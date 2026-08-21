from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for value in (PACKAGE_ROOT, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.mission_executive import (  # noqa: E402
    CheckpointReferenceError,
    assert_executive_epoch_authority_current,
    commit_continuation_checkpoint,
    commit_executive_epoch,
    commit_failed_executive_epoch,
    executive_epoch_record_from_document,
    failed_executive_epoch_record_from_document,
    issue_executive_strategy_decision,
    prepare_checkpoint_reference,
    prepare_continuation_checkpoint,
    prepare_executive_epoch_record,
    prepare_failed_executive_epoch_record,
    read_continuity_entry,
    read_current_executive_epoch_authority,
    reconstruct_mission_frontier,
)
from research_core.mission_model import (  # noqa: E402
    MissionTransitionKind,
    apply_executive_strategy_decision,
    executive_strategy_transition_parameters,
    issue_mission_state_transition,
    validate_mission_bundle,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
)
from research_core_test_support import (  # noqa: E402
    mission_runtime_bootstrap_document,
)


class MissionExecutiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.paths = WorkspacePaths.from_root(
            Path(self.temporary.name) / "mission-workspace"
        )
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        self.store = WorkspaceStore.initialize_mission_runtime(
            self.paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="mission-executive-test",
        )
        self.paths = self.store.paths
        metadata = self.store.read_metadata()
        self.lease = self.store.claim_writer(
            owner="mission-executive-test",
            creation_basis="disposable-gate-a-test",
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
            command_id="mission-executive.bootstrap",
            actor="mission-executive-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        self.cas = EvidenceCAS(self.paths)

    @staticmethod
    def _limits():
        return {
            "allowed_network_scopes": [],
            "allowed_filesystem_scopes": ["disposable_workspace"],
            "allowed_effects": ["noncanonical_research_state"],
        }

    def _prepare_epoch(
        self,
        *,
        epoch_id="epoch.gate-a.1",
        disposition="initial",
        opened_at="2026-08-12T04:00:00Z",
    ):
        return prepare_executive_epoch_record(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            objective="Produce one exact RH-facing discriminator.",
            non_goals=("Do not claim or canonically admit RH.",),
            resource_limits=self._limits(),
            validation_criteria=("Record exact evidence and one objection.",),
            stopping_conditions=("Checkpoint before the elapsed-time cap.",),
            goal_thread_id=f"goal-thread:{epoch_id}",
            opening_disposition=disposition,
            strategy_id="strategy.theta.1",
            opened_at=opened_at,
        )

    def _open_epoch(self):
        record = self._prepare_epoch()
        committed = commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=record,
            lease=self.lease,
            command_id="mission-executive.open.1",
            actor="coordinating-codex",
        )
        self.assertIsNotNone(committed.authority)
        assert committed.authority is not None
        return record, committed

    def _checkpoint_kwargs(
        self,
        authority,
        *,
        authored_at="2026-08-12T05:00:00Z",
    ):
        strategy = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="strategy",
            identity="strategy.theta.1",
        )
        branch = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="branch",
            identity="branch.theta",
        )
        return {
            "store": self.store,
            "cas": self.cas,
            "authority": authority,
            "strategy": {
                "reference": strategy,
                "rationale": "Test the exact transform obstruction first.",
            },
            "rejected_alternatives": (
                {
                    "kind": "unmaterialized_alternative",
                    "description": "blind global search",
                    "reason": "not yet constrained",
                },
            ),
            "branches": (
                {
                    "reference": branch,
                    "posture": "live",
                    "rationale": "Current bounded construction branch.",
                },
            ),
            "strongest_evidence": (),
            "objections": (),
            "failed_mechanisms": (
                {
                    "description": "naive positivity",
                    "reason": "sign changes remain",
                    "reference": None,
                },
            ),
            "proof_obligations": (
                {
                    "obligation": "derive the exact kernel identity",
                    "status": "open",
                    "reference": None,
                },
            ),
            "candidates_and_holds": (),
            "context_and_provenance": (),
            "resource_posture": {"tokens_used": 1_000},
            "stopping_conditions": ("Checkpoint written.",),
            "next_reassessment": {
                "question": "Does the obstruction survive?"
            },
            "unresolved_risks": (),
            "invalidation_conditions": ("Any normalization mismatch.",),
            "terminal_fact": {"status": "checkpointed"},
            "authored_at": authored_at,
        }

    def _checkpoint(self, authority, *, authored_at="2026-08-12T05:00:00Z"):
        return prepare_continuation_checkpoint(
            **self._checkpoint_kwargs(authority, authored_at=authored_at)
        )

    def _commit_ordinary_evidence(
        self,
        *,
        evidence_id: str,
        raw: bytes,
        command_id: str,
        timestamp: str,
        metadata_override=None,
        blob_role_names=("material_output",),
        expected_metadata=None,
    ):
        installed = self.cas.ingest_bytes(
            raw,
            original_name=f"{evidence_id}.txt",
            media_type="text/plain",
            encoding="utf-8",
        )
        blob = replace(
            installed.record,
            availability_state="verified_available",
            first_verified_at=timestamp,
            last_verified_at=timestamp,
        )
        if metadata_override is not None:
            blob = replace(blob, **metadata_override)
        evidence = EvidenceItemRevision(
            evidence_id=evidence_id,
            revision=1,
            subtype="gate_a_fixture",
            subject={
                "project_id": "project.rh",
                "mission_id": "mission.1",
                "fixture": evidence_id,
            },
            exact_scope="disposable Gate A fixture",
            rigor="test_fixture",
            limitations=("not mathematical evidence",),
            non_inferences=("does not establish RH",),
            security_classification="internal",
            retention="disposable",
            blob_roles=tuple(
                (role, blob.sha256) for role in blob_role_names
            ),
            availability_state="verified_available",
        )
        evidence_digest = hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest()
        provenance = {
            "provenance_id": f"provenance:{evidence_id}",
            "evidence_id": evidence_id,
            "evidence_revision": 1,
            "origin": {"source": "gate_a_test"},
            "activity": {"kind": "fixture"},
            "agent": {"id": "test"},
            "tool": {"id": "unittest"},
            "input": {"kind": "bytes"},
            "transformation": {"kind": "none"},
            "custody": {"state": "store_cas_verified"},
        }
        independence = {
            "disclosure_id": f"independence:{evidence_id}",
            "evidence_id": evidence_id,
            "evidence_revision": 1,
            "model": {"role": "fixture"},
            "exposure": {},
            "method": {"kind": "fixture"},
            "sources": [],
            "implementation": {},
            "environment": {"host": "test"},
            "correlation": {"independent_review": False},
        }
        dependency = {
            "kind": "gate_a_fixture_dependency",
            "evidence_id": evidence_id,
            "source": "disposable_test",
        }
        dependency_digest = hashlib.sha256(
            canonical_json_bytes(dependency)
        ).hexdigest()
        dependency_id = f"dependency:{evidence_id}"
        members = (
            ClosureMember(
                "evidence",
                evidence_id,
                1,
                evidence_digest,
                references=(
                    ClosureReference("blob", "blob", blob.sha256),
                    ClosureReference(
                        "provenance", "provenance", provenance["provenance_id"], 1
                    ),
                    ClosureReference(
                        "independence_disclosure",
                        "independence_disclosure",
                        independence["disclosure_id"],
                        1,
                    ),
                    ClosureReference(
                        "dependency", "dependency", dependency_id, 1
                    ),
                ),
            ),
            ClosureMember("blob", blob.sha256, None, blob.sha256),
            ClosureMember(
                "provenance",
                provenance["provenance_id"],
                1,
                hashlib.sha256(canonical_json_bytes(provenance)).hexdigest(),
            ),
            ClosureMember(
                "independence_disclosure",
                independence["disclosure_id"],
                1,
                hashlib.sha256(canonical_json_bytes(independence)).hexdigest(),
            ),
            ClosureMember("dependency", dependency_id, 1, dependency_digest),
        )
        authority = loads_strict_json_object(
            str(self.store.read_metadata()["canonical_authority_json"])
        )
        closure = build_closure_manifest(
            closure_id=f"closure:{evidence_id}",
            root=ClosureReference("evidence", "evidence", evidence_id, 1),
            members=members,
            blobs={blob.sha256: blob},
            cas=self.cas,
            canonical_pre_state=authority,
        )
        metadata = (
            self.store.read_metadata()
            if expected_metadata is None
            else expected_metadata
        )
        return self.store.commit_verified_evidence_revision(
            closure=closure,
            evidence=evidence,
            blobs=(blob,),
            provenance=provenance,
            independence=independence,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=self.lease,
            command_id=command_id,
            actor="gate-a-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )

    def test_new_epoch_has_no_repository_quotas_and_legacy_history_is_readable(
        self,
    ) -> None:
        record = self._prepare_epoch()
        self.assertEqual(record.document["schema_version"], 4)
        for field_name in (
            "token_budget",
            "elapsed_time_seconds",
            "native_subagent_concurrency",
            "formal_attempt_limit",
            "remote_compute_job_limit",
        ):
            self.assertNotIn(field_name, record.document["resource_limits"])

        invalid_v4 = deep_thaw(record.document)
        invalid_v4["resource_limits"]["formal_attempt_limit"] = 0
        with self.assertRaisesRegex(ValueError, "wrong closed shape"):
            executive_epoch_record_from_document(invalid_v4)

        legacy_v3 = deep_thaw(record.document)
        legacy_v3["schema_version"] = 3
        legacy_v3["resource_limits"]["formal_attempt_limit"] = 0
        legacy_v3["resource_limits"]["remote_compute_job_limit"] = 0
        restored_v3 = executive_epoch_record_from_document(legacy_v3)
        self.assertEqual(restored_v3.document["schema_version"], 3)

        legacy_v2 = deep_thaw(legacy_v3)
        legacy_v2["schema_version"] = 2
        legacy_v2["resource_limits"]["elapsed_time_seconds"] = 7_200
        legacy_v2["resource_limits"]["native_subagent_concurrency"] = 3
        restored_v2 = executive_epoch_record_from_document(legacy_v2)
        self.assertEqual(restored_v2.document["schema_version"], 2)

        legacy_v1 = deep_thaw(legacy_v2)
        legacy_v1["schema_version"] = 1
        legacy_v1["resource_limits"]["token_budget"] = 100_000
        restored_v1 = executive_epoch_record_from_document(legacy_v1)
        self.assertEqual(restored_v1.document["schema_version"], 1)
        self.assertEqual(
            restored_v1.document["resource_limits"]["token_budget"],
            100_000,
        )

    def test_epoch_open_is_durable_reissuable_and_exactly_replayable(self) -> None:
        record, first = self._open_epoch()
        self.assertFalse(first.outcome.replayed)
        self.assertEqual(first.entry.evidence_revision, 1)
        self.assertTrue(first.entry.is_current_head)
        self.assertEqual(first.entry.document_sha256, record.digest_sha256)

        replay = commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=record,
            lease=self.lease,
            command_id="mission-executive.open.1",
            actor="coordinating-codex",
        )
        self.assertTrue(replay.outcome.replayed)
        self.assertEqual(replay.outcome.project_commit, first.outcome.project_commit)
        self.assertEqual(replay.outcome.root_digest, first.outcome.root_digest)
        self.assertEqual(replay.entry.document_sha256, record.digest_sha256)

        reopened = WorkspaceStore.open(
            self.paths,
            expected_project_id="project.rh",
            expected_canonical_authority=(
                self.canonical.authority_vector.to_mapping()
            ),
        )
        authority = read_current_executive_epoch_authority(
            reopened,
            cas=EvidenceCAS(self.paths),
            mission_id="mission.1",
        )
        self.assertEqual(authority.executive_epoch_id, "epoch.gate-a.1")
        self.assertEqual(
            authority.entry.evidence_payload_digest,
            first.entry.evidence_payload_digest,
        )

        with self.assertRaises(CommandConflictError):
            commit_executive_epoch(
                self.store,
                cas=self.cas,
                record=record,
                lease=self.lease,
                command_id="mission-executive.open.1",
                actor="another-actor",
            )

    def test_checkpoint_closes_authority_and_successor_reconstructs(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        checkpoint = self._checkpoint(opened.authority)
        closed = commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="mission-executive.checkpoint.1",
            actor="coordinating-codex",
        )
        self.assertEqual(closed.entry.evidence_revision, 2)
        self.assertEqual(closed.entry.entry_kind, "continuation_checkpoint")
        with self.assertRaises(StaleCommandError):
            assert_executive_epoch_authority_current(
                self.store,
                cas=self.cas,
                authority=opened.authority,
            )
        with self.assertRaises(StaleCommandError):
            read_current_executive_epoch_authority(
                self.store,
                cas=self.cas,
                mission_id="mission.1",
            )

        frontier = reconstruct_mission_frontier(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        reopened = WorkspaceStore.open(
            self.paths,
            expected_project_id="project.rh",
            expected_canonical_authority=(
                self.canonical.authority_vector.to_mapping()
            ),
        )
        reconstructed_without_predecessor_objects = reconstruct_mission_frontier(
            reopened,
            cas=EvidenceCAS(self.paths),
            mission_id="mission.1",
        )
        self.assertEqual(
            canonical_json_bytes(frontier),
            canonical_json_bytes(reconstructed_without_predecessor_objects),
        )
        self.assertEqual(
            frontier["current_checkpoint"]["reference"]["digest_sha256"],
            checkpoint.digest_sha256,
        )
        self.assertFalse(frontier["transcript_required"])
        self.assertEqual(frontier["canonical_effect"], "none")
        self.assertEqual(frontier["mathematical_effect"], "none")
        self.assertEqual(frontier["strategy_effect"], "none")
        self.assertEqual(
            frontier["holds"]["blocker_code"],
            "checkpoint_hold_reference_unversioned",
        )
        self.assertNotIn(b"goal-thread:", canonical_json_bytes(frontier))

        successor = self._prepare_epoch(
            epoch_id="epoch.gate-a.2",
            disposition="undecided",
            opened_at="2026-08-12T06:00:00Z",
        )
        self.assertEqual(successor.document["opening_disposition"], "undecided")
        self.assertEqual(successor.document["continuity_revision"], 3)
        self.assertEqual(
            successor.document["predecessor_checkpoint"]["document_sha256"],
            checkpoint.digest_sha256,
        )
        successor_commit = commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=successor,
            lease=self.lease,
            command_id="mission-executive.open.2",
            actor="fresh-coordinating-codex",
        )
        self.assertEqual(successor_commit.entry.evidence_revision, 3)
        self.assertEqual(
            successor_commit.authority.executive_epoch_id,  # type: ignore[union-attr]
            "epoch.gate-a.2",
        )
        historical = read_continuity_entry(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            revision=2,
        )
        self.assertFalse(historical.is_current_head)
        self.assertEqual(historical.document_sha256, checkpoint.digest_sha256)
        successor_frontier = reconstruct_mission_frontier(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        self.assertEqual(
            successor_frontier["current_checkpoint"]["reference"]["head_role"],
            "historical",
        )

    def test_second_open_without_checkpoint_fails_closed(self) -> None:
        self._open_epoch()
        with self.assertRaises(StaleCommandError):
            self._prepare_epoch(
                epoch_id="epoch.illegal-overlap",
                disposition="adopt",
            )

    def test_initial_epoch_cannot_open_with_undecided_disposition(self) -> None:
        with self.assertRaises(ValueError):
            self._prepare_epoch(disposition="undecided")

    def test_failed_epoch_is_terminal_not_checkpoint_and_successor_reconstructs(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        failed = prepare_failed_executive_epoch_record(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            failure_stage="checkpoint",
            failure_reason="the Executive failed before producing a valid checkpoint",
            committed_material_references=(),
            correction_eligible=True,
            failed_at="2026-08-12T04:45:00Z",
        )
        closed = commit_failed_executive_epoch(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            record=failed,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertEqual(closed.entry.entry_kind, "failed_executive_epoch")
        self.assertIsNone(closed.authority)
        frontier = reconstruct_mission_frontier(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        self.assertIsNone(frontier["current_checkpoint"])
        self.assertNotIn(
            "qualification_consequence",
            frontier["failed_epoch_interval"]["document"],
        )

        legacy_document = deep_thaw(failed.document)
        legacy_document["schema_version"] = 1
        legacy_document["qualification_consequence"] = "epoch_not_checkpointed"
        legacy = failed_executive_epoch_record_from_document(legacy_document)
        self.assertEqual(legacy.document["schema_version"], 1)

        successor = self._prepare_epoch(
            epoch_id="epoch.after-failure",
            disposition="undecided",
            opened_at="2026-08-12T04:46:00Z",
        )
        self.assertEqual(successor.document["opening_disposition"], "undecided")
        self.assertEqual(
            successor.document["predecessor_checkpoint"]["entry_kind"],
            "failed_executive_epoch",
        )
        successor_commit = commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=successor,
            lease=self.lease,
            command_id="mission-executive.open.after-failure",
            actor="coordinating-codex",
        )
        self.assertIsNotNone(successor_commit.authority)
        reconstructed = reconstruct_mission_frontier(
            self.store, cas=self.cas, mission_id="mission.1"
        )
        self.assertIsNone(reconstructed["current_checkpoint"])
        self.assertEqual(
            reconstructed["failed_epoch_interval"]["document"]["executive_epoch_id"],
            "epoch.gate-a.1",
        )

    def test_only_current_executive_epoch_can_revise_strategy(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        snapshot = self.store.read_mission_runtime_snapshot()
        strategy = next(
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["strategy_id"] == "strategy.theta.1"
        )
        branch = next(
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] == strategy["branch_id"]
        )
        capsule = deep_thaw(strategy["decision_capsule"])
        decision = issue_executive_strategy_decision(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            target_strategy_id=strategy["strategy_id"],
            expected_strategy_revision=strategy["revision"],
            expected_branch_revision=branch["revision"],
            attention_state="active",
            decision_capsule=capsule,
            issued_at="2026-08-12T04:15:00Z",
        )
        revised = apply_executive_strategy_decision(
            snapshot.mission_bundle,
            decision,
        )
        self.assertTrue(revised.ok, revised.failure)
        assert revised.value is not None
        parameters = executive_strategy_transition_parameters(decision)
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            revised.value,
            transition_kind=MissionTransitionKind.REVISE_STRATEGY,
            parameters=parameters,
            executive_strategy_decision=decision,
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        outcome = self.store.apply_mission_state_transition(
            issued.value,
            snapshot=snapshot,
            lease=self.lease,
            command_id="mission-executive.strategy.1",
            actor="coordinating-codex",
        )
        self.assertFalse(outcome.replayed)
        current = self.store.read_mission_runtime_snapshot().mission_bundle
        current_strategy = next(
            item
            for item in current.document["strategies"]
            if item["strategy_id"] == "strategy.theta.1"
        )
        self.assertEqual(current_strategy["revision"], 2)
        with self.assertRaises(StaleCommandError):
            assert_executive_epoch_authority_current(
                self.store,
                cas=self.cas,
                authority=opened.authority,
            )
        reissued = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        self.assertEqual(reissued.executive_epoch_id, opened.authority.executive_epoch_id)
        self.assertNotEqual(reissued.authority_sha256, opened.authority.authority_sha256)

    def test_checkpoint_references_reject_tampered_unknown_foreign_and_implicit(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None

        cases = (
            ("digest_sha256", "0" * 64, "checkpoint_reference_digest_mismatch"),
            ("digest_sha256", "not-a-digest", "checkpoint_reference_shape_invalid"),
            ("identity", "strategy.unknown", "checkpoint_reference_unknown"),
            ("identity", "strategy identity malformed", "checkpoint_reference_unknown"),
            ("owner", "evidence_store", "checkpoint_reference_owner_mismatch"),
            ("project_id", "project.foreign", "checkpoint_reference_foreign"),
            ("root_identity", "foreign-root", "checkpoint_reference_foreign"),
            ("head_role", "historical", "checkpoint_reference_role_mismatch"),
        )
        for field_name, replacement, expected_code in cases:
            with self.subTest(field_name=field_name):
                kwargs = self._checkpoint_kwargs(opened.authority)
                strategy = deep_thaw(kwargs["strategy"])
                strategy["reference"][field_name] = replacement
                kwargs["strategy"] = strategy
                with self.assertRaises(CheckpointReferenceError) as raised:
                    prepare_continuation_checkpoint(**kwargs)
                self.assertEqual(raised.exception.code, expected_code)

        implicit = self._checkpoint_kwargs(opened.authority)
        implicit["next_reassessment"] = {
            "branch_id": "branch.theta",
            "question": "This structured citation lacks an exact reference.",
        }
        with self.assertRaises(CheckpointReferenceError) as raised:
            prepare_continuation_checkpoint(**implicit)
        self.assertEqual(
            raised.exception.code,
            "checkpoint_reference_shape_invalid",
        )

        unaudited_exact = self._checkpoint_kwargs(opened.authority)
        unaudited_exact["next_reassessment"] = {
            "question": "This exact citation is in an unaudited open field.",
            "reference": unaudited_exact["strategy"]["reference"],
        }
        with self.assertRaises(CheckpointReferenceError) as raised:
            prepare_continuation_checkpoint(**unaudited_exact)
        self.assertEqual(
            raised.exception.code,
            "checkpoint_reference_shape_invalid",
        )

    def test_checkpoint_current_and_historical_roles_are_exact(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        once_current = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="strategy",
            identity="strategy.theta.1",
            revision=1,
        )
        self.assertEqual(once_current["head_role"], "current")

        snapshot = self.store.read_mission_runtime_snapshot()
        strategy = next(
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["strategy_id"] == "strategy.theta.1"
        )
        branch = next(
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] == strategy["branch_id"]
        )
        decision = issue_executive_strategy_decision(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            target_strategy_id=strategy["strategy_id"],
            expected_strategy_revision=strategy["revision"],
            expected_branch_revision=branch["revision"],
            attention_state="active",
            decision_capsule=deep_thaw(strategy["decision_capsule"]),
            issued_at="2026-08-12T04:20:00Z",
        )
        revised = apply_executive_strategy_decision(snapshot.mission_bundle, decision)
        self.assertTrue(revised.ok, revised.failure)
        assert revised.value is not None
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            revised.value,
            transition_kind=MissionTransitionKind.REVISE_STRATEGY,
            parameters=executive_strategy_transition_parameters(decision),
            executive_strategy_decision=decision,
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        self.store.apply_mission_state_transition(
            issued.value,
            snapshot=snapshot,
            lease=self.lease,
            command_id="mission-executive.strategy.reference-roles",
            actor="coordinating-codex",
        )
        reissued = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )

        stale_claim = self._checkpoint_kwargs(reissued)
        stale_claim["rejected_alternatives"] = (
            {
                "kind": "referenced_strategy",
                "reference": once_current,
                "reason": "Former strategy head.",
            },
        )
        with self.assertRaises(CheckpointReferenceError) as raised:
            prepare_continuation_checkpoint(**stale_claim)
        self.assertEqual(
            raised.exception.code,
            "checkpoint_reference_role_mismatch",
        )

        historical = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="strategy",
            identity="strategy.theta.1",
            revision=1,
        )
        self.assertEqual(historical["head_role"], "historical")
        valid = self._checkpoint_kwargs(reissued)
        valid["rejected_alternatives"] = (
            {
                "kind": "referenced_strategy",
                "reference": historical,
                "reason": "Superseded by the exact current revision.",
            },
        )
        checkpoint = prepare_continuation_checkpoint(**valid)
        self.assertEqual(
            checkpoint.document["rejected_alternatives"][0]["reference"][
                "head_role"
            ],
            "historical",
        )

    def test_checkpoint_hold_reference_fails_with_stable_unversioned_blocker(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        kwargs = self._checkpoint_kwargs(opened.authority)
        kwargs["candidates_and_holds"] = (
            {
                "kind": "hold",
                "reference": {
                    "kind": "hold",
                    "owner": "unversioned_hold",
                    "project_id": "project.rh",
                    "root_identity": self.store.paths.root_identity,
                    "identity": "hold.synthetic",
                    "revision": 1,
                    "digest_sha256": "0" * 64,
                    "head_role": "current",
                },
                "posture": "blocking",
            },
        )
        with self.assertRaises(CheckpointReferenceError) as raised:
            prepare_continuation_checkpoint(**kwargs)
        self.assertEqual(
            raised.exception.code,
            "checkpoint_hold_reference_unversioned",
        )

    def test_checkpoint_and_reconstruction_bind_exact_mission_evidence(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        self._commit_ordinary_evidence(
            evidence_id="evidence.mission-bound.1",
            raw=b"one exact noncanonical Mission result",
            command_id="evidence.mission-bound.1",
            timestamp="2026-08-12T04:30:00Z",
        )
        authority = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        reference = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="evidence",
            identity="evidence.mission-bound.1",
            revision=1,
        )
        kwargs = self._checkpoint_kwargs(authority)
        kwargs["strongest_evidence"] = (
            {
                "reference": reference,
                "significance": "Exact bytes constrain the next reassessment.",
            },
        )
        checkpoint = prepare_continuation_checkpoint(**kwargs)
        commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="mission-executive.checkpoint.evidence",
            actor="coordinating-codex",
        )
        frontier = reconstruct_mission_frontier(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        self.assertEqual(len(frontier["evidence"]), 1)
        self.assertEqual(
            frontier["evidence"][0]["reference"]["digest_sha256"],
            reference["digest_sha256"],
        )
        self.assertEqual(
            frontier["evidence"][0]["observed_head_role"],
            "current",
        )

    def test_unrelated_commit_requires_authority_reissue_but_epoch_survives(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        self._commit_ordinary_evidence(
            evidence_id="evidence.unrelated.1",
            raw=b"unrelated fixture",
            command_id="evidence.unrelated.1",
            timestamp="2026-08-12T04:10:00Z",
        )
        current_entry = read_continuity_entry(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        self.assertEqual(current_entry.entry_kind, "executive_epoch")
        self.assertTrue(current_entry.is_current_head)
        with self.assertRaises(StaleCommandError):
            assert_executive_epoch_authority_current(
                self.store,
                cas=self.cas,
                authority=opened.authority,
            )
        reissued = read_current_executive_epoch_authority(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
        )
        self.assertEqual(reissued.executive_epoch_id, opened.authority.executive_epoch_id)
        self.assertNotEqual(reissued.authority_sha256, opened.authority.authority_sha256)

    def test_checkpoint_replay_returns_original_sealed_envelope(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        checkpoint = self._checkpoint(opened.authority)
        first = commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="mission-executive.checkpoint.replay",
            actor="coordinating-codex",
        )
        replay = commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="mission-executive.checkpoint.replay",
            actor="coordinating-codex",
        )
        self.assertTrue(replay.outcome.replayed)
        self.assertEqual(replay.outcome.project_commit, first.outcome.project_commit)
        self.assertEqual(replay.outcome.root_digest, first.outcome.root_digest)
        self.assertEqual(replay.entry.document_sha256, checkpoint.digest_sha256)

    def test_successor_stop_is_durable_and_issues_no_authority(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        checkpoint = self._checkpoint(opened.authority)
        commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="mission-executive.checkpoint.stop",
            actor="coordinating-codex",
        )
        stop = self._prepare_epoch(
            epoch_id="epoch.gate-a.stop",
            disposition="stop",
            opened_at="2026-08-12T06:00:00Z",
        )
        stopped = commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=stop,
            lease=self.lease,
            command_id="mission-executive.stop",
            actor="fresh-coordinating-codex",
        )
        self.assertIsNone(stopped.authority)
        self.assertEqual(stopped.entry.record.document["opening_disposition"], "stop")
        with self.assertRaises(StaleCommandError):
            read_current_executive_epoch_authority(
                self.store,
                cas=self.cas,
                mission_id="mission.1",
            )

    def test_foreign_and_tampered_authority_fail_closed(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        foreign_root = Path(self.temporary.name) / "foreign-workspace"
        foreign_store = WorkspaceStore.initialize_mission_runtime(
            WorkspacePaths.from_root(foreign_root),
            project_id="project.foreign",
            canonical_snapshot=self.canonical,
            actor="foreign-test",
        )
        with self.assertRaises((StaleCommandError, WorkspaceIntegrityError)):
            assert_executive_epoch_authority_current(
                foreign_store,
                cas=EvidenceCAS(foreign_store.paths),
                authority=opened.authority,
            )
        with self.assertRaises(ValueError):
            replace(
                opened.authority,
                mission_bundle_sha256="0" * 64,
            )

    def test_blob_identity_reuse_is_exact_and_metadata_mismatch_rejected(self) -> None:
        first = self._commit_ordinary_evidence(
            evidence_id="evidence.reuse.1",
            raw=b"identical immutable bytes",
            command_id="evidence.reuse.1",
            timestamp="2026-08-12T04:20:00Z",
        )
        before_second = self.store.read_metadata()
        second = self._commit_ordinary_evidence(
            evidence_id="evidence.reuse.2",
            raw=b"identical immutable bytes",
            command_id="evidence.reuse.2",
            timestamp="2026-08-12T04:20:00Z",
            expected_metadata=before_second,
        )
        self.assertFalse(first.replayed)
        self.assertFalse(second.replayed)
        replay = self._commit_ordinary_evidence(
            evidence_id="evidence.reuse.2",
            raw=b"identical immutable bytes",
            command_id="evidence.reuse.2",
            timestamp="2026-08-12T04:20:00Z",
            expected_metadata=before_second,
        )
        self.assertTrue(replay.replayed)
        multi_role = self._commit_ordinary_evidence(
            evidence_id="evidence.reuse.multi-role",
            raw=b"identical immutable bytes",
            command_id="evidence.reuse.multi-role",
            timestamp="2026-08-12T04:20:00Z",
            blob_role_names=(
                "native_evidence_record",
                "delegation_assignment",
                "material_output",
            ),
        )
        self.assertFalse(multi_role.replayed)
        with self.assertRaises(StaleCommandError):
            self._commit_ordinary_evidence(
                evidence_id="evidence.reuse.bad",
                raw=b"identical immutable bytes",
                command_id="evidence.reuse.bad",
                timestamp="2026-08-12T04:20:00Z",
                metadata_override={"media_type": "application/octet-stream"},
            )

    def test_integrity_passes_after_epoch_checkpoint_and_reconstruction(self) -> None:
        _record, opened = self._open_epoch()
        assert opened.authority is not None
        checkpoint = self._checkpoint(opened.authority)
        commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=opened.authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="mission-executive.checkpoint.integrity",
            actor="coordinating-codex",
        )
        successor = self._prepare_epoch(
            epoch_id="epoch.gate-a.integrity.2",
            disposition="revise",
            opened_at="2026-08-12T06:00:00Z",
        )
        commit_executive_epoch(
            self.store,
            cas=self.cas,
            record=successor,
            lease=self.lease,
            command_id="mission-executive.integrity.open.2",
            actor="fresh-coordinating-codex",
        )
        report = self.store.verify_integrity()
        self.assertEqual(report.current_project_commit, self.store.read_metadata()["current_project_commit"])


if __name__ == "__main__":
    unittest.main()
