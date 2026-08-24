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
    CaptureScope,
    InterpretedOwnerReference,
    RawCaptureArtifactInput,
    commit_capture_scope_annotation,
    commit_evidence_meaning,
    commit_raw_capture,
    commit_captured_native_material,
    prepare_evidence_meaning,
    prepare_capture_scope_annotation,
    prepare_raw_capture,
    prepare_captured_native_material,
    read_evidence_meaning,
    read_capture_scope_annotation,
    read_raw_capture,
)
from research_core.mission_executive import (  # noqa: E402
    DirectExecutiveEpochAuthority,
    OwnerRevisionRef,
    commit_executive_epoch,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    prepare_direct_executive_epoch_failed_before_checkpoint_event,
    prepare_executive_epoch_record,
    read_current_executive_epoch_authority,
    reissue_direct_executive_epoch_authority,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    IdentityKind,
    StaleCommandError,
    TypedWorkspaceId,
    WorkspaceIntegrityError,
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

    def _open_direct_epoch(self) -> DirectExecutiveEpochAuthority:
        mission_head = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        )
        self.assertIsNotNone(mission_head)
        assert mission_head is not None
        epoch_id = "epoch.direct-native-evidence.1"
        authorized = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=epoch_id,
            mission_root=OwnerRevisionRef(
                "mission",
                "mission.1",
                mission_head.reference.revision,
                mission_head.payload_digest,
            ),
            predecessor_checkpoint=None,
        )
        bound = prepare_direct_executive_epoch_bound_event(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
            goal_thread_id="goal-thread:direct-native-evidence-test",
            workspace_root="C:/work/rh",
        )
        metadata = self.store.read_metadata()
        authority_digest = str(metadata["canonical_authority_digest"])
        self.store.authorize_executive_epoch(
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            event=authorized,
            lease=self.lease,
            command_id="native-evidence.direct.authorize",
            actor="coordinating-codex",
            expected_canonical_authority_digest=authority_digest,
        )
        self.store.bind_executive_epoch(
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            event=bound,
            expected_event_ordinal=1,
            expected_event_digest=authorized.digest_sha256,
            lease=self.lease,
            command_id="native-evidence.direct.bind",
            actor="coordinating-codex",
            expected_canonical_authority_digest=authority_digest,
        )

        event_readbacks = self.store.read_active_executive_epoch("mission.1")
        self.assertIsNotNone(event_readbacks)
        assert event_readbacks is not None
        return reissue_direct_executive_epoch_authority(
            event_readbacks=event_readbacks,
            project_id="project.rh",
            root_identity=self.store.paths.root_identity,
            canonical_authority_digest=authority_digest,
        )

    def test_schema9_root5_rejects_capture_as_evidence_lineage(self) -> None:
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
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            r"^schema9/root5 rejects the obsolete capture-as-Evidence "
            r"and Context-through-Evidence writers$",
        ):
            commit_captured_native_material(
                self.store,
                cas=self.cas,
                authority=self.authority,
                record=capture,
                lease=self.lease,
                actor="native-capture-boundary",
            )

    def test_schema9_root5_rejects_assignment_capture_as_evidence(self) -> None:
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
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            r"^schema9/root5 rejects the obsolete capture-as-Evidence "
            r"and Context-through-Evidence writers$",
        ):
            commit_captured_native_material(
                self.store,
                cas=self.cas,
                authority=self.authority,
                record=capture,
                lease=self.lease,
                actor="native-capture-boundary",
            )

    def test_successor_capture_preserves_empty_binary_multi_artifact_and_late_output(
        self,
    ) -> None:
        authority = self._open_direct_epoch()
        failed = prepare_direct_executive_epoch_failed_before_checkpoint_event(
            executive_epoch_id=authority.executive_epoch_id,
            mission_id=authority.mission_id,
            reconciliation={
                "stage": "goal_runtime",
                "failure_reason": "Goal ended before a continuation checkpoint.",
            },
        )
        self.store.fail_executive_epoch_before_checkpoint(
            mission_id=authority.mission_id,
            executive_epoch_id=authority.executive_epoch_id,
            event=failed,
            expected_event_ordinal=authority.bound_event_ordinal,
            expected_event_digest=authority.bound_event_digest,
            lease=self.lease,
            command_id="native-evidence.direct.fail-before-late-capture",
            actor="coordinating-codex",
            expected_canonical_authority_digest=(
                authority.canonical_authority_digest
            ),
        )
        artifacts = (
            RawCaptureArtifactInput(
                role="stdout",
                logical_name="stdout.bin",
                content_bytes=b"",
            ),
            RawCaptureArtifactInput(
                role="result",
                logical_name="result.bin",
                content_bytes=b"\x00\xff\x10exact",
            ),
        )
        capture = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=authority.executive_epoch_id,
            capture_kind="output",
            observation_id="native-output-observation.17",
            assignment_id="native-assignment.17",
            provenance={
                "kind": "native_subagent_output",
                "root_thread_id": "goal-thread:native-evidence-test",
                "child_thread_id": "goal-child.17",
            },
            completion={"lifecycle": "completed", "exit_kind": "returned"},
            artifacts=artifacts,
        )
        # Custody deliberately takes no current Executive Epoch authority: an
        # authentic late result remains capturable after its producer closes.
        first = commit_raw_capture(
            self.store,
            cas=self.cas,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        replay = commit_raw_capture(
            self.store,
            cas=self.cas,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(first.project_commit, replay.project_commit)

        readback = read_raw_capture(self.store, capture_id=capture.capture_id)
        self.assertEqual(readback.capture_id, capture.capture_id)
        self.assertEqual(
            readback.executive_epoch_id,
            authority.executive_epoch_id,
        )
        self.assertEqual(
            tuple(item.role for item in readback.artifacts), ("stdout", "result")
        )
        for artifact_input, descriptor in zip(
            artifacts, readback.artifacts, strict=True
        ):
            self.assertEqual(
                self.cas.path_for_digest(descriptor.blob_sha256).read_bytes(),
                artifact_input.content_bytes,
            )

        changed_facts = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=authority.executive_epoch_id,
            capture_kind="output",
            observation_id="native-output-observation.17",
            assignment_id="native-assignment.17",
            provenance={
                "kind": "native_subagent_output",
                "root_thread_id": "goal-thread:native-evidence-test",
                "child_thread_id": "goal-child.17",
            },
            completion={"lifecycle": "completed", "exit_kind": "returned"},
            artifacts=(
                artifacts[0],
                RawCaptureArtifactInput(
                    role="result",
                    logical_name="result.bin",
                    content_bytes=b"changed bytes",
                ),
            ),
        )
        self.assertEqual(changed_facts.capture_id, capture.capture_id)
        with self.assertRaises(StaleCommandError):
            commit_raw_capture(
                self.store,
                cas=self.cas,
                record=changed_facts,
                lease=self.lease,
                actor="native-capture-boundary",
            )

    def test_successor_evidence_meanings_are_independent_and_scope_capture_bytes(
        self,
    ) -> None:
        authority = self._open_direct_epoch()
        capture = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=authority.executive_epoch_id,
            capture_kind="output",
            observation_id="native-output-observation.meanings",
            assignment_id="native-assignment.meanings",
            provenance={"kind": "native_subagent_output", "child": "worker.1"},
            completion={"lifecycle": "completed"},
            artifacts=(
                RawCaptureArtifactInput(
                    role="derivation",
                    logical_name="derivation.txt",
                    content_bytes=b"identity and objection in one mixed result",
                    media_type="text/plain",
                    encoding="utf-8",
                ),
                RawCaptureArtifactInput(
                    role="calculation",
                    logical_name="check.bin",
                    content_bytes=b"\x00\x01",
                ),
            ),
        )
        commit_raw_capture(
            self.store,
            cas=self.cas,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        scopes = (
            CaptureScope(capture.capture_id, 0, {"lines": [1, 1]}),
            CaptureScope(capture.capture_id, 1, "the complete exact calculation"),
        )
        first = prepare_evidence_meaning(
            authority=authority,
            evidence_id="evidence.meaning.sign-objection",
            statement="The returned normalization has an unresolved sign mismatch.",
            exact_scope="the stated transform normalization",
            strength="objection",
            semantic_role="objection",
            authority_basis="executive interpretation of exact captured material",
            sources=scopes,
            non_inferences=("does not establish or disprove RH",),
            limitations=("the cited source has not yet been independently fetched",),
            standing="active_objection",
            decision_consequence="retain a named sign obligation",
        )
        committed = commit_evidence_meaning(
            self.store,
            record=first,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertFalse(committed.replayed)
        read_first = read_evidence_meaning(
            self.store, evidence_id=first.evidence_id
        )
        self.assertEqual(read_first.revision, 1)
        self.assertEqual(read_first.sources, scopes)
        self.assertEqual(read_first.evidence.blob_roles, ())

        sibling = prepare_evidence_meaning(
            authority=authority,
            evidence_id="evidence.meaning.finite-identity",
            statement="The captured finite calculation is exact at its stated scope.",
            exact_scope="the two-byte finite calculation",
            strength="exact_finite_identity",
            semantic_role="result",
            authority_basis="direct finite verification",
            sources=(scopes[1],),
            non_inferences=("does not extend beyond the finite case",),
            standing="usable",
        )
        commit_evidence_meaning(
            self.store,
            record=sibling,
            lease=self.lease,
            actor="coordinating-codex",
        )
        read_sibling = read_evidence_meaning(
            self.store, evidence_id=sibling.evidence_id
        )
        correction = prepare_evidence_meaning(
            authority=authority,
            evidence_id=first.evidence_id,
            statement="The sign mismatch is confined to the first normalization.",
            exact_scope="only the first transform normalization",
            strength="objection",
            semantic_role="corrected_objection",
            authority_basis="executive correction against exact captured material",
            sources=(scopes[0],),
            non_inferences=("does not affect the sibling finite identity",),
            standing="scope_narrowed",
            dependencies=(
                {
                    "kind": "evidence",
                    "identity": sibling.evidence_id,
                    "revision": read_sibling.revision,
                    "payload_sha256": read_sibling.payload_digest,
                },
            ),
            expected_head_revision=read_first.revision,
            expected_head_payload_digest=read_first.payload_digest,
            expected_dependency_heads={
                f"evidence:{sibling.evidence_id}": (
                    read_sibling.revision,
                    read_sibling.payload_digest,
                )
            },
        )
        commit_evidence_meaning(
            self.store,
            record=correction,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertEqual(
            read_evidence_meaning(
                self.store, evidence_id=first.evidence_id
            ).revision,
            2,
        )
        self.assertEqual(
            read_evidence_meaning(
                self.store, evidence_id=sibling.evidence_id
            ).revision,
            1,
        )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM evidence_blob WHERE evidence_id IN (?, ?)",
                    (first.evidence_id, sibling.evidence_id),
                ).fetchone()[0],
                0,
            )

    def test_capture_scope_annotation_is_revisable_and_never_evidence(self) -> None:
        authority = self._open_direct_epoch()
        capture = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=authority.executive_epoch_id,
            capture_kind="output",
            observation_id="native-output-observation.neutral",
            assignment_id="native-assignment.neutral",
            provenance={"kind": "native_subagent_output", "child": "worker.2"},
            completion={"lifecycle": "completed"},
            artifacts=(
                RawCaptureArtifactInput(
                    role="output",
                    logical_name="neutral.txt",
                    content_bytes=b"No presently useful semantic consequence.",
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        commit_raw_capture(
            self.store,
            cas=self.cas,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )
        with self.store.snapshot_connection() as connection:
            evidence_before = connection.execute(
                "SELECT COUNT(*) FROM evidence_item_revision"
            ).fetchone()[0]
        active = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id="capture-annotation.neutral.1",
            capture_id=capture.capture_id,
            exact_scope={"artifact_ordinal": 0, "coverage": "complete artifact"},
            lifecycle="active",
            dependency_heads={},
        )
        commit_capture_scope_annotation(
            self.store,
            record=active,
            lease=self.lease,
            actor="coordinating-codex",
        )
        read_active = read_capture_scope_annotation(
            self.store, annotation_id=active.annotation_id
        )
        self.assertEqual(
            read_active.annotation_kind,
            "reviewed-no-current-semantic-delta",
        )
        self.assertEqual(read_active.lifecycle, "active")

        removed = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id=active.annotation_id,
            capture_id=capture.capture_id,
            exact_scope={"artifact_ordinal": 0, "coverage": "complete artifact"},
            lifecycle="removed",
            expected_head_revision=read_active.revision,
            expected_head_payload_digest=read_active.payload_digest,
        )
        commit_capture_scope_annotation(
            self.store,
            record=removed,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertEqual(
            read_capture_scope_annotation(
                self.store, annotation_id=active.annotation_id
            ).lifecycle,
            "removed",
        )
        self.assertEqual(
            read_capture_scope_annotation(
                self.store, annotation_id=active.annotation_id, revision=1
            ).lifecycle,
            "active",
        )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM evidence_item_revision"
                ).fetchone()[0],
                evidence_before,
            )

    def test_derived_evidence_uses_two_exact_interpreted_inputs_without_capture(self) -> None:
        authority = self._open_direct_epoch()
        capture = prepare_raw_capture(
            self.store,
            mission_id="mission.1",
            executive_epoch_id=authority.executive_epoch_id,
            capture_kind="output",
            observation_id="native-output-observation.synthesis-inputs",
            assignment_id="native-assignment.synthesis-inputs",
            provenance={"kind": "native_subagent_output", "child": "worker.synthesis"},
            completion={"lifecycle": "completed"},
            artifacts=(
                RawCaptureArtifactInput(
                    role="output",
                    logical_name="lemma-a.txt",
                    content_bytes=b"Exact finite identity A.",
                    media_type="text/plain",
                    encoding="utf-8",
                ),
                RawCaptureArtifactInput(
                    role="output",
                    logical_name="lemma-b.txt",
                    content_bytes=b"Exact compatibility condition B.",
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        commit_raw_capture(
            self.store,
            cas=self.cas,
            record=capture,
            lease=self.lease,
            actor="native-capture-boundary",
        )

        inputs = []
        for ordinal, evidence_id in enumerate(("evidence.synthesis.a", "evidence.synthesis.b")):
            prepared = prepare_evidence_meaning(
                authority=authority,
                evidence_id=evidence_id,
                statement=f"Interpreted premise {ordinal}.",
                exact_scope=f"exact premise scope {ordinal}",
                strength="exact_finite_identity",
                semantic_role="result",
                authority_basis="executive interpretation of exact captured material",
                sources=(CaptureScope(capture.capture_id, ordinal, "complete artifact"),),
                non_inferences=("does not establish RH",),
            )
            commit_evidence_meaning(
                self.store,
                record=prepared,
                lease=self.lease,
                actor="coordinating-codex",
            )
            persisted = read_evidence_meaning(self.store, evidence_id=evidence_id)
            inputs.append(
                InterpretedOwnerReference(
                    kind="evidence",
                    identity=evidence_id,
                    revision=persisted.revision,
                    payload_sha256=persisted.payload_digest,
                )
            )

        dependencies = {
            f"evidence:{item.identity}": (item.revision, item.payload_sha256)
            for item in inputs
        }
        derived = prepare_evidence_meaning(
            authority=authority,
            evidence_id="evidence.synthesis.derived",
            statement="Premise A composes with compatibility condition B.",
            exact_scope="the exact stated finite composition",
            strength="rigorous_bounded_result",
            semantic_role="derivation",
            authority_basis="executive synthesis of two exact interpreted meanings",
            sources=(),
            interpreted_inputs=tuple(reversed(inputs)),
            non_inferences=("does not extend beyond the stated finite scope",),
            expected_dependency_heads=dependencies,
        )
        committed = commit_evidence_meaning(
            self.store,
            record=derived,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertFalse(committed.replayed)
        persisted = read_evidence_meaning(
            self.store, evidence_id=derived.evidence_id
        )
        self.assertEqual(persisted.sources, ())
        self.assertEqual(
            persisted.interpreted_inputs,
            tuple(sorted(inputs, key=lambda item: item.identity)),
        )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM evidence_capture_source WHERE evidence_id = ?",
                    (derived.evidence_id,),
                ).fetchone()[0],
                0,
            )

        before_noop = int(self.store.read_metadata()["current_project_commit"])
        no_op = prepare_evidence_meaning(
            authority=authority,
            evidence_id=derived.evidence_id,
            statement="Premise A composes with compatibility condition B.",
            exact_scope="the exact stated finite composition",
            strength="rigorous_bounded_result",
            semantic_role="derivation",
            authority_basis="executive synthesis of two exact interpreted meanings",
            sources=(),
            interpreted_inputs=tuple(inputs),
            non_inferences=("does not extend beyond the stated finite scope",),
            expected_head_revision=persisted.revision,
            expected_head_payload_digest=persisted.payload_digest,
            expected_dependency_heads=dependencies,
        )
        replayed = commit_evidence_meaning(
            self.store,
            record=no_op,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertTrue(replayed.replayed)
        self.assertEqual(
            int(self.store.read_metadata()["current_project_commit"]), before_noop
        )
        self.assertEqual(
            read_evidence_meaning(
                self.store, evidence_id=derived.evidence_id
            ).revision,
            1,
        )

        with self.assertRaisesRegex(ValueError, "at least two distinct"):
            prepare_evidence_meaning(
                authority=authority,
                evidence_id="evidence.synthesis.invalid",
                statement="One premise cannot establish a synthesis.",
                exact_scope="one premise only",
                strength="heuristic",
                semantic_role="derivation",
                authority_basis="invalid synthesis fixture",
                sources=(),
                interpreted_inputs=(inputs[0],),
                non_inferences=("no conclusion",),
            )


if __name__ == "__main__":
    unittest.main()
