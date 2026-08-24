from __future__ import annotations

import base64
import hashlib
import os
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
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    prepare_executive_epoch_record,
    read_current_executive_epoch_authority,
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
    RECORD_BRANCH,
    RECORD_CANDIDATE,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
    RETRIEVE,
    SYNTHESIZE,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePaths,
    _issue_principal_attestation,
    attest_current_principal,
    stable_principal_owner_binding,
)
from research_core.workspace_store import (  # noqa: E402
    StaleCommandError,
    StaleWriterError,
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

    def _owner_genesis_bundle(self, document: dict | None = None):
        source = mission_runtime_bootstrap_document() if document is None else document
        source["contexts"] = []
        source["sessions"] = []
        source["reservations"] = []
        capsule = source["strategies"][0]["decision_capsule"]
        capsule["evidence_basis"] = []
        source["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(capsule)
        ).hexdigest()
        validated = validate_mission_bundle(source)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        return validated.value

    @staticmethod
    def _linux_principal(*, uid: int = 1000):
        return _issue_principal_attestation(
            {
                "host_name": "rh-remote-host-worker",
                "principal_name": "rh-runtime",
                "principal_sid": f"linux-uid:{uid}:effective-uid:{uid}",
                "session_id": 41,
                "process_id": os.getpid(),
            },
            platform_family="linux",
        )

    @staticmethod
    def _semantic_context_request() -> dict[str, object]:
        return {
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": RECORD_CONTEXT,
            "input": {
                "context_id": "context:context.preview.frontier",
                "subject": "Test one exact RH-facing Context judgment.",
                "question": "Which current material should govern the next decision?",
                "material": [
                    {
                        "id": "canonical_claim:claim.preview",
                        "why": "It is the exact claim being considered.",
                    }
                ],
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

    def _host_predecessor_binding(self) -> dict[str, object]:
        return {
            "role": "predecessor",
            "openingDisposition": "initial",
            "rootThreadId": "thread.successor-choice.predecessor",
            "objective": "Produce one exact predecessor frontier.",
            "workspaceRoot": str(self.store.paths.root),
        }

    def _checkpoint_host_predecessor(self) -> str:
        self.interface.open_executive_epoch_from_owner(
            self._host_predecessor_binding()
        )
        checkpoint = self._execute_semantic(
            CHECKPOINT,
            {
                "disposition": "continue",
                "frontier": "The predecessor frontier is ready for independent review.",
                "strategy": "Preserve the current bounded Strategy for successor judgment.",
                "selected_evidence": [],
                "open_questions": ["Should the successor adopt, revise, or stop?"],
                "next_reassessment": "At fresh-successor reconstruction.",
            },
        )
        return str(checkpoint["record_id"])

    def _host_successor_binding(self) -> dict[str, object]:
        return {
            "role": "fresh_successor",
            "openingDisposition": "undecided",
            "rootThreadId": "thread.successor-choice.fresh",
            "objective": "Independently disposition the exact predecessor frontier.",
            "workspaceRoot": str(self.store.paths.root),
        }

    def _activate_successor_strategy_owner(self) -> str:
        snapshot = self.store.read_mission_runtime_snapshot()
        current = [
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["mission_id"] == "mission.1" and item["is_current"] is True
        ]
        self.assertEqual(len(current), 1)
        strategy_id = str(current[0]["strategy_id"])
        stored = self.store.read_strategy_revision(
            mission_id="mission.1", strategy_id=strategy_id
        )
        neutral = {
            "schema_version": 1,
            "kind": "mission_strategy",
            "project_id": "project.rh",
            "mission_id": "mission.1",
            "strategy_id": strategy_id,
            "mission_continuation": "continue",
            "integrated_comparison": (
                "No successor-native research bet has yet displaced another."
            ),
            "causal_inputs": [],
            "serious_opportunities": [],
            "selected_bets": [],
            "attention_actions": [],
            "context_treatment": [],
            "creativity_treatment": [],
            "reconsideration_conditions": [],
            "reversal_conditions": [],
            "revival_conditions": [],
            "owner_refs": [],
        }
        metadata = self.store.read_metadata()
        self.store.commit_strategy_revision(
            mission_id="mission.1",
            strategy_id=strategy_id,
            payload=neutral,
            expected_head_revision=int(stored["revision"]),
            expected_head_payload_digest=str(stored["payload_digest"]),
            dependency_heads={},
            lease=self.lease,
            command_id="mission-interface.successor-strategy",
            actor="mission-interface-test",
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return strategy_id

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
        self.assertNotIn("allowed_tools", projection["authorization"])
        self.assertNotIn("allowed_network_scopes", projection["authorization"])
        self.assertNotIn("resource_ceilings", projection["authorization"])
        self.assertNotIn("expires_at", projection["authorization"])
        self.assertNotIn("authorization_runtime", projection)
        self.assertNotIn("authorization_runtime", status)
        self.assertEqual(projection["canonical_effect"], "none")
        self.assertEqual(status["store_integrity"]["status"], "verified")
        self.assertEqual(
            status["codex_process_liveness"],
            "owned_by_mission_host",
        )
        self.assertEqual(epoch["state"], "not_opened")
        projection_text = canonical_json_bytes(projection).decode("utf-8")
        self.assertNotIn("_sha256", projection_text)
        self.assertNotIn("_digest", projection_text)

    def test_legacy_authorization_runtime_is_not_projected_at_any_host_clock(self) -> None:
        metadata_before = dict(self.store.read_metadata())
        for instant in (
            datetime(2026, 12, 1, tzinfo=timezone.utc) - timedelta(microseconds=1),
            datetime(2026, 12, 1, tzinfo=timezone.utc),
            datetime(2027, 1, 1, tzinfo=timezone.utc),
        ):
            with self.subTest(instant=instant.isoformat()):
                interface = self._interface_at(instant)
                projection = interface.mission_projection()
                status = interface.status()
                reconstruction = interface.reconstruct()
                for outward in (projection, status, reconstruction):
                    text = canonical_json_bytes(outward).decode("utf-8")
                    self.assertNotIn('"authorization_runtime"', text)
                    self.assertNotIn('"expires_at"', text)
                    self.assertNotIn('"resource_ceilings"', text)
                self.assertEqual(interface.current_epoch()["state"], "not_opened")
                self.assertEqual(
                    reconstruction["mission"]["payload"]["mission_id"],
                    "mission.1",
                )
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_native_goal_epoch_is_not_gated_by_legacy_authorization_expiry(self) -> None:
        expiry = datetime(2026, 12, 1, tzinfo=timezone.utc)
        interface = MissionInterface(
            store=self.store,
            cas=self.cas,
            expected_mission_id="mission.1",
            _clock=lambda: expiry,
        )
        opened = interface.open_executive_epoch_from_owner(
            {
                "role": "predecessor",
                "openingDisposition": "initial",
                "rootThreadId": "thread.expiry.compatibility",
                "objective": "Continue useful native Goal research without a repository expiry.",
                "workspaceRoot": str(self.store.paths.root),
            }
        )
        self.assertFalse(opened["replayed"])
        self.assertEqual(interface.current_epoch()["state"], "open")

    def test_current_epoch_and_exact_evidence_read_reissue_from_store(self) -> None:
        self._open_epoch_directly()
        epoch = self.interface.current_epoch()
        self.assertEqual(epoch["state"], "open")
        self.assertEqual(
            epoch["entry"]["executive_epoch_id"],
            "epoch.interface.1",
        )
        self.assertNotIn("root_digest", self.interface.expected_state())
        self.assertNotIn("canonical_authority_digest", self.interface.expected_state())
        self.assertNotIn("executive_epoch_authority_sha256", self.interface.expected_state())
        self.assertNotIn("authority_sha256", epoch)

        evidence = self.interface.read_evidence(
            epoch["entry"]["evidence_id"],
            epoch["entry"]["evidence_revision"],
        )
        raw = base64.b64decode(evidence["blobs"][0]["content_base64"])
        raw_document = loads_strict_json_object(raw)
        self.assertEqual(raw_document["objective"], epoch["entry"]["document"]["objective"])
        self.assertIn("store_preconditions", raw_document)
        self.assertNotIn("store_preconditions", epoch["entry"]["document"])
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

    def test_goal_stop_and_mission_fence_use_the_lean_thread_context(self) -> None:
        stopped = self.interface.terminate_goal_from_owner(
            {
                "threadId": "thread.goal.1",
                "reason": "boundary_failure",
                "containmentScope": "goal_local",
            }
        )
        self.assertEqual(stopped["status"], "goal_local_containment_observed")
        self.assertEqual(stopped["thread_id"], "thread.goal.1")

        fenced = self.interface.fence_mission_from_owner(
            {
                "threadId": "thread.goal.1",
                "reason": "shared_authority_loss",
                "containmentScope": "mission_fence",
            }
        )
        self.assertEqual(fenced["status"], "mission_fenced")

        with self.assertRaises(MissionInterfaceError):
            self.interface.terminate_goal_from_owner(
                {
                    "threadId": "thread.goal.1",
                    "turnId": "turn.obsolete",
                    "reason": "boundary_failure",
                    "containmentScope": "goal_local",
                }
            )

    def test_semantic_errors_preserve_exact_owner_property_and_scope(self) -> None:
        no_epoch = self.interface.execute_semantic_operation(
            self._semantic_request(ORIENT, {})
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
                    "ids": ["evidence:evidence.missing"],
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
                    "evidence_id": "evidence:evidence.first",
                    "capture_scopes": [
                        {
                            "captured_material_id": "capture:capture.first",
                            "artifact_ordinal": 0,
                            "exact_scope": "the complete first artifact",
                        }
                    ],
                    "unexpected_second_material_id": "evidence:evidence.second",
                    "interpretation": "This request must fail before either lineage changes.",
                    "scope": "the exact preserved first artifact",
                    "strength": "heuristic",
                    "limitations": [],
                    "significance": "No semantic effect is permitted.",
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
            self._semantic_request(ORIENT, {})
        )
        self.assertIsNone(expired_result["error"])
        self.assertTrue(expired_result["result"]["panorama"])

    def test_orient_and_retrieve_project_only_readable_research_content(self) -> None:
        self._open_epoch_directly()
        oriented = self._execute_semantic(ORIENT, {})
        self.assertTrue(oriented["panorama"])
        forbidden = (
            "ctxh1",
            "_sha256",
            "provenance",
            "closure",
            '"owner"',
            '"lifecycle"',
            '"effective"',
            '"authorization_runtime"',
        )
        for item in oriented["panorama"]:
            content = str(item["readable_content"]).casefold()
            self.assertTrue(content)
            for token in forbidden:
                self.assertNotIn(token, content)

        readable_ids = [
            item["id"]
            for item in oriented["panorama"]
            if str(item["id"]).partition(":")[0]
            in {"branch", "context", "evidence", "strategy"}
        ]
        self.assertTrue(readable_ids)
        retrieved = self._execute_semantic(
            RETRIEVE,
            {
                "mode": "read",
                "purpose": "Read one exact current research item.",
                "ids": [readable_ids[0]],
            },
        )
        self.assertEqual(len(retrieved["items"]), 1)
        content = str(retrieved["items"][0]["readable_content"]).casefold()
        for token in forbidden:
            self.assertNotIn(token, content)

    def test_retrieve_resolves_catalog_native_kinds_without_checkpoint_conversion(self) -> None:
        self._open_epoch_directly()
        epoch = self.interface.current_epoch()["entry"]
        snapshot = self.interface._snapshot()
        current_branch = next(
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["lifecycle"] == "active"
        )
        current_strategy = next(
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["is_current"] is True
        )
        ids = [
            f"canonical_claim:{self.canonical.state['claims'][0]['id']}",
            "canonical_projection:canonical_current_view",
            f"canonical_receipt:{self.canonical.state['audit_receipts'][0]['id']}",
            f"canonical_project:{self.canonical.state['project']['id']}",
            f"branch:{current_branch['branch_id']}",
            f"strategy:{current_strategy['strategy_id']}",
            f"evidence:{epoch['evidence_id']}",
        ]

        retrieved = self._execute_semantic(
            RETRIEVE,
            {
                "mode": "read",
                "purpose": "Read exact current owner-catalog material.",
                "ids": ids,
            },
        )

        self.assertEqual([item["id"] for item in retrieved["items"]], ids)
        for item in retrieved["items"]:
            self.assertEqual(item["completeness"], "complete")
            content = str(item["readable_content"]).casefold()
            self.assertTrue(content)
            for token in ("ctxh1", "_sha256", "_digest", '"provenance"'):
                self.assertNotIn(token, content)

    def test_native_record_id_resolution_is_catalog_defined_and_rejects_ambiguity(self) -> None:
        kinds = (
            "branch",
            "context",
            "evidence",
            "strategy",
            "canonical_claim",
            "canonical_projection",
            "canonical_receipt",
            "future_owner_kind",
        )
        references = [
            {
                "kind": kind,
                "identity": f"{kind}.1",
                "revision": 1,
                "payload_sha256": f"{index + 1:064x}",
            }
            for index, kind in enumerate(kinds)
        ]
        catalog = SimpleNamespace(
            document={
                "entries": [{"reference": reference} for reference in references]
            }
        )
        result = SimpleNamespace(ok=True, value=catalog, failure=None)

        with patch(
            "research_core.mission_interface.issue_context_catalog",
            return_value=result,
        ):
            resolved = self.interface._native_references_for_record_ids(
                object(),
                [f"{kind}:{kind}.1" for kind in kinds],
            )
        self.assertEqual(resolved, references)

        ambiguous = SimpleNamespace(
            document={
                "entries": [
                    {
                        "reference": {
                            "kind": "evidence",
                            "identity": "evidence.ambiguous",
                            "revision": revision,
                            "payload_sha256": f"{revision:064x}",
                        }
                    }
                    for revision in (1, 2)
                ]
            }
        )
        with patch(
            "research_core.mission_interface.issue_context_catalog",
            return_value=SimpleNamespace(
                ok=True, value=ambiguous, failure=None
            ),
        ), self.assertRaisesRegex(ValueError, "ambiguous"):
            self.interface._native_references_for_record_ids(
                object(), ["evidence:evidence.ambiguous"]
            )

    def test_record_context_accepts_catalog_native_material_and_dependency_ids(self) -> None:
        self._open_epoch_directly()
        claim_id = f"canonical_claim:{self.canonical.state['claims'][0]['id']}"
        projection_id = "canonical_projection:canonical_current_view"
        receipt_id = (
            f"canonical_receipt:{self.canonical.state['audit_receipts'][0]['id']}"
        )
        request = {
            "context_id": "context:context.claim-frontier",
            "subject": "The canonical claim is constrained by the current projection.",
            "question": "Where does the claim belong on the active research frontier?",
            "material": [
                {
                    "id": claim_id,
                    "why": "It is the exact mathematical claim under consideration.",
                },
                {
                    "id": receipt_id,
                    "why": "It records the exact prior canonical audit disposition.",
                },
            ],
            "known_omissions": ["No new numerical experiment is included."],
            "restricted_uses": ["Do not treat this Context as a proof."],
            "restrictions": ["Use only for the active research decision."],
            "dependencies": [
                {
                    "id": projection_id,
                    "change_that_matters": "The current projection changes materially.",
                    "dependent_judgment": "Reassess the claim's active frontier placement.",
                }
            ],
        }
        with patch(
            "research_core.context_catalog.commit_native_context_judgment",
            side_effect=AssertionError("legacy Context-as-Evidence writer called"),
        ):
            recorded = self._execute_semantic(RECORD_CONTEXT, request)
            replay = self._execute_semantic(RECORD_CONTEXT, request)

        self.assertEqual(recorded["record_id"], "context:context.claim-frontier")
        self.assertEqual(replay["revision"], recorded["revision"])
        persisted = self.store.read_context_revision("context.claim-frontier")
        self.assertEqual(persisted["revision"], 1)
        self.assertEqual(
            persisted["payload"]["question"],
            "Where does the claim belong on the active research frontier?",
        )
        self.assertEqual(len(persisted["payload"]["indispensable_ground"]), 2)

    def test_record_context_defaults_optional_assurance_fields(self) -> None:
        self._open_epoch_directly()
        oriented = self._execute_semantic(ORIENT, {})
        selected = next(
            item["id"]
            for item in oriented["panorama"]
            if str(item["id"]).partition(":")[0]
            in {"branch", "context", "evidence", "strategy"}
        )
        recorded = self._execute_semantic(
            RECORD_CONTEXT,
            {
                "context_id": "context:context.active-branch-relevance",
                "subject": "The selected material is relevant to the active branch.",
                "question": "Should this material govern the active branch?",
                "material": [
                    {
                        "id": selected,
                        "why": "It is the exact current material being judged.",
                    }
                ],
            },
        )
        self.assertEqual(
            recorded["record_id"], "context:context.active-branch-relevance"
        )
        persisted = self.store.read_context_revision(
            "context.active-branch-relevance"
        )
        self.assertEqual(tuple(persisted["payload"]["known_omissions"]), ())
        self.assertEqual(tuple(persisted["payload"]["restricted_uses"]), ())
        self.assertEqual(tuple(persisted["payload"]["restrictions"]), ())
        self.assertEqual(
            persisted["payload"]["independence_treatment"]["treatment"],
            (
                "ordinary integrated executive judgment; no special "
                "independence treatment claimed"
            ),
        )

    def test_systemic_owner_integrity_failure_is_operation_unavailable(self) -> None:
        self._open_epoch_directly()
        metadata_before = dict(self.store.read_metadata())
        with patch(
            "research_core.mission_interface.issue_native_context_panorama",
            side_effect=WorkspaceIntegrityError("simulated systemic Store/CAS corruption"),
        ):
            result = self.interface.execute_semantic_operation(
                self._semantic_request(ORIENT, {})
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["error"]["code"], "mission_operation_unavailable")
        self.assertEqual(result["error"]["property"], "interface_availability")
        self.assertEqual(result["error"]["failure_scope"], "operation")
        self.assertEqual(result["error"]["correction"], "repair_owner_interface")
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_host_epoch_open_replays_exactly_after_lost_response(self) -> None:
        binding = {
            "role": "predecessor",
            "openingDisposition": "initial",
            "rootThreadId": "thread.open.replay",
            "objective": "Open one exact disposable Executive Epoch.",
            "workspaceRoot": str(self.store.paths.root),
        }
        first = self.interface.open_executive_epoch_from_owner(binding)
        authority = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        resource_limits = authority.entry.record.document["resource_limits"]
        self.assertNotIn(
            "token_budget",
            resource_limits,
        )
        self.assertNotIn(
            "elapsed_time_seconds",
            resource_limits,
        )
        self.assertNotIn(
            "native_subagent_concurrency",
            resource_limits,
        )
        self.assertNotIn(
            "formal_attempt_limit",
            resource_limits,
        )
        self.assertNotIn(
            "remote_compute_job_limit",
            resource_limits,
        )
        self.assertEqual(
            resource_limits["allowed_network_scopes"],
            ("public_internet",),
        )
        projection_authorization = self.interface.mission_projection()["authorization"]
        self.assertNotIn("resource_ceilings", projection_authorization)
        self.assertNotIn("expires_at", projection_authorization)
        _authority, context_source = self.interface._semantic_authority_and_source()
        self.assertNotIn(
            "max_prompt_bytes", context_source.execution_policy.document
        )
        self.assertNotIn(
            "max_prompt_units", context_source.execution_policy.document
        )
        self.assertEqual(
            context_source.validation_policy.document["budget_behavior"],
            "no_repository_ceiling",
        )
        commit_after_first = self.store.read_metadata()["current_project_commit"]
        replay = self.interface.open_executive_epoch_from_owner(binding)
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(
            replay["executive_epoch_id"], first["executive_epoch_id"]
        )
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"], commit_after_first
        )
        with self.assertRaisesRegex(StaleCommandError, "replay differs"):
            self.interface.open_executive_epoch_from_owner(
                {**binding, "objective": "A changed objective must not replay."}
            )

    def test_host_predecessor_still_requires_initial_disposition(self) -> None:
        binding = self._host_predecessor_binding()
        metadata_before = dict(self.store.read_metadata())
        with self.assertRaisesRegex(
            MissionInterfaceError,
            "predecessor openingDisposition must be initial",
        ):
            self.interface.open_executive_epoch_from_owner(
                {**binding, "openingDisposition": "adopt"}
            )
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

        opened = self.interface.open_executive_epoch_from_owner(binding)
        self.assertEqual(opened["opening_disposition"], "initial")
        self.assertEqual(self.interface.current_epoch()["state"], "open")

    def test_host_epoch_open_rejects_removed_quota_fields(self) -> None:
        binding = self._host_predecessor_binding()
        metadata_before = dict(self.store.read_metadata())
        for field_name, value in (
            ("wallClockMs", 21_600_000),
            ("maxConcurrentSubagents", 2),
        ):
            with self.subTest(field_name=field_name), self.assertRaisesRegex(
                MissionInterfaceError,
                "wrong closed shape",
            ):
                self.interface.open_executive_epoch_from_owner(
                    {**binding, field_name: value}
                )
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_host_successor_opens_undecided_research_authority(self) -> None:
        self._checkpoint_host_predecessor()
        opened = self.interface.open_executive_epoch_from_owner(
            self._host_successor_binding()
        )

        current = self.interface.current_epoch()
        self.assertEqual(opened["opening_disposition"], "undecided")
        self.assertEqual(current["state"], "open")
        self.assertEqual(
            current["entry"]["document"]["opening_disposition"], "undecided"
        )
        self.assertNotIn("authority_sha256", current)

    def test_host_successor_rejects_predecided_opening(self) -> None:
        self._checkpoint_host_predecessor()
        metadata_before = dict(self.store.read_metadata())
        for disposition in ("adopt", "revise", "stop"):
            with self.subTest(disposition=disposition), self.assertRaisesRegex(
                MissionInterfaceError,
                "fresh_successor openingDisposition must be undecided",
            ):
                self.interface.open_executive_epoch_from_owner(
                    {
                        **self._host_successor_binding(),
                        "openingDisposition": disposition,
                    }
                )
        self.assertEqual(metadata_before, dict(self.store.read_metadata()))

    def test_host_successor_replay_binds_exact_undecided_opening(self) -> None:
        self._checkpoint_host_predecessor()
        binding = self._host_successor_binding()
        first = self.interface.open_executive_epoch_from_owner(binding)
        commit_after_first = self.store.read_metadata()["current_project_commit"]
        replay = self.interface.open_executive_epoch_from_owner(binding)

        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(
            replay["executive_epoch_id"], first["executive_epoch_id"]
        )
        self.assertEqual(replay["opening_disposition"], "undecided")
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"],
            commit_after_first,
        )
        with self.assertRaisesRegex(StaleCommandError, "replay differs"):
            self.interface.open_executive_epoch_from_owner(
                {**binding, "objective": "A changed successor objective must not replay."}
            )
        self.assertEqual(
            self.store.read_metadata()["current_project_commit"],
            commit_after_first,
        )

    def test_reconstruction_is_an_owner_read(self) -> None:
        reconstruction = self.interface.reconstruct()
        self.assertEqual(reconstruction["mission"]["payload"]["mission_id"], "mission.1")

    def test_reconstruction_round_trips_checkpoint_identity_without_writing(self) -> None:
        checkpoint_id = self._checkpoint_host_predecessor()
        metadata_before = dict(self.store.read_metadata())

        first = self.interface.reconstruct()
        reopened = MissionInterface.open(
            self.store.paths.root,
            expected_project_id="project.rh",
            expected_mission_id="mission.1",
        )
        second = reopened.reconstruct()

        first_reference = first["current_checkpoint"]["reference"]
        second_reference = second["current_checkpoint"]["reference"]
        self.assertEqual(checkpoint_id, first_reference["id"])
        self.assertEqual(checkpoint_id, second_reference["id"])
        self.assertNotIn("record_handle", first["current_checkpoint"])
        self.assertNotIn("projection_sha256", first)
        self.assertEqual(canonical_json_bytes(first), canonical_json_bytes(second))
        self.assertEqual(dict(self.store.read_metadata()), metadata_before)

    def test_reconstruction_reads_failed_epoch_without_projecting_recovery_handle(
        self,
    ) -> None:
        self.interface.open_executive_epoch_from_owner(
            self._host_predecessor_binding()
        )
        self.interface.record_failed_executive_epoch_from_owner(
            {"reason": "boundary_failure"}
        )
        metadata_before = dict(self.store.read_metadata())

        first = self.interface.reconstruct()
        reopened = MissionInterface.open(
            self.store.paths.root,
            expected_project_id="project.rh",
            expected_mission_id="mission.1",
        )
        second = reopened.reconstruct()

        self.assertIsNone(first["current_checkpoint"])
        failed_interval = first["failed_epoch_interval"]
        self.assertNotIn("record_handle", failed_interval)
        self.assertNotIn("projection_sha256", first)
        self.assertEqual(
            failed_interval["document"]["failure_reason"],
            "boundary_failure",
        )
        self.assertEqual(canonical_json_bytes(first), canonical_json_bytes(second))
        self.assertEqual(dict(self.store.read_metadata()), metadata_before)

    def test_retained_dot6_workspace_continues_native_goal_after_legacy_expiry(
        self,
    ) -> None:
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        document["missions"][0]["unresolved_decision_bundle_ceiling"] = 16
        for authorization in document["authorizations"]:
            authorization["allowed_tools"] = ["rh_mission"]
            authorization["allowed_network_scopes"] = ["none"]
            self.assertTrue(authorization["resource_ceilings"])
            self.assertIsNotNone(authorization["expires_at"])
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None

        paths = WorkspacePaths.from_root(Path(self.temporary.name) / "retained-dot6")
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="retained-dot6-regression",
        )
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner=stable_principal_owner_binding(attest_current_principal()),
            creation_basis="retained-dot6-regression",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            validated.value,
            lease=lease,
            command_id="retained-dot6.bootstrap",
            actor="retained-dot6-regression",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        stored = store.read_mission_runtime_snapshot().mission_bundle.document
        self.assertEqual(
            stored["missions"][0]["unresolved_decision_bundle_ceiling"], 16
        )
        self.assertEqual(
            stored["authorizations"][1]["allowed_tools"], ("rh_mission",)
        )
        self.assertEqual(
            stored["authorizations"][1]["allowed_network_scopes"], ("none",)
        )
        self.assertTrue(stored["authorizations"][1]["resource_ceilings"])
        self.assertEqual(
            stored["authorizations"][1]["expires_at"],
            "2026-12-01T00:00:00+00:00",
        )

        before_expiry = datetime(2026, 11, 30, tzinfo=timezone.utc)
        interface = MissionInterface(
            store=store,
            cas=EvidenceCAS(store.paths),
            expected_mission_id="mission.1",
            _clock=lambda: before_expiry,
        )
        predecessor_thread = "thread.retained-dot6.predecessor"
        interface.open_executive_epoch_from_owner(
            {
                "role": "predecessor",
                "openingDisposition": "initial",
                "rootThreadId": predecessor_thread,
                "objective": "Preserve one exact retained-.6 predecessor frontier.",
                "workspaceRoot": str(store.paths.root),
            }
        )
        checkpoint_response = interface.execute_semantic_operation(
            self._semantic_request(
                CHECKPOINT,
                {
                    "disposition": "continue",
                    "frontier": "The retained-.6 predecessor frontier remains useful.",
                    "strategy": "Preserve the exact frontier for a fresh successor.",
                    "selected_evidence": [],
                    "open_questions": ["What should the fresh successor test next?"],
                    "next_reassessment": "At fresh-successor reconstruction.",
                },
            )
        )
        self.assertEqual(
            checkpoint_response["status"], "completed", checkpoint_response
        )
        checkpoint_id = checkpoint_response["result"]["record_id"]

        failed_thread = "thread.retained-dot6.successor.failed"
        failed_opened = interface.open_executive_epoch_from_owner(
            {
                "role": "fresh_successor",
                "openingDisposition": "undecided",
                "rootThreadId": failed_thread,
                "objective": "Independently reassess the retained-.6 frontier.",
                "workspaceRoot": str(store.paths.root),
            }
        )
        self.assertEqual(failed_opened["opening_disposition"], "undecided")
        interface.record_failed_executive_epoch_from_owner(
            {"reason": "budgetLimited"}
        )

        reopened_store = WorkspaceStore.open(
            store.paths,
            expected_project_id="project.rh",
        )
        reopened_cas = EvidenceCAS(reopened_store.paths)
        reopened_bundle = (
            reopened_store.read_mission_runtime_snapshot().mission_bundle.document
        )
        self.assertEqual(
            reopened_bundle["missions"][0]["unresolved_decision_bundle_ceiling"],
            16,
        )
        self.assertTrue(reopened_bundle["authorizations"][1]["resource_ceilings"])
        after_expiry = datetime(2027, 1, 1, tzinfo=timezone.utc)
        reopened = MissionInterface(
            store=reopened_store,
            cas=reopened_cas,
            expected_mission_id="mission.1",
            _clock=lambda: after_expiry,
        )
        reconstruction = reopened.reconstruct()
        self.assertEqual(
            reconstruction["current_checkpoint"]["reference"]["id"], checkpoint_id
        )
        self.assertEqual(
            reconstruction["failed_epoch_interval"]["document"]["failure_reason"],
            "budgetLimited",
        )
        for outward in (
            reconstruction,
            reopened.mission_projection(),
            reopened.status(),
        ):
            text = canonical_json_bytes(outward).decode("utf-8")
            for legacy_field in (
                "authorization_runtime",
                "allowed_tools",
                "allowed_network_scopes",
                "resource_ceilings",
                "expires_at",
                "unresolved_decision_bundle_ceiling",
                "token_budget",
                "elapsed_time_seconds",
                "native_subagent_concurrency",
                "formal_attempt_limit",
                "remote_compute_job_limit",
            ):
                self.assertNotIn(f'"{legacy_field}"', text)

        successor_thread = "thread.retained-dot6.successor.recovered"
        self.assertNotEqual(successor_thread, failed_thread)
        opened = reopened.open_executive_epoch_from_owner(
            {
                "role": "fresh_successor",
                "openingDisposition": "undecided",
                "rootThreadId": successor_thread,
                "objective": (
                    "Continue the retained frontier without legacy Goal quotas."
                ),
                "workspaceRoot": str(reopened_store.paths.root),
            }
        )
        self.assertEqual(opened["opening_disposition"], "undecided")
        current = reopened.current_epoch()
        self.assertEqual(current["state"], "open")
        current_authority = read_current_executive_epoch_authority(
            reopened_store,
            cas=reopened_cas,
            mission_id="mission.1",
        )
        current_document = current_authority.entry.record.document
        self.assertEqual(current_document["schema_version"], 4)
        self.assertEqual(
            set(current_document["resource_limits"]),
            {
                "allowed_network_scopes",
                "allowed_filesystem_scopes",
                "allowed_effects",
            },
        )
        self.assertEqual(
            current_document["resource_limits"]["allowed_network_scopes"],
            ("public_internet",),
        )
        self.assertEqual(
            current_document["resource_limits"]["allowed_filesystem_scopes"],
            (str(reopened_store.paths.root),),
        )
        self.assertEqual(
            current_document["resource_limits"]["allowed_effects"],
            ("noncanonical_mission_state", "noncanonical_evidence"),
        )
        final_checkpoint = reopened.execute_semantic_operation(
            self._semantic_request(
                CHECKPOINT,
                {
                    "disposition": "continue",
                    "frontier": (
                        "The post-expiry successor preserved and advanced the frontier."
                    ),
                    "strategy": "Continue from the useful retained checkpoint.",
                    "selected_evidence": [],
                    "open_questions": ["Which mathematical discriminator is next?"],
                    "next_reassessment": "At the next semantic checkpoint.",
                },
            )
        )
        self.assertEqual(
            final_checkpoint["status"], "completed", final_checkpoint
        )
        self.assertIsNone(final_checkpoint["error"])

    def test_lean_model_inputs_preserve_research_state_and_owner_continuity(
        self,
    ) -> None:
        predecessor_thread = "thread.predecessor.lean"
        binding = {
            **self._host_predecessor_binding(),
            "rootThreadId": predecessor_thread,
        }
        self.interface.open_executive_epoch_from_owner(binding)
        captured = self.interface.capture_native_material_observation(
            {
                "observationId": "observation.lean.output",
                "materialKind": "output",
                "content": "The finite identity survives; the limit interchange remains open.",
                "rootThreadId": predecessor_thread,
                "childThreadId": "thread.child.constructive",
            }
        )
        interpretation_request = {
            "evidence_id": "evidence:evidence.limit-interchange",
            "capture_scopes": [
                {
                    "captured_material_id": captured["material_id"],
                    "artifact_ordinal": 0,
                    "exact_scope": "the complete returned UTF-8 output",
                }
            ],
            "interpretation": (
                "The child established one exact finite identity but did not justify "
                "the limiting interchange."
            ),
            "scope": "the finite identity and limiting interchange in the output",
            "strength": "exact_finite_identity",
            "limitations": ["The limit interchange remains unproved."],
            "significance": "The next useful step is to test the interchange directly.",
        }
        interpreted = self._execute_semantic(
            INTERPRET_MATERIAL, interpretation_request
        )
        interpretation_id = interpreted["records"][0]["record_id"]
        interpreted_replay = self._execute_semantic(
            INTERPRET_MATERIAL, interpretation_request
        )
        self.assertEqual(
            interpreted_replay["records"][0]["record_id"],
            interpretation_id,
        )

        strategy_request = {
            "decision": "Retain the finite identity and test the limiting interchange.",
            "rationale": "That is the narrowest unresolved step supported by the output.",
            "next_action": "Determine whether the limiting interchange is justified.",
            "selected_evidence": [interpretation_id],
        }
        strategy = self._execute_semantic(RECORD_STRATEGY, strategy_request)
        strategy_replay = self._execute_semantic(RECORD_STRATEGY, strategy_request)
        self.assertEqual(strategy_replay["record_id"], strategy["record_id"])
        current_strategy = self.interface.mission_projection()["strategies"][0]
        self.assertEqual(
            current_strategy["decision_capsule"]["selected_action"],
            strategy_request["decision"],
        )
        self.assertEqual(
            current_strategy["decision_capsule"]["selected_ready_unit"]["question"],
            strategy_request["next_action"],
        )

        checkpoint = self._execute_semantic(
            CHECKPOINT,
            {
                "disposition": "continue",
                "frontier": "The finite identity is retained; the interchange is open.",
                "strategy": "Test the limiting interchange before any broader claim.",
                "selected_evidence": [interpretation_id],
                "open_questions": ["Can the interchange be justified under the current bounds?"],
                "next_reassessment": "After the direct interchange test.",
            },
        )
        reconstruction = self.interface.reconstruct()
        durable_checkpoint = reconstruction["current_checkpoint"]["document"]
        self.assertEqual(
            durable_checkpoint["terminal_fact"]["frontier"],
            "The finite identity is retained; the interchange is open.",
        )
        self.assertEqual(
            durable_checkpoint["strategy"]["rationale"],
            "Test the limiting interchange before any broader claim.",
        )
        self.assertEqual(len(durable_checkpoint["strongest_evidence"]), 1)
        self.assertEqual(
            checkpoint["record_id"],
            reconstruction["current_checkpoint"]["reference"]["id"],
        )

        successor = self.interface.open_executive_epoch_from_owner(
            {
                **self._host_successor_binding(),
                "rootThreadId": "thread.successor.lean",
            }
        )
        self.assertEqual(successor["opening_disposition"], "undecided")
        current = self.interface.current_epoch()["entry"]["document"]
        self.assertEqual(
            "evidence:" + current["predecessor_checkpoint"]["evidence_id"],
            reconstruction["current_checkpoint"]["reference"]["id"],
        )
        successor_orientation = self._execute_semantic(ORIENT, {})
        strategy_material = next(
            item
            for item in successor_orientation["panorama"]
            if item["id"] == strategy["record_id"]
        )
        readable_strategy = str(strategy_material["readable_content"])
        self.assertIn(strategy_request["decision"], readable_strategy)
        for token in ("ctxh1", "_sha256", "provenance", "closure"):
            self.assertNotIn(token, readable_strategy.casefold())

    def test_capture_uses_historical_provenance_without_current_authority(
        self,
    ) -> None:
        predecessor_thread = "thread.predecessor.capture"
        self.interface.open_executive_epoch_from_owner(
            {
                **self._host_predecessor_binding(),
                "rootThreadId": predecessor_thread,
            }
        )
        predecessor_epoch_id = self.interface.current_epoch()["entry"][
            "executive_epoch_id"
        ]
        observation = {
            "observationId": "observation.late.empty-output",
            "materialKind": "output",
            "content": "",
            "rootThreadId": predecessor_thread,
            "childThreadId": "thread.child.late",
        }
        with patch(
            "research_core.mission_evidence.commit_captured_native_material",
            side_effect=AssertionError("legacy capture-as-Evidence writer called"),
        ), patch(
            "research_core.mission_interface.read_current_executive_epoch_authority",
            side_effect=AssertionError("capture requested current Executive authority"),
        ):
            captured = self.interface.capture_native_material_observation(observation)
            capture_replay = self.interface.capture_native_material_observation(
                observation
            )
        self.assertEqual(capture_replay, captured)
        self.assertTrue(str(captured["material_id"]).startswith("capture:"))
        capture_id = str(captured["material_id"]).partition(":")[2]
        captured_owner = self.store.read_raw_capture(capture_id)
        self.assertEqual(
            captured_owner["record"]["executive_epoch_id"], predecessor_epoch_id
        )
        self.assertEqual(
            captured_owner["record"]["assignment_id"], "thread.child.late"
        )
        self.assertEqual(
            captured_owner["artifacts"][0]["blob_sha256"],
            hashlib.sha256(b"").hexdigest(),
        )

        interpretation_request = {
            "evidence_id": "evidence:evidence.late-empty-output",
            "capture_scopes": [
                {
                    "captured_material_id": captured["material_id"],
                    "artifact_ordinal": 0,
                    "exact_scope": "the complete zero-byte UTF-8 artifact",
                }
            ],
            "interpretation": (
                "The authentic child output is empty and contains no mathematical argument."
            ),
            "scope": "the complete preserved child output",
            "strength": "source",
            "limitations": ["This says nothing about work not returned by the child."],
            "significance": "Do not infer a mathematical result from this assignment.",
        }
        with patch(
            "research_core.mission_evidence.commit_native_material_interpretation",
            side_effect=AssertionError("legacy interpretation lineage writer called"),
        ):
            interpreted = self._execute_semantic(
                INTERPRET_MATERIAL, interpretation_request
            )
        replay = self._execute_semantic(
            INTERPRET_MATERIAL, interpretation_request
        )
        self.assertEqual(
            interpreted["records"][0], replay["records"][0]
        )
        self.assertEqual(
            interpreted["records"][0]["record_id"],
            "evidence:evidence.late-empty-output",
        )
        meaning = self.store.read_evidence_meaning_revision(
            "evidence.late-empty-output"
        )
        self.assertEqual(meaning["sources"][0]["capture_id"], capture_id)
        self.assertEqual(meaning["record"]["blob_roles"], ())

    def test_owner_initializer_creates_one_linux_compatible_writer_and_can_mutate(
        self,
    ) -> None:
        bundle = self._owner_genesis_bundle()
        root = Path(self.temporary.name) / "linux-state" / "missions" / "rh"
        principal = self._linux_principal()
        foreign_principal = self._linux_principal(uid=2000)
        with patch(
            "research_core.mission_interface.attest_current_principal",
            return_value=principal,
        ):
            initialized = MissionInterface.initialize_from_owner(
                root,
                project_id="project.rh",
                mission_id="mission.1",
                canonical_snapshot=self.canonical,
                mission_bundle=bundle,
                authority_source_ref="owner.authorization.research.1",
                owner_command_id="owner.mission.genesis.1",
            )

        self.assertEqual(initialized.workspace_root, root.resolve())
        self.assertEqual(initialized.mission_id, "mission.1")
        self.assertEqual(initialized.mission_projection()["canonical_effect"], "none")
        with initialized._store.snapshot_connection() as connection:
            writers = tuple(
                connection.execute(
                    "SELECT owner, creation_basis FROM writer_epoch ORDER BY epoch"
                )
            )
            commands = tuple(
                connection.execute(
                    "SELECT command_id FROM command_result ORDER BY command_id"
                )
            )
        self.assertEqual(len(writers), 1)
        self.assertEqual(writers[0]["owner"], stable_principal_owner_binding(principal))
        self.assertEqual(
            writers[0]["creation_basis"],
            "owner-authorized-rh-mission-genesis:owner.mission.genesis.1",
        )
        self.assertIn("owner.mission.genesis.1", {row["command_id"] for row in commands})
        metadata = initialized._store.read_metadata()
        with self.assertRaisesRegex(
            StaleWriterError,
            "active writer can be replaced only",
        ):
            initialized._store.claim_writer(
                owner=stable_principal_owner_binding(principal),
                creation_basis="concurrent-writer-must-fail",
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
                expected_current_epoch=int(metadata["current_writer_epoch"]),
            )

        with patch(
            "research_core.mission_interface.attest_current_principal",
            return_value=foreign_principal,
        ):
            with self.assertRaisesRegex(
                StaleWriterError,
                "another stable OS principal",
            ):
                initialized.authorize_executive_epoch_from_owner({})
        with patch(
            "research_core.mission_interface.attest_current_principal",
            return_value=principal,
        ):
            authorized = initialized.authorize_executive_epoch_from_owner({})
            opened = initialized.bind_executive_epoch_from_owner(
                {
                    "executiveEpochId": authorized["executive_epoch_id"],
                    "rootThreadId": "thread.owner.linux",
                    "workspaceRoot": str(root.resolve()),
                }
            )
        self.assertEqual(opened["state"], "bound")
        self.assertEqual(initialized.current_epoch()["state"], "open")

    def test_owner_initializer_refuses_existing_or_duplicate_workspace_root(self) -> None:
        bundle = self._owner_genesis_bundle()
        root = Path(self.temporary.name) / "owner-root-collision"
        root.mkdir()
        sentinel = root / "unrelated.txt"
        sentinel.write_text("preserve", encoding="utf-8")
        with self.assertRaises(MissionInterfaceError) as raised:
            MissionInterface.initialize_from_owner(
                root,
                project_id="project.rh",
                mission_id="mission.1",
                canonical_snapshot=self.canonical,
                mission_bundle=bundle,
                authority_source_ref="owner.authorization.research.1",
                owner_command_id="owner.mission.collision.1",
            )
        self.assertEqual(
            raised.exception.code,
            "mission_interface_workspace_collision",
        )
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")

        duplicate_root = Path(self.temporary.name) / "owner-root-duplicate"
        principal = self._linux_principal()
        with patch(
            "research_core.mission_interface.attest_current_principal",
            return_value=principal,
        ):
            MissionInterface.initialize_from_owner(
                duplicate_root,
                project_id="project.rh",
                mission_id="mission.1",
                canonical_snapshot=self.canonical,
                mission_bundle=bundle,
                authority_source_ref="owner.authorization.research.1",
                owner_command_id="owner.mission.duplicate.1",
            )
            with self.assertRaises(MissionInterfaceError) as duplicate:
                MissionInterface.initialize_from_owner(
                    duplicate_root,
                    project_id="project.rh",
                    mission_id="mission.1",
                    canonical_snapshot=self.canonical,
                    mission_bundle=bundle,
                    authority_source_ref="owner.authorization.research.1",
                    owner_command_id="owner.mission.duplicate.1",
                )
        self.assertEqual(
            duplicate.exception.code,
            "mission_interface_workspace_collision",
        )

    def test_owner_initializer_rejects_mission_and_authority_mismatches_pre_root(self) -> None:
        bundle = self._owner_genesis_bundle()
        cases = (
            (
                "mission",
                {"mission_id": "mission.other"},
                "mission_interface_seed_invalid",
            ),
            (
                "authority-source",
                {"authority_source_ref": "owner.authorization.other"},
                "mission_authorization_invalid",
            ),
            (
                "empty-authority-source",
                {"authority_source_ref": ""},
                "mission_interface_request_invalid",
            ),
            (
                "empty-owner-command",
                {"owner_command_id": ""},
                "mission_interface_request_invalid",
            ),
        )
        for label, overrides, expected_code in cases:
            with self.subTest(case=label):
                root = Path(self.temporary.name) / f"owner-invalid-{label}"
                arguments = {
                    "project_id": "project.rh",
                    "mission_id": "mission.1",
                    "canonical_snapshot": self.canonical,
                    "mission_bundle": bundle,
                    "authority_source_ref": "owner.authorization.research.1",
                    "owner_command_id": f"owner.mission.invalid.{label}",
                    **overrides,
                }
                with self.assertRaises(MissionInterfaceError) as raised:
                    MissionInterface.initialize_from_owner(root, **arguments)
                self.assertEqual(raised.exception.code, expected_code)
                self.assertFalse(root.exists())

        nonautonomous_document = mission_runtime_bootstrap_document()
        nonautonomous_document["missions"][0]["autonomous"] = False
        nonautonomous_bundle = self._owner_genesis_bundle(nonautonomous_document)
        nonautonomous_root = (
            Path(self.temporary.name) / "owner-invalid-nonautonomous"
        )
        with self.assertRaises(MissionInterfaceError) as raised:
            MissionInterface.initialize_from_owner(
                nonautonomous_root,
                project_id="project.rh",
                mission_id="mission.1",
                canonical_snapshot=self.canonical,
                mission_bundle=nonautonomous_bundle,
                authority_source_ref="owner.authorization.research.1",
                owner_command_id="owner.mission.invalid.nonautonomous",
            )
        self.assertEqual(raised.exception.code, "mission_interface_seed_invalid")
        self.assertFalse(nonautonomous_root.exists())

        system_document = mission_runtime_bootstrap_document()
        system_document["authorizations"][0]["mode"] = "system_root"
        system_document["authorizations"][0]["authority_source_ref"] = (
            "system.policy.research.1"
        )
        system_bundle = self._owner_genesis_bundle(system_document)
        system_root = Path(self.temporary.name) / "owner-invalid-system-root"
        with self.assertRaises(MissionInterfaceError) as raised:
            MissionInterface.initialize_from_owner(
                system_root,
                project_id="project.rh",
                mission_id="mission.1",
                canonical_snapshot=self.canonical,
                mission_bundle=system_bundle,
                authority_source_ref="system.policy.research.1",
                owner_command_id="owner.mission.invalid.system-root",
            )
        self.assertEqual(raised.exception.code, "mission_authorization_invalid")
        self.assertFalse(system_root.exists())

    def test_owner_initializer_rejects_expired_chain_before_writing_root(self) -> None:
        bundle = self._owner_genesis_bundle()
        root = Path(self.temporary.name) / "expired-owner-genesis"
        with patch(
            "research_core.mission_interface._host_utc_now",
            return_value=datetime(2026, 12, 1, tzinfo=timezone.utc),
        ):
            with self.assertRaises(MissionInterfaceError) as raised:
                MissionInterface.initialize_from_owner(
                    root,
                    project_id="project.rh",
                    mission_id="mission.1",
                    canonical_snapshot=self.canonical,
                    mission_bundle=bundle,
                    authority_source_ref="owner.authorization.research.1",
                    owner_command_id="owner.mission.expired.1",
                )
        self.assertEqual(raised.exception.code, "mission_authorization_expired")
        self.assertFalse(root.exists())

    def test_successor_direct_owners_synthesize_and_retrieve_history(self) -> None:
        self.interface.open_executive_epoch_from_owner(
            self._host_predecessor_binding()
        )
        self._activate_successor_strategy_owner()

        candidate_a_input = {
            "candidate_id": "candidate:candidate.interface.a",
            "proposal_kind": "lemma",
            "exact_statement": "The normalized local obstruction is positive at n=3.",
            "standing": {
                "status": "open",
                "basis": "The finite identity is exact but not yet generalized.",
            },
            "non_inferences": ["This does not establish RH."],
        }
        candidate_b_input = {
            "candidate_id": "candidate:candidate.interface.b",
            "proposal_kind": "mechanism",
            "exact_statement": "A nonlocal transform may avoid the local sign defect.",
            "standing": {
                "status": "open",
                "basis": "The transform remains a definite unproved mechanism.",
            },
            "mechanism": "Transfer the obstruction through a nonlocal kernel.",
            "non_inferences": ["This does not establish the transform or RH."],
        }
        candidate_a = self._execute_semantic(RECORD_CANDIDATE, candidate_a_input)
        candidate_b = self._execute_semantic(RECORD_CANDIDATE, candidate_b_input)
        self.assertEqual(candidate_a["revision"], 1)
        self.assertEqual(candidate_b["revision"], 1)

        branch = self._execute_semantic(
            RECORD_BRANCH,
            {
                "branch_id": "branch:branch.interface.nonlocal",
                "question": "Can a nonlocal kernel avoid the exact local sign defect?",
                "leverage_fingerprint": "nonlocal-kernel-versus-local-sign",
                "target_hook": "Construct or falsify one normalized kernel identity.",
                "owner_refs": [
                    {"id": candidate_b["record_id"], "role": "target mechanism"}
                ],
                "revival_conditions": [
                    {
                        "condition": "A source yields the missing normalized transform.",
                        "owner_refs": [],
                    }
                ],
            },
        )
        formal_context = self._execute_semantic(
            RECORD_CONTEXT,
            {
                "context_id": "context:context.interface.formal-check",
                "subject": "The nonlocal kernel needs one targeted formal check.",
                "question": "Which exact Context should constrain that check?",
                "material": [
                    {
                        "id": branch["record_id"],
                        "why": "It owns the exact mechanism and discriminator.",
                    }
                ],
                "restricted_uses": [
                    "Use only for the selected targeted verification."
                ],
            },
        )
        strategy = self._execute_semantic(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": (
                    "The exact local obstruction displaces another local pass, while "
                    "the nonlocal Branch remains a genuinely different mechanism."
                ),
                "causal_inputs": [
                    {
                        "source": {
                            "id": candidate_a["record_id"],
                            "role": "displacing obstruction",
                        },
                        "decision_consequence": "Do not repeat the local construction.",
                    }
                ],
                "serious_opportunities": [
                    {
                        "relationship": "alternative",
                        "opportunity": {
                            "id": branch["record_id"],
                            "role": "different mechanism",
                        },
                        "qualitative_opportunity_cost": (
                            "It postpones a direct source-transfer check."
                        ),
                    }
                ],
                "selected_bets": [
                    {
                        "bet": "Construct the normalized nonlocal kernel identity.",
                        "discriminator": "Either derive it or isolate its exact defect.",
                        "owner_refs": [
                            {"id": branch["record_id"], "role": "selected Branch"}
                        ],
                        "formal_request": {
                            "purpose": "targeted_verification",
                            "context": {
                                "id": formal_context["record_id"],
                                "role": "exact formal assignment Context",
                            },
                        },
                    }
                ],
                "attention_actions": [
                    {
                        "branch": {
                            "id": branch["record_id"],
                            "role": "selected Branch",
                        },
                        "attention": "active",
                        "consequence": "Test its exact discriminator next.",
                    }
                ],
                "reconsideration_conditions": [
                    {
                        "condition": "The normalized kernel identity is resolved.",
                        "owner_refs": [],
                    }
                ],
            },
        )
        self.assertEqual(strategy["revision"], 3)
        persisted_context = self.store.read_context_revision(
            "context.interface.formal-check"
        )
        strategy_id = str(strategy["record_id"]).partition(":")[2]
        persisted_strategy = self.store.read_strategy_revision(
            mission_id="mission.1", strategy_id=strategy_id
        )
        self.assertEqual(
            persisted_strategy["payload"]["selected_bets"][0]["formal_request"],
            {
                "purpose": "targeted_verification",
                "context_ref": {
                    "kind": "context",
                    "identity": "context.interface.formal-check",
                    "revision": persisted_context["revision"],
                    "payload_sha256": persisted_context["payload_digest"],
                },
            },
        )

        synthesis_input = {
            "relation_question": (
                "Does the nonlocal mechanism remain compatible with the local obstruction?"
            ),
            "inputs": [
                {"id": candidate_a["record_id"], "role": "obstruction"},
                {"id": candidate_b["record_id"], "role": "mechanism"},
            ],
            "compatibility_analysis": (
                "The mechanism changes locality but preserves the normalization."
            ),
            "derivation_or_incompatibility": (
                "The local result does not yet exclude the nonlocal mechanism."
            ),
            "scope": "The two exact Candidate meanings only.",
            "strength": "heuristic",
            "edge_survival": "The normalization edge survives; locality does not.",
            "consequences": [
                {
                    "kind": "evidence",
                    "evidence_id": "evidence:evidence.interface.synthesis",
                    "statement": (
                        "The exact local obstruction does not by itself exclude the "
                        "nonlocal mechanism."
                    ),
                    "scope": "The two selected Candidate revisions.",
                    "strength": "heuristic",
                    "semantic_role": "non_exclusion",
                    "limitations": ["No nonlocal construction is proved."],
                    "non_inferences": ["Do not infer that the mechanism succeeds."],
                    "decision_consequence": "The nonlocal Branch remains available.",
                },
                {
                    "kind": "candidate",
                    "candidate": {
                        "candidate_id": "branch:not-a-candidate",
                        "proposal_kind": "lemma",
                        "exact_statement": "This deliberately targets the wrong owner.",
                        "standing": {
                            "status": "open",
                            "basis": "Used to prove consequence-local rejection.",
                        },
                    },
                },
            ],
        }
        synthesis = self._execute_semantic(SYNTHESIZE, synthesis_input)
        self.assertEqual(len(synthesis["records"]), 1)
        self.assertEqual(len(synthesis["rejections"]), 1)
        self.assertEqual(synthesis["rejections"][0]["consequence_index"], 1)
        replay = self._execute_semantic(SYNTHESIZE, synthesis_input)
        self.assertEqual(replay["records"][0]["revision"], 1)

        revised_a = dict(candidate_a_input)
        revised_a["gaps"] = ["Extend the exact finite sign calculation uniformly."]
        candidate_a_revision_2 = self._execute_semantic(
            RECORD_CANDIDATE, revised_a
        )
        self.assertEqual(candidate_a_revision_2["revision"], 2)
        historical = self._execute_semantic(
            RETRIEVE,
            {
                "mode": "read",
                "purpose": "Read the exact first Candidate revision.",
                "ids": [candidate_a["record_id"] + "@1"],
            },
        )
        self.assertEqual(historical["items"][0]["id"], candidate_a["record_id"] + "@1")
        self.assertNotIn(
            "Extend the exact finite sign calculation uniformly",
            historical["items"][0]["readable_content"],
        )
        orientation = self._execute_semantic(ORIENT, {})
        ids = {item["id"] for item in orientation["panorama"]}
        self.assertIn("view:opportunity-portfolio", ids)
        self.assertIn(branch["record_id"], ids)
        self.assertIn(candidate_a["record_id"], ids)

    def test_successor_complete_rh_candidate_atomically_opens_a1_preservation(self) -> None:
        self.interface.open_executive_epoch_from_owner(
            self._host_predecessor_binding()
        )
        self._activate_successor_strategy_owner()
        candidate_input = {
            "candidate_id": "candidate:candidate.interface.complete-rh",
            "proposal_kind": "proof_architecture",
            "exact_statement": (
                "Every nontrivial zero of the Riemann zeta function lies on "
                "the critical line."
            ),
            "mechanism": (
                "A purported unconditional argument proves the exact statement."
            ),
            "scope_and_reach": "complete proof of the Riemann Hypothesis",
            "standing": {
                "status": "open",
                "basis": (
                    "The purported complete argument requires adversarial review."
                ),
            },
            "non_inferences": [
                "Do not infer that the purported proof has survived review."
            ],
        }

        committed = self._execute_semantic(RECORD_CANDIDATE, candidate_input)
        self.assertEqual(committed["revision"], 1)
        stored = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.interface.complete-rh",
        )
        binding = self.store.read_candidate_a1_binding(
            candidate_id="candidate.interface.complete-rh",
            candidate_revision=int(stored["revision"]),
            candidate_digest=str(stored["payload_digest"]),
        )
        binding.verify_issued()
        self.assertEqual(binding.artifact_digest, stored["payload_digest"])
        self.assertEqual(binding.hold_lifecycle, "open")
        self.assertEqual(binding.canonical_effect, "none")
        self.assertEqual(binding.mathematical_effect, "none")

        replay = self._execute_semantic(RECORD_CANDIDATE, candidate_input)
        self.assertEqual(replay["revision"], 1)
        replayed_binding = self.store.read_candidate_a1_binding(
            candidate_id="candidate.interface.complete-rh",
            candidate_revision=int(stored["revision"]),
            candidate_digest=str(stored["payload_digest"]),
        )
        self.assertEqual(replayed_binding.digest_sha256, binding.digest_sha256)
        self.store.verify_integrity()


if __name__ == "__main__":
    unittest.main()
