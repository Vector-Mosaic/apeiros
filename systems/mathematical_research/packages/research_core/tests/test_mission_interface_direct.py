from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_evidence import (  # noqa: E402
    RawCaptureArtifactInput,
    commit_raw_capture,
    prepare_raw_capture,
)
from research_core.mission_interface import (  # noqa: E402
    MissionInterface,
    MissionInterfaceError,
)
from research_core.mission_model import (  # noqa: E402
    SUCCESSOR_MISSION_OBJECTIVE,
    successor_mission_contract,
    validate_mission_bundle,
)
from research_core.mission_operation_contract import (  # noqa: E402
    CHECKPOINT,
    INTERPRET_MATERIAL,
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    ORIENT,
    RECORD_CANDIDATE,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
    RETRIEVE,
)
from research_core.workspace_paths import (  # noqa: E402
    attest_current_principal,
)
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
)
from research_core.workspace_store import (  # noqa: E402
    StaleCommandError,
)
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402


class DirectMissionInterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        workspace_root = Path(self.temporary.name) / "mission"
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        capsule = document["strategies"][0]["decision_capsule"]
        capsule["evidence_basis"] = []
        document["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(capsule)
        ).hexdigest()
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        self.interface = MissionInterface.initialize_from_owner(
            workspace_root,
            project_id="project.rh",
            mission_id="mission.1",
            canonical_snapshot=self.canonical,
            mission_bundle=validated.value,
            authority_source_ref="owner.authorization.research.1",
            owner_command_id="direct-mission-interface.bootstrap",
        )
        self.store = self.interface._store
        self.cas = EvidenceCAS(self.store.paths)
        self.goal_thread_id = "goal-thread:direct-mission-interface"
        self.goal_workspace = Path(self.temporary.name) / "goal-workspaces" / "direct"
        self.goal_workspace.mkdir(parents=True)

    @staticmethod
    def _request(operation: str, semantic_input: dict[str, object]) -> dict[str, object]:
        return {
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": operation,
            "input": semantic_input,
        }

    def _authorize(self) -> str:
        result = self.interface.authorize_executive_epoch_from_owner({})
        self.assertEqual(result["state"], "authorized")
        epoch_id = str(result["executive_epoch_id"])
        current = self.interface.current_epoch()
        self.assertEqual(current["state"], "authorized")
        self.assertEqual(current["entry"]["executive_epoch_id"], epoch_id)
        self.assertIsNone(current["entry"]["goal_thread_id"])
        return epoch_id

    def _bind(self, epoch_id: str) -> None:
        result = self.interface.bind_executive_epoch_from_owner(
            {
                "executiveEpochId": epoch_id,
                "rootThreadId": self.goal_thread_id,
                "workspaceRoot": str(self.goal_workspace.resolve()),
            }
        )
        self.assertEqual(result["state"], "bound")
        self.assertEqual(result["executive_epoch_id"], epoch_id)
        current = self.interface.current_epoch()
        self.assertEqual(current["state"], "open")
        self.assertEqual(current["entry"]["goal_thread_id"], self.goal_thread_id)
        self.assertEqual(
            current["entry"]["workspace_root"], str(self.goal_workspace.resolve())
        )

    def _assert_checkpoint_rejected(self, epoch_id: str) -> None:
        response = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(response["status"], "rejected", response)
        self.assertIsNotNone(response["error"])
        self.assertIsNone(
            self.store.read_continuation_checkpoint(executive_epoch_id=epoch_id)
        )

    def _capture_pending_material(self, epoch_id: str) -> str:
        record = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            capture_kind="output",
            observation_id="observation.pending-before-checkpoint",
            assignment_id="child-thread:pending-output",
            provenance={"kind": "direct_interface_test_fixture"},
            completion={"lifecycle": "completed"},
            artifacts=(
                RawCaptureArtifactInput(
                    role="result",
                    logical_name="pending-output.txt",
                    content_bytes=b"Pending factual output before checkpoint.",
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        commit_raw_capture(
            self.store,
            cas=self.cas,
            record=record,
            lease=self.store.reissue_writer_lease(attest_current_principal()),
            actor="direct-mission-interface-test",
        )
        return record.capture_id

    def _assert_compact_recovery_projection(
        self, reconstruction: dict[str, object]
    ) -> None:
        paths: list[tuple[tuple[str, ...], str]] = []

        def visit(value: object, path: tuple[str, ...] = ()) -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    paths.append((path, key))
                    visit(child, (*path, key))
            elif isinstance(value, (list, tuple)):
                for index, child in enumerate(value):
                    visit(child, (*path, str(index)))

        visit(reconstruction)
        forbidden = {
            "payload",
            "events",
            "readable_content",
            "content",
            "content_bytes",
            "inline_bytes",
            "inline_utf8",
            "transcript",
            "disposition",
            "receipt",
            "score",
            "quota",
        }
        self.assertFalse(
            [(path, key) for path, key in paths if key in forbidden]
        )
        expected_document_paths = (
            []
            if reconstruction["recovery_opening"]["cut"] is None  # type: ignore[index]
            else [("recovery_opening", "cut")]
        )
        self.assertEqual(
            [path for path, key in paths if key == "document"],
            expected_document_paths,
        )

    def _prepare_exact_retrieval_fixture(
        self,
    ) -> tuple[str, bytes, bytes, object]:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        exact_text = b'{"mission_id":"literal research text","value":"exact"}\n'
        exact_binary = b"\x00\xff\x10raw\x00bytes\xfe"
        record = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            capture_kind="output",
            observation_id="observation.lossless-retrieval",
            assignment_id="child-thread:lossless-retrieval",
            provenance={"kind": "direct_interface_test_fixture"},
            completion={"lifecycle": "completed"},
            artifacts=(
                RawCaptureArtifactInput(
                    role="text_result",
                    logical_name="exact-result.jsonl",
                    content_bytes=exact_text,
                    media_type="application/x-ndjson",
                    encoding="utf-8",
                ),
                RawCaptureArtifactInput(
                    role="binary_result",
                    logical_name="exact-result.bin",
                    content_bytes=exact_binary,
                ),
            ),
        )
        commit_raw_capture(
            self.store,
            cas=self.cas,
            record=record,
            lease=self.store.reissue_writer_lease(attest_current_principal()),
            actor="direct-mission-interface-test",
        )
        self.assertEqual(
            self.store.list_mission_evidence_meaning_heads("mission.1"), ()
        )
        return epoch_id, exact_text, exact_binary, record

    def test_fresh_genesis_appends_the_exact_mission_contract_at_commit_two(
        self,
    ) -> None:
        metadata = self.store.read_metadata()
        self.assertEqual(metadata["current_project_commit"], 2)
        heads = {
            kind: self.store.get_head(TypedWorkspaceId(kind, identity))
            for kind, identity in (
                (IdentityKind.MISSION, "mission.1"),
                (IdentityKind.BRANCH, "branch.theta"),
                (IdentityKind.STRATEGY, "strategy.theta.1"),
            )
        }
        self.assertTrue(all(head is not None for head in heads.values()))
        self.assertEqual(
            {kind: head.reference.revision for kind, head in heads.items()},
            {
                IdentityKind.MISSION: 2,
                IdentityKind.BRANCH: 2,
                IdentityKind.STRATEGY: 2,
            },
        )
        mission = heads[IdentityKind.MISSION]
        assert mission is not None
        expected = json.loads(canonical_json_bytes(successor_mission_contract()))
        self.assertEqual(
            canonical_json_bytes(
                {
                    "purpose": mission.payload["purpose"],
                    "execution_policy": mission.payload["execution_policy"],
                }
            ),
            canonical_json_bytes(expected),
        )
        self.assertEqual(
            mission.payload["purpose"]["objective"],
            SUCCESSOR_MISSION_OBJECTIVE,
        )
        self.assertEqual(
            mission.payload["execution_policy"]["selected_local_roots"], ()
        )
        future = successor_mission_contract(
            selected_local_roots=(
                {
                    "id": "selected-math-skill",
                    "release_relative_path": "ai/skills/selected-math-skill",
                },
            )
        )
        self.assertEqual(successor_mission_contract(future), future)
        with self.assertRaises(ValueError):
            successor_mission_contract(
                selected_local_roots=(
                    {
                        "id": "selected-math-skill",
                        "release_relative_path": "ai/skills/selected-math-skill",
                        "ambient_path": "forbidden",
                    },
                )
            )
        forbidden_field_fragments = {
            "token",
            "time",
            "worker",
            "tool",
            "payload",
            "context",
            "deadline",
        }

        def keys(value: object) -> list[str]:
            if isinstance(value, dict):
                return list(value) + [
                    nested
                    for child in value.values()
                    for nested in keys(child)
                ]
            if isinstance(value, (list, tuple)):
                return [nested for child in value for nested in keys(child)]
            return []

        self.assertFalse(
            [
                key
                for key in keys(expected)
                if any(fragment in key.casefold() for fragment in forbidden_field_fragments)
            ]
        )

    def test_direct_authorization_rejects_missing_or_drifted_mission_contract(
        self,
    ) -> None:
        current = self.interface._require_mission()
        missing = dict(current)
        del missing["purpose"]
        drifted = json.loads(canonical_json_bytes(current))
        drifted["execution_policy"]["model"] = "different-model"
        for invalid in (missing, drifted):
            with (
                mock.patch.object(
                    self.interface,
                    "_require_mission",
                    return_value=invalid,
                ),
                self.assertRaises(MissionInterfaceError) as raised,
            ):
                self.interface.authorize_executive_epoch_from_owner({})
            self.assertEqual(
                raised.exception.code,
                "successor_mission_contract_invalid",
            )

    def test_reconstruct_v2_without_checkpoint_opens_from_current_genesis_heads(
        self,
    ) -> None:
        reconstruction = self.interface.reconstruct()
        self.assertEqual(
            set(reconstruction),
            {
                "schema_version",
                "project_id",
                "mission_id",
                "observed_project_commit",
                "recovery_opening",
                "latest_executive_epoch",
            },
        )
        opening = reconstruction["recovery_opening"]
        self.assertEqual(
            set(opening),
            {
                "cut",
                "owner_deltas",
                "hooks",
                "opportunity_portfolio",
                "raw_captures",
                "post_cut_transitions",
            },
        )
        self.assertIsNone(opening["cut"])
        self.assertIsNone(reconstruction["latest_executive_epoch"])
        self.assertEqual(opening["raw_captures"], [])
        deltas = opening["owner_deltas"]
        self.assertEqual(
            {
                item["current_reference"]["kind"]
                for item in deltas
            },
            {"mission", "branch", "strategy"},
        )
        for delta in deltas:
            self.assertEqual(
                set(delta),
                {
                    "before_reference",
                    "current_reference",
                    "relation",
                    "retrieval_handle",
                    "decision_connections",
                    "summary",
                },
            )
            self.assertIsNone(delta["before_reference"])
            self.assertEqual(delta["relation"], "no_prior_cut")
            current = delta["current_reference"]
            self.assertEqual(
                delta["retrieval_handle"],
                f"{current['kind']}:{current['identity']}@{current['revision']}",
            )
        branch_delta = next(
            item
            for item in deltas
            if item["current_reference"]["kind"] == "branch"
        )
        mission_delta = next(
            item
            for item in deltas
            if item["current_reference"]["kind"] == "mission"
        )
        strategy_delta = next(
            item
            for item in deltas
            if item["current_reference"]["kind"] == "strategy"
        )
        self.assertEqual(
            set(mission_delta["summary"]),
            {
                "lifecycle",
                "effective",
                "fence_reason",
                "fenced_at",
                "autonomous",
                "strategy_ids",
                "purpose",
                "execution_policy",
            },
        )
        self.assertEqual(
            mission_delta["summary"]["purpose"]["objective"],
            SUCCESSOR_MISSION_OBJECTIVE,
        )
        self.assertEqual(
            mission_delta["summary"]["execution_policy"],
            json.loads(canonical_json_bytes(successor_mission_contract()))[
                "execution_policy"
            ],
        )
        self.assertEqual(
            set(strategy_delta["summary"]),
            {"mission_continuation", "integrated_comparison"},
        )
        self.assertEqual(
            set(branch_delta["summary"]),
            {"question", "leverage_fingerprint", "target_hook"},
        )
        for removed in (
            "scoped_failures",
            "non_exclusions",
            "retained_residue",
            "composition_interfaces",
            "recombination_interfaces",
            "revival_conditions",
        ):
            self.assertNotIn(removed, branch_delta["summary"])
        self.assertIn(
            "/attention_actions/0/branch_ref",
            {
                item["json_pointer"]
                for item in branch_delta["decision_connections"]
            },
        )
        hooks = opening["hooks"]
        self.assertEqual(
            set(hooks),
            {
                "unresolved",
                "revival",
                "recombination",
                "reconsideration",
                "reversal",
            },
        )
        self.assertTrue(hooks["reconsideration"])
        self.assertEqual(hooks["reversal"], [])
        portfolio = opening["opportunity_portfolio"]
        self.assertIn("reconsideration_conditions", portfolio)
        self.assertIn("reversal_conditions", portfolio)
        transitions = opening["post_cut_transitions"]
        self.assertEqual(
            [item["project_commit"] for item in transitions],
            list(range(1, reconstruction["observed_project_commit"] + 1)),
        )
        self.assertTrue(
            all(
                set(item)
                == {
                    "project_commit",
                    "command_kind",
                    "changed_owner_refs",
                    "evidence_head_advances",
                    "auxiliary_facts",
                }
                for item in transitions
            )
        )
        self._assert_compact_recovery_projection(reconstruction)

    def test_reconstruct_v2_projects_cut_late_capture_and_exact_owner_deltas(
        self,
    ) -> None:
        predecessor_epoch = self._authorize()
        self._bind(predecessor_epoch)
        pending_capture_id = self._capture_pending_material(predecessor_epoch)
        checkpointed = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=predecessor_epoch,
        )
        self.assertEqual(checkpointed["status"], "completed", checkpointed)
        checkpoint = self.store.read_continuation_checkpoint(
            executive_epoch_id=predecessor_epoch
        )
        self.assertIsNotNone(checkpoint)
        assert checkpoint is not None

        late = self.interface.capture_native_material_observation(
            {
                "observationId": "observation.recovery.late",
                "materialKind": "output",
                "content": "Exact late material remains uninterpreted custody.",
                "rootThreadId": self.goal_thread_id,
                "childThreadId": "child-thread:recovery-late",
            },
            executive_epoch_id=predecessor_epoch,
        )
        late_capture_id = str(late["material_id"]).partition(":")[2]

        self.goal_thread_id = "goal-thread:direct-mission-interface-successor"
        self.goal_workspace = self.goal_workspace.parent / "successor"
        self.goal_workspace.mkdir()
        successor_epoch = self._authorize()
        self._bind(successor_epoch)
        context = self.interface.execute_semantic_operation(
            self._request(
                RECORD_CONTEXT,
                {
                    "context_id": "context:context.after.cut",
                    "subject": "Exact post-cut Context.",
                    "question": "What changed after the checkpoint cut?",
                    "material": [
                        {
                            "id": "mission:mission.1",
                            "why": "The Mission fixes the exact recovery scope.",
                        }
                    ],
                },
            ),
            executive_epoch_id=successor_epoch,
        )
        self.assertEqual(context["status"], "completed", context)
        candidate = self.interface.execute_semantic_operation(
            self._request(
                RECORD_CANDIDATE,
                {
                    "candidate_id": "candidate:candidate.after.cut",
                    "proposal_kind": "mechanism",
                    "exact_statement": (
                        "A cut-local obstruction may isolate the next exact test."
                    ),
                    "mechanism": "Compare the preserved finite identities at the cut.",
                    "standing": {
                        "status": "open",
                        "basis": "The mechanism remains an authored research proposal.",
                    },
                    "gaps": ["The comparison has not been extended uniformly."],
                    "objections": ["The current evidence is only cut-local."],
                    "circularity_risks": [
                        "The comparison must not assume its target identity."
                    ],
                },
            ),
            executive_epoch_id=successor_epoch,
        )
        self.assertEqual(candidate["status"], "completed", candidate)
        evidence = self.interface.execute_semantic_operation(
            self._request(
                INTERPRET_MATERIAL,
                {
                    "evidence_id": "evidence:evidence.after.cut",
                    "capture_scopes": [
                        {
                            "captured_material_id": f"capture:{pending_capture_id}",
                            "artifact_ordinal": 0,
                            "exact_scope": "Every byte in the pending output artifact.",
                            "coverage": "complete_artifact",
                        }
                    ],
                    "interpretation": (
                        "The exact pending output preserves one cut-local obstruction."
                    ),
                    "scope": "The one preserved output artifact only.",
                    "strength": "heuristic",
                    "limitations": ["No uniform theorem follows."],
                    "significance": (
                        "The obstruction can inform the next exact comparison."
                    ),
                },
            ),
            executive_epoch_id=successor_epoch,
        )
        self.assertEqual(evidence["status"], "completed", evidence)
        strategy = self.interface.execute_semantic_operation(
            self._request(
                RECORD_STRATEGY,
                {
                    "mission_continuation": "continue",
                    "integrated_comparison": (
                        "The new Context is current while the mathematical Branch "
                        "is unchanged."
                    ),
                    "causal_inputs": [
                        {
                            "source": {
                                "id": evidence["result"]["records"][0]["record_id"],
                                "role": "cut-local obstruction",
                            },
                            "decision_consequence": (
                                "Retain the exact comparison as the next discriminator."
                            ),
                        }
                    ],
                    "attention_actions": [
                        {
                            "branch": {
                                "id": "branch:branch.theta",
                                "role": "unchanged mathematical Branch",
                            },
                            "attention": "active",
                            "consequence": "Continue the exact construction.",
                        }
                    ],
                    "reconsideration_conditions": [
                        {
                            "condition": (
                                "The exact construction closes or exposes its residual."
                            ),
                            "owner_refs": [],
                        }
                    ],
                    "reversal_conditions": [
                        {
                            "condition": (
                                "A cited contradiction refutes the construction at scope."
                            ),
                            "owner_refs": [],
                        }
                    ],
                },
            ),
            executive_epoch_id=successor_epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)

        reconstruction = self.interface.reconstruct()
        opening = reconstruction["recovery_opening"]
        self.assertEqual(opening["cut"]["document"], checkpoint["document"])
        deltas = {
            (
                item["current_reference"]["kind"],
                item["current_reference"]["identity"],
            ): item
            for item in opening["owner_deltas"]
        }
        self.assertEqual(deltas[("mission", "mission.1")]["relation"], "unchanged")
        self.assertEqual(deltas[("branch", "branch.theta")]["relation"], "unchanged")
        self.assertEqual(
            deltas[("strategy", "strategy.theta.1")]["relation"],
            "advanced",
        )
        new_context = deltas[("context", "context.after.cut")]
        self.assertEqual(new_context["relation"], "new")
        self.assertIsNone(new_context["before_reference"])
        self.assertEqual(set(new_context["summary"]), {"purpose", "question"})
        self.assertNotIn("known_omissions", new_context["summary"])
        self.assertNotIn("restricted_uses", new_context["summary"])
        candidate_delta = deltas[("candidate", "candidate.after.cut")]
        self.assertEqual(candidate_delta["relation"], "new")
        self.assertEqual(
            set(candidate_delta["summary"]),
            {"proposal_kind", "exact_statement", "standing"},
        )
        for removed in (
            "mechanism",
            "gaps",
            "objections",
            "circularity_risks",
            "limitations",
            "non_inferences",
        ):
            self.assertNotIn(removed, candidate_delta["summary"])
        evidence_delta = deltas[("evidence", "evidence.after.cut")]
        self.assertEqual(evidence_delta["relation"], "new")
        self.assertEqual(
            set(evidence_delta["summary"]),
            {"subject", "exact_scope", "rigor", "limitations", "non_inferences"},
        )
        self.assertEqual(
            set(evidence_delta["summary"]["subject"]),
            {"statement", "semantic_role", "decision_consequence"},
        )
        self.assertNotIn("mission_id", evidence_delta["summary"]["subject"])
        self.assertIn(
            "/causal_inputs/0/source_ref",
            {
                item["json_pointer"]
                for item in evidence_delta["decision_connections"]
            },
        )
        self.assertEqual(
            set(opening["hooks"]),
            {
                "unresolved",
                "revival",
                "recombination",
                "reconsideration",
                "reversal",
            },
        )
        self.assertEqual(len(opening["hooks"]["reconsideration"]), 1)
        self.assertEqual(len(opening["hooks"]["reversal"]), 1)
        self.assertEqual(
            {
                item["semantic_field"] for item in opening["hooks"]["unresolved"]
            },
            {"gaps", "objections", "circularity_risks"},
        )

        captures = {
            item["capture_id"]: item for item in opening["raw_captures"]
        }
        self.assertEqual(
            captures[pending_capture_id]["late_classification"],
            "at_or_before_terminal",
        )
        self.assertTrue(captures[pending_capture_id]["artifacts"][0]["pending_at_cut"])
        self.assertFalse(
            captures[pending_capture_id]["artifacts"][0]["pending_current"]
        )
        self.assertEqual(
            captures[late_capture_id]["late_classification"],
            "after_checkpoint_terminal",
        )
        self.assertIsNone(
            captures[late_capture_id]["artifacts"][0]["pending_at_cut"]
        )
        self.assertTrue(
            captures[late_capture_id]["artifacts"][0]["pending_current"]
        )
        self.assertTrue(
            all(
                item["project_commit"] > checkpoint["project_commit_no"]
                for item in opening["post_cut_transitions"]
            )
        )
        self.assertEqual(reconstruction["latest_executive_epoch"]["state"], "bound")
        self.assertEqual(
            set(reconstruction["latest_executive_epoch"]),
            {
                "executive_epoch_id",
                "state",
                "goal_thread_id",
                "last_event_project_commit",
                "checkpoint_ref",
                "reconciliation",
            },
        )
        self.assertEqual(
            reconstruction["latest_executive_epoch"]["goal_thread_id"],
            self.goal_thread_id,
        )
        self.assertIsNone(
            reconstruction["latest_executive_epoch"]["checkpoint_ref"]
        )
        self._assert_compact_recovery_projection(reconstruction)

    def test_retrieve_reads_exact_raw_artifact_bytes_without_evidence_meaning(self) -> None:
        epoch_id, exact_text, exact_binary, record = (
            self._prepare_exact_retrieval_fixture()
        )
        capture_id = record.capture_id
        descriptor_id = f"capture:{capture_id}"
        text_id = f"capture-artifact:{capture_id}#0"
        binary_id = f"capture-artifact:{capture_id}#1"
        response = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "read",
                    "purpose": "Read the exact untrusted worker material.",
                    "ids": [descriptor_id, text_id, binary_id],
                },
            ),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(response["status"], "completed", response)
        items = {item["id"]: item for item in response["result"]["items"]}
        self.assertEqual(set(items), {descriptor_id, text_id, binary_id})
        self.assertNotIn("literal research text", items[descriptor_id]["readable_content"])

        text_transfer = json.loads(items[text_id]["readable_content"])
        self.assertEqual(
            text_transfer,
            {
                "representation": "text",
                "media_type": "application/x-ndjson",
                "text_encoding": "utf-8",
                "content": exact_text.decode("utf-8"),
            },
        )
        self.assertEqual(
            text_transfer["content"].encode(text_transfer["text_encoding"]),
            exact_text,
        )
        binary_transfer = json.loads(items[binary_id]["readable_content"])
        self.assertEqual(binary_transfer["representation"], "base64_rfc4648")
        self.assertEqual(binary_transfer["media_type"], "application/octet-stream")
        self.assertEqual(
            base64.b64decode(binary_transfer["content"], validate=True),
            exact_binary,
        )
        self.assertNotIn("blob_sha256", binary_transfer)
        self.assertNotIn("byte_length", binary_transfer)

        with self.assertRaisesRegex(StaleCommandError, "another Mission"):
            self.store.read_raw_capture_artifact_bytes(
                cas=self.cas,
                mission_id="mission.another",
                capture_id=capture_id,
                artifact_ordinal=0,
            )

        binary_path = self.cas.path_for_digest(record.artifacts[1].blob_sha256)
        os.chmod(
            binary_path,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )
        binary_path.write_bytes(b"tampered")
        corrupt = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "read",
                    "purpose": "Reject changed custody bytes.",
                    "ids": [binary_id],
                },
            ),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(corrupt["status"], "unavailable", corrupt)
        self.assertEqual(corrupt["error"]["code"], "mission_operation_unavailable")

        binary_path.write_bytes(exact_binary)
        text_path = self.cas.path_for_digest(record.artifacts[0].blob_sha256)
        os.chmod(
            text_path,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )
        text_path.unlink()
        missing = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "read",
                    "purpose": "Reject absent custody bytes.",
                    "ids": [text_id],
                },
            ),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(missing["status"], "unavailable", missing)
        self.assertEqual(missing["error"]["code"], "mission_operation_unavailable")

        self.assertEqual(
            self.store.list_mission_evidence_meaning_heads("mission.1"), ()
        )

    def test_direct_epoch_orients_checkpoints_replays_and_fences_semantics(self) -> None:
        epoch_id = self._authorize()
        orient_request = self._request(ORIENT, {})

        with self.assertRaisesRegex(TypeError, "executive_epoch_id"):
            self.interface.execute_semantic_operation(orient_request)  # type: ignore[call-arg]

        before_binding = self.interface.execute_semantic_operation(
            orient_request,
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(before_binding["status"], "rejected", before_binding)

        with self.assertRaises(MissionInterfaceError):
            self.interface.bind_executive_epoch_from_owner(
                {
                    "executiveEpochId": epoch_id,
                    "rootThreadId": self.goal_thread_id,
                    "workspaceRoot": str(self.store.paths.root),
                }
            )

        self._bind(epoch_id)
        oriented = self.interface.execute_semantic_operation(
            orient_request,
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(oriented["status"], "completed", oriented)
        panorama = oriented["result"]["panorama"]
        self.assertIn("strategy", {item["kind"] for item in panorama})
        self.assertIn(
            "opportunity_portfolio_view", {item["kind"] for item in panorama}
        )

        pending_capture_id = self._capture_pending_material(epoch_id)
        checkpointed = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(checkpointed["status"], "completed", checkpointed)
        checkpoint_id = checkpointed["result"]["checkpoint_id"]
        chain = self.store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
        )
        checkpoint = self.store.read_continuation_checkpoint(
            executive_epoch_id=epoch_id
        )
        self.assertIsNotNone(checkpoint)
        assert checkpoint is not None
        self.assertEqual(
            tuple(item["event_kind"] for item in chain),
            ("authorized", "bound", "checkpointed"),
        )
        self.assertEqual(checkpoint["checkpoint_id"], checkpoint_id)
        self.assertEqual(
            checkpoint["document"]["pending_capture_locators"],
            [
                {
                    "capture_id": pending_capture_id,
                    "artifact_ordinal": 0,
                }
            ],
        )
        self.assertEqual(
            checkpoint["project_commit_no"], chain[-1]["project_commit_no"]
        )
        self.assertEqual(self.interface.current_epoch()["state"], "closed")

        reconstruction = self.interface.reconstruct()
        self.assertEqual(
            set(reconstruction),
            {
                "schema_version",
                "project_id",
                "mission_id",
                "observed_project_commit",
                "recovery_opening",
                "latest_executive_epoch",
            },
        )
        self.assertEqual(
            reconstruction["schema_version"],
            "mathematical_research.direct_mission_reconstruction.v2",
        )
        opening = reconstruction["recovery_opening"]
        self.assertEqual(
            set(opening),
            {
                "cut",
                "owner_deltas",
                "hooks",
                "opportunity_portfolio",
                "raw_captures",
                "post_cut_transitions",
            },
        )
        self.assertEqual(
            opening["cut"]["reference"]["checkpoint_id"],
            checkpoint_id,
        )
        self.assertEqual(opening["cut"]["document"], checkpoint["document"])
        deltas = {
            item["current_reference"]["kind"]: item
            for item in opening["owner_deltas"]
        }
        self.assertEqual(deltas["strategy"]["relation"], "unchanged")
        self.assertEqual(
            deltas["strategy"]["summary"]["mission_continuation"],
            "continue",
        )
        self.assertEqual(
            set(opening["hooks"]),
            {
                "unresolved",
                "revival",
                "recombination",
                "reconsideration",
                "reversal",
            },
        )
        pending_capture = next(
            item
            for item in opening["raw_captures"]
            if item["capture_id"] == pending_capture_id
        )
        self.assertEqual(
            pending_capture["late_classification"],
            "at_or_before_terminal",
        )
        self.assertTrue(pending_capture["artifacts"][0]["pending_at_cut"])
        self.assertTrue(pending_capture["artifacts"][0]["pending_current"])
        self.assertEqual(
            reconstruction["latest_executive_epoch"]["state"],
            "checkpointed",
        )
        self.assertEqual(
            set(reconstruction["latest_executive_epoch"]),
            {
                "executive_epoch_id",
                "state",
                "goal_thread_id",
                "last_event_project_commit",
                "checkpoint_ref",
                "reconciliation",
            },
        )
        self.assertEqual(
            reconstruction["latest_executive_epoch"]["checkpoint_ref"],
            opening["cut"]["reference"],
        )
        self.assertIsNone(
            reconstruction["latest_executive_epoch"]["reconciliation"]
        )
        self._assert_compact_recovery_projection(reconstruction)

        replay = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(replay, checkpointed)
        self.assertEqual(
            len(
                self.store.read_executive_epoch_events(
                    executive_epoch_id=epoch_id,
                    mission_id="mission.1",
                )
            ),
            3,
        )

        later_write = self.interface.execute_semantic_operation(
            self._request(
                RECORD_CONTEXT,
                {
                    "context_id": "context:after-checkpoint",
                    "subject": "This semantic write must remain outside the closed epoch.",
                    "question": "Can a closed epoch still revise semantic owners?",
                    "material": [
                        {
                            "id": "mission:mission.1",
                            "why": "The current Mission is the exact lifecycle boundary.",
                        }
                    ],
                },
            ),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(later_write["status"], "rejected", later_write)
        self.assertIsNotNone(later_write["error"])

        captured = self.interface.capture_native_material_observation(
            {
                "observationId": "observation.late-after-checkpoint",
                "materialKind": "output",
                "content": "Late factual output remains preservable after terminal state.",
                "rootThreadId": self.goal_thread_id,
                "childThreadId": "child-thread:late-output",
            },
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(captured["custody_status"], "store_cas_verified")

    def test_failed_before_checkpoint_is_terminal_from_authorized(self) -> None:
        epoch_id = self._authorize()
        failed = self.interface.record_direct_failed_executive_epoch_from_owner(
            {
                "executiveEpochId": epoch_id,
                "reconciliation": {
                    "stage": "authorization_only",
                    "failure_reason": "Goal identity did not materialize.",
                },
            }
        )
        self.assertEqual(failed["state"], "failed_before_checkpoint")
        chain = self.store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
        )
        self.assertEqual(
            tuple(item["event_kind"] for item in chain),
            ("authorized", "failed_before_checkpoint"),
        )
        reconstruction = self.interface.reconstruct()
        self.assertEqual(
            reconstruction["latest_executive_epoch"],
            {
                "executive_epoch_id": epoch_id,
                "state": "failed_before_checkpoint",
                "goal_thread_id": None,
                "last_event_project_commit": chain[-1]["project_commit_no"],
                "checkpoint_ref": None,
                "reconciliation": {
                    "stage": "authorization_only",
                    "failure_reason": "Goal identity did not materialize.",
                },
            },
        )
        self._assert_checkpoint_rejected(epoch_id)

    def test_checkpoint_accepts_an_exact_empty_pending_capture_set(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        result = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(result["status"], "completed", result)
        stored = self.store.read_continuation_checkpoint(
            executive_epoch_id=epoch_id
        )
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored["document"]["pending_capture_locators"], [])

    def test_complete_neutral_capture_annotation_removes_only_its_artifact_from_pending(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        capture_id = self._capture_pending_material(epoch_id)

        annotated = self.interface.execute_semantic_operation(
            self._request(
                INTERPRET_MATERIAL,
                {
                    "judgment": "reviewed_no_current_semantic_delta",
                    "annotation_id": "capture-annotation:neutral-output",
                    "captured_material_id": f"capture:{capture_id}",
                    "artifact_ordinal": 0,
                    "exact_scope": "The complete captured output artifact.",
                    "coverage": "complete_artifact",
                    "lifecycle": "active",
                },
            ),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(annotated["status"], "completed", annotated)

        checkpointed = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(checkpointed["status"], "completed", checkpointed)
        stored = self.store.read_continuation_checkpoint(
            executive_epoch_id=epoch_id
        )
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored["document"]["pending_capture_locators"], [])

    def test_explicit_complete_evidence_coverage_clears_pending_without_magic_prose(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        capture_id = self._capture_pending_material(epoch_id)

        interpreted = self.interface.execute_semantic_operation(
            self._request(
                INTERPRET_MATERIAL,
                {
                    "evidence_id": "evidence:interpreted-output",
                    "capture_scopes": [
                        {
                            "captured_material_id": f"capture:{capture_id}",
                            "artifact_ordinal": 0,
                            "exact_scope": "Every byte in the worker output file.",
                            "coverage": "complete_artifact",
                        }
                    ],
                    "interpretation": (
                        "The output preserves one useful exact obstruction candidate."
                    ),
                    "scope": "The preserved worker output only.",
                    "strength": "heuristic",
                    "limitations": ["No general theorem follows yet."],
                    "significance": "The obstruction should shape the next branch.",
                },
            ),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(interpreted["status"], "completed", interpreted)

        checkpointed = self.interface.execute_semantic_operation(
            self._request(CHECKPOINT, {}),
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(checkpointed["status"], "completed", checkpointed)
        stored = self.store.read_continuation_checkpoint(
            executive_epoch_id=epoch_id
        )
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored["document"]["pending_capture_locators"], [])

    def test_failed_before_checkpoint_is_terminal_from_bound(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        failed = self.interface.record_direct_failed_executive_epoch_from_owner(
            {
                "executiveEpochId": epoch_id,
                "reconciliation": {
                    "stage": "goal_runtime",
                    "failure_reason": "Goal ended without a checkpoint.",
                },
            }
        )
        self.assertEqual(failed["state"], "failed_before_checkpoint")
        chain = self.store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
        )
        self.assertEqual(
            tuple(item["event_kind"] for item in chain),
            ("authorized", "bound", "failed_before_checkpoint"),
        )
        self._assert_checkpoint_rejected(epoch_id)

    def test_failed_before_checkpoint_terminalizes_the_historical_root_after_fence(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        self.interface.fence_mission_from_owner(
            {
                "threadId": self.goal_thread_id,
                "reason": "shared_authority_loss",
                "containmentScope": "mission_fence",
            },
            executive_epoch_id=epoch_id,
        )
        failed = self.interface.record_direct_failed_executive_epoch_from_owner(
            {
                "executiveEpochId": epoch_id,
                "reconciliation": {
                    "stage": "goal_runtime",
                    "failure_reason": "Mission-wide effect required fencing.",
                },
            }
        )
        self.assertEqual(
            failed,
            {
                "executive_epoch_id": epoch_id,
                "state": "failed_before_checkpoint",
            },
        )
        chain = self.store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
        )
        self.assertEqual(
            tuple(item["event_kind"] for item in chain),
            ("authorized", "bound", "failed_before_checkpoint"),
        )

    def test_reconciled_failure_can_still_fence_the_bound_mission(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        before = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        )
        self.assertIsNotNone(before)
        failed = self.interface.record_direct_failed_executive_epoch_from_owner(
            {
                "executiveEpochId": epoch_id,
                "reconciliation": {
                    "stage": "goal_runtime",
                    "failure_reason": "Goal effect required Mission containment.",
                },
            }
        )
        self.assertEqual(failed["state"], "failed_before_checkpoint")
        fenced = self.interface.fence_mission_from_owner(
            {
                "threadId": self.goal_thread_id,
                "reason": "unknown_effect",
                "containmentScope": "mission_fence",
            },
            executive_epoch_id=epoch_id,
        )
        self.assertEqual(fenced, {"mission_id": "mission.1", "state": "fenced"})
        after = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        )
        self.assertIsNotNone(after)
        assert before is not None and after is not None
        self.assertEqual(after.reference.revision, before.reference.revision + 1)
        self.assertEqual(after.payload["fence_reason"], "revoked")
        chain = self.store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
        )
        self.assertEqual(
            tuple(item["event_kind"] for item in chain),
            ("authorized", "bound", "failed_before_checkpoint"),
        )

    def test_mission_fence_requires_the_durable_goal_thread(self) -> None:
        epoch_id = self._authorize()
        self._bind(epoch_id)
        before = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        )
        self.assertIsNotNone(before)
        with self.assertRaises(StaleCommandError):
            self.interface.fence_mission_from_owner(
                {
                    "threadId": "goal-thread:another-runtime",
                    "reason": "shared_authority_loss",
                    "containmentScope": "mission_fence",
                },
                executive_epoch_id=epoch_id,
            )
        after = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        )
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
