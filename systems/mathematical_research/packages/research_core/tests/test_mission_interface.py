from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for value in (PACKAGE_ROOT, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    prepare_executive_epoch_record,
)
from research_core.mission_interface import (  # noqa: E402
    MissionInterface,
    MissionInterfaceError,
)
from research_core.mission_operation_contract import (  # noqa: E402
    CHECKPOINT,
    INTERPRET_MATERIAL,
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    ORIENT,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePaths,
    attest_current_principal,
    stable_principal_owner_binding,
)
from research_core.workspace_store import (  # noqa: E402
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
)
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402


class MissionInterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        paths = WorkspacePaths.from_root(Path(self.temporary.name) / "mission")
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        self.store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="mission-interface-test",
        )
        metadata = self.store.read_metadata()
        self.lease = self.store.claim_writer(
            owner=stable_principal_owner_binding(attest_current_principal()),
            creation_basis="disposable-gate-a-interface-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = self.store.read_metadata()
        self.store.persist_mission_runtime_bundle(
            validated.value,
            lease=self.lease,
            command_id="mission-interface.bootstrap",
            actor="mission-interface-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        self.cas = EvidenceCAS(self.store.paths)
        self.interface = MissionInterface.open(
            self.store.paths.root,
            "project.rh",
            "mission.1",
        )

    @staticmethod
    def _limits() -> dict[str, object]:
        return {
            "token_budget": 10_000,
            "elapsed_time_seconds": 3_600,
            "native_subagent_concurrency": 2,
            "formal_attempt_limit": 0,
            "remote_compute_job_limit": 0,
            "allowed_network_scopes": [],
            "allowed_filesystem_scopes": ["disposable_workspace"],
            "allowed_effects": ["noncanonical_research_state"],
        }

    def _interface_at(self, value: datetime) -> MissionInterface:
        return MissionInterface(
            store=self.store,
            cas=self.cas,
            expected_mission_id="mission.1",
            _clock=lambda: value,
        )

    @staticmethod
    def _semantic_context_request() -> dict[str, object]:
        return {
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": RECORD_CONTEXT,
            "input": {
                "subject": "Test one exact RH-facing Context judgment.",
                "material": [],
                "known_material_omissions": [],
                "dependencies": [],
                "independence": None,
            },
        }

    @staticmethod
    def _semantic_request(
        operation: str, semantic_input: dict[str, object]
    ) -> dict[str, object]:
        return {
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": operation,
            "input": semantic_input,
        }

    def _execute_semantic(
        self, operation: str, semantic_input: dict[str, object]
    ) -> dict[str, object]:
        result = self.interface.execute_semantic_operation(
            self._semantic_request(operation, semantic_input)
        )
        self.assertEqual(result["status"], "completed", result)
        self.assertIsNone(result["error"])
        return dict(result["result"])

    def _open_epoch_directly(self) -> None:
        record = prepare_executive_epoch_record(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            executive_epoch_id="epoch.interface.1",
            objective="Produce one exact RH-facing discriminator.",
            non_goals=("Do not claim or canonically admit RH.",),
            resource_limits=self._limits(),
            validation_criteria=("Record one exact result and one objection.",),
            stopping_conditions=("Checkpoint before the elapsed-time cap.",),
            goal_thread_id="goal.interface.1",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-12T12:00:00Z",
        )
        commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=record,
            lease=self.lease,
            command_id="mission-interface.epoch-direct",
            actor="mission-interface-test",
        )

    def test_open_authenticates_exact_project_and_mission(self) -> None:
        self.assertEqual(self.interface.project_id, "project.rh")
        self.assertEqual(self.interface.mission_id, "mission.1")
        with self.assertRaisesRegex(Exception, "project identity mismatch"):
            MissionInterface.open(self.store.paths.root, "project.other", "mission.1")
        with self.assertRaisesRegex(
            MissionInterfaceError, "Expected Mission is absent"
        ):
            MissionInterface.open(self.store.paths.root, "project.rh", "mission.other")

    def test_projection_status_and_epoch_are_read_only_exact_views(self) -> None:
        before = dict(self.store.read_metadata())
        projection = self.interface.mission_projection()
        status = self.interface.status()
        epoch = self.interface.current_epoch()
        after = dict(self.store.read_metadata())

        self.assertEqual(before, after)
        self.assertEqual(projection["mission"]["mission_id"], "mission.1")
        self.assertEqual(projection["authorization"]["mode"], "restrictive_descendant")
        self.assertTrue(projection["authorization_runtime"]["valid_now"])
        self.assertEqual(
            projection["authorization_runtime"]["chain_authorization_ids"],
            ["auth.child.2", "auth.root.1"],
        )
        self.assertEqual(
            projection["authorization_runtime"]["effective_authorization_id"],
            status["authorization_runtime"]["effective_authorization_id"],
        )
        self.assertEqual(projection["canonical_effect"], "none")
        self.assertEqual(status["store_integrity"]["status"], "verified")
        self.assertEqual(
            status["codex_process_liveness"],
            "external_not_integrated_gate_a",
        )
        self.assertEqual(epoch["state"], "not_opened")

    def test_live_authorization_boundary_is_host_clocked_and_reads_remain_available(self) -> None:
        expiry = datetime(2026, 12, 1, tzinfo=timezone.utc)
        before_expiry = self._interface_at(expiry - timedelta(microseconds=1))
        before = before_expiry.mission_projection()["authorization_runtime"]
        self.assertTrue(before["valid_now"])
        self.assertEqual(before["expired_authorization_ids"], [])
        self.assertEqual(before["earliest_expires_at"], "2026-12-01T00:00:00.000000Z")

        metadata_before = dict(self.store.read_metadata())
        at_expiry = self._interface_at(expiry)
        projection = at_expiry.mission_projection()
        status = at_expiry.status()
        self.assertFalse(projection["authorization_runtime"]["valid_now"])
        self.assertEqual(
            projection["authorization_runtime"]["expired_authorization_ids"],
            ["auth.child.2"],
        )
        self.assertEqual(
            projection["authorization_runtime"]["evaluated_at"],
            "2026-12-01T00:00:00.000000Z",
        )
        self.assertFalse(status["authorization_runtime"]["valid_now"])
        self.assertEqual(at_expiry.current_epoch()["state"], "not_opened")
        self.assertEqual(
            at_expiry.checkpoint_reference(
                kind="strategy", identity="strategy.theta.1"
            )["reference"]["kind"],
            "strategy",
        )
        self.assertEqual(
            at_expiry.reconstruct()["mission"]["payload"]["mission_id"],
            "mission.1",
        )
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_writer_rechecks_host_expiry_immediately_before_epoch_open(self) -> None:
        expiry = datetime(2026, 12, 1, tzinfo=timezone.utc)
        values = iter((expiry - timedelta(microseconds=1), expiry))
        interface = MissionInterface(
            store=self.store,
            cas=self.cas,
            expected_mission_id="mission.1",
            _clock=lambda: next(values),
        )
        metadata_before = dict(self.store.read_metadata())
        with self.assertRaises(MissionInterfaceError) as raised:
            interface.open_executive_epoch_from_owner(
                {
                    "qualificationId": "rh-gate-a-expiry-race-test",
                    "role": "predecessor",
                    "openingDisposition": "initial",
                    "rootThreadId": "thread.expiry.race",
                    "rootTurnId": None,
                    "objective": "Prove expiry cannot race epoch creation.",
                    "tokenBudget": 1_000,
                    "wallClockMs": 60_000,
                    "maxConcurrentSubagents": 1,
                    "workspaceRoot": str(self.store.paths.root),
                    "predecessorCheckpointHandle": None,
                    "predecessorTranscriptSupplied": False,
                    "predecessorWorkspaceSupplied": False,
                }
            )
        self.assertEqual(raised.exception.code, "mission_authorization_expired")
        self.assertEqual(interface.current_epoch()["state"], "not_opened")
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_authorization_runtime_traverses_and_expires_the_root_ancestor(self) -> None:
        root_expiry = self._interface_at(
            datetime(2027, 1, 1, tzinfo=timezone.utc)
        ).status()["authorization_runtime"]
        self.assertFalse(root_expiry["valid_now"])
        self.assertEqual(
            root_expiry["expired_authorization_ids"],
            ["auth.child.2", "auth.root.1"],
        )
        self.assertTrue(root_expiry["chain"][1]["expired"])

    def test_current_epoch_and_exact_evidence_read_reissue_from_store(self) -> None:
        self._open_epoch_directly()
        epoch = self.interface.current_epoch()
        self.assertEqual(epoch["state"], "open")
        self.assertEqual(
            epoch["entry"]["executive_epoch_id"],
            "epoch.interface.1",
        )
        self.assertEqual(
            self.interface.expected_state()["executive_epoch_authority_sha256"],
            epoch["authority_sha256"],
        )

        evidence = self.interface.read_evidence(
            epoch["entry"]["evidence_id"],
            epoch["entry"]["evidence_revision"],
        )
        raw = base64.b64decode(evidence["blobs"][0]["content_base64"])
        self.assertEqual(raw, canonical_json_bytes(epoch["entry"]["document"]))
        self.assertEqual(evidence["evidence"]["subtype"], "executive_continuity")
        self.assertEqual(evidence["canonical_effect"], "none")

        metadata_before = dict(self.store.read_metadata())
        preview = self.interface.preview_semantic_operation(
            self._semantic_context_request()
        )
        self.assertEqual(preview["status"], "validated")
        self.assertEqual(preview["operation"], RECORD_CONTEXT)
        self.assertEqual(preview["canonical_effect"], "none")
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_semantic_errors_preserve_exact_owner_property_and_scope(self) -> None:
        no_epoch = self.interface.execute_semantic_operation(
            self._semantic_request(ORIENT, {"focus_question": None})
        )
        self.assertEqual(no_epoch["error"]["code"], "executive_epoch_unavailable")
        self.assertEqual(no_epoch["error"]["failure_scope"], "goal")

        self._open_epoch_directly()
        missing = self.interface.execute_semantic_operation(
            self._semantic_request(
                "retrieve",
                {
                    "mode": "read",
                    "purpose": "Read one exact selected item.",
                    "handles": [
                        "ctxh1/evidence/evidence.missing/1/"
                        + ("0" * 64)
                    ],
                },
            )
        )
        self.assertEqual(missing["error"]["code"], "mission_material_not_found")
        self.assertEqual(missing["error"]["failure_scope"], "call")

        before_rejected_interpretation = dict(self.store.read_metadata())
        plural = self.interface.execute_semantic_operation(
            self._semantic_request(
                INTERPRET_MATERIAL,
                {
                    "captured_material_handles": [
                        "ctxh1/evidence/evidence.first/1/" + ("1" * 64),
                        "ctxh1/evidence/evidence.second/1/" + ("2" * 64),
                    ],
                    "subject": "This request must fail before either lineage changes.",
                    "scope": "Two unrelated Evidence lineages.",
                    "strength": "heuristic",
                    "limitations": [],
                    "non_inferences": [],
                    "dependencies": [],
                    "mission_significance": "No semantic effect is permitted.",
                    "resulting_decision": None,
                },
            )
        )
        self.assertEqual(
            plural["error"]["code"], "mission_operation_request_invalid"
        )
        self.assertEqual(
            before_rejected_interpretation, dict(self.store.read_metadata())
        )

        expired = self._interface_at(datetime(2026, 12, 1, tzinfo=timezone.utc))
        expired_result = expired.execute_semantic_operation(
            self._semantic_request(ORIENT, {"focus_question": None})
        )
        self.assertEqual(
            expired_result["error"]["code"], "mission_authorization_expired"
        )
        self.assertEqual(expired_result["error"]["failure_scope"], "operation")

    def test_systemic_owner_integrity_failure_is_operation_unavailable(self) -> None:
        self._open_epoch_directly()
        metadata_before = dict(self.store.read_metadata())
        with patch(
            "research_core.mission_interface.issue_native_context_panorama",
            side_effect=WorkspaceIntegrityError("simulated systemic Store/CAS corruption"),
        ):
            result = self.interface.execute_semantic_operation(
                self._semantic_request(ORIENT, {"focus_question": None})
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["error"]["code"], "mission_operation_unavailable")
        self.assertEqual(result["error"]["property"], "interface_availability")
        self.assertEqual(result["error"]["failure_scope"], "operation")
        self.assertEqual(result["error"]["correction"], "repair_owner_interface")
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_host_epoch_open_replays_exactly_after_lost_response(self) -> None:
        binding = {
            "qualificationId": "rh-gate-a-open-replay-test",
            "role": "predecessor",
            "openingDisposition": "initial",
            "rootThreadId": "thread.open.replay",
            "rootTurnId": None,
            "objective": "Open one exact disposable Executive Epoch.",
            "tokenBudget": 10_000,
            "wallClockMs": 3_600_000,
            "maxConcurrentSubagents": 2,
            "workspaceRoot": str(self.store.paths.root),
            "predecessorCheckpointHandle": None,
            "predecessorTranscriptSupplied": False,
            "predecessorWorkspaceSupplied": False,
        }
        first = self.interface.open_executive_epoch_from_owner(binding)
        commit_after_first = self.store.read_metadata()["current_project_commit"]
        replay = self.interface.open_executive_epoch_from_owner(binding)
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(
            replay["executive_epoch_handle"], first["executive_epoch_handle"]
        )
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"], commit_after_first
        )
        with self.assertRaisesRegex(StaleCommandError, "replay differs"):
            self.interface.open_executive_epoch_from_owner(
                {**binding, "objective": "A changed objective must not replay."}
            )

    def test_checkpoint_reference_and_reconstruction_are_owner_reads(self) -> None:
        reference = self.interface.checkpoint_reference(
            kind="strategy",
            identity="strategy.theta.1",
        )
        self.assertEqual(reference["reference"]["kind"], "strategy")
        self.assertEqual(reference["reference"]["head_role"], "current")
        reconstruction = self.interface.reconstruct()
        self.assertEqual(reconstruction["mission"]["payload"]["mission_id"], "mission.1")

    def test_owner_builds_semantic_review_manifest_from_exact_live_lineages(self) -> None:
        qualification_id = "rh-gate-a-interface-manifest-test"
        predecessor_thread = "thread.predecessor.manifest"
        predecessor_binding = {
            "qualificationId": qualification_id,
            "role": "predecessor",
            "openingDisposition": "initial",
            "rootThreadId": predecessor_thread,
            "rootTurnId": None,
            "objective": "Test whether two independent RH-facing routes change the research decision.",
            "tokenBudget": 10_000,
            "wallClockMs": 3_600_000,
            "maxConcurrentSubagents": 2,
            "workspaceRoot": str(self.store.paths.root),
            "predecessorCheckpointHandle": None,
            "predecessorTranscriptSupplied": False,
            "predecessorWorkspaceSupplied": False,
        }
        predecessor = self.interface.open_executive_epoch_from_owner(
            predecessor_binding
        )
        predecessor_epoch_handle = predecessor["executive_epoch_handle"]
        replayed_predecessor = self.interface.open_executive_epoch_from_owner(
            predecessor_binding
        )
        self.assertTrue(replayed_predecessor["replayed"])
        self.assertEqual(
            replayed_predecessor["executive_epoch_handle"],
            predecessor_epoch_handle,
        )
        panorama = self._execute_semantic(ORIENT, {"focus_question": "RH"})
        strategy_handle = next(
            item["handle"]
            for item in panorama["panorama"]
            if item["kind"] == "strategy"
        )
        context = self._execute_semantic(
            RECORD_CONTEXT,
            {
                "subject": "Compare a constructive identity with an adversarial normalization attack.",
                "material": [
                    {
                        "handle": strategy_handle,
                        "why": "The current Strategy defines the exact decision frontier.",
                    }
                ],
                "known_material_omissions": [],
                "dependencies": [
                    {
                        "handle": strategy_handle,
                        "change_that_matters": "The selected discriminator changes.",
                        "dependent_judgment": "The chosen two-route comparison would need revision.",
                    }
                ],
                "independence": None,
            },
        )
        context_handle = context["record_handle"]

        investigations: list[dict[str, object]] = []
        interpretation_handles: list[str] = []
        for index, role in enumerate(("constructive", "hostile"), start=1):
            child = f"thread.child.{role}"
            assignment = self.interface.capture_native_material_observation(
                {
                    "observationId": f"observation.assignment.{index}",
                    "materialKind": "assignment",
                    "content": f"Perform one {role} RH-facing investigation.",
                    "rootThreadId": predecessor_thread,
                    "parentThreadId": predecessor_thread,
                    "childThreadId": child,
                    "depth": 1,
                    "rootTurnId": "turn.predecessor.1",
                    "sourceThreadId": predecessor_thread,
                    "sourceTurnId": "turn.predecessor.1",
                    "sourceCallId": f"call.spawn.{index}",
                    "sourceTool": "spawnAgent",
                    "observedAtEventOrdinal": index * 10,
                    "completedAt": None,
                    "provider": "openai",
                    "model": "gpt-5.6-sol",
                    "reasoningEffort": "ultra",
                }
            )
            output = self.interface.capture_native_material_observation(
                {
                    "observationId": f"observation.output.{index}",
                    "materialKind": "output",
                    "content": (
                        "The normalized finite identity survives the exact check."
                        if role == "constructive"
                        else "The proposed generalization still depends on an unproved interchange."
                    ),
                    "rootThreadId": predecessor_thread,
                    "parentThreadId": predecessor_thread,
                    "childThreadId": child,
                    "depth": 1,
                    "rootTurnId": "turn.predecessor.1",
                    "sourceThreadId": child,
                    "sourceTurnId": f"turn.child.{index}",
                    "sourceCallId": f"call.wait.{index}",
                    "sourceTool": "wait",
                    "observedAtEventOrdinal": index * 10 + 1,
                    "completedAt": f"2026-08-13T12:0{index}:00Z",
                    "provider": "openai",
                    "model": "gpt-5.6-sol",
                    "reasoningEffort": "ultra",
                }
            )
            interpreted = self._execute_semantic(
                INTERPRET_MATERIAL,
                {
                    "captured_material_handles": [output["material_handle"]],
                    "subject": f"Interpret the {role} route at its exact strength.",
                    "scope": "One exact bounded RH-facing discriminator.",
                    "strength": "rigorous_bounded_result",
                    "limitations": ["The result is bounded and does not establish RH."],
                    "non_inferences": ["No general theorem or canonical claim follows."],
                    "dependencies": [],
                    "mission_significance": "This result changes which route should be tested next.",
                    "resulting_decision": "Retain the exact identity and narrow the unresolved interchange.",
                },
            )
            interpretation_handle = interpreted["records"][0]["record_handle"]
            interpretation_handles.append(interpretation_handle)
            investigations.append(
                {
                    "child_thread_handle": child,
                    "assignment_handle": assignment["material_handle"],
                    "material_handles": [output["material_handle"]],
                }
            )

        strategy = self._execute_semantic(
            RECORD_STRATEGY,
            {
                "strategy_handle": strategy_handle,
                "decision_class": "ordinary_continuation",
                "attention_transition": "continue",
                "attention_state": "active",
                "selected_action": "Preserve the exact identity and test the remaining interchange.",
                "selected_ready_unit": {
                    "unit_kind": "construction",
                    "exact_reference": "ready-unit:interchange-discriminator",
                    "question": "Can the interchange be justified under the exact normalization?",
                    "decisive_discriminator": "The interchange either admits a bound or produces a counterexample.",
                    "expected_decision_consequence": "Advance the route or reject the generalization.",
                    "stop_or_reconsideration_condition": "Stop this route if the interchange fails.",
                },
                "exact_no_unit_reason": None,
                "concise_rationale": "The two preserved results identify one exact next discriminator.",
                "evidence_basis": interpretation_handles,
                "eligibility_frontier": [],
                "successor_mapping": None,
            },
        )
        revised_strategy_handle = strategy["record_handle"]
        predecessor_checkpoint = self._execute_semantic(
            CHECKPOINT,
            {
                "disposition": "continue",
                "frontier": "One bounded identity survived; one interchange remains open.",
                "strategy_and_rationale": "Test the interchange before any broader claim.",
                "rejected_alternatives": ["Do not infer a general theorem from the finite identity."],
                "live_and_dormant_branches": ["The normalized construction remains live."],
                "strongest_evidence": [
                    {"handle": handle, "why": "It is exact preserved and interpreted material."}
                    for handle in interpretation_handles
                ],
                "objections": ["The interchange is still unproved."],
                "failed_mechanisms": [],
                "open_questions": ["Can the interchange be bounded?"],
                "material_context": [
                    {"handle": context_handle, "why": "It records the active comparison."}
                ],
                "resource_posture": "Within the disposable Gate-A limits.",
                "next_reassessment": "After the exact interchange test.",
            },
        )
        predecessor_checkpoint_handle = predecessor_checkpoint["record_handle"]

        successor_thread = "thread.successor.manifest"
        successor_binding = {
            "qualificationId": qualification_id,
            "role": "fresh_successor",
            "openingDisposition": "undecided",
            "rootThreadId": successor_thread,
            "rootTurnId": None,
            "objective": "Independently reconstruct and disposition the predecessor frontier.",
            "tokenBudget": 5_000,
            "wallClockMs": 1_800_000,
            "maxConcurrentSubagents": 1,
            "workspaceRoot": str(self.store.paths.root),
            "predecessorCheckpointHandle": predecessor_checkpoint_handle,
            "predecessorTranscriptSupplied": False,
            "predecessorWorkspaceSupplied": False,
        }
        prefix, _digest = predecessor_checkpoint_handle.rsplit("/", 1)
        forged_digest_handle = f"{prefix}/{'0' * 64}"
        with self.assertRaisesRegex(
            StaleCommandError,
            "predecessor handle differs from durable continuity head",
        ):
            self.interface.open_executive_epoch_from_owner(
                {
                    **successor_binding,
                    "predecessorCheckpointHandle": forged_digest_handle,
                }
            )
        successor = self.interface.open_executive_epoch_from_owner(
            successor_binding
        )
        successor_output = self.interface.capture_native_material_observation(
            {
                "observationId": "observation.successor.output",
                "materialKind": "output",
                "content": "This output belongs only to the fresh successor epoch.",
                "rootThreadId": successor_thread,
                "parentThreadId": successor_thread,
                "childThreadId": "child.successor.foreign",
                "depth": 1,
                "rootTurnId": "turn.successor.1",
                "sourceThreadId": "child.successor.foreign",
                "sourceTurnId": "turn.successor.child.1",
                "sourceCallId": "call.successor.wait.1",
                "sourceTool": "wait",
                "observedAtEventOrdinal": 90,
                "completedAt": "2026-08-13T13:00:00Z",
                "provider": "openai",
                "model": "gpt-5.6-sol",
                "reasoningEffort": "ultra",
            }
        )
        successor_checkpoint = self._execute_semantic(
            CHECKPOINT,
            {
                "disposition": "adopt",
                "frontier": "The predecessor frontier is coherent and retains one explicit gap.",
                "strategy_and_rationale": "Adopt the bounded next discriminator without strengthening its claims.",
                "rejected_alternatives": [],
                "live_and_dormant_branches": ["The normalized construction remains live."],
                "strongest_evidence": [
                    {"handle": handle, "why": "It survives independent reconstruction."}
                    for handle in interpretation_handles
                ],
                "objections": ["The interchange remains unresolved."],
                "failed_mechanisms": [],
                "open_questions": ["Can the interchange be bounded?"],
                "material_context": [
                    {"handle": context_handle, "why": "It defines the relevant comparison."}
                ],
                "resource_posture": "Within the successor limits.",
                "next_reassessment": "At the next exact interchange result.",
            },
        )

        candidate_graph = {
            "schema_version": "mathematical_research.gate_a_candidate_causal_graph.v1",
            "qualification_id": qualification_id,
            "predecessor": {
                "epoch_handle": predecessor_epoch_handle,
                "strategy_handles": [revised_strategy_handle],
                "context_judgment_handles": [context_handle],
                "investigations": investigations,
                "interpretation_handles": interpretation_handles,
                "decision_edges": [
                    {
                        "interpretation_handle": interpretation_handles[0],
                        "decision_handle": revised_strategy_handle,
                    },
                    {
                        "interpretation_handle": interpretation_handles[1],
                        "decision_handle": predecessor_checkpoint_handle,
                    },
                ],
                "checkpoint_handle": predecessor_checkpoint_handle,
            },
            "successor": {
                "epoch_handle": successor["executive_epoch_handle"],
                "predecessor_checkpoint_handle": predecessor_checkpoint_handle,
                "predecessor_transcript_supplied": False,
                "predecessor_workspace_supplied": False,
                "disposition": "adopt",
                "disposition_handle": successor_checkpoint["record_handle"],
            },
        }
        manifest_request = {
            "qualificationId": qualification_id,
            "candidateCausalGraph": candidate_graph,
        }
        manifest = self.interface.build_semantic_review_manifest_from_owner(
            manifest_request
        )
        self.assertEqual(
            manifest["schema_version"],
            "mathematical_research.gate_a_semantic_review_manifest.v1",
        )
        self.assertEqual(len(manifest["predecessor"]["investigations"]), 2)
        self.assertEqual(len(manifest["predecessor"]["decision_edges"]), 2)
        self.assertEqual(manifest["successor"]["disposition"], "adopt")
        self.assertEqual(
            {item["author_role"] for item in manifest["semantic_items"]},
            {"predecessor", "fresh_successor", "native_subagent"},
        )
        for investigation in manifest["predecessor"]["investigations"]:
            self.assertEqual(len(investigation["material_handles"]), 1)
            self.assertEqual(len(investigation["interpretation_handles"]), 1)
            self.assertNotEqual(
                investigation["material_handles"][0],
                investigation["interpretation_handles"][0],
            )

        foreign_graph = json.loads(json.dumps(candidate_graph))
        foreign_graph["predecessor"]["investigations"][0]["material_handles"] = [
            successor_output["material_handle"]
        ]
        with self.assertRaisesRegex(ValueError, "interpreted exact lineage"):
            self.interface.build_semantic_review_manifest_from_owner(
                {
                    "qualificationId": qualification_id,
                    "candidateCausalGraph": foreign_graph,
                }
            )

        drifted_canonical = SimpleNamespace(
            authority_vector=SimpleNamespace(canonical_state_sha256="0" * 64),
            state={},
        )
        with patch(
            "research_core.mission_interface.load_canonical_snapshot",
            return_value=SimpleNamespace(
                ok=True,
                value=drifted_canonical,
                failure=None,
            ),
        ):
            with self.assertRaisesRegex(
                StaleCommandError, "canonical authority differs"
            ):
                self.interface.build_semantic_review_manifest_from_owner(
                    manifest_request
                )

    def test_qualification_only_initializer_uses_exact_seed_and_owner(self) -> None:
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        root = Path(self.temporary.name) / "qualification-genesis"
        initialized = MissionInterface.initialize_disposable(
            root,
            project_id="project.rh",
            mission_id="mission.1",
            canonical_snapshot=self.canonical,
            mission_bundle=validated.value,
            command_id="qualification.bootstrap.1",
        )
        self.assertEqual(initialized.mission_id, "mission.1")
        self.assertEqual(initialized.mission_projection()["canonical_effect"], "none")

    def test_qualification_initializer_rejects_expired_seed_before_writing_root(self) -> None:
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        for authorization in document["authorizations"]:
            authorization["expires_at"] = "2026-08-05T00:00:00+00:00"
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        root = Path(self.temporary.name) / "expired-qualification-genesis"
        with patch(
            "research_core.mission_interface._host_utc_now",
            return_value=datetime(2026, 8, 5, tzinfo=timezone.utc),
        ):
            with self.assertRaises(MissionInterfaceError) as raised:
                MissionInterface.initialize_disposable(
                    root,
                    project_id="project.rh",
                    mission_id="mission.1",
                    canonical_snapshot=self.canonical,
                    mission_bundle=validated.value,
                    command_id="qualification.expired-bootstrap.1",
                )
        self.assertEqual(raised.exception.code, "mission_authorization_expired")
        self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
