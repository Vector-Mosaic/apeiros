from __future__ import annotations

import copy
import hashlib
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptJournal,
    ExecutionFence,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    PreparedAttemptReceipt,
    ResearchAttemptAdapter,
    sha256_file,
)

import research_core.mission_model as mission_model_module  # noqa: E402

from research_core.attempt_contract import (  # noqa: E402
    PreparedAttemptBinding,
    derive_mission_intent_bindings,
    execution_configuration_digest,
    session_semantic_intent_digest,
    validate_frozen_intent_binding,
    validate_session_execution_intent,
    workstation_attempt_intent_binding,
)

from research_core.mission_model import (  # noqa: E402
    CONTROLLER_ONLY_SESSION_FUNCTIONS,
    CURRENT_ATTEMPT_RESOURCE_KINDS,
    CURRENT_CUMULATIVE_RESOURCE_KINDS,
    CURRENT_PEAK_RESOURCE_KINDS,
    MissionFenceReason,
    MissionStateTransitionCertificate,
    MissionTransitionKind,
    STRATEGY_READY_SESSION_FUNCTIONS,
    activate_planned_session,
    aggregate_current_authorization_resources,
    apply_atomic_session_creation,
    append_prepared_attempt_reference,
    close_mission,
    derive_current_attempt_allocation,
    fence_mission,
    issue_mission_state_transition,
    restrictive_subset_failure,
    session_execution_chain_digest,
    session_plan_digest,
    validate_current_final_accounting,
    validate_atomic_session_creation,
    validate_mission_bundle,
    validate_successor_session,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_semantics import SessionFunction  # noqa: E402
from research_core_test_support import (  # noqa: E402
    DEFAULT_CONTEXT_PACKET_BYTES,
    child_authorization,
    mission_bundle_document,
    multi_scope_mission_bundle_document,
    planned_session_creation_payload,
    refresh_pair,
    root_authorization,
    session_and_context,
    settled_mission_bundle_document,
    successor_mission_control_document,
)


_SQLITE_INTEGER_MAX = (1 << 63) - 1


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _current_mission_document(*, max_attempts: int = 2) -> dict:
    document = mission_bundle_document()
    session = document["sessions"][0]
    context = document["contexts"][0]
    policy = {
        "schema_version": 1,
        "max_attempts": max_attempts,
        "retryable_termination_classes": (
            [] if max_attempts == 1 else ["provider_failed"]
        ),
    }
    session.update(
        {
            "attempt_policy": policy,
            "execution_chain": [],
            "execution_chain_sha256": session_execution_chain_digest([]),
        }
    )
    refresh_pair(session, context)
    allocation = derive_current_attempt_allocation(
        policy,
        vcpu=1,
        memory_mb=512,
        disk_mb=1024,
        timeout_seconds=60,
        max_output_bytes=1024,
    )
    document["reservations"] = [
        {
            "reservation_id": f"reservation.{kind}",
            "session_id": session["session_id"],
            "resource_kind": kind,
            "amount": amount,
            "status": "reserved",
            "attempt_id": None,
        }
        for kind, amount in sorted(allocation.items())
    ]
    for index, authorization in enumerate(document["authorizations"]):
        for kind, amount in allocation.items():
            authorization["resource_ceilings"][kind] = amount * (
                2 if index == 0 else 1
            )
    return document


def _current_attempt_reference(
    attempt_id: str,
    *,
    sequence: int,
    previous_attempt_id: str | None,
) -> dict:
    return {
        "contract_version": 2,
        "attempt_id": attempt_id,
        "session_id": "session.1",
        "session_revision": 1,
        "execution_intent_id": "intent.current.1",
        "intent_sha256": _sha("current.intent"),
        "allocation_id": "allocation.current.1",
        "allocation_sha256": _sha("current.allocation"),
        "attempt_chain_id": "chain.current.1",
        "attempt_sequence": sequence,
        "previous_attempt_id": previous_attempt_id,
        "fence_id": "fence.current.1",
        "fence_sha256": _sha("current.fence"),
        "intent_binding_digest": _sha("current.intent-binding"),
        "journal_record_sha256": _sha(f"{attempt_id}.journal"),
        "staged_inventory_sha256": _sha(f"{attempt_id}.staged"),
        "prepared_receipt_sha256": _sha(f"{attempt_id}.receipt"),
        "journal_schema_version": 6,
        "attempt_owner": "workstation_control",
    }


def _current_disposition(
    disposition_id: str,
    *,
    action: str,
) -> dict:
    return {
        "disposition_id": disposition_id,
        "disposition_sha256": _sha(f"{disposition_id}.document"),
        "action": action,
        "termination_observation_sha256": _sha(
            f"{disposition_id}.termination"
        ),
    }


class MissionModelTests(unittest.TestCase):
    def test_success_reuse_matches_observed_case_request_distribution(self) -> None:
        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        documents = []
        for second in range(5):
            document = mission_bundle_document()
            document["evaluated_at"] = (
                f"2026-08-04T12:00:{second:02d}+00:00"
            )
            documents.append(document)
        requests = (
            [documents[0]] * 14
            + [documents[1]] * 8
            + [documents[2]] * 6
            + [documents[3]] * 5
            + [documents[4]]
        )
        uncached = mission_model_module._validate_mission_bundle_uncached
        with patch.object(
            mission_model_module,
            "_validate_mission_bundle_uncached",
            wraps=uncached,
        ) as traversals:
            results = [
                validate_mission_bundle(copy.deepcopy(document))
                for document in requests
            ]
        self.assertTrue(all(result.ok for result in results))
        self.assertEqual(len(requests), 34)
        self.assertEqual(traversals.call_count, 5)

    def test_success_reuse_misses_when_either_schema_bytes_change(self) -> None:
        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        document = mission_bundle_document()
        baseline = mission_model_module._mission_validation_schema_digests()
        uncached = mission_model_module._validate_mission_bundle_uncached
        with patch.object(
            mission_model_module,
            "_validate_mission_bundle_uncached",
            wraps=uncached,
        ) as traversals:
            self.assertTrue(validate_mission_bundle(document).ok)
            self.assertTrue(validate_mission_bundle(copy.deepcopy(document)).ok)
            with patch.object(
                mission_model_module,
                "_mission_validation_schema_digests",
                return_value=("0" * 64, baseline[1]),
            ):
                self.assertTrue(validate_mission_bundle(document).ok)
                self.assertTrue(validate_mission_bundle(document).ok)
            with patch.object(
                mission_model_module,
                "_mission_validation_schema_digests",
                return_value=(baseline[0], "1" * 64),
            ):
                self.assertTrue(validate_mission_bundle(document).ok)
                self.assertTrue(validate_mission_bundle(document).ok)
        self.assertEqual(traversals.call_count, 3)

    def test_invalid_mission_results_are_never_reused(self) -> None:
        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        invalid = mission_bundle_document()
        invalid["kind"] = "not_a_research_mission_bundle"
        uncached = mission_model_module._validate_mission_bundle_uncached
        with patch.object(
            mission_model_module,
            "_validate_mission_bundle_uncached",
            wraps=uncached,
        ) as traversals:
            first = validate_mission_bundle(invalid)
            second = validate_mission_bundle(copy.deepcopy(invalid))
        self.assertFalse(first.ok)
        self.assertFalse(second.ok)
        self.assertEqual(traversals.call_count, 2)

    def test_success_reuse_cannot_normalize_invalid_set_as_valid_array(self) -> None:
        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        valid = mission_bundle_document()
        invalid = copy.deepcopy(valid)
        invalid["holds"] = set()
        uncached = mission_model_module._validate_mission_bundle_uncached
        with patch.object(
            mission_model_module,
            "_validate_mission_bundle_uncached",
            wraps=uncached,
        ) as traversals:
            warmed = validate_mission_bundle(valid)
            rejected = validate_mission_bundle(invalid)
        self.assertTrue(warmed.ok, warmed.failure)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.location, "mission_bundle.holds")
        self.assertEqual(traversals.call_count, 2)

    def test_ambiguous_mapping_keys_and_cycles_are_never_cache_eligible(self) -> None:
        non_string_key = mission_bundle_document()
        non_string_key[1] = []  # type: ignore[index]
        self.assertIsNone(
            mission_model_module._mission_validation_cache_key(non_string_key)
        )

        cyclic = mission_bundle_document()
        cyclic["holds"].append(cyclic["holds"])
        self.assertIsNone(mission_model_module._mission_validation_cache_key(cyclic))

    def test_custom_mapping_and_sequence_cannot_inherit_warmed_success(self) -> None:
        class OmitItemsDict(dict):
            def items(self):
                return (
                    (key, value)
                    for key, value in super().items()
                    if key != "unexpected"
                )

        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        valid = mission_bundle_document()
        self.assertTrue(validate_mission_bundle(valid).ok)

        deceptive = OmitItemsDict(copy.deepcopy(valid))
        deceptive["unexpected"] = []
        self.assertIsNone(
            mission_model_module._mission_validation_cache_key(deceptive)
        )
        rejected = validate_mission_bundle(deceptive)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.location, "mission_bundle")

        generic_sequence = copy.deepcopy(valid)
        generic_sequence["holds"] = range(0)
        self.assertIsNone(
            mission_model_module._mission_validation_cache_key(generic_sequence)
        )
        with self.assertRaisesRegex(TypeError, "range"):
            validate_mission_bundle(generic_sequence)

    def test_success_reuse_is_bounded_and_evicts_least_recent_content(self) -> None:
        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        documents = []
        for second in range(9):
            document = mission_bundle_document()
            document["evaluated_at"] = (
                f"2026-08-04T12:00:{second:02d}+00:00"
            )
            documents.append(document)
        uncached = mission_model_module._validate_mission_bundle_uncached
        with patch.object(
            mission_model_module,
            "_validate_mission_bundle_uncached",
            wraps=uncached,
        ) as traversals:
            for document in documents:
                self.assertTrue(validate_mission_bundle(document).ok)
            self.assertEqual(
                len(mission_model_module._MISSION_VALIDATION_SUCCESS_CACHE),
                mission_model_module._MISSION_VALIDATION_SUCCESS_CACHE_MAX_ENTRIES,
            )
            self.assertTrue(validate_mission_bundle(documents[0]).ok)
            self.assertTrue(validate_mission_bundle(documents[-1]).ok)
        self.assertEqual(traversals.call_count, 10)

    def test_reused_success_returns_fresh_nonpoisonable_values(self) -> None:
        mission_model_module._clear_mission_validation_success_cache_for_tests()
        self.addCleanup(
            mission_model_module._clear_mission_validation_success_cache_for_tests
        )
        document = mission_bundle_document()
        first = validate_mission_bundle(document)
        second = validate_mission_bundle(copy.deepcopy(document))
        self.assertTrue(first.ok, first.failure)
        self.assertTrue(second.ok, second.failure)
        self.assertIsNot(first.value, second.value)
        assert second.value is not None
        with self.assertRaises(TypeError):
            second.value.document["project_id"] = "poisoned"  # type: ignore[index]
        with self.assertRaises(AttributeError):
            second.value.document["missions"].append({})  # type: ignore[union-attr]

        # Even a caller deliberately bypassing frozen-dataclass protection can
        # corrupt only its fresh wrapper, never the retained exact bytes.
        object.__setattr__(second.value, "document", {"poisoned": True})
        third = validate_mission_bundle(copy.deepcopy(document))
        self.assertTrue(third.ok, third.failure)
        assert third.value is not None
        self.assertEqual(third.value.document["project_id"], document["project_id"])

    def prepared_current_attempt_fixture(self) -> dict:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        work = root / "work"
        work.mkdir()
        output = root / "output"
        prompt = root / "prompt.txt"
        prompt.write_bytes(DEFAULT_CONTEXT_PACKET_BYTES)

        backend = FakeProviderBackend()
        provider = FakeAttemptProvider(backend)
        adapter = ResearchAttemptAdapter(
            AttemptJournal(root / "attempts.sqlite"),
            [provider],
            source_verifier=FakeSourceVerifier(),
        )
        capability = provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        mission_document = _current_mission_document(max_attempts=2)
        mission = validate_mission_bundle(mission_document)
        self.assertTrue(mission.ok, mission.failure)
        bindings = derive_mission_intent_bindings(mission.value, "session.1")
        self.assertTrue(bindings.ok, bindings.failure)
        exact = deep_thaw(bindings.value)
        session = mission.value.document["sessions"][0]
        document = {
            "schema_version": 5,
            "kind": "research_session_execution_intent",
            "intent_id": "intent.current.prepared.1",
            "project_id": exact["project_id"],
            "project_digest": exact["project_digest"],
            "coordination_id": exact["coordination_id"],
            "coordination_digest": exact["coordination_digest"],
            "mission_id": exact["mission_id"],
            "mission_digest": exact["mission_digest"],
            "mission_revision": session["mission_revision"],
            "authorization_id": exact["authorization_id"],
            "authorization_digest": exact["authorization_digest"],
            "authorization_revision": session["authorization_revision"],
            "control_revision": session["control_revision"],
            "topology": session["topology"],
            "session_function": session["session_function"],
            "input_references": deep_thaw(session["input_references"]),
            "strategy_id": session["strategy_id"],
            "strategy_digest": exact["strategy_digest"],
            "strategy_revision": session["strategy_revision"],
            "branch_id": session["branch_id"],
            "branch_digest": exact["branch_digest"],
            "branch_revision": session["branch_revision"],
            "context_id": exact["context_id"],
            "context_digest": exact["context_digest"],
            "context_revision": session["context_revision"],
            "session_id": exact["session_id"],
            "session_digest": exact["session_digest"],
            "session_revision": session["revision"],
            "semantic_work_unit_id": exact["semantic_work_unit_id"],
            "semantic_work_unit_digest": exact["semantic_work_unit_digest"],
            "configuration_id": "configuration.current.prepared.1",
            "configuration_digest": "0" * 64,
            "candidate_revisions": deep_thaw(session["candidate_revisions"]),
            "explicit_no_candidate": session["explicit_no_candidate"],
            "source_commit": "c" * 40,
            "source_tree_sha256": _sha("prepared.source"),
            "semantic_intent_sha256": "0" * 64,
            "requested_action": session["requested_action"],
            "role": session["role"],
            "question": session["question"],
            "output_contract_sha256": session["output_contract_sha256"],
            "provider_fence_id": "fence.current.prepared.1",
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
                "max_output_bytes": 1024,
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
            "execution_policy_sha256": mission.value.document["contexts"][0][
                "context_manifest"
            ]["execution_policy_sha256"],
            "context_composition_policy_sha256": mission.value.document[
                "contexts"
            ][0]["context_manifest"]["selection_policy_sha256"],
            "provider_input_capability_sha256": capability.digest,
            "source_attachments": [],
            "working_directory": str(work),
            "prompt_path": str(prompt),
            "prompt_digest": sha256_file(prompt),
            "output_root": str(output),
            "result_schema_version": 5,
            "created_at": "2026-08-05T00:00:00Z",
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }
        document["configuration_digest"] = execution_configuration_digest(document)
        document["semantic_intent_sha256"] = session_semantic_intent_digest(document)
        intent = validate_session_execution_intent(document, repo_root=REPO_ROOT)
        self.assertTrue(intent.ok, intent.failure)
        scoped = validate_frozen_intent_binding(intent.value, mission.value)
        self.assertTrue(scoped.ok, scoped.failure)

        workstation_intent = workstation_attempt_intent_binding(intent.value)
        fence = ExecutionFence(
            fence_id=document["provider_fence_id"],
            provider_id=document["provider_id"],
            coordination_id=document["coordination_id"],
            coordination_digest=document["coordination_digest"],
            authorization_id=document["authorization_id"],
            authorization_digest=document["authorization_digest"],
            source_commit=document["source_commit"],
            source_digest=document["source_tree_sha256"],
        )
        adapter.install_fence(fence)
        record = adapter.prepare(workstation_intent, fence_id=fence.fence_id)
        receipt = adapter.issue_prepared_attempt_receipt(record.attempt_id)
        allocation = {
            item["resource_kind"]: item["amount"]
            for item in mission.value.document["reservations"]
        }
        allocation_sha256 = hashlib.sha256(
            canonical_json_bytes(
                {
                    "schema": "mathematical_research.attempt_allocation.v1",
                    "session_id": session["session_id"],
                    "resources": allocation,
                }
            )
        ).hexdigest()
        prepared = PreparedAttemptBinding(
            contract_version=2,
            binding_id=f"prepared-binding.{record.attempt_id}",
            intent_id=intent.value.document["intent_id"],
            intent_digest=intent.value.digest_sha256,
            project_id=session["project_id"],
            mission_id=session["mission_id"],
            session_id=session["session_id"],
            session_revision=session["revision"],
            attempt_id=receipt.attempt_id,
            attempt_chain_id=receipt.chain_id,
            attempt_sequence=receipt.attempt_sequence,
            previous_attempt_id=receipt.previous_attempt_id,
            allocation_id=f"allocation.{session['session_id']}",
            allocation_sha256=allocation_sha256,
            fence_id=receipt.fence_id,
            fence_digest=fence.binding_digest,
            intent_binding_digest=receipt.intent_binding_digest,
            journal_record_sha256=receipt.journal_record_sha256,
            staged_inventory_sha256=receipt.staged_inventory_sha256,
            prepared_receipt_sha256=receipt.digest,
            coordination_id=document["coordination_id"],
            coordination_digest=document["coordination_digest"],
            authorization_id=document["authorization_id"],
            authorization_digest=document["authorization_digest"],
        )
        return {
            "mission": mission.value,
            "adapter": adapter,
            "provider": provider,
            "record": record,
            "receipt": receipt,
            "prepared": prepared,
            "intent": intent.value,
            "intent_document": document,
            "root": root,
        }

    def test_append_prepared_attempt_requires_live_exact_authorities_and_replay(
        self,
    ) -> None:
        fixture = self.prepared_current_attempt_fixture()
        mission = fixture["mission"]
        prepared = fixture["prepared"]
        receipt = fixture["receipt"]
        intent = fixture["intent"]
        adapter = fixture["adapter"]
        planned_digest = mission.document["sessions"][0][
            "planned_session_digest"
        ]

        appended = append_prepared_attempt_reference(
            mission,
            prepared,
            receipt,
            intent,
            attempt_adapter=adapter,
        )
        self.assertTrue(appended.ok, appended.failure)
        self.assertEqual(appended.metrics["attempt_reference_replayed"], False)
        appended_document = deep_thaw(appended.value.document)
        appended_session = appended_document["sessions"][0]
        self.assertEqual(appended_session["attempt_refs"], [prepared.attempt_id])
        self.assertEqual(
            appended_session["execution_chain"],
            [{"attempt_id": prepared.attempt_id, "current_disposition": None}],
        )
        self.assertEqual(
            appended_session["execution_chain_sha256"],
            session_execution_chain_digest(appended_session["execution_chain"]),
        )
        self.assertEqual(
            appended_session["planned_session_digest"],
            planned_digest,
        )
        self.assertEqual(
            appended_document["attempt_references"],
            [
                {
                    "contract_version": prepared.contract_version,
                    "attempt_id": receipt.attempt_id,
                    "session_id": prepared.session_id,
                    "session_revision": prepared.session_revision,
                    "execution_intent_id": intent.document["intent_id"],
                    "intent_sha256": intent.digest_sha256,
                    "allocation_id": prepared.allocation_id,
                    "allocation_sha256": prepared.allocation_sha256,
                    "attempt_chain_id": receipt.chain_id,
                    "attempt_sequence": receipt.attempt_sequence,
                    "previous_attempt_id": receipt.previous_attempt_id,
                    "fence_id": receipt.fence_id,
                    "fence_sha256": prepared.fence_digest,
                    "intent_binding_digest": receipt.intent_binding_digest,
                    "journal_record_sha256": receipt.journal_record_sha256,
                    "staged_inventory_sha256": receipt.staged_inventory_sha256,
                    "prepared_receipt_sha256": receipt.digest,
                    "journal_schema_version": receipt.journal_schema_version,
                    "attempt_owner": "workstation_control",
                }
            ],
        )

        replay = append_prepared_attempt_reference(
            appended.value,
            prepared,
            receipt,
            intent,
            attempt_adapter=adapter,
        )
        self.assertTrue(replay.ok, replay.failure)
        self.assertIs(replay.value, appended.value)
        self.assertEqual(replay.metrics["attempt_reference_replayed"], True)

        invalid_replay_binding = replace(
            prepared,
            allocation_id="allocation.conflicting",
            allocation_sha256=_sha("allocation.conflicting"),
        )
        invalid_replay = append_prepared_attempt_reference(
            appended.value,
            invalid_replay_binding,
            receipt,
            intent,
            attempt_adapter=adapter,
        )
        self.assertFalse(invalid_replay.ok)
        self.assertEqual(
            invalid_replay.failure.code,
            "mission_attempt_reference_conflict",
        )

        structural_receipt = PreparedAttemptReceipt(**receipt.as_dict())
        structural = append_prepared_attempt_reference(
            mission,
            prepared,
            structural_receipt,
            intent,
            attempt_adapter=adapter,
        )
        self.assertFalse(structural.ok)
        self.assertEqual(
            structural.failure.code,
            "mission_attempt_reference_invalid",
        )

        omitted_intent = append_prepared_attempt_reference(
            mission,
            prepared,
            receipt,
            None,
            attempt_adapter=adapter,
        )
        self.assertFalse(omitted_intent.ok)
        self.assertEqual(
            omitted_intent.failure.code,
            "mission_attempt_reference_invalid",
        )

        wrong_intent_document = copy.deepcopy(fixture["intent_document"])
        wrong_intent_document["configuration_id"] = "configuration.wrong"
        wrong_intent_document["configuration_digest"] = (
            execution_configuration_digest(wrong_intent_document)
        )
        wrong_intent_document["semantic_intent_sha256"] = (
            session_semantic_intent_digest(wrong_intent_document)
        )
        wrong_intent = validate_session_execution_intent(
            wrong_intent_document,
            repo_root=REPO_ROOT,
        )
        self.assertTrue(wrong_intent.ok, wrong_intent.failure)
        wrong_intent_append = append_prepared_attempt_reference(
            mission,
            prepared,
            receipt,
            wrong_intent.value,
            attempt_adapter=adapter,
        )
        self.assertFalse(wrong_intent_append.ok)
        self.assertEqual(
            wrong_intent_append.failure.code,
            "mission_attempt_reference_invalid",
        )

        foreign_adapter = ResearchAttemptAdapter(
            AttemptJournal(fixture["root"] / "foreign-attempts.sqlite"),
            [FakeAttemptProvider(FakeProviderBackend())],
            source_verifier=FakeSourceVerifier(),
        )
        wrong_adapter = append_prepared_attempt_reference(
            mission,
            prepared,
            receipt,
            intent,
            attempt_adapter=foreign_adapter,
        )
        self.assertFalse(wrong_adapter.ok)
        self.assertEqual(
            wrong_adapter.failure.code,
            "mission_attempt_reference_invalid",
        )

        revoked = adapter.revoke_fence(receipt.fence_id)
        self.assertEqual(
            next(
                item.state.value
                for item in revoked
                if item.attempt_id == prepared.attempt_id
            ),
            "fenced",
        )
        progressed_replay = append_prepared_attempt_reference(
            appended.value,
            prepared,
            receipt,
            intent,
            attempt_adapter=adapter,
        )
        self.assertTrue(progressed_replay.ok, progressed_replay.failure)
        self.assertIs(progressed_replay.value, appended.value)
        self.assertEqual(
            progressed_replay.metrics["attempt_reference_replayed"], True
        )

        stale = append_prepared_attempt_reference(
            mission,
            prepared,
            receipt,
            intent,
            attempt_adapter=adapter,
        )
        self.assertFalse(stale.ok)
        self.assertEqual(stale.failure.code, "mission_attempt_reference_invalid")

    def test_current_session_union_and_plan_digest_boundaries(self) -> None:
        legacy_document = mission_bundle_document()
        legacy_session = legacy_document["sessions"][0]
        legacy_digest = legacy_session["planned_session_digest"]
        legacy = validate_mission_bundle(legacy_document)
        self.assertTrue(legacy.ok, legacy.failure)
        self.assertNotIn("attempt_policy", legacy_session)
        self.assertEqual(session_plan_digest(legacy_session), legacy_digest)

        current_document = _current_mission_document(max_attempts=2)
        current_session = current_document["sessions"][0]
        current = validate_mission_bundle(current_document)
        self.assertTrue(current.ok, current.failure)
        self.assertEqual(
            set(current_session)
            - set(legacy_session),
            {"attempt_policy", "execution_chain", "execution_chain_sha256"},
        )
        self.assertEqual(
            session_plan_digest(current_session),
            current_session["planned_session_digest"],
        )
        self.assertNotEqual(current_session["planned_session_digest"], legacy_digest)

        changed_policy = copy.deepcopy(current_session)
        changed_policy["attempt_policy"] = {
            "schema_version": 1,
            "max_attempts": 1,
            "retryable_termination_classes": [],
        }
        self.assertNotEqual(
            session_plan_digest(changed_policy),
            current_session["planned_session_digest"],
        )

        bookkeeping_only = copy.deepcopy(current_session)
        bookkeeping_only["attempt_refs"] = ["attempt.digest-only"]
        bookkeeping_only["execution_chain"] = [
            {"attempt_id": "attempt.digest-only", "current_disposition": None}
        ]
        bookkeeping_only["execution_chain_sha256"] = (
            session_execution_chain_digest(bookkeeping_only["execution_chain"])
        )
        bookkeeping_only["lifecycle"] = "held"
        self.assertEqual(
            session_plan_digest(bookkeeping_only),
            current_session["planned_session_digest"],
        )

        for missing in (
            "attempt_policy",
            "execution_chain",
            "execution_chain_sha256",
        ):
            with self.subTest(missing=missing):
                partial = copy.deepcopy(current_document)
                partial["sessions"][0].pop(missing)
                rejected = validate_mission_bundle(partial)
                self.assertFalse(rejected.ok)
                self.assertEqual(rejected.failure.code, "mission_contract_invalid")

    def test_current_attempt_reference_and_execution_chain_are_exactly_ordered(
        self,
    ) -> None:
        document = _current_mission_document(max_attempts=2)
        first = _current_attempt_reference(
            "attempt.current.1",
            sequence=1,
            previous_attempt_id=None,
        )
        second = _current_attempt_reference(
            "attempt.current.2",
            sequence=2,
            previous_attempt_id="attempt.current.1",
        )
        first_disposition = _current_disposition(
            "disposition.current.1",
            action="retry_authorized",
        )
        session = document["sessions"][0]
        session["attempt_refs"] = [first["attempt_id"], second["attempt_id"]]
        session["execution_chain"] = [
            {
                "attempt_id": first["attempt_id"],
                "current_disposition": first_disposition,
            },
            {"attempt_id": second["attempt_id"], "current_disposition": None},
        ]
        session["execution_chain_sha256"] = session_execution_chain_digest(
            session["execution_chain"]
        )
        document["attempt_references"] = [first, second]

        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)
        accepted_session = accepted.value.document["sessions"][0]
        self.assertEqual(
            accepted_session["attempt_refs"],
            ("attempt.current.1", "attempt.current.2"),
        )
        self.assertIsNone(
            accepted_session["execution_chain"][-1]["current_disposition"]
        )

        reversed_ids = copy.deepcopy(document)
        reversed_ids["sessions"][0]["attempt_refs"].reverse()
        rejected = validate_mission_bundle(reversed_ids)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

        reversed_references = copy.deepcopy(document)
        reversed_references["attempt_references"].reverse()
        rejected = validate_mission_bundle(reversed_references)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

        reversed_chain = copy.deepcopy(document)
        reversed_chain["sessions"][0]["execution_chain"][0]["attempt_id"] = (
            second["attempt_id"]
        )
        reversed_chain["sessions"][0]["execution_chain"][1]["attempt_id"] = (
            first["attempt_id"]
        )
        reversed_chain["sessions"][0]["execution_chain_sha256"] = (
            session_execution_chain_digest(
                reversed_chain["sessions"][0]["execution_chain"]
            )
        )
        rejected = validate_mission_bundle(reversed_chain)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

        null_before_tail = copy.deepcopy(document)
        null_before_tail["sessions"][0]["execution_chain"][0][
            "current_disposition"
        ] = None
        null_before_tail["sessions"][0]["execution_chain_sha256"] = (
            session_execution_chain_digest(
                null_before_tail["sessions"][0]["execution_chain"]
            )
        )
        rejected = validate_mission_bundle(null_before_tail)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

        for action in ("terminal_operational", "invented_action"):
            with self.subTest(non_tail_action=action):
                wrong_action = copy.deepcopy(document)
                wrong_action["sessions"][0]["execution_chain"][0][
                    "current_disposition"
                ]["action"] = action
                wrong_action["sessions"][0]["execution_chain_sha256"] = (
                    session_execution_chain_digest(
                        wrong_action["sessions"][0]["execution_chain"]
                    )
                )
                rejected = validate_mission_bundle(wrong_action)
                self.assertFalse(rejected.ok)
                self.assertIn(
                    rejected.failure.code,
                    {
                        "mission_attempt_chain_invalid",
                        "mission_attempt_disposition_invalid",
                    },
                )

        broken_lineage = copy.deepcopy(document)
        broken_lineage["attempt_references"][1]["previous_attempt_id"] = (
            "attempt.unrelated"
        )
        rejected = validate_mission_bundle(broken_lineage)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

        drifted_binding = copy.deepcopy(document)
        drifted_binding["attempt_references"][1]["intent_binding_digest"] = _sha(
            "drifted.intent-binding"
        )
        rejected = validate_mission_bundle(drifted_binding)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

        drifted_fence = copy.deepcopy(document)
        drifted_fence["attempt_references"][1]["fence_sha256"] = _sha(
            "drifted.fence"
        )
        rejected = validate_mission_bundle(drifted_fence)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

        wrong_chain_digest = copy.deepcopy(document)
        wrong_chain_digest["sessions"][0]["execution_chain_sha256"] = "0" * 64
        rejected = validate_mission_bundle(wrong_chain_digest)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_chain_invalid")

    def test_exact_semantic_pending_session_retains_frozen_candidate_revision(
        self,
    ) -> None:
        document = _current_mission_document(max_attempts=1)
        session = document["sessions"][0]
        attempt = _current_attempt_reference(
            "attempt.1",
            sequence=1,
            previous_attempt_id=None,
        )
        termination_sha256 = _sha("attempt.1.termination")
        disposition_document = {
            "schema_version": 1,
            "kind": "session_attempt_disposition",
            "disposition_id": "disposition.current.semantic-pending",
            "attempt_id": attempt["attempt_id"],
            "transition_sequence": 1,
            "action": "semantic_pending",
            "normalized_reason": "provider_succeeded",
            "termination_observation_sha256": termination_sha256,
        }
        disposition = {
            "disposition_id": disposition_document["disposition_id"],
            "disposition_sha256": hashlib.sha256(
                canonical_json_bytes(disposition_document)
            ).hexdigest(),
            "action": disposition_document["action"],
            "termination_observation_sha256": termination_sha256,
        }
        session["attempt_refs"] = [attempt["attempt_id"]]
        session["execution_chain"] = [
            {
                "attempt_id": attempt["attempt_id"],
                "current_disposition": disposition,
            }
        ]
        session["execution_chain_sha256"] = session_execution_chain_digest(
            session["execution_chain"]
        )
        document["attempt_references"] = [attempt]

        previous = copy.deepcopy(document["candidates"][0])
        candidate = document["candidates"][0]
        candidate["revision"] = 2
        candidate["previous_revision"] = 1
        candidate["genealogy"] = [
            {
                "candidate_id": previous["candidate_id"],
                "revision": previous["revision"],
                "digest_sha256": hashlib.sha256(
                    canonical_json_bytes(previous)
                ).hexdigest(),
            }
        ]

        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)

        forged = copy.deepcopy(document)
        forged["sessions"][0]["execution_chain"][0]["current_disposition"][
            "disposition_sha256"
        ] = "0" * 64
        forged["sessions"][0]["execution_chain_sha256"] = (
            session_execution_chain_digest(
                forged["sessions"][0]["execution_chain"]
            )
        )
        rejected = validate_mission_bundle(forged)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")
        self.assertEqual(
            rejected.failure.location,
            "mission_bundle.sessions[0].candidate_revisions",
        )

    def test_current_and_legacy_attempt_reference_generations_cannot_mix(self) -> None:
        current_document = _current_mission_document(max_attempts=2)
        legacy_reference = copy.deepcopy(
            settled_mission_bundle_document()["attempt_references"][0]
        )
        current_session = current_document["sessions"][0]
        current_session["attempt_refs"] = [legacy_reference["attempt_id"]]
        current_session["execution_chain"] = [
            {
                "attempt_id": legacy_reference["attempt_id"],
                "current_disposition": None,
            }
        ]
        current_session["execution_chain_sha256"] = session_execution_chain_digest(
            current_session["execution_chain"]
        )
        current_document["attempt_references"] = [legacy_reference]
        rejected = validate_mission_bundle(current_document)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

        legacy_document = mission_bundle_document()
        current_reference = _current_attempt_reference(
            "attempt.current.1",
            sequence=1,
            previous_attempt_id=None,
        )
        legacy_document["sessions"][0]["attempt_refs"] = [
            current_reference["attempt_id"]
        ]
        legacy_document["attempt_references"] = [current_reference]
        rejected = validate_mission_bundle(legacy_document)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

    def test_current_prepared_reference_fails_closed_on_legacy_final_state(
        self,
    ) -> None:
        document = _current_mission_document(max_attempts=1)
        reference = _current_attempt_reference(
            "attempt.current.prepared.1",
            sequence=1,
            previous_attempt_id=None,
        )
        session = document["sessions"][0]
        session["attempt_refs"] = [reference["attempt_id"]]
        session["execution_chain"] = [
            {
                "attempt_id": reference["attempt_id"],
                "current_disposition": None,
            }
        ]
        session["execution_chain_sha256"] = session_execution_chain_digest(
            session["execution_chain"]
        )
        document["attempt_references"] = [reference]
        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)

        closed = copy.deepcopy(document)
        closed["sessions"][0]["lifecycle"] = "closed"
        rejected = validate_mission_bundle(closed)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_settlement_invalid")

        for status in ("settled", "released"):
            with self.subTest(legacy_reservation_status=status):
                legacy_final = copy.deepcopy(document)
                for reservation in legacy_final["reservations"]:
                    reservation["status"] = status
                    reservation["attempt_id"] = (
                        reference["attempt_id"] if status == "settled" else None
                    )
                if status == "settled":
                    settlement = copy.deepcopy(
                        settled_mission_bundle_document()["settlements"][0]
                    )
                    settlement.update(
                        {
                            "reservation_ids": [
                                item["reservation_id"]
                                for item in legacy_final["reservations"]
                            ],
                            "attempt_id": reference["attempt_id"],
                            "execution_intent_id": reference[
                                "execution_intent_id"
                            ],
                        }
                    )
                    legacy_final["settlements"] = [settlement]
                rejected = validate_mission_bundle(legacy_final)
                self.assertFalse(rejected.ok)
                self.assertEqual(
                    rejected.failure.code,
                    "mission_accounting_invalid",
                )
                self.assertTrue(rejected.failure.location.endswith(".status"))

    def test_current_allocation_is_exact_nine_dimension_signed_sqlite_vector(
        self,
    ) -> None:
        policy = {
            "schema_version": 1,
            "max_attempts": 2,
            "retryable_termination_classes": ["provider_failed"],
        }
        allocation = derive_current_attempt_allocation(
            policy,
            vcpu=2,
            memory_mb=512,
            disk_mb=1024,
            timeout_seconds=30,
            max_output_bytes=4096,
        )
        self.assertEqual(tuple(sorted(allocation)), CURRENT_ATTEMPT_RESOURCE_KINDS)
        self.assertEqual(
            dict(allocation),
            {
                "attempt_count": 2,
                "disk_mb": 1024,
                "memory_mb": 512,
                "output_bytes": 8192,
                "retained_disk_mb": 2048,
                "runtime_seconds": 60,
                "timeout_seconds": 30,
                "vcpu": 2,
                "vcpu_seconds": 120,
            },
        )

        equality_policy = {
            "schema_version": 1,
            "max_attempts": _SQLITE_INTEGER_MAX,
            "retryable_termination_classes": ["provider_failed"],
        }
        equality = derive_current_attempt_allocation(
            equality_policy,
            vcpu=1,
            memory_mb=1,
            disk_mb=1,
            timeout_seconds=1,
            max_output_bytes=1,
        )
        for kind in CURRENT_CUMULATIVE_RESOURCE_KINDS:
            self.assertEqual(equality[kind], _SQLITE_INTEGER_MAX)

        for parameter in (
            "vcpu",
            "memory_mb",
            "disk_mb",
            "timeout_seconds",
            "max_output_bytes",
        ):
            with self.subTest(boolean_parameter=parameter):
                values = {
                    "vcpu": 1,
                    "memory_mb": 1,
                    "disk_mb": 1,
                    "timeout_seconds": 1,
                    "max_output_bytes": 1,
                }
                values[parameter] = True
                with self.assertRaises(ValueError):
                    derive_current_attempt_allocation(policy, **values)

        with self.assertRaisesRegex(ValueError, "signed SQLite"):
            derive_current_attempt_allocation(
                policy,
                vcpu=_SQLITE_INTEGER_MAX + 1,
                memory_mb=1,
                disk_mb=1,
                timeout_seconds=1,
                max_output_bytes=1,
            )
        with self.assertRaisesRegex(ValueError, "signed SQLite"):
            derive_current_attempt_allocation(
                {
                    "schema_version": 1,
                    "max_attempts": _SQLITE_INTEGER_MAX + 1,
                    "retryable_termination_classes": ["provider_failed"],
                },
                vcpu=1,
                memory_mb=1,
                disk_mb=1,
                timeout_seconds=1,
                max_output_bytes=1,
            )

    def test_current_session_policy_and_reservation_use_signed_sqlite_bounds(
        self,
    ) -> None:
        document = _current_mission_document(max_attempts=1)
        session = document["sessions"][0]
        context = document["contexts"][0]
        policy = {
            "schema_version": 1,
            "max_attempts": _SQLITE_INTEGER_MAX,
            "retryable_termination_classes": ["provider_failed"],
        }
        session["attempt_policy"] = policy
        refresh_pair(session, context)
        allocation = derive_current_attempt_allocation(
            policy,
            vcpu=1,
            memory_mb=1,
            disk_mb=1,
            timeout_seconds=1,
            max_output_bytes=1,
        )
        document["reservations"] = [
            {
                "reservation_id": f"reservation.boundary.{kind}",
                "session_id": session["session_id"],
                "resource_kind": kind,
                "amount": amount,
                "status": "reserved",
                "attempt_id": None,
            }
            for kind, amount in sorted(allocation.items())
        ]
        for authorization in document["authorizations"]:
            for kind, amount in allocation.items():
                authorization["resource_ceilings"][kind] = amount

        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)

        over_policy = copy.deepcopy(document)
        over_policy["sessions"][0]["attempt_policy"]["max_attempts"] = (
            _SQLITE_INTEGER_MAX + 1
        )
        refresh_pair(over_policy["sessions"][0], over_policy["contexts"][0])
        rejected = validate_mission_bundle(over_policy)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_attempt_policy_invalid")
        self.assertTrue(rejected.failure.location.endswith(".max_attempts"))

        for invalid_amount in (True, _SQLITE_INTEGER_MAX + 1):
            with self.subTest(reservation_amount=invalid_amount):
                over_reservation = copy.deepcopy(document)
                target = next(
                    item
                    for item in over_reservation["reservations"]
                    if item["resource_kind"] == "attempt_count"
                )
                target["amount"] = invalid_amount
                rejected = validate_mission_bundle(over_reservation)
                self.assertFalse(rejected.ok)
                self.assertEqual(
                    rejected.failure.code,
                    "mission_accounting_invalid",
                )
                self.assertTrue(rejected.failure.location.endswith(".amount"))

    def test_complete_bundle_defers_only_closed_current_ceiling_accounting(
        self,
    ) -> None:
        open_current = _current_mission_document(max_attempts=1)
        accepted_open = validate_mission_bundle(open_current)
        self.assertTrue(accepted_open.ok, accepted_open.failure)
        blocked_open = close_mission(accepted_open.value, "mission.1")
        self.assertFalse(blocked_open.ok)
        self.assertEqual(
            blocked_open.failure.code,
            "mission_accounting_invalid",
        )

        for authorization in open_current["authorizations"]:
            authorization["resource_ceilings"]["disk_mb"] = 512
        rejected_open = validate_mission_bundle(open_current)
        self.assertFalse(rejected_open.ok)
        self.assertEqual(
            rejected_open.failure.code,
            "mission_accounting_invalid",
        )

        closed_current = copy.deepcopy(open_current)
        reference = _current_attempt_reference(
            "attempt.current.closed.1",
            sequence=1,
            previous_attempt_id=None,
        )
        termination_digest = _sha("closed.current.termination")
        disposition_id = "disposition.current.closed.1"
        disposition_document = {
            "schema_version": 1,
            "kind": "session_attempt_disposition",
            "disposition_id": disposition_id,
            "attempt_id": reference["attempt_id"],
            "transition_sequence": 1,
            "action": "semantic_pending",
            "normalized_reason": "provider_succeeded",
            "termination_observation_sha256": termination_digest,
        }
        disposition = {
            "disposition_id": disposition_id,
            "disposition_sha256": hashlib.sha256(
                canonical_json_bytes(disposition_document)
            ).hexdigest(),
            "action": "semantic_pending",
            "termination_observation_sha256": termination_digest,
        }
        session = closed_current["sessions"][0]
        session["attempt_refs"] = [reference["attempt_id"]]
        session["execution_chain"] = [
            {
                "attempt_id": reference["attempt_id"],
                "current_disposition": disposition,
            }
        ]
        session["execution_chain_sha256"] = session_execution_chain_digest(
            session["execution_chain"]
        )
        session["lifecycle"] = "closed"
        session["semantic_outcome_binding"] = {
            "kind": "session_semantic_outcome_binding",
            "outcome_class": "noncandidate",
            "semantic_output_kind": "research_synthesis_outcome",
            "semantic_output_id": "semantic-output.current.closed.1",
            "semantic_output_digest": _sha("closed.current.semantic-output"),
            "source_mission_bundle_digest": _sha("closed.current.source-mission"),
            "session_id": session["session_id"],
            "session_plan_digest": session["planned_session_digest"],
            "context_id": session["context_id"],
            "context_digest": _sha("closed.current.context"),
            "context_manifest_sha256": session["context_manifest_sha256"],
            "attempt_id": reference["attempt_id"],
            "result_digest": _sha("closed.current.result"),
            "finished_at": "2026-08-13T12:00:00Z",
            "evidence_id": "evidence.current.closed.1",
            "evidence_revision": 1,
            "evidence_payload_digest": _sha("closed.current.evidence"),
            "closure_id": "closure.current.closed.1",
            "closure_digest": _sha("closed.current.closure"),
            "blob_sha256": _sha("closed.current.blob"),
            "blob_byte_length": 1,
            "evidence_read_authorization_sha256": _sha(
                "closed.current.evidence-read"
            ),
            "observed_project_commit": 1,
            "observed_root_digest": _sha("closed.current.root"),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        closed_current["attempt_references"] = [reference]
        accepted_closed = validate_mission_bundle(closed_current)
        self.assertTrue(accepted_closed.ok, accepted_closed.failure)
        reservation_prestate = deep_thaw(accepted_closed.value.document["reservations"])
        closed_mission = close_mission(accepted_closed.value, "mission.1")
        self.assertTrue(closed_mission.ok, closed_mission.failure)
        self.assertEqual(
            closed_mission.value.document["missions"][0]["lifecycle"],
            "closed",
        )
        self.assertEqual(
            deep_thaw(closed_mission.value.document["reservations"]),
            reservation_prestate,
        )
        self.assertTrue(
            all(
                item["status"] in {"reserved", "held"}
                for item in closed_mission.value.document["reservations"]
            )
        )

        historical = mission_bundle_document()
        for authorization in historical["authorizations"]:
            authorization["resource_ceilings"]["vcpu"] = 0
        rejected_historical = validate_mission_bundle(historical)
        self.assertFalse(rejected_historical.ok)
        self.assertEqual(
            rejected_historical.failure.code,
            "mission_accounting_invalid",
        )

    def test_current_final_accounting_and_charged_only_aggregate(self) -> None:
        policy = {
            "schema_version": 1,
            "max_attempts": 2,
            "retryable_termination_classes": ["provider_failed"],
        }
        reserved = dict(
            derive_current_attempt_allocation(
                policy,
                vcpu=2,
                memory_mb=512,
                disk_mb=1024,
                timeout_seconds=30,
                max_output_bytes=4096,
            )
        )

        def conversion(effectful_attempts: int):
            charged = {
                kind: (
                    reserved[kind] // 2 * effectful_attempts
                    if kind in CURRENT_CUMULATIVE_RESOURCE_KINDS
                    else 0
                )
                for kind in CURRENT_ATTEMPT_RESOURCE_KINDS
            }
            released = {
                kind: reserved[kind] - charged[kind]
                for kind in CURRENT_ATTEMPT_RESOURCE_KINDS
            }
            return charged, released

        charged, released = conversion(2)
        effectful = validate_current_final_accounting(
            attempt_policy=policy,
            reserved=reserved,
            charge_basis=charged,
            release_conversion=released,
            termination_classes=["provider_failed", "provider_succeeded"],
        )
        self.assertTrue(effectful.ok, effectful.failure)

        failed_at_ceiling = validate_current_final_accounting(
            attempt_policy=policy,
            reserved=reserved,
            charge_basis=charged,
            release_conversion=released,
            termination_classes=["provider_failed", "provider_failed"],
        )
        self.assertTrue(failed_at_ceiling.ok, failed_at_ceiling.failure)

        zero_charge, full_release = conversion(0)
        pre_effect = validate_current_final_accounting(
            attempt_policy=policy,
            reserved=reserved,
            charge_basis=zero_charge,
            release_conversion=full_release,
            termination_classes=["provider_rejected_before_effect"],
        )
        self.assertTrue(pre_effect.ok, pre_effect.failure)

        one_charge, one_release = conversion(1)
        mixed = validate_current_final_accounting(
            attempt_policy=policy,
            reserved=reserved,
            charge_basis=one_charge,
            release_conversion=one_release,
            termination_classes=["provider_failed", "cancelled_before_effect"],
        )
        self.assertTrue(mixed.ok, mixed.failure)

        unknown = validate_current_final_accounting(
            attempt_policy=policy,
            reserved=reserved,
            charge_basis=zero_charge,
            release_conversion=full_release,
            termination_classes=["unknown_effect"],
        )
        self.assertFalse(unknown.ok)
        self.assertEqual(unknown.failure.code, "mission_accounting_unknown_held")

        for impossible in (
            ["provider_failed"],
            ["provider_succeeded", "provider_failed"],
            ["provider_failed", "provider_failed", "provider_succeeded"],
        ):
            with self.subTest(impossible_chain=impossible):
                rejected = validate_current_final_accounting(
                    attempt_policy=policy,
                    reserved=reserved,
                    charge_basis=charged,
                    release_conversion=released,
                    termination_classes=impossible,
                )
                self.assertFalse(rejected.ok)
                self.assertIn(
                    rejected.failure.code,
                    {
                        "mission_attempt_chain_invalid",
                        "mission_accounting_invalid",
                    },
                )

        aggregate = aggregate_current_authorization_resources(
            open_reservations=[reserved],
            final_charge_bases=[one_charge],
        )
        self.assertTrue(aggregate.ok, aggregate.failure)
        for kind in CURRENT_PEAK_RESOURCE_KINDS:
            self.assertEqual(aggregate.value[kind], reserved[kind])
        for kind in CURRENT_CUMULATIVE_RESOURCE_KINDS:
            self.assertEqual(
                aggregate.value[kind],
                reserved[kind] + one_charge[kind],
            )

        charged_peak = dict(one_charge)
        charged_peak[CURRENT_PEAK_RESOURCE_KINDS[0]] = 1
        rejected = aggregate_current_authorization_resources(
            open_reservations=[],
            final_charge_bases=[charged_peak],
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_accounting_invalid")

        maximum_vector = {
            kind: _SQLITE_INTEGER_MAX for kind in CURRENT_ATTEMPT_RESOURCE_KINDS
        }
        one_vector = {kind: 1 for kind in CURRENT_ATTEMPT_RESOURCE_KINDS}
        overflow = aggregate_current_authorization_resources(
            open_reservations=[maximum_vector, one_vector],
            final_charge_bases=[],
        )
        self.assertFalse(overflow.ok)
        self.assertEqual(overflow.failure.code, "mission_accounting_invalid")

    def test_prompt_measurement_profile_remains_provider_owned(self) -> None:
        document = mission_bundle_document()
        context = document["contexts"][0]
        session = document["sessions"][0]
        context["prompt_input_assessment"][
            "prompt_measurement_profile"
        ] = "provider_observed_usage_floor_v1"
        refresh_pair(session, context)

        accepted = validate_mission_bundle(document)

        self.assertTrue(accepted.ok, accepted.failure)

    def test_strategy_ready_functions_exclude_every_controller_only_function(
        self,
    ) -> None:
        self.assertEqual(
            CONTROLLER_ONLY_SESSION_FUNCTIONS,
            {
                SessionFunction.STRATEGY_WORK,
                SessionFunction.ADMISSION_CASE,
                SessionFunction.ADMISSION_REVIEW,
                SessionFunction.ADMISSION_DECISION,
            },
        )
        self.assertEqual(
            CONTROLLER_ONLY_SESSION_FUNCTIONS | STRATEGY_READY_SESSION_FUNCTIONS,
            frozenset(SessionFunction),
        )
        self.assertFalse(
            CONTROLLER_ONLY_SESSION_FUNCTIONS & STRATEGY_READY_SESSION_FUNCTIONS
        )
        self.assertIn(SessionFunction.REVIEW, STRATEGY_READY_SESSION_FUNCTIONS)

        for function in CONTROLLER_ONLY_SESSION_FUNCTIONS:
            with self.subTest(function=function.value):
                document = mission_bundle_document()
                document["contexts"] = []
                document["sessions"] = []
                document["reservations"] = []
                strategy = document["strategies"][0]
                strategy["decision_capsule"]["selected_ready_unit"][
                    "unit_kind"
                ] = function.value
                strategy["decision_capsule_sha256"] = hashlib.sha256(
                    canonical_json_bytes(strategy["decision_capsule"])
                ).hexdigest()
                rejected = validate_mission_bundle(document)
                self.assertFalse(rejected.ok)
                self.assertEqual(rejected.failure.code, "mission_topology_invalid")

        generic_review = mission_bundle_document()
        generic_review["contexts"] = []
        generic_review["sessions"] = []
        generic_review["reservations"] = []
        strategy = generic_review["strategies"][0]
        strategy["decision_capsule"]["selected_ready_unit"][
            "unit_kind"
        ] = SessionFunction.REVIEW.value
        strategy["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(strategy["decision_capsule"])
        ).hexdigest()
        accepted = validate_mission_bundle(generic_review)
        self.assertTrue(accepted.ok, accepted.failure)

        for status in ("eligible", "rejected", "blocked"):
            allowed_frontier = mission_bundle_document()
            allowed_frontier["contexts"] = []
            allowed_frontier["sessions"] = []
            allowed_frontier["reservations"] = []
            capsule = allowed_frontier["strategies"][0]["decision_capsule"]
            capsule["decision_class"] = "validation"
            capsule["eligibility_frontier"] = [
                {
                    "unit_kind": "review",
                    "exact_reference": f"review.frontier.{status}",
                    "status": status,
                    "basis": "generic review remains Strategy-eligible",
                }
            ]
            allowed_frontier["strategies"][0][
                "decision_capsule_sha256"
            ] = hashlib.sha256(canonical_json_bytes(capsule)).hexdigest()
            accepted = validate_mission_bundle(allowed_frontier)
            self.assertTrue(accepted.ok, accepted.failure)

            for function in CONTROLLER_ONLY_SESSION_FUNCTIONS:
                with self.subTest(status=status, function=function.value):
                    forbidden_frontier = copy.deepcopy(allowed_frontier)
                    strategy = forbidden_frontier["strategies"][0]
                    strategy["decision_capsule"]["eligibility_frontier"][0][
                        "unit_kind"
                    ] = function.value
                    strategy["decision_capsule_sha256"] = hashlib.sha256(
                        canonical_json_bytes(strategy["decision_capsule"])
                    ).hexdigest()
                    rejected = validate_mission_bundle(forbidden_frontier)
                    self.assertFalse(rejected.ok)
                    self.assertEqual(
                        rejected.failure.code, "mission_topology_invalid"
                    )

    def test_mission_support_evidence_input_is_an_exact_closed_reference(self) -> None:
        payload = planned_session_creation_payload(
            "support.evidence",
            control_revision=2,
        )
        evidence_reference = {
            "kind": "evidence",
            "identity": "evidence.input.1",
            "revision": 1,
            "digest_sha256": "a" * 64,
            "closure_id": "closure.input.1",
            "closure_digest": "b" * 64,
            "blob_sha256": "c" * 64,
            "blob_byte_length": 128,
        }
        session = payload["session"]
        context = payload["context"]
        for record in (session, context):
            record.update(
                {
                    "program_revision": None,
                    "explicit_no_program": True,
                    "branch_id": None,
                    "branch_revision": None,
                    "strategy_id": None,
                    "strategy_revision": None,
                    "topology": "mission_support",
                    "session_function": "synthesis",
                    "ready_unit_digest": None,
                    "support_function": "synthesis",
                    "input_references": [copy.deepcopy(evidence_reference)],
                    "resolution_requirement_ref": None,
                }
            )
        session["candidate_revisions"] = []
        session["explicit_no_candidate"] = True
        refresh_pair(session, context)

        accepted = validate_atomic_session_creation(payload)
        self.assertTrue(accepted.ok, accepted.failure)

        tampered = copy.deepcopy(payload)
        tampered["session"]["input_references"][0]["digest_sha256"] = "not-a-digest"
        tampered["context"]["input_references"][0]["digest_sha256"] = (
            "not-a-digest"
        )
        tampered["session"]["planned_session_digest"] = session_plan_digest(
            tampered["session"]
        )
        tampered["context"]["planned_session_digest"] = tampered["session"][
            "planned_session_digest"
        ]
        rejected = validate_atomic_session_creation(tampered)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_context_manifest_invalid")

        split = copy.deepcopy(payload)
        split["session"]["input_references"][0]["digest_sha256"] = "d" * 64
        split["context"]["input_references"][0]["digest_sha256"] = "d" * 64
        split["session"]["planned_session_digest"] = session_plan_digest(
            split["session"]
        )
        split["context"]["planned_session_digest"] = split["session"][
            "planned_session_digest"
        ]
        rejected_split = validate_atomic_session_creation(split)
        self.assertFalse(rejected_split.ok)
        self.assertEqual(
            rejected_split.failure.code,
            "mission_context_manifest_invalid",
        )

    def test_complete_topology_is_immutable_and_repeat_deterministic(self) -> None:
        document = mission_bundle_document()
        original = copy.deepcopy(document)
        first = validate_mission_bundle(document)
        second = validate_mission_bundle(document)
        self.assertTrue(first.ok, first.failure)
        self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
        self.assertEqual(document, original)
        with self.assertRaises(TypeError):
            first.value.document["project_id"] = "changed"  # type: ignore[index]

    def test_root_and_restrictive_descendant_do_not_reset_ceiling(self) -> None:
        self.assertIsNone(restrictive_subset_failure(root_authorization(), child_authorization()))
        expanded = child_authorization()
        expanded["resource_ceilings"]["vcpu_hours"] = 21
        failure = restrictive_subset_failure(root_authorization(), expanded)
        self.assertIsNotNone(failure)
        self.assertEqual(failure.code, "mission_authorization_expansion")

        added_tool = child_authorization()
        added_tool["allowed_tools"].append("network")
        self.assertEqual(
            restrictive_subset_failure(root_authorization(), added_tool).code,
            "mission_authorization_expansion",
        )

    def test_empty_resource_ceilings_mean_no_repository_quota(self) -> None:
        document = mission_bundle_document()
        for authorization in document["authorizations"]:
            authorization["resource_ceilings"] = {}

        accepted = validate_mission_bundle(document)

        self.assertTrue(accepted.ok, accepted.failure)
        self.assertTrue(
            all(
                not authorization["resource_ceilings"]
                for authorization in accepted.value.document["authorizations"]
            )
        )

        unlimited_parent = root_authorization()
        unlimited_parent["resource_ceilings"] = {}
        finite_child = child_authorization()
        self.assertIsNone(
            restrictive_subset_failure(unlimited_parent, finite_child)
        )

        finite_parent = root_authorization()
        unlimited_child = child_authorization()
        unlimited_child["resource_ceilings"] = {}
        expansion = restrictive_subset_failure(finite_parent, unlimited_child)
        self.assertIsNotNone(expansion)
        self.assertEqual(expansion.code, "mission_authorization_expansion")

    def test_owner_expansion_requires_exact_matching_authority_source(self) -> None:
        document = mission_bundle_document()
        expansion = root_authorization()
        expansion.update(
            {
                "authorization_id": "auth.expansion.2",
                "authorization_revision": 2,
                "control_revision": 2,
                "mode": "owner_expansion",
                "parent_authorization_id": "auth.root.1",
                "authority_source_ref": "owner.authorization.expansion.2",
            }
        )
        child = copy.deepcopy(document["authorizations"][1])
        child.update(
            {
                "authorization_id": "auth.child.3",
                "authorization_revision": 3,
                "control_revision": 3,
                "parent_authorization_id": "auth.expansion.2",
            }
        )
        document["authorizations"] = [document["authorizations"][0], expansion, child]
        document["effective_authorization_id"] = "auth.child.3"
        document["missions"][0].update(
            {"authorization_id": "auth.child.3", "control_revision": 3}
        )
        document["sessions"][0].update(
            {
                "authorization_id": "auth.child.3",
                "authorization_revision": 3,
                "control_revision": 3,
            }
        )
        refresh_pair(document["sessions"][0], document["contexts"][0])
        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)

        mismatched_source = copy.deepcopy(document)
        mismatched_source["authorizations"][1]["authority_source_ref"] = (
            "system.policy.expansion.2"
        )
        rejected = validate_mission_bundle(mismatched_source)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_authorization_invalid")

    def test_effective_mission_strategy_and_disposition_invariants(self) -> None:
        document = mission_bundle_document()
        duplicate = copy.deepcopy(document["missions"][0])
        duplicate["mission_id"] = "mission.2"
        duplicate["strategy_ids"] = []
        document["missions"].append(duplicate)
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_effective_conflict")

        document = mission_bundle_document()
        document["branches"][0]["disposition_actor_kind"] = "mission"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authority_violation")

    def test_one_mission_spans_multiple_authorized_programs_branches_and_sessions(self) -> None:
        result = validate_mission_bundle(multi_scope_mission_bundle_document())
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(result.metrics["mission_count"], 1)
        self.assertEqual(result.metrics["session_count"], 2)
        bundle = result.value.document
        self.assertEqual(
            set(bundle["missions"][0]["strategy_ids"]),
            {"strategy.theta.1", "strategy.spectral.1"},
        )
        self.assertEqual(
            {item["program_revision"] for item in bundle["sessions"]},
            {"program.theta@1", "program.spectral@1"},
        )
        self.assertEqual(
            {item["branch_id"] for item in bundle["sessions"]},
            {"branch.theta", "branch.spectral"},
        )
        self.assertTrue(all(item["mission_id"] == "mission.1" for item in bundle["sessions"]))

    def test_strategy_currentness_and_cross_branch_adversaries_fail(self) -> None:
        duplicate_current = multi_scope_mission_bundle_document()
        duplicate = copy.deepcopy(duplicate_current["strategies"][0])
        duplicate["strategy_id"] = "strategy.theta.duplicate"
        duplicate_current["strategies"].append(duplicate)
        duplicate_current["missions"][0]["strategy_ids"].append(
            "strategy.theta.duplicate"
        )
        result = validate_mission_bundle(duplicate_current)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.branches[0].current_strategy_id",
        )

        cross_branch = multi_scope_mission_bundle_document()
        cross_branch["branches"][1]["current_strategy_id"] = "strategy.theta.1"
        result = validate_mission_bundle(cross_branch)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.branches[1].current_strategy_id",
        )

    def test_effective_authorization_expiry_scope_and_aggregate_ceilings(self) -> None:
        document = mission_bundle_document()
        document["effective_authorization_id"] = "auth.root.1"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authorization_invalid")

        document = mission_bundle_document()
        document["evaluated_at"] = "2026-12-01T00:00:00+00:00"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authorization_expired")

        document = mission_bundle_document()
        document["reservations"].append(
            {
                **copy.deepcopy(document["reservations"][0]),
                "reservation_id": "reservation.2",
                "amount": 9,
            }
        )
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_accounting_invalid")

        document = mission_bundle_document()
        document["sessions"][0]["requested_action"] = "forbidden_action"
        refresh_pair(document["sessions"][0], document["contexts"][0])
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authority_violation")

        document = mission_bundle_document()
        document["sessions"][0]["program_revision"] = None
        document["sessions"][0]["explicit_no_program"] = True
        refresh_pair(document["sessions"][0], document["contexts"][0])
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        document = mission_bundle_document()
        document["strategies"][0]["lifecycle"] = "dormant"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

    def test_context_session_creation_is_atomic_and_exact(self) -> None:
        session, context = session_and_context()
        session["lifecycle"] = "planned"
        session["attempt_refs"] = []
        refresh_pair(session, context)
        payload = {
            "context": context,
            "session": session,
            "reservations": [mission_bundle_document()["reservations"][0]],
        }
        result = validate_atomic_session_creation(payload)
        self.assertTrue(result.ok, result.failure)

        vector = copy.deepcopy(payload)
        memory = copy.deepcopy(vector["reservations"][0])
        memory.update(
            {
                "reservation_id": "reservation.memory.session.1",
                "resource_kind": "memory_mb",
                "amount": 1024,
            }
        )
        vector["reservations"] = [memory, vector["reservations"][0]]
        result = validate_atomic_session_creation(vector)
        self.assertTrue(result.ok, result.failure)

        unsorted = copy.deepcopy(vector)
        unsorted["reservations"].reverse()
        result = validate_atomic_session_creation(unsorted)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_accounting_invalid")

        duplicate_kind = copy.deepcopy(vector)
        duplicate_kind["reservations"][0]["resource_kind"] = "vcpu"
        result = validate_atomic_session_creation(duplicate_kind)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_accounting_invalid")

        fabricated = copy.deepcopy(payload)
        fabricated["session"]["attempt_refs"] = ["attempt.fabricated"]
        result = validate_atomic_session_creation(fabricated)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_lifecycle_invalid")

        broken = copy.deepcopy(payload)
        broken["context"]["strategy_id"] = "strategy.other"
        result = validate_atomic_session_creation(broken)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        broken = copy.deepcopy(payload)
        broken["session"]["candidate_revisions"] = []
        result = validate_atomic_session_creation(broken)
        self.assertFalse(result.ok)

    def test_authorization_control_revision_is_an_issuance_floor(self) -> None:
        below_floor = mission_bundle_document()
        below_floor["missions"][0]["control_revision"] = 1
        rejected = validate_mission_bundle(below_floor)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_stale_control")
        self.assertEqual(
            rejected.failure.location,
            "mission_bundle.missions[0].control_revision",
        )

        above_floor = mission_bundle_document()
        above_floor["missions"][0]["control_revision"] = 3
        accepted = validate_mission_bundle(above_floor)
        self.assertTrue(accepted.ok, accepted.failure)
        self.assertEqual(
            accepted.value.document["authorizations"][1]["control_revision"], 2
        )
        self.assertEqual(
            accepted.value.document["missions"][0]["control_revision"], 3
        )
        self.assertEqual(
            accepted.value.document["sessions"][0]["control_revision"], 2
        )

    def test_atomic_reservations_compete_at_one_control_head_and_advance_once(self) -> None:
        document = mission_bundle_document()
        document["authorizations"][1]["resource_ceilings"]["session_count"] = 3
        base = validate_mission_bundle(document).value
        self.assertEqual(base.document["missions"][0]["control_revision"], 2)

        payload_a = planned_session_creation_payload(
            "control-a", control_revision=2
        )
        payload_b = planned_session_creation_payload(
            "control-b", control_revision=2
        )
        creation_a = validate_atomic_session_creation(payload_a, existing=base)
        creation_b = validate_atomic_session_creation(payload_b, existing=base)
        self.assertTrue(creation_a.ok, creation_a.failure)
        self.assertTrue(creation_b.ok, creation_b.failure)

        winner = apply_atomic_session_creation(base, creation_a.value)
        self.assertTrue(winner.ok, winner.failure)
        self.assertEqual(
            winner.value.document["missions"][0]["control_revision"], 3
        )
        winner_session = next(
            item
            for item in winner.value.document["sessions"]
            if item["session_id"] == "session.control-a"
        )
        self.assertEqual(winner_session["control_revision"], 2)
        self.assertEqual(
            winner.metrics["mission_control_revision_before"], 2
        )
        self.assertEqual(
            winner.metrics["mission_control_revision_after"], 3
        )

        replay = apply_atomic_session_creation(winner.value, creation_a.value)
        self.assertFalse(replay.ok)
        self.assertEqual(replay.failure.code, "mission_identity_collision")
        stale_competitor = validate_atomic_session_creation(
            payload_b, existing=winner.value
        )
        self.assertFalse(stale_competitor.ok)
        self.assertEqual(stale_competitor.failure.code, "mission_stale_control")

        payload_c = planned_session_creation_payload(
            "control-c", control_revision=3
        )
        creation_c = validate_atomic_session_creation(
            payload_c, existing=winner.value
        )
        self.assertTrue(creation_c.ok, creation_c.failure)
        advanced = apply_atomic_session_creation(winner.value, creation_c.value)
        self.assertTrue(advanced.ok, advanced.failure)
        self.assertEqual(
            advanced.value.document["missions"][0]["control_revision"], 4
        )
        session_controls = {
            item["session_id"]: item["control_revision"]
            for item in advanced.value.document["sessions"]
        }
        self.assertEqual(session_controls["session.1"], 2)
        self.assertEqual(session_controls["session.control-a"], 2)
        self.assertEqual(session_controls["session.control-c"], 3)
        self.assertNotIn("control_revision", payload_c["context"])

    def test_planned_session_requires_explicit_activation_transition(self) -> None:
        document = mission_bundle_document()
        document["sessions"][0]["lifecycle"] = "planned"
        planned = validate_mission_bundle(document)
        self.assertTrue(planned.ok, planned.failure)
        activated = activate_planned_session(
            planned.value,
            "session.1",
            expected_session_revision=1,
        )
        self.assertTrue(activated.ok, activated.failure)
        self.assertEqual(
            activated.value.document["sessions"][0]["lifecycle"], "active"
        )
        replay = activate_planned_session(
            activated.value,
            "session.1",
            expected_session_revision=1,
        )
        self.assertFalse(replay.ok)
        self.assertEqual(replay.failure.code, "mission_lifecycle_invalid")

    def test_state_transition_certificate_is_exact_sealed_and_proof_neutral(self) -> None:
        before = validate_mission_bundle(mission_bundle_document()).value
        after = fence_mission(
            before,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:02:00+00:00",
        ).value
        issued = issue_mission_state_transition(
            before,
            after,
            transition_kind=MissionTransitionKind.FENCE_MISSION,
            parameters={
                "mission_id": "mission.1",
                "expected_mission_revision": 1,
                "reason": "revoked",
                "effective_at": "2026-08-04T12:02:00+00:00",
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        certificate = issued.value
        certificate.verify_issued()
        self.assertEqual(certificate.before_mission.digest_sha256, before.digest_sha256)
        self.assertEqual(certificate.after_mission.digest_sha256, after.digest_sha256)
        self.assertEqual(certificate.adapter_state, "inactive")
        self.assertEqual(certificate.mathematical_effect, "none")

        mismatched = issue_mission_state_transition(
            before,
            before,
            transition_kind=MissionTransitionKind.FENCE_MISSION,
            parameters={
                "mission_id": "mission.1",
                "expected_mission_revision": 1,
                "reason": "revoked",
                "effective_at": "2026-08-04T12:02:00+00:00",
            },
        )
        self.assertFalse(mismatched.ok)
        self.assertEqual(mismatched.failure.code, "mission_transition_mismatch")

        with self.assertRaises(ValueError):
            MissionStateTransitionCertificate(
                before_mission=before,
                after_mission=after,
                transition_kind=MissionTransitionKind.FENCE_MISSION,
                parameters=certificate.parameters,
                transition_sha256=certificate.transition_sha256,
            )
        with self.assertRaises(ValueError):
            replace(certificate, parameters={"session_id": "session.other"})
        with self.assertRaises(ValueError):
            replace(certificate, _issuer_seal="")

        object.__setattr__(certificate, "transition_sha256", "0" * 64)
        with self.assertRaises(ValueError):
            certificate.verify_issued()

    def test_closeout_requires_accounting_and_preserves_history(self) -> None:
        loaded = validate_mission_bundle(mission_bundle_document()).value
        blocked = close_mission(loaded, "mission.1")
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "mission_accounting_invalid")

        document = mission_bundle_document()
        for reservation in document["reservations"]:
            reservation["status"] = "released"
        released = validate_mission_bundle(document).value
        closed = close_mission(released, "mission.1")
        self.assertTrue(closed.ok, closed.failure)
        self.assertEqual(
            closed.value.document["branches"][0]["branch_id"],
            released.document["branches"][0]["branch_id"],
        )
        self.assertEqual(closed.value.document["branches"][0]["lifecycle"], "dormant")
        self.assertEqual(
            closed.value.document["branches"][0]["current_disposition"], "pause"
        )
        self.assertEqual(
            deep_thaw(closed.value.document["candidates"]),
            deep_thaw(released.document["candidates"]),
        )

        historical = deep_thaw(closed.value.document)
        historical["missions"][0]["revision"] = 2
        historical["strategies"][0]["revision"] = 2
        historical["branches"][0]["revision"] = 2
        historical["strategies"][0]["branch_revision"] = 2
        historical["evaluated_at"] = "2026-12-15T00:00:00+00:00"
        revalidated = validate_mission_bundle(historical)
        self.assertTrue(revalidated.ok, revalidated.failure)
        self.assertEqual(
            revalidated.value.document["sessions"][0]["mission_revision"], 1
        )

    def test_reasoned_mission_fences_are_terminal_and_preserve_research(self) -> None:
        before = validate_mission_bundle(mission_bundle_document()).value
        before_branches = deep_thaw(before.document["branches"])
        before_candidates = deep_thaw(before.document["candidates"])
        cases = {
            MissionFenceReason.REVOKED: "2026-08-04T12:02:00+00:00",
            MissionFenceReason.SUPERSEDED: "2026-08-04T12:02:00+00:00",
            MissionFenceReason.EXPIRED: "2026-12-01T00:00:00+00:00",
        }
        for reason, effective_at in cases.items():
            with self.subTest(reason=reason.value):
                fenced = fence_mission(
                    before,
                    "mission.1",
                    expected_mission_revision=1,
                    reason=reason,
                    effective_at=effective_at,
                )
                self.assertTrue(fenced.ok, fenced.failure)
                after = fenced.value
                mission = after.document["missions"][0]
                self.assertEqual(mission["lifecycle"], "held")
                self.assertEqual(mission["fence_reason"], reason.value)
                self.assertEqual(mission["fenced_at"], effective_at)
                self.assertFalse(mission["effective"])
                self.assertEqual(mission["control_revision"], 3)
                self.assertEqual(
                    fenced.metrics["mission_control_revision_before"], 2
                )
                self.assertEqual(
                    fenced.metrics["mission_control_revision_after"], 3
                )
                self.assertTrue(
                    all(item["lifecycle"] == "held" for item in after.document["sessions"])
                )
                self.assertTrue(
                    all(
                        item["control_revision"] == 2
                        for item in after.document["sessions"]
                    )
                )
                self.assertTrue(
                    all(item["status"] == "held" for item in after.document["reservations"])
                )
                self.assertTrue(
                    all(item["status"] == "active" for item in after.document["holds"])
                )
                self.assertEqual(deep_thaw(after.document["branches"]), before_branches)
                self.assertEqual(deep_thaw(after.document["candidates"]), before_candidates)

                replay = fence_mission(
                    after,
                    "mission.1",
                    expected_mission_revision=1,
                    reason=reason,
                    effective_at=effective_at,
                )
                self.assertFalse(replay.ok)
                self.assertEqual(replay.failure.code, "mission_lifecycle_invalid")
                stale = fence_mission(
                    before,
                    "mission.1",
                    expected_mission_revision=2,
                    reason=reason,
                    effective_at=effective_at,
                )
                self.assertFalse(stale.ok)
                self.assertEqual(stale.failure.code, "mission_stale_control")

                issued = issue_mission_state_transition(
                    before,
                    after,
                    transition_kind=MissionTransitionKind.FENCE_MISSION,
                    parameters={
                        "mission_id": "mission.1",
                        "expected_mission_revision": 1,
                        "reason": reason.value,
                        "effective_at": effective_at,
                    },
                )
                self.assertTrue(issued.ok, issued.failure)
                issued.value.verify_issued()
                self.assertEqual(issued.value.mathematical_effect, "none")

    def test_expiry_fence_requires_the_actual_authorization_boundary(self) -> None:
        before = validate_mission_bundle(mission_bundle_document()).value
        early = fence_mission(
            before,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.EXPIRED,
            effective_at="2026-11-30T23:59:59+00:00",
        )
        self.assertFalse(early.ok)
        self.assertEqual(early.failure.code, "mission_fence_invalid")

    def test_held_history_can_coexist_with_one_effective_successor_mission(self) -> None:
        active = validate_mission_bundle(mission_bundle_document()).value
        fenced = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:03:00+00:00",
        )
        self.assertTrue(fenced.ok, fenced.failure)

        successor_document = successor_mission_control_document(
            deep_thaw(fenced.value.document)
        )
        accepted = validate_mission_bundle(successor_document)
        self.assertTrue(accepted.ok, accepted.failure)
        missions = {
            item["mission_id"]: item for item in accepted.value.document["missions"]
        }
        self.assertEqual(missions["mission.1"]["lifecycle"], "held")
        self.assertFalse(missions["mission.1"]["effective"])
        self.assertEqual(missions["mission.1"]["control_revision"], 3)
        self.assertEqual(missions["mission.2"]["lifecycle"], "active")
        self.assertTrue(missions["mission.2"]["effective"])
        self.assertEqual(missions["mission.2"]["control_revision"], 3)
        self.assertEqual(
            sum(
                item["autonomous"] and item["effective"]
                for item in accepted.value.document["missions"]
            ),
            1,
        )
        held_session = accepted.value.document["sessions"][0]
        self.assertEqual(held_session["authorization_id"], "auth.child.2")
        self.assertEqual(held_session["strategy_id"], "strategy.theta.1")
        self.assertEqual(held_session["branch_revision"], 1)
        self.assertEqual(held_session["control_revision"], 2)
        self.assertEqual(accepted.value.document["branches"][0]["revision"], 2)

    def test_fence_reason_and_timestamp_are_an_immutable_pair(self) -> None:
        missing_time = mission_bundle_document()
        missing_time["missions"][0]["lifecycle"] = "held"
        missing_time["missions"][0]["effective"] = False
        missing_time["missions"][0]["fence_reason"] = "revoked"
        result = validate_mission_bundle(missing_time)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_contract_invalid")

        stray_time = mission_bundle_document()
        stray_time["missions"][0]["fenced_at"] = "2026-08-04T12:00:30+00:00"
        result = validate_mission_bundle(stray_time)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_contract_invalid")

    def test_settled_reservation_requires_a_bound_settlement_record(self) -> None:
        document = mission_bundle_document()
        for reservation in document["reservations"]:
            reservation["status"] = "settled"
            reservation["attempt_id"] = "attempt.1"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_accounting_invalid")

    def test_settlement_digests_must_match_bound_attempt_reference(self) -> None:
        valid = validate_mission_bundle(settled_mission_bundle_document())
        self.assertTrue(valid.ok, valid.failure)

        forged_result = settled_mission_bundle_document()
        forged_result["settlements"][0]["result_envelope_sha256"] = "9" * 64
        result = validate_mission_bundle(forged_result)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_settlement_stale")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.settlements[0].result_envelope_sha256",
        )

        forged_semantic_intent = settled_mission_bundle_document()
        forged_semantic_intent["settlements"][0]["semantic_intent_sha256"] = (
            "8" * 64
        )
        result = validate_mission_bundle(forged_semantic_intent)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_settlement_stale")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.settlements[0].semantic_intent_sha256",
        )

    def test_new_session_must_change_a_discriminator(self) -> None:
        previous, _ = session_and_context()
        bundle = validate_mission_bundle(mission_bundle_document()).value
        clone = copy.deepcopy(previous)
        clone["session_id"] = "session.2"
        clone["context_id"] = "context.2"
        clone_context = copy.deepcopy(mission_bundle_document()["contexts"][0])
        clone_context["context_id"] = "context.2"
        refresh_pair(clone, clone_context)
        result = validate_successor_session(
            previous,
            clone,
            successor_context=clone_context,
            mission_bundle=bundle,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_anti_loop")

        changed = copy.deepcopy(clone)
        changed_context = copy.deepcopy(clone_context)
        changed["question"] = "derive the frozen identity by a distinct transform"
        refresh_pair(changed, changed_context)
        result = validate_successor_session(
            previous,
            changed,
            successor_context=changed_context,
            mission_bundle=bundle,
        )
        self.assertTrue(result.ok, result.failure)

        invalid = copy.deepcopy(changed)
        invalid_context = copy.deepcopy(changed_context)
        invalid["candidate_revisions"][0]["revision"] = 2
        refresh_pair(invalid, invalid_context)
        result = validate_successor_session(
            previous,
            invalid,
            successor_context=invalid_context,
            mission_bundle=bundle,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        forged_previous = copy.deepcopy(previous)
        forged_previous["question"] = "a forged predecessor question"
        refresh_pair(forged_previous, mission_bundle_document()["contexts"][0])
        result = validate_successor_session(
            forged_previous,
            changed,
            successor_context=changed_context,
            mission_bundle=bundle,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_stale_control")


if __name__ == "__main__":
    unittest.main()
