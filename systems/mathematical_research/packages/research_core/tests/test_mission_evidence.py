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
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.mission_evidence import (  # noqa: E402
    NATIVE_MATERIAL_EVIDENCE_SUBTYPE,
    commit_captured_native_material,
    commit_native_material_interpretation,
    prepare_captured_native_material,
    prepare_native_material_interpretation,
    read_native_material_lineage,
)
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    prepare_executive_epoch_record,
    read_current_executive_epoch_authority,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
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
        self.authority = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )

    def test_capture_precedes_append_only_interpretation_and_replays_exactly(self) -> None:
        output = b"Returned native material: the two normalizations differ by a sign."
        observation = {
            "observation_id": "observation.native-lineage.output.1",
            "material_kind": "output",
            "root_thread_id": "goal-thread:native-evidence-test",
            "child_thread_id": "goal.child.1",
        }
        capture = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            observation=observation,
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
            lineage.interpretations[0]["capture"]["observed_material_kind"],
            "output",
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
            observation=observation,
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

    def test_assignment_capture_stands_alone_without_fabricated_provenance(self) -> None:
        assignment = b"Investigate the supplied transform without assuming the verdict."
        observation = {
            "observation_id": "observation.native-lineage.assignment.1",
            "material_kind": "assignment",
            "root_thread_id": "goal-thread:native-evidence-test",
            "child_thread_id": "goal.child.1",
        }
        capture = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=self.authority,
            observation=observation,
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
        self.assertEqual(
            lineage.capture["root_thread_id"],
            "goal-thread:native-evidence-test",
        )
        self.assertEqual(lineage.capture["child_thread_id"], "goal.child.1")
        self.assertNotIn("provider", lineage.capture)
        self.assertNotIn("model", lineage.capture)
        self.assertNotIn("reasoning_effort", lineage.capture)
        self.assertNotIn("completed_at", lineage.capture)
        self.assertNotIn("capture_store_preconditions", lineage.capture)
        self.assertIsInstance(lineage.capture["observed_at"], str)
        self.assertTrue(lineage.capture["observed_at"])

        verified = self.store.read_verified_evidence_revision(
            cas=self.cas,
            evidence_id=committed.evidence_id,
        )
        self.assertIsNone(verified.closure)
        self.assertEqual(verified.provenance, ())
        self.assertEqual(verified.independence_disclosures, ())
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM provenance_event WHERE evidence_id = ?",
                    (committed.evidence_id,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM independence_disclosure "
                    "WHERE evidence_id = ?",
                    (committed.evidence_id,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM closure_manifest WHERE closure_id LIKE ?",
                    ("%" + committed.evidence_id + "%",),
                ).fetchone()[0],
                0,
            )

        current = read_current_executive_epoch_authority(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        duplicate = prepare_captured_native_material(
            self.store,
            cas=self.cas,
            authority=current,
            observation=observation,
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

        with self.assertRaisesRegex(ValueError, "wrong closed shape"):
            prepare_captured_native_material(
                self.store,
                cas=self.cas,
                authority=current,
                observation={**observation, "completed_at": "obsolete"},
                content_bytes=assignment,
            )


if __name__ == "__main__":
    unittest.main()
