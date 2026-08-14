from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for value in (PACKAGE_ROOT, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.context_catalog import (  # noqa: E402
    commit_authored_context_evidence,
    compose_authored_context,
    issue_context_catalog,
    issue_context_selection,
    read_authored_context_evidence,
)
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_evidence import (  # noqa: E402
    NATIVE_MATERIAL_EVIDENCE_SUBTYPE,
    commit_captured_native_material,
    commit_native_material_evidence,
    commit_native_material_interpretation,
    prepare_captured_native_material,
    prepare_native_material_evidence,
    prepare_native_material_interpretation,
    read_native_material_lineage,
)
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    prepare_executive_epoch_record,
    read_current_executive_epoch_authority,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.mission_semantic_output import semantic_output_contract  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_projections import project_autonomous_context  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    StaleCommandError,
    WorkspaceStore,
)
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402


class MissionNativeEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value
        projected = project_autonomous_context(cls.canonical)
        if not projected.ok or projected.value is None:
            raise AssertionError(projected.failure)
        cls.projections = projected.value
        cls.semantic_contract = semantic_output_contract(
            REPO_ROOT,
            "research_synthesis_outcome",
        )

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        paths = WorkspacePaths.from_root(Path(self.temporary.name) / "workspace")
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
            actor="native-evidence-test",
        )
        metadata = self.store.read_metadata()
        self.lease = self.store.claim_writer(
            owner="native-evidence-test",
            creation_basis="disposable-native-evidence-test",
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
            command_id="native-evidence.bootstrap",
            actor="native-evidence-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        self.cas = EvidenceCAS(self.store.paths)
        epoch = prepare_executive_epoch_record(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            executive_epoch_id="epoch.native-evidence.1",
            objective="Test one falsifiable RH-facing discriminator.",
            non_goals=("Do not claim RH.",),
            resource_limits={
                "token_budget": 100_000,
                "elapsed_time_seconds": 7_200,
                "native_subagent_concurrency": 2,
                "formal_attempt_limit": 0,
                "remote_compute_job_limit": 0,
                "allowed_network_scopes": [],
                "allowed_filesystem_scopes": ["disposable_workspace"],
                "allowed_effects": ["noncanonical_research_state"],
            },
            validation_criteria=("Preserve exact output and limitations.",),
            stopping_conditions=("Checkpoint after one delegation.",),
            goal_thread_id="goal-thread:native-evidence-test",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-12T10:00:00Z",
        )
        committed = commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=epoch,
            lease=self.lease,
            command_id="native-evidence.open-epoch",
            actor="coordinating-codex",
        )
        assert committed.authority is not None
        self.authority = committed.authority
        self.context_reference = self._persist_native_context()
        self.authority = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )

    def _persist_native_context(self):
        runtime_snapshot = self.store.read_mission_runtime_snapshot()
        source = self.store.read_native_context_source_snapshot(
            snapshot=runtime_snapshot,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            semantic_contract=self.semantic_contract,
            executive_authority=self.authority,
            delegation_id="native-delegation.evidence.1",
            delegation_function="adversarial_reconstruction",
            exact_question="Challenge the normalization in the supplied identity.",
            role="native_critic_subagent",
        )
        assignment = source.assignment
        catalog = issue_context_catalog(source)
        self.assertTrue(catalog.ok, catalog.failure)
        assert catalog.value is not None
        inclusions = tuple(
            {
                "reference": deep_thaw(entry["reference"]),
                "reason": "coordinating Codex explicitly selected this Context fact",
            }
            for entry in catalog.value.document["entries"]
        )
        selection = issue_context_selection(
            catalog.value,
            assignment,
            source.validation_policy,
            self.authority,
            store=self.store,
            cas=self.cas,
            inclusions=inclusions,
            omissions=(),
            authored_at="2026-08-12T10:05:00Z",
        )
        self.assertTrue(selection.ok, selection.failure)
        assert selection.value is not None
        composed = compose_authored_context(
            catalog.value,
            assignment,
            source.validation_policy,
            source.semantic_contract,
            selection.value,
            store=self.store,
            cas=self.cas,
            context_id="context.native-evidence.1",
            repo_root=REPO_ROOT,
        )
        self.assertTrue(composed.ok, composed.failure)
        assert composed.value is not None
        commit_authored_context_evidence(
            self.store,
            composed.value,
            cas=self.cas,
            lease=self.lease,
            command_id="native-evidence.context.commit.1",
            actor="coordinating-codex",
            recorded_at="2026-08-12T10:06:00Z",
        )
        return read_authored_context_evidence(
            self.store,
            cas=self.cas,
            assignment_id=assignment.document["assignment_id"],
        )

    def _prepare(self, *, evidence_id: str = "evidence.native.1"):
        return prepare_native_material_evidence(
            self.store,
            cas=self.cas,
            authority=self.authority,
            evidence_id=evidence_id,
            evidence_revision=1,
            material_kind="objection",
            subject={
                "claim_id": "claim.disposable.rh-discriminator",
                "mission_id": "mission.1",
            },
            exact_scope="one normalization objection in a disposable RH fixture",
            rigor="fresh_context_critical_review",
            limitations=(
                "the underlying literature source was not independently fetched",
            ),
            non_inferences=(
                "does not establish or disprove RH",
                "does not revise Strategy without a separate executive decision",
            ),
            security_classification="internal",
            retention="retain_mission_evidence",
            delegate_agent_id="agent.critic.1",
            delegate_task_id="native-task.critic.1",
            delegate_model="codex",
            context_exposure=("bounded assignment", "selected source excerpt"),
            authored_context=self.context_reference,
            assignment_bytes=b"Challenge the normalization in the supplied identity.",
            output_bytes=(
                b"Objection: the sign convention is not fixed across the two transforms."
            ),
            independence_method={"kind": "fresh_context_critique"},
            independence_sources=("source.theta.identity",),
            independence_implementation={"shared_code": False},
            independence_environment={"kind": "native_codex_subagent"},
            independence_correlation={"known_shared_context": ["mission objective"]},
            observed_at="2026-08-12T10:15:00Z",
        )

    def test_native_material_commits_without_session_or_attempt_identity(self) -> None:
        before = self.store.read_mission_runtime_snapshot()
        record = self._prepare()
        committed = commit_native_material_evidence(
            self.store,
            cas=self.cas,
            authority=self.authority,
            record=record,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=self.lease,
            command_id="native-evidence.commit.1",
            actor="coordinating-codex",
        )
        self.assertFalse(committed.outcome.replayed)
        verified = self.store.read_verified_evidence_revision(
            cas=self.cas,
            evidence_id=committed.evidence_id,
        )
        verified.verify_issued()
        self.assertEqual(verified.evidence.subtype, NATIVE_MATERIAL_EVIDENCE_SUBTYPE)
        self.assertEqual(
            [role for role, _digest, _raw in verified.blob_bytes],
            [
                "native_evidence_record",
                "delegation_assignment",
                "material_output",
            ],
        )
        self.assertEqual(verified.blob_bytes[2][2], record.output_bytes)
        self.assertEqual(
            record.document["authored_context"]["context_manifest_sha256"],
            self.context_reference.context_manifest_sha256,
        )
        after = self.store.read_mission_runtime_snapshot()
        self.assertEqual(before.mission_bundle.digest_sha256, after.mission_bundle.digest_sha256)
        self.assertEqual(after.mission_bundle.document["sessions"], ())
        self.assertEqual(after.mission_bundle.document["attempt_references"], ())

    def test_native_material_replay_is_exact_and_stale_epoch_is_rejected(self) -> None:
        record = self._prepare(evidence_id="evidence.native.replay")
        first = commit_native_material_evidence(
            self.store,
            cas=self.cas,
            authority=self.authority,
            record=record,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=self.lease,
            command_id="native-evidence.commit.replay",
            actor="coordinating-codex",
        )
        replay = commit_native_material_evidence(
            self.store,
            cas=self.cas,
            authority=self.authority,
            record=record,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=self.lease,
            command_id="native-evidence.commit.replay",
            actor="coordinating-codex",
        )
        self.assertTrue(replay.outcome.replayed)
        self.assertEqual(replay.outcome.project_commit, first.outcome.project_commit)
        with self.assertRaises(StaleCommandError):
            self._prepare(evidence_id="evidence.native.stale-authority")

    def test_native_material_rejects_forged_or_foreign_context_reference(self) -> None:
        self.context_reference.verify_issued()
        forged = object.__new__(type(self.context_reference))
        for field_name in self.context_reference.__dataclass_fields__:
            object.__setattr__(
                forged,
                field_name,
                getattr(self.context_reference, field_name),
            )
        object.__setattr__(forged, "mission_id", "mission.foreign")
        with self.assertRaises(ValueError):
            prepare_native_material_evidence(
                self.store,
                cas=self.cas,
                authority=self.authority,
                evidence_id="evidence.native.foreign-context",
                evidence_revision=1,
                material_kind="objection",
                subject={"claim_id": "claim.foreign"},
                exact_scope="foreign Context rejection",
                rigor="adversarial_test",
                limitations=(),
                non_inferences=("does not establish RH",),
                security_classification="internal",
                retention="retain_mission_evidence",
                delegate_agent_id="agent.critic.foreign",
                delegate_task_id="native-task.critic.foreign",
                delegate_model="codex",
                context_exposure=(),
                authored_context=forged,
                assignment_bytes=canonical_json_bytes({"question": "challenge"}),
                output_bytes=canonical_json_bytes({"answer": "objection"}),
                independence_method={"kind": "fresh_context_critique"},
                independence_sources=(),
                independence_implementation={},
                independence_environment={"kind": "native_codex_subagent"},
                independence_correlation={},
                observed_at="2026-08-12T10:20:00Z",
            )

    def test_capture_precedes_append_only_interpretation_and_replays_exactly(self) -> None:
        output = b"Returned native material: the two normalizations differ by a sign."
        provenance = {
            "observation_id": "observation.native-lineage.output.1",
            "material_kind": "output",
            "root_thread_id": "goal.root.1",
            "parent_thread_id": "goal.root.1",
            "child_thread_id": "goal.child.1",
            "delegation_depth": 1,
            "root_turn_id": "turn.root.1",
            "source_thread_id": "thread.child.1",
            "source_turn_id": "turn.child.1",
            "source_call_id": "call.child.1",
            "source_tool": "wait",
            "observed_at_event_ordinal": 2,
            "completed_at": "2026-08-12T10:30:00Z",
            "provider": "openai",
            "model": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
        }
        capture = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            observation_provenance=provenance,
            content_bytes=output,
        )
        first = commit_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        replay = commit_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        self.assertTrue(replay.outcome.replayed)
        self.assertEqual(first.outcome.project_commit, replay.outcome.project_commit)
        before = read_native_material_lineage(
            self.store, cas=self.cas, evidence_id=first.evidence_id
        )
        self.assertEqual(before.content_bytes, output)
        self.assertEqual(before.interpretations, ())

        current = read_current_executive_epoch_authority(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        capture_reference = {
            "kind": "evidence",
            "identity": first.evidence_id,
            "revision": 1,
            "payload_sha256": first.evidence_payload_digest,
        }
        interpretation = prepare_native_material_interpretation(
            self.store,
            cas=self.cas,
            authority=current,
            evidence_id=first.evidence_id,
            subject="the sign normalization in the active transform",
            scope="the returned sign-normalization objection",
            strength="objection",
            limitations=("source literature was not independently fetched",),
            non_inferences=("does not establish or disprove RH",),
            invalidation_dependencies=(
                {
                    "reference": capture_reference,
                    "why": "the judgment depends on the exact captured output",
                },
            ),
            mission_significance="the active route must resolve the sign convention",
            resulting_decision="keep the route live with a named sign obligation",
        )
        committed_interpretation = commit_native_material_interpretation(
            self.store,
            cas=self.cas,
            authority=current,
            record=interpretation,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertEqual(committed_interpretation.evidence_id, first.evidence_id)
        self.assertEqual(committed_interpretation.evidence_revision, 2)
        lineage = read_native_material_lineage(
            self.store, cas=self.cas, evidence_id=first.evidence_id
        )
        self.assertEqual(lineage.capture, before.capture)
        self.assertEqual(lineage.content_bytes, output)
        self.assertEqual(len(lineage.interpretations), 1)
        self.assertEqual(
            lineage.interpretations[0]["capture"]["record_sha256"],
            capture.digest_sha256,
        )
        self.assertEqual(
            lineage.interpretations[0]["subject"],
            "the sign normalization in the active transform",
        )
        self.assertEqual(
            lineage.interpretations[0]["invalidation_dependencies"],
            (
                {
                    "reference": capture_reference,
                    "why": "the judgment depends on the exact captured output",
                },
            ),
        )
        self.assertEqual(
            lineage.interpretations[0]["mission_significance"],
            "the active route must resolve the sign convention",
        )
        self.assertEqual(
            lineage.interpretations[0]["resulting_decision"],
            "keep the route live with a named sign obligation",
        )

        latest = read_current_executive_epoch_authority(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        divergent = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=latest,
            observation_provenance=provenance,
            content_bytes=b"different bytes under the same mechanical observation",
        )
        self.assertEqual(divergent.document["evidence_id"], first.evidence_id)
        with self.assertRaises(StaleCommandError):
            commit_captured_native_material(
                self.store,
                cas=self.cas,
                authority=latest,
                record=divergent,
                lease=self.lease,
                actor="native-capture-boundary",
            )

    def test_assignment_capture_stands_alone_and_binds_complete_provenance(self) -> None:
        assignment = b"Investigate the supplied transform without assuming the verdict."
        provenance = {
            "observation_id": "observation.native-lineage.assignment.1",
            "material_kind": "assignment",
            "root_thread_id": "goal.root.1",
            "parent_thread_id": "goal.root.1",
            "child_thread_id": "goal.child.1",
            "delegation_depth": 1,
            "root_turn_id": "turn.root.1",
            "source_thread_id": "thread.root.1",
            "source_turn_id": "turn.root.1",
            "source_call_id": "call.root.delegate.1",
            "source_tool": "spawnAgent",
            "observed_at_event_ordinal": 1,
            "completed_at": None,
            "provider": "openai",
            "model": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
        }
        capture = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            observation_provenance=provenance,
            content_bytes=assignment,
        )
        committed = commit_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        lineage = read_native_material_lineage(
            self.store, cas=self.cas, evidence_id=committed.evidence_id
        )
        self.assertEqual(lineage.content_bytes, assignment)
        self.assertEqual(lineage.interpretations, ())
        self.assertEqual(lineage.capture["observed_material_kind"], "assignment")
        self.assertEqual(lineage.capture["observation_provenance"], provenance)
        self.assertIsInstance(lineage.capture["observed_at"], str)
        self.assertTrue(lineage.capture["observed_at"])

        current = read_current_executive_epoch_authority(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        duplicate = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=current,
            observation_provenance=provenance,
            content_bytes=assignment,
        )
        self.assertEqual(duplicate.digest_sha256, capture.digest_sha256)
        duplicate_commit = commit_captured_native_material(
            self.store,
            cas=self.cas,
            authority=current,
            record=duplicate,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        self.assertTrue(duplicate_commit.outcome.replayed)

        current = read_current_executive_epoch_authority(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        tampered_provenance = dict(provenance)
        tampered_provenance["source_thread_id"] = "thread.tampered"
        tampered = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=current,
            observation_provenance=tampered_provenance,
            content_bytes=assignment,
        )
        self.assertEqual(tampered.document["evidence_id"], committed.evidence_id)
        with self.assertRaises(StaleCommandError):
            commit_captured_native_material(
                self.store,
                cas=self.cas,
                authority=current,
                record=tampered,
                lease=self.lease,
                actor="native-capture-boundary",
            )
        unchanged = read_native_material_lineage(
            self.store, cas=self.cas, evidence_id=committed.evidence_id
        )
        self.assertEqual(unchanged.capture["observation_provenance"], provenance)


if __name__ == "__main__":
    unittest.main()
