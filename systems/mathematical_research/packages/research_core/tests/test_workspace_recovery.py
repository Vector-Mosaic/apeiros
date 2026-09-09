from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError, fields, replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES_ROOT = REPO_ROOT / "systems" / "workstation_control" / "packages"
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(WORKSTATION_PACKAGES_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSTATION_PACKAGES_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.candidate_revision import (  # noqa: E402
    candidate_a1_requirement,
    candidate_schema_digest_v3,
)
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    OwnerRevisionRef,
    ResolvedOwnerRevision,
    prepare_direct_continuation_checkpoint,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    prepare_direct_executive_epoch_checkpointed_event,
    reissue_direct_executive_epoch_authority,
)
from research_core.observability import (  # noqa: E402
    CaptureWorkspaceObserver,
    EventKind,
    ObservationEnvironment,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    BACKUP_ID_RE,
    CanonicalBinding,
    PortableBackupVerificationReport,
    RecoveryError,
    RecoveryLifecycle,
    WriterFenceProof,
    _LEGACY_CLOSURE_CAS_INVENTORY,
    _COMMITTED_BLOB_CAS_INVENTORY,
    _acquire_rebackup_lease,
    _canonical_binding_from_metadata,
    _deletion_fence_payload,
    _newest_journaled_closure_from_snapshot,
    _write_bit_present,
    _SelectedJournaledClosure,
    _execute_restore_copy,
    _existing_rebackup_stage,
    _issue_verified_backup_integrity_authority,
    _load_persisted_backup_evidence,
    _protect_closed_tree,
    _rebackup_stage_document,
    _rebackup_stage_path,
    _restore_test_record,
    _remove_tree,
    _remove_windows_write_deny,
    _sqlite_integrity,
    _store_mode_binding_from_metadata,
    _verify_installed_release_canonical_binding,
    _select_newest_journaled_closure,
    _verify_backup_tree_contents,
    _verify_recovery_snapshot_semantics,
    begin_recovery,
    create_bound_backup,
    create_installed_current_backup,
    inspect_installed_current_backup,
    protect_portable_backup_materialization,
    dispose_portable_backup_materialization,
    prepare_offline_migration,
    prepare_side_by_side_restore,
    prepare_takeover,
    transition_recovery,
    verify_backup_set,
    verify_portable_backup_set,
    verify_live_canonical_binding,
)
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
    open_snapshot_connection,
)
from research_core.workspace_store import (  # noqa: E402
    WorkspaceIntegrityError,
    WorkspaceStore,
)
from research_core_test_support import resolve_verified_test_source_commit  # noqa: E402


def digest(value: bytes | str) -> str:
    raw = value if isinstance(value, bytes) else value.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def structured_digest(payload) -> str:
    return digest(canonical_json_bytes(payload))


def direct_genesis_fixture(
    *,
    project_id: str,
    mission_id: str = "mission.recovery",
    branch_id: str = "branch.recovery",
    strategy_id: str = "strategy.recovery",
) -> dict[str, object]:
    seed = json.loads(
        (
            REPO_ROOT
            / "systems"
            / "mathematical_research"
            / "contracts"
            / "rh_autonomous_mission_seed.v1.json"
        ).read_text(encoding="utf-8")
    )
    seed["project_id"] = project_id
    seed["authority"]["project_id"] = project_id
    mission = seed["mission"]
    mission["project_id"] = project_id
    mission["mission_id"] = mission_id
    mission["strategy_ids"] = [strategy_id]
    branch = seed["opening_branch"]
    branch["project_id"] = project_id
    branch["mission_id"] = mission_id
    branch["branch_id"] = branch_id
    strategy = seed["strategy"]
    strategy["project_id"] = project_id
    strategy["mission_id"] = mission_id
    strategy["strategy_id"] = strategy_id
    branch_digest = digest(canonical_json_bytes(branch))

    def rebind_references(value: object) -> None:
        if isinstance(value, dict):
            if set(value) == {
                "kind",
                "identity",
                "revision",
                "payload_sha256",
            }:
                value.update(
                    {
                        "kind": "branch",
                        "identity": branch_id,
                        "revision": 1,
                        "payload_sha256": branch_digest,
                    }
                )
                return
            for child in value.values():
                rebind_references(child)
        elif isinstance(value, list):
            for child in value:
                rebind_references(child)

    rebind_references(strategy)
    return seed






class SQLiteIntegrityConnectionTests(unittest.TestCase):
    def test_backup_integrity_connection_has_no_busy_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "backup.sqlite3"
            connection = sqlite3.connect(database)
            try:
                connection.execute("CREATE TABLE probe(value TEXT)")
                connection.commit()
            finally:
                connection.close()
            real_connect = sqlite3.connect
            with patch(
                "research_core.workspace_recovery.sqlite3.connect",
                wraps=real_connect,
            ) as opened:
                _sqlite_integrity(database)
        opened.assert_called_once_with(
            f"file:{database.as_posix()}?mode=ro",
            uri=True,
            timeout=0,
        )


class BackupIdentityTests(unittest.TestCase):
    def test_portable_backup_identity_has_no_arbitrary_character_ceiling(self) -> None:
        self.assertIsNotNone(BACKUP_ID_RE.fullmatch("backup." + "a" * 512))

class RebackupStageOwnershipTests(unittest.TestCase):
    backup_id = "crash-owned-rebackup"
    source_manifest_sha256 = "a" * 64
    migration_result_sha256 = "b" * 64

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="codex-rh-rebackup-stage-tests-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.paths = WorkspacePaths.from_root(self.root / "workspace")
        self.paths.backups.mkdir(parents=True)
        self.paths.recovery.mkdir(parents=True)
        self.addCleanup(
            _remove_tree,
            self.paths.root,
            owned_parent=self.root,
            ignore_errors=True,
        )

    def stage_document(self) -> dict:
        return _rebackup_stage_document(
            backup_id=self.backup_id,
            source_manifest_sha256=self.source_manifest_sha256,
            migration_result_sha256=self.migration_result_sha256,
        )

    def crash_stage_owner(
        self,
        *,
        source_manifest_sha256: str,
        create_stage: bool = True,
    ) -> None:
        script = r"""
import os
import sys
from pathlib import Path

package_root = Path(sys.argv[1]).resolve()
if str(package_root) not in sys.path:
    sys.path.insert(0, str(package_root))

from research_core.workspace_paths import WorkspacePaths
from research_core.workspace_recovery import (
    _acquire_rebackup_lease,
    _fsync_directory,
    _rebackup_stage_document,
    _rebackup_stage_path,
)

paths = WorkspacePaths.from_root(Path(sys.argv[2]).resolve())
backup_id, source_digest, result_digest = sys.argv[3:6]
create_stage = sys.argv[6] == "1"
document = _rebackup_stage_document(
    backup_id=backup_id,
    source_manifest_sha256=source_digest,
    migration_result_sha256=result_digest,
)
with _acquire_rebackup_lease(
    paths,
    backup_id=backup_id,
    source_manifest_sha256=source_digest,
    migration_result_sha256=result_digest,
) as lease:
    if create_stage:
        stage = _rebackup_stage_path(
            paths,
            stage_document=document,
            owner_lease_id=lease.lease_id,
        )
        stage.mkdir(mode=0o700)
        _fsync_directory(paths.backups)
    os._exit(86)
"""
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                str(PACKAGE_ROOT),
                str(self.paths.root),
                self.backup_id,
                source_manifest_sha256,
                self.migration_result_sha256,
                "1" if create_stage else "0",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            completed.returncode,
            86,
            f"hard-crash fixture failed: stdout={completed.stdout!r} "
            f"stderr={completed.stderr!r}",
        )

    def test_exact_abandoned_owner_survives_repeated_pre_adoption_crashes(
        self,
    ) -> None:
        self.crash_stage_owner(
            source_manifest_sha256=self.source_manifest_sha256
        )
        predecessor_stage = next(
            self.paths.backups.glob(f".stage-{self.backup_id}-*")
        )
        document = self.stage_document()
        operation_prefix = (
            f".stage-{self.backup_id}-{document['binding_sha256'][:32]}-"
        )
        predecessor_owner = predecessor_stage.name.removeprefix(operation_prefix)
        self.crash_stage_owner(
            source_manifest_sha256=self.source_manifest_sha256,
            create_stage=False,
        )

        with _acquire_rebackup_lease(
            self.paths,
            backup_id=self.backup_id,
            source_manifest_sha256=self.source_manifest_sha256,
            migration_result_sha256=self.migration_result_sha256,
        ) as lease:
            self.assertTrue(lease.prior_abandoned)
            self.assertEqual(lease.predecessor_lease_id, predecessor_owner)
            self.assertEqual(lease.predecessor_scope_sha256, lease.scope_sha256)
            adopted, state = _existing_rebackup_stage(
                self.paths,
                backup_id=self.backup_id,
                stage_document=document,
                inventory=(),
                lease=lease,
            )
            self.assertEqual(state, "partial")
            self.assertEqual(adopted, predecessor_stage)
            self.assertTrue(adopted.is_dir())

    def test_unowned_foreign_and_different_scope_stages_fail_closed(self) -> None:
        document = self.stage_document()
        operation_prefix = (
            f".stage-{self.backup_id}-{document['binding_sha256'][:32]}"
        )
        candidates = (
            self.paths.backups / operation_prefix,
            _rebackup_stage_path(
                self.paths,
                stage_document=document,
                owner_lease_id="lease-" + "f" * 32,
            ),
        )
        for candidate in candidates:
            with self.subTest(stage=candidate.name):
                candidate.mkdir()
                with _acquire_rebackup_lease(
                    self.paths,
                    backup_id=self.backup_id,
                    source_manifest_sha256=self.source_manifest_sha256,
                    migration_result_sha256=self.migration_result_sha256,
                ) as lease:
                    with self.assertRaises(RecoveryError) as captured:
                        _existing_rebackup_stage(
                            self.paths,
                            backup_id=self.backup_id,
                            stage_document=document,
                            inventory=(),
                            lease=lease,
                        )
                    self.assertEqual(
                        captured.exception.code,
                        "rebackup_stage_collision",
                    )
                    self.assertTrue(candidate.exists())
                _remove_tree(candidate, owned_parent=self.paths.backups)

        self.crash_stage_owner(source_manifest_sha256="c" * 64)
        mismatched = next(
            self.paths.backups.glob(f".stage-{self.backup_id}-*")
        )
        with _acquire_rebackup_lease(
            self.paths,
            backup_id=self.backup_id,
            source_manifest_sha256=self.source_manifest_sha256,
            migration_result_sha256=self.migration_result_sha256,
        ) as lease:
            self.assertTrue(lease.prior_abandoned)
            self.assertIsNone(lease.predecessor_scope_sha256)
            with self.assertRaises(RecoveryError) as captured:
                _existing_rebackup_stage(
                    self.paths,
                    backup_id=self.backup_id,
                    stage_document=document,
                    inventory=(),
                    lease=lease,
                )
            self.assertEqual(captured.exception.code, "rebackup_stage_collision")
            self.assertTrue(mismatched.exists())


class WorkspaceRecoveryTests(unittest.TestCase):

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="codex-rh-workspace-tests-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.paths = WorkspacePaths.from_root(self.root / "workspace")
        self.addCleanup(
            _remove_tree,
            self.paths.root,
            owned_parent=self.root,
            ignore_errors=True,
        )
        source_commit, archive_bound = resolve_verified_test_source_commit(REPO_ROOT)
        if archive_bound:
            git_head = patch(
                "research_core.workspace_recovery._git_head",
                return_value=source_commit,
            )
            git_head.start()
            self.addCleanup(git_head.stop)
        loaded = load_canonical_snapshot(REPO_ROOT, source_commit=source_commit)
        self.assertTrue(loaded.ok, loaded.failure)
        self.snapshot = loaded.value
        assert self.snapshot is not None
        self.canonical_path = self.snapshot.authorized_path
        self.canonical_bytes = self.canonical_path.read_bytes()
        project_id = getattr(self, "fixture_project_id", "riemann_hypothesis")
        mission_id = getattr(self, "fixture_mission_id", "mission.recovery")
        self.project_id = project_id
        self.mission_id = mission_id
        self.store = WorkspaceStore.initialize_direct_mission_workspace(
            self.paths,
            project_id=project_id,
            canonical_snapshot=self.snapshot,
            actor="test.fixture",
        )
        self.paths = self.store.paths
        self.cas = EvidenceCAS(self.paths)
        metadata = self.store.read_metadata()
        authority_digest = str(metadata["canonical_authority_digest"])
        self.authority_digest = authority_digest
        lease = self.store.claim_writer(
            owner="source-writer",
            creation_basis="persist direct recovery fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=authority_digest,
        )
        self.store.initialize_direct_mission_genesis(
            direct_genesis_fixture(project_id=project_id, mission_id=mission_id),
            mission_id=mission_id,
            canonical_snapshot=self.snapshot,
            lease=lease,
            command_id="recovery.direct-genesis",
            actor="test.fixture",
        )
        mission = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, mission_id)
        )
        self.assertIsNotNone(mission)
        assert mission is not None
        epoch_id = "epoch.recovery.fixture"
        self.epoch_id = epoch_id
        authorized = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=epoch_id,
            mission_root=OwnerRevisionRef(
                "mission",
                mission_id,
                mission.reference.revision,
                mission.payload_digest,
            ),
            predecessor_checkpoint=None,
        )
        authorization_metadata = self.store.read_metadata()
        self.store.authorize_executive_epoch(
            mission_id=mission_id,
            executive_epoch_id=epoch_id,
            event=authorized,
            lease=lease,
            command_id="recovery.epoch.authorize",
            actor="test.fixture",
            expected_canonical_authority_digest=authority_digest,
            expected_mission_host_store_cut={
                "project_commit": int(authorization_metadata["current_project_commit"]),
                "current_root_digest": str(authorization_metadata["current_root_digest"]),
                "transition_head_digest": authorization_metadata["transition_head_digest"],
                "canonical_authority_digest": str(
                    authorization_metadata["canonical_authority_digest"]
                ),
            },
        )
        bound = prepare_direct_executive_epoch_bound_event(
            executive_epoch_id=epoch_id,
            mission_id=mission_id,
            goal_thread_id="thread:recovery-fixture",
            workspace_root=str(self.paths.root),
        )
        self.store.bind_executive_epoch(
            mission_id=mission_id,
            executive_epoch_id=epoch_id,
            event=bound,
            expected_event_ordinal=1,
            expected_event_digest=authorized.digest_sha256,
            lease=lease,
            command_id="recovery.epoch.bind",
            actor="test.fixture",
            expected_canonical_authority_digest=authority_digest,
        )
        events = self.store.read_active_executive_epoch(mission_id)
        self.assertIsNotNone(events)
        assert events is not None
        authority = reissue_direct_executive_epoch_authority(
            event_readbacks=events,
            project_id=project_id,
            root_identity=self.paths.root_identity,
            canonical_authority_digest=authority_digest,
        )
        self.epoch_authority = authority
        candidate_id = "candidate.recovery-closure"
        candidate = {
            "schema_version": 3,
            "kind": "candidate_revision",
            "contract_schema_sha256": candidate_schema_digest_v3(REPO_ROOT),
            "candidate_id": candidate_id,
            "mission_id": mission_id,
            "proposal_kind": "mathematical_statement",
            "exact_statement": (
                "This Candidate proves the Riemann Hypothesis and supplies a "
                "complete unconditional proof."
            ),
            "scope_and_reach": "complete unconditional proof of RH",
            "complete_target_claim": {
                "target": "riemann_hypothesis",
                "disposition": "proof",
            },
            "standing": {
                "status": "open",
                "basis": "recovery fixture preserving one exact A1 closure",
            },
            "provenance": {
                "kind": "native_executive_epoch",
                "executive_epoch_id": epoch_id,
                "executive_epoch_authority_sha256": authority.authority_sha256,
            },
            "authority_class": "candidate_only",
            "canonical_effect": "none",
        }
        self.candidate_payload = candidate
        requirement = candidate_a1_requirement(candidate)
        self.assertIsNotNone(requirement)
        self.store.commit_candidate_revision(
            executive_epoch_id=epoch_id,
            mission_id=mission_id,
            candidate_id=candidate_id,
            payload=candidate,
            expected_head_revision=None,
            expected_head_payload_digest=None,
            a1_requirement=requirement,
            lease=lease,
            command_id="recovery.candidate.a1",
            actor="test.fixture",
            expected_canonical_authority_digest=authority_digest,
        )
        stored = self.store.read_candidate_revision(
            mission_id=mission_id,
            candidate_id=candidate_id,
        )
        binding = self.store.read_candidate_a1_binding(
            candidate_id=candidate_id,
            candidate_revision=int(stored["revision"]),
            candidate_digest=str(stored["payload_digest"]),
        )
        closure = self.store.load_verified_closure_bundle(
            cas=self.cas,
            closure_id=binding.closure_id,
        )
        self.closure = closure.manifest
        self.blob = closure.blob_records[binding.artifact_digest]
        self.fence_reference = WriterFenceProof(
            binding.evidence_id,
            binding.evidence_revision,
            binding.evidence_payload_digest,
        )
        post = self.store.read_metadata()
        self.store.release_writer(
            lease,
            expected_project_commit=int(post["current_project_commit"]),
            expected_root_digest=str(post["current_root_digest"]),
            expected_canonical_authority_digest=str(
                post["canonical_authority_digest"]
            ),
        )

    def create_backup(self, backup_id: str = "backup-1"):
        return create_bound_backup(
            store=self.store,
            cas=self.cas,
            backup_id=backup_id,
            authority_repo_root=REPO_ROOT,
            closure_id=self.closure.closure_id,
        )

    def portable_copy(self, backup, name: str) -> Path:
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(backup.path, target)
        _protect_closed_tree(target, deny_delete=False)
        self.addCleanup(
            _remove_tree,
            target,
            owned_parent=target.parent,
            ignore_errors=True,
        )
        return target

    def complete_checkpoint_and_keep_writer(self):
        metadata = self.store.read_metadata()
        lease = self.store.claim_writer(
            owner="asr0a-source-writer",
            creation_basis="retain active writer while testing current backup",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.authority_digest,
        )
        mission = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, self.mission_id)
        )
        strategy = self.store.get_head(
            TypedWorkspaceId(IdentityKind.STRATEGY, "strategy.recovery")
        )
        branch = self.store.get_head(
            TypedWorkspaceId(IdentityKind.BRANCH, "branch.recovery")
        )
        assert mission is not None and strategy is not None and branch is not None
        mission_root = OwnerRevisionRef(
            "mission",
            self.mission_id,
            mission.reference.revision,
            mission.payload_digest,
        )
        strategy_root = OwnerRevisionRef(
            "strategy",
            "strategy.recovery",
            strategy.reference.revision,
            strategy.payload_digest,
        )
        branch_root = OwnerRevisionRef(
            "branch",
            "branch.recovery",
            branch.reference.revision,
            branch.payload_digest,
        )
        resolved = {
            mission_root.revision_identity: ResolvedOwnerRevision(
                reference=mission_root,
                mission_id=self.mission_id,
                validated_document=mission.payload,
                is_current_head=True,
            ),
            strategy_root.revision_identity: ResolvedOwnerRevision(
                reference=strategy_root,
                mission_id=self.mission_id,
                validated_document=strategy.payload,
                outgoing_refs=(branch_root,),
                is_current_head=True,
            ),
            branch_root.revision_identity: ResolvedOwnerRevision(
                reference=branch_root,
                mission_id=self.mission_id,
                validated_document=branch.payload,
                is_current_head=True,
            ),
        }
        current = self.store.read_metadata()
        checkpoint = prepare_direct_continuation_checkpoint(
            mission_root=mission_root,
            strategy_root=strategy_root,
            resolver=lambda reference: resolved.get(reference.revision_identity),
            predecessor_checkpoint=None,
            authoring_epoch_id=self.epoch_id,
            project_commit=int(current["current_project_commit"]) + 1,
            schema_version=1,
        )
        chain = self.store.read_executive_epoch_events(
            executive_epoch_id=self.epoch_id,
            mission_id=self.mission_id,
        )
        event = prepare_direct_executive_epoch_checkpointed_event(checkpoint)
        with self.store.direct_checkpoint_write_scope():
            self.store.commit_direct_continuation_checkpoint(
                mission_id=self.mission_id,
                executive_epoch_id=self.epoch_id,
                checkpoint_document=checkpoint,
                event=event,
                expected_event_ordinal=int(chain[-1]["event_ordinal"]),
                expected_event_digest=str(chain[-1]["event_digest"]),
                lease=lease,
                command_id="asr0a.fixture.checkpoint",
                actor="test.fixture",
                expected_canonical_authority_digest=self.authority_digest,
            )
        return lease, checkpoint

    def start_successor_epoch(self, lease, checkpoint) -> str:
        epoch_id = "epoch.recovery.after-checkpoint"
        mission = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, self.mission_id)
        )
        assert mission is not None
        authorized = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=epoch_id,
            mission_root=OwnerRevisionRef(
                "mission",
                self.mission_id,
                mission.reference.revision,
                mission.payload_digest,
            ),
            predecessor_checkpoint=checkpoint.to_reference(),
        )
        authorization_metadata = self.store.read_metadata()
        self.store.authorize_executive_epoch(
            mission_id=self.mission_id,
            executive_epoch_id=epoch_id,
            event=authorized,
            lease=lease,
            command_id="asr0a.successor.authorize",
            actor="test.fixture",
            expected_canonical_authority_digest=self.authority_digest,
            expected_mission_host_store_cut={
                "project_commit": int(authorization_metadata["current_project_commit"]),
                "current_root_digest": str(authorization_metadata["current_root_digest"]),
                "transition_head_digest": authorization_metadata["transition_head_digest"],
                "canonical_authority_digest": str(
                    authorization_metadata["canonical_authority_digest"]
                ),
            },
        )
        bound = prepare_direct_executive_epoch_bound_event(
            executive_epoch_id=epoch_id,
            mission_id=self.mission_id,
            goal_thread_id="thread:asr0a-active-goal",
            workspace_root=str(self.paths.root),
        )
        self.store.bind_executive_epoch(
            mission_id=self.mission_id,
            executive_epoch_id=epoch_id,
            event=bound,
            expected_event_ordinal=1,
            expected_event_digest=authorized.digest_sha256,
            lease=lease,
            command_id="asr0a.successor.bind",
            actor="test.fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        return epoch_id

    def advance_live_branch(self, lease, epoch_id: str) -> int:
        branch = self.store.get_head(
            TypedWorkspaceId(IdentityKind.BRANCH, "branch.recovery")
        )
        assert branch is not None
        payload = deep_thaw(branch.payload)
        payload["question"] = "What changed after the immutable ASR-0A cut?"
        outcome = self.store.commit_branch_revision(
            executive_epoch_id=epoch_id,
            mission_id=self.mission_id,
            branch_id="branch.recovery",
            payload=payload,
            expected_head_revision=branch.reference.revision,
            expected_head_payload_digest=branch.payload_digest,
            lease=lease,
            command_id="asr0a.live.advance",
            actor="test.fixture",
            expected_canonical_authority_digest=self.authority_digest,
        )
        return outcome.project_commit

    def release_writer(self, lease) -> None:
        metadata = self.store.read_metadata()
        if metadata["current_writer_epoch"] == lease.epoch:
            self.store.release_writer(
                lease,
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=self.authority_digest,
            )

    def installed_release_fixture(self) -> tuple[Path, str]:
        release_sha = "f" * 40
        root = self.root / "installed" / release_sha
        canonical = root / self.snapshot.authority_vector.canonical_state_path
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(self.canonical_bytes)
        record = {
            "schema_version": "wc.rh_mission_host_release.v1",
            "release_sha": release_sha,
            "bundle_sha256": digest("installed-bundle"),
            "bundle_size": 1,
            "node_version": "test-node",
            "pnpm_version": "test-pnpm",
            "codex_version": "test-codex",
            "service_package": "@workstation-control/rh-mission-host",
        }
        (root / ".vector-mosaic-rh-mission-release.json").write_bytes(
            canonical_json_bytes(record)
        )
        return root, release_sha

    def rebind_manifest_to_database(self, root: Path) -> None:
        database = root / "workspace.sqlite3"
        sqlite_raw = database.read_bytes()
        sqlite_sha256 = digest(sqlite_raw)
        sqlite_length = len(sqlite_raw)

        def bind(payload: dict) -> None:
            self.assertEqual(payload["deletion_directives"], [])
            self.assertEqual(payload["tombstones"], [])
            payload["sqlite_sha256"] = sqlite_sha256
            payload["sqlite_length"] = sqlite_length
            fence_raw = canonical_json_bytes(_deletion_fence_payload((), ()))
            entries = [
                {
                    "path": "workspace.sqlite3",
                    "sha256": sqlite_sha256,
                    "length": sqlite_length,
                },
                {
                    "path": "deletion_fence.json",
                    "sha256": digest(fence_raw),
                    "length": len(fence_raw),
                },
                *(
                    {
                        "path": item["logical_path"],
                        "sha256": item["sha256"],
                        "length": item["length"],
                    }
                    for item in payload["evidence_inventory"]
                ),
            ]
            restored_root = digest(
                canonical_json_bytes(
                    sorted(entries, key=lambda item: str(item["path"]))
                )
            )
            protected = sorted(
                [
                    "workspace.sqlite3",
                    "deletion_fence.json",
                    *(item["logical_path"] for item in payload["evidence_inventory"]),
                ]
            )
            receipt = payload["restore_test"]
            receipt["restored_root_sha256"] = restored_root
            receipt["read_only_seal_sha256"] = digest(
                canonical_json_bytes(
                    {
                        "format": "research-workspace-read-only-v1",
                        "lifecycle": "verified_read_only",
                        "protected_files": protected,
                        "protected_root_sha256": restored_root,
                        "writable": False,
                        "mission_auto_resume": False,
                        "canonical_effect": "none",
                    }
                )
            )
            receipt["receipt_sha256"] = digest(
                canonical_json_bytes(
                    {
                        key: value
                        for key, value in receipt.items()
                        if key != "receipt_sha256"
                    }
                )
            )

        self.rewrite_manifest(root, bind)
        _protect_closed_tree(root, deny_delete=False)

    def test_portable_verifier_moves_only_location_and_returns_closed_facts(self) -> None:
        backup = self.create_backup("portable-moved")
        moved = self.portable_copy(backup, "operator-root/portable-moved")

        def identities(root: Path) -> tuple[tuple[str, str, int], ...]:
            return tuple(
                sorted(
                    (
                        item.relative_to(root).as_posix(),
                        digest(item.read_bytes()),
                        item.stat().st_size,
                    )
                    for item in root.rglob("*")
                    if item.is_file()
                )
            )

        before = identities(moved)
        with self.assertRaises(RecoveryError) as strict:
            verify_backup_set(moved)
        self.assertIn(
            strict.exception.code,
            {"backup_path_invalid", "backup_store_binding_invalid"},
        )

        report = verify_portable_backup_set(moved)

        self.assertIs(type(report), PortableBackupVerificationReport)
        self.assertEqual(identities(moved), before)
        self.assertEqual(report.manifest_sha256, backup.manifest.manifest_sha256)
        self.assertEqual(report.source_root_identity, self.paths.root_identity)
        self.assertTrue(report.structural_verification_passed)
        self.assertTrue(report.semantic_verification_passed)
        self.assertTrue(report.read_only_tree_verified)
        self.assertFalse(report.capability_bearing_values_returned)
        for name in (
            "claim_writer",
            "prepare_takeover",
            "transition_recovery",
            "verify_integrity",
        ):
            self.assertFalse(hasattr(report, name))
        self.assertTrue(
            all(
                isinstance(getattr(report, item.name), (str, int, bool, type(None)))
                for item in fields(report)
            )
        )
        with self.assertRaises(FrozenInstanceError):
            report.backup_id = "changed"  # type: ignore[misc]

    def test_portable_verifier_rejects_source_provenance_substitution(self) -> None:
        backup = self.create_backup("portable-provenance")
        moved = self.portable_copy(backup, "portable-provenance-copy")
        self.rewrite_manifest(
            moved,
            lambda payload: payload["store"].update(root_identity="a" * 64),
        )
        _protect_closed_tree(moved, deny_delete=False)

        with self.assertRaises(RecoveryError) as captured:
            verify_portable_backup_set(moved)

        self.assertEqual(captured.exception.code, "backup_store_binding_invalid")

    def test_portable_verifier_rejects_external_hardlinks_for_every_file_class(
        self,
    ) -> None:
        backup = self.create_backup("portable-hardlinks")
        cases = {
            "manifest": "manifest.json",
            "database": "workspace.sqlite3",
            "cas": backup.manifest.evidence_inventory[0].logical_path,
        }
        for label, relative in cases.items():
            with self.subTest(file_class=label):
                target = backup.path / relative
                external = self.root / f"external-{label}"
                self.unlock_fixture_tree(backup.path)
                _remove_windows_write_deny(backup.path, recursive=True)
                os.chmod(target, stat.S_IMODE(target.stat().st_mode) | stat.S_IWUSR)
                os.link(target, external)
                try:
                    _protect_closed_tree(backup.path, deny_delete=False)
                    self.assertEqual(target.stat().st_nlink, 2)
                    # Ordinary location-bound verification retains its existing
                    # contract; independent physical files are portable-only.
                    self.assertEqual(
                        verify_backup_set(backup.path).manifest.manifest_sha256,
                        backup.manifest.manifest_sha256,
                    )
                    with patch.object(
                        Path,
                        "open",
                        side_effect=AssertionError("unsafe portable tree was opened"),
                    ) as opened:
                        with self.assertRaises(RecoveryError) as captured:
                            verify_portable_backup_set(backup.path)
                    opened.assert_not_called()
                    self.assertEqual(captured.exception.code, "backup_manifest_invalid")
                finally:
                    self.unlock_fixture_tree(backup.path)
                    _remove_windows_write_deny(backup.path, recursive=True)
                    os.chmod(target, stat.S_IMODE(target.stat().st_mode) | stat.S_IWUSR)
                    external.unlink()
                    _protect_closed_tree(backup.path, deny_delete=False)

    @unittest.skipUnless(os.name == "nt", "requires a native Windows junction")
    def test_portable_verifier_rejects_native_junction_root(self) -> None:
        backup = self.create_backup("portable-junction")
        moved = self.portable_copy(backup, "portable-junction-target")
        junction = self.root / "portable-junction-root"
        created = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "New-Item -ItemType Junction -Path '"
                + str(junction).replace("'", "''")
                + "' -Target '"
                + str(moved).replace("'", "''")
                + "' | Out-Null",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        try:
            self.assertTrue(
                junction.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            self.assertEqual(junction.resolve(), moved.resolve())
            with patch.object(
                Path,
                "open",
                side_effect=AssertionError("junction target was opened"),
            ) as opened:
                with self.assertRaises(RecoveryError) as captured:
                    verify_portable_backup_set(junction)
            opened.assert_not_called()
            self.assertEqual(captured.exception.code, "backup_manifest_invalid")
        finally:
            # Remove only the junction entry, never recursively its target.
            junction.rmdir()
        self.assertTrue((moved / "manifest.json").is_file())

    def test_portable_verifier_rejects_special_entries_before_any_payload_read(
        self,
    ) -> None:
        backup = self.create_backup("portable-special-adapter")
        moved = self.portable_copy(backup, "portable-special-adapter-copy")
        target = moved / "manifest.json"
        original_lstat = Path.lstat
        target_identity = os.path.normcase(os.path.abspath(target))
        for special_type in (stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFBLK):
            with self.subTest(file_type=special_type):
                def adapted_lstat(path, *args, **kwargs):
                    metadata = original_lstat(path, *args, **kwargs)
                    if os.path.normcase(os.path.abspath(path)) == target_identity:
                        values = list(metadata)
                        values[0] = special_type | 0o400
                        return os.stat_result(
                            values,
                            {
                                "st_file_attributes": getattr(
                                    metadata, "st_file_attributes", 0
                                ),
                                "st_reparse_tag": getattr(metadata, "st_reparse_tag", 0),
                            },
                        )
                    return metadata

                with patch.object(Path, "lstat", adapted_lstat), patch.object(
                    Path,
                    "open",
                    side_effect=AssertionError("special-file payload was opened"),
                ) as opened:
                    with self.assertRaises(RecoveryError) as captured:
                        verify_portable_backup_set(moved)
                opened.assert_not_called()
                self.assertEqual(captured.exception.code, "backup_manifest_invalid")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires native POSIX FIFO support")
    def test_portable_verifier_rejects_native_fifo_before_open(self) -> None:
        backup = self.create_backup("portable-fifo")
        moved = self.portable_copy(backup, "portable-fifo-copy")
        self.unlock_fixture_tree(moved)
        fifo = moved / "unbound-fifo"
        os.mkfifo(fifo, 0o400)
        try:
            _protect_closed_tree(moved, deny_delete=False)
            with patch.object(
                Path,
                "open",
                side_effect=AssertionError("FIFO tree payload was opened"),
            ) as opened:
                with self.assertRaises(RecoveryError) as captured:
                    verify_portable_backup_set(moved)
            opened.assert_not_called()
            self.assertEqual(captured.exception.code, "backup_manifest_invalid")
        finally:
            self.unlock_fixture_tree(moved)
            fifo.unlink()

    def test_portable_verifier_rejects_unbound_and_casefold_colliding_directories(
        self,
    ) -> None:
        backup = self.create_backup("portable-directory-closure")
        cases = {
            "unbound": (("unbound-empty",), "backup_closure_unexpected"),
            "casefold": (("Straße", "STRASSE"), "backup_path_collision"),
        }
        for label, (names, expected_code) in cases.items():
            with self.subTest(directory_class=label):
                moved = self.portable_copy(backup, f"portable-directories-{label}")
                self.unlock_fixture_tree(moved)
                for name in names:
                    (moved / name).mkdir()
                _protect_closed_tree(moved, deny_delete=False)
                with self.assertRaises(RecoveryError) as captured:
                    verify_portable_backup_set(moved)
                self.assertEqual(captured.exception.code, expected_code)

    def test_portable_verifier_rejects_every_writable_tree_class(self) -> None:
        backup = self.create_backup("portable-protection")
        cas_relative = backup.manifest.evidence_inventory[0].logical_path
        cases = {
            "manifest": "manifest.json",
            "database": "workspace.sqlite3",
            "cas": cas_relative,
            "directory": None,
        }
        for label, relative in cases.items():
            with self.subTest(protected_class=label):
                moved = self.portable_copy(
                    backup,
                    f"portable-writable-{label}",
                )
                self.unlock_fixture_tree(moved)
                target = moved if relative is None else moved / relative
                os.chmod(
                    target,
                    stat.S_IMODE(target.stat().st_mode) | stat.S_IWUSR,
                )
                with self.assertRaises(RecoveryError) as captured:
                    verify_portable_backup_set(moved)
                self.assertEqual(
                    captured.exception.code,
                    "backup_tree_protection_invalid",
                )

    def test_portable_verifier_rejects_manifest_database_and_cas_corruption(self) -> None:
        backup = self.create_backup("portable-corruption-source")

        wrong_hash = self.portable_copy(backup, "portable-wrong-database-hash")
        self.unlock_fixture_tree(wrong_hash)
        database = wrong_hash / "workspace.sqlite3"
        os.chmod(database, stat.S_IMODE(database.stat().st_mode) | stat.S_IWUSR)
        database.write_bytes(database.read_bytes() + b"changed")
        _protect_closed_tree(wrong_hash, deny_delete=False)
        with self.assertRaises(RecoveryError) as captured:
            verify_portable_backup_set(wrong_hash)
        self.assertEqual(captured.exception.code, "backup_sqlite_corrupt")

        malformed = self.portable_copy(backup, "portable-malformed-database")
        self.unlock_fixture_tree(malformed)
        database = malformed / "workspace.sqlite3"
        os.chmod(database, stat.S_IMODE(database.stat().st_mode) | stat.S_IWUSR)
        database.write_bytes(b"not sqlite")
        self.rebind_manifest_to_database(malformed)
        with self.assertRaises(RecoveryError) as captured:
            verify_portable_backup_set(malformed)
        self.assertEqual(captured.exception.code, "backup_sqlite_invalid")

        missing = self.portable_copy(backup, "portable-missing-cas")
        self.unlock_fixture_tree(missing)
        blob = missing / backup.manifest.evidence_inventory[0].logical_path
        os.chmod(blob, stat.S_IMODE(blob.stat().st_mode) | stat.S_IWUSR)
        blob.unlink()
        _protect_closed_tree(missing, deny_delete=False)
        with self.assertRaises(RecoveryError) as captured:
            verify_portable_backup_set(missing)
        self.assertIn(
            captured.exception.code,
            {"backup_cas_invalid", "backup_closure_unexpected"},
        )

        extra = self.portable_copy(backup, "portable-extra-cas")
        self.unlock_fixture_tree(extra)
        extra_path = extra / "cas" / "sha256" / "ff" / ("0" * 62)
        extra_path.parent.mkdir(parents=True, exist_ok=True)
        extra_path.write_bytes(b"extra")
        _protect_closed_tree(extra, deny_delete=False)
        with self.assertRaises(RecoveryError) as captured:
            verify_portable_backup_set(extra)
        self.assertEqual(captured.exception.code, "backup_closure_unexpected")

        manifest = self.portable_copy(backup, "portable-manifest-mismatch")
        self.unlock_fixture_tree(manifest)
        manifest_path = manifest / "manifest.json"
        os.chmod(
            manifest_path,
            stat.S_IMODE(manifest_path.stat().st_mode) | stat.S_IWUSR,
        )
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["created_at"] = "changed-without-rebinding"
        manifest_path.write_bytes(canonical_json_bytes(payload))
        _protect_closed_tree(manifest, deny_delete=False)
        with self.assertRaises(RecoveryError) as captured:
            verify_portable_backup_set(manifest)
        self.assertEqual(captured.exception.code, "backup_manifest_corrupt")

    def test_portable_verifier_runs_full_semantic_integrity_for_all_row_classes(
        self,
    ) -> None:
        lease, _checkpoint = self.complete_checkpoint_and_keep_writer()
        try:
            source = self.create_backup("portable-semantic-source")
        finally:
            self.release_writer(lease)

        def journal(connection) -> None:
            connection.execute(
                "UPDATE transition_journal SET predecessor_digest = ? "
                "WHERE sequence_no = (SELECT MAX(sequence_no) FROM transition_journal)",
                ("f" * 64,),
            )

        def revision(connection) -> None:
            connection.execute(
                "UPDATE branch_revision SET payload_digest = ? "
                "WHERE object_id = 'branch.recovery' AND revision = 1",
                ("f" * 64,),
            )

        def head(connection) -> None:
            connection.execute(
                "UPDATE branch_head SET payload_digest = ? "
                "WHERE object_id = 'branch.recovery'",
                ("f" * 64,),
            )

        def command_result(connection) -> None:
            connection.execute(
                "UPDATE command_result SET result_digest = ? WHERE command_id = "
                "(SELECT command_id FROM command_result ORDER BY command_id LIMIT 1)",
                ("f" * 64,),
            )

        def checkpoint(connection) -> None:
            connection.execute(
                "UPDATE continuation_checkpoint SET payload_digest = ?",
                ("f" * 64,),
            )

        def canonical(connection) -> None:
            connection.execute(
                "UPDATE project_commit SET canonical_authority_digest = ? WHERE commit_no = "
                "(SELECT MIN(commit_no) FROM project_commit)",
                ("f" * 64,),
            )

        def closure(connection) -> None:
            connection.execute(
                "INSERT INTO closure_manifest VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "closure.invalid-portable",
                    "candidate",
                    "f" * 64,
                    "[]",
                    "{}",
                    "2026-09-04T00:00:00Z",
                ),
            )

        def deletion_directive(connection) -> None:
            connection.execute(
                "INSERT INTO deletion_directive VALUES (?, ?, ?, ?, ?)",
                (
                    "directive.invalid-portable",
                    "{}",
                    "{}",
                    "active",
                    "2026-09-04T00:00:00Z",
                ),
            )

        def tombstone(connection) -> None:
            evidence = connection.execute(
                "SELECT evidence_id, revision FROM evidence_item_revision "
                "ORDER BY evidence_id, revision LIMIT 1"
            ).fetchone()
            assert evidence is not None
            directive_id = "directive.for-invalid-tombstone"
            connection.execute(
                "INSERT INTO deletion_directive VALUES (?, ?, ?, ?, ?)",
                (
                    directive_id,
                    json.dumps({"authorization_sha256": "a" * 64}),
                    json.dumps(
                        {
                            "reason": "fixture",
                            "blob_sha256s": [],
                            "evidence_references": [],
                        }
                    ),
                    "active",
                    "2026-09-04T00:00:00Z",
                ),
            )
            connection.execute(
                "INSERT INTO evidence_tombstone VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "tombstone.invalid-portable",
                    str(evidence[0]),
                    int(evidence[1]),
                    directive_id,
                    json.dumps({"reason_sha256": "b" * 64}),
                    "2026-09-04T00:00:00Z",
                ),
            )

        corruptions = {
            "journal": journal,
            "revision": revision,
            "head": head,
            "command_result": command_result,
            "checkpoint": checkpoint,
            "canonical": canonical,
            "closure": closure,
            "deletion_directive": deletion_directive,
            "tombstone": tombstone,
        }
        for label, corrupt in corruptions.items():
            with self.subTest(row_class=label):
                moved = self.portable_copy(source, f"portable-semantic-{label}")
                self.unlock_fixture_tree(moved)
                database = moved / "workspace.sqlite3"
                os.chmod(
                    database,
                    stat.S_IMODE(database.stat().st_mode) | stat.S_IWUSR,
                )
                connection = sqlite3.connect(database)
                try:
                    corrupt(connection)
                    connection.commit()
                finally:
                    connection.close()
                self.rebind_manifest_to_database(moved)
                with self.assertRaises(RecoveryError) as captured:
                    verify_portable_backup_set(moved)
                self.assertEqual(
                    captured.exception.code,
                    "backup_semantic_integrity_failed",
                )

    def test_portable_mode_and_path_adapters_cover_cross_platform_ambiguity(self) -> None:
        self.assertFalse(_write_bit_present((0o400, 0o500, 0o440)))
        self.assertTrue(_write_bit_present((0o400, 0o700)))
        self.assertTrue(_write_bit_present((0o402, 0o500)))
        backup = self.create_backup("portable-posix-adapter")
        moved = self.portable_copy(backup, "portable-posix-adapter-copy")
        self.assertFalse(
            _write_bit_present(
                item.stat().st_mode for item in moved.rglob("*") if item.is_file()
            )
        )
        self.assertFalse(
            _write_bit_present(
                path.stat().st_mode
                for path in (moved, *(item for item in moved.rglob("*") if item.is_dir()))
            )
        )
        from research_core.workspace_recovery import _validate_backup_relative_paths

        _validate_backup_relative_paths(("manifest.json", "cas/sha256/aa/value"))
        with self.assertRaises(RecoveryError) as captured:
            _validate_backup_relative_paths(("CAS/item", "cas/item"))
        self.assertEqual(captured.exception.code, "backup_path_collision")
        with self.assertRaises(RecoveryError) as captured:
            _validate_backup_relative_paths(("cas/Straße", "cas/STRASSE"))
        self.assertEqual(captured.exception.code, "backup_path_collision")

    def test_portable_scope_is_sealed_and_unscoped_live_rules_stay_strict(self) -> None:
        backup = self.create_backup("portable-scope")
        moved = self.portable_copy(backup, "portable-scope-copy")
        portable = _verify_backup_tree_contents(
            moved,
            enforce_source_location=False,
        )
        authority = _issue_verified_backup_integrity_authority(
            portable,
            portable_materialization=True,
        )
        with self.assertRaises(ValueError):
            replace(authority, source_root_identity="b" * 64)
        with self.assertRaises(ValueError):
            replace(authority, portable_materialization=False)
        other = self.portable_copy(backup, "portable-scope-foreign-copy")
        with self.assertRaises(ValueError):
            replace(
                authority,
                database=other / "workspace.sqlite3",
                cas_root=other,
            )

        verifier = WorkspaceStore(
            WorkspacePaths.from_root(moved),
            self.project_id,
        )
        connection = open_snapshot_connection(moved / "workspace.sqlite3")
        try:
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "workspace root identity changed",
            ):
                verifier.verify_integrity(
                    _connection_override=connection,
                    _allow_sealed_delete=True,
                )
        finally:
            connection.close()

    def test_closure_selector_rejects_absence_and_authoritative_ties(self) -> None:
        with self.assertRaises(RecoveryError) as absent:
            _select_newest_journaled_closure(())
        self.assertEqual(absent.exception.code, "qualifying_closure_absent")
        tied = (
            _SelectedJournaledClosure(self.closure, 12),
            _SelectedJournaledClosure(self.closure, 12),
        )
        with self.assertRaises(RecoveryError) as ambiguous:
            _select_newest_journaled_closure(tied)
        self.assertEqual(ambiguous.exception.code, "closure_order_ambiguous")

    def test_closure_selector_skips_stale_newest_then_fails_when_none_qualify(
        self,
    ) -> None:
        metadata = self.store.read_metadata()
        lease = self.store.claim_writer(
            owner="closure-selection-writer",
            creation_basis="create a later independently rooted closure",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.authority_digest,
        )
        try:
            candidate = deep_thaw(self.candidate_payload)
            candidate["candidate_id"] = "candidate.recovery-newest"
            candidate["standing"]["basis"] = "later closure selection fixture"
            requirement = candidate_a1_requirement(candidate)
            self.assertIsNotNone(requirement)
            self.store.commit_candidate_revision(
                executive_epoch_id=self.epoch_id,
                mission_id=self.mission_id,
                candidate_id=candidate["candidate_id"],
                payload=candidate,
                expected_head_revision=None,
                expected_head_payload_digest=None,
                a1_requirement=requirement,
                lease=lease,
                command_id="asr0a.closure.newest",
                actor="test.fixture",
                expected_canonical_authority_digest=self.authority_digest,
            )
            database = self.root / "closure-selection.sqlite3"
            self.store.export_verified_backup(database)
        finally:
            self.release_writer(lease)

        newest = _newest_journaled_closure_from_snapshot(database)
        self.assertNotEqual(newest.closure.closure_id, self.closure.closure_id)

        def invalidate_root(closure) -> None:
            binding = {
                "mission": ("mission_head", "object_id"),
                "context": ("context_head", "object_id"),
                "session": ("session_head", "object_id"),
                "candidate": ("candidate_head", "object_id"),
                "evidence": ("evidence_item_head", "evidence_id"),
            }[closure.root.target_kind]
            connection = sqlite3.connect(database)
            try:
                connection.execute(
                    f"UPDATE {binding[0]} SET payload_digest = ? "
                    f"WHERE {binding[1]} = ?",
                    ("0" * 64, closure.root.target_id),
                )
                connection.commit()
            finally:
                connection.close()

        invalidate_root(newest.closure)
        selected = _newest_journaled_closure_from_snapshot(database)
        self.assertEqual(selected.closure.closure_id, self.closure.closure_id)

        invalidate_root(selected.closure)
        with self.assertRaises(RecoveryError) as absent:
            _newest_journaled_closure_from_snapshot(database)
        self.assertEqual(absent.exception.code, "qualifying_closure_absent")

    def test_installed_current_backup_rejects_mismatched_canonical_bytes(self) -> None:
        lease, _checkpoint = self.complete_checkpoint_and_keep_writer()
        release_root, release_sha = self.installed_release_fixture()
        canonical = release_root / self.snapshot.authority_vector.canonical_state_path
        canonical.write_bytes(self.canonical_bytes + b"changed")
        try:
            with self.assertRaises(RecoveryError) as captured:
                create_installed_current_backup(
                    store=self.store,
                    cas=self.cas,
                    backup_id="asr0a.canonical-mismatch",
                    mission_id=self.mission_id,
                    project_id=self.project_id,
                    installed_release_root=release_root,
                    executing_release_sha=release_sha,
                )
            self.assertEqual(captured.exception.code, "canonical_binding_stale")
            self.assertFalse(
                (self.paths.backups / "asr0a.canonical-mismatch").exists()
            )
        finally:
            self.release_writer(lease)

    def test_installed_current_backup_uses_one_copied_cut_while_live_mission_advances(
        self,
    ) -> None:
        lease, checkpoint = self.complete_checkpoint_and_keep_writer()
        epoch_id = self.start_successor_epoch(lease, checkpoint)
        release_root, release_sha = self.installed_release_fixture()
        self.assertFalse((release_root / ".git").exists())
        active_goal_marker = self.root / "active-goal.marker"
        active_goal_marker.write_text("must remain irrelevant", encoding="utf-8")
        cut_commit = int(self.store.read_metadata()["current_project_commit"])
        live_commit: list[int] = []

        def advance_after_cut(event, _path, _value) -> None:
            if event == "after_sqlite_snapshot" and not live_commit:
                live_commit.append(self.advance_live_branch(lease, epoch_id))

        try:
            with patch(
                "research_core.workspace_recovery._git_head",
                side_effect=AssertionError("installed backup must not read Git HEAD"),
            ):
                backup, report = create_installed_current_backup(
                    store=self.store,
                    cas=self.cas,
                    backup_id="asr0a.generation-current-cut",
                    mission_id=self.mission_id,
                    project_id=self.project_id,
                    installed_release_root=release_root,
                    executing_release_sha=release_sha,
                    fault_hook=advance_after_cut,
                )
            self.assertEqual(report.database_project_commit, cut_commit)
            before_read = self.store.read_metadata()
            existing, recovered = inspect_installed_current_backup(
                store=self.store, backup_id=backup.manifest.backup_id,
                mission_id=self.mission_id, project_id=self.project_id,
                installed_release_root=release_root, executing_release_sha=release_sha,
            )
            self.assertEqual(recovered, report)
            self.assertEqual(existing, backup)
            self.assertEqual(self.store.read_metadata(), before_read)
            disposable_parent = self.root / "operational-disposable"
            disposable_parent.mkdir()
            materialized = disposable_parent / backup.path.name
            shutil.copytree(backup.path, materialized)
            protect_portable_backup_materialization(materialized, owned_parent=disposable_parent)
            self.assertEqual(verify_portable_backup_set(materialized).manifest_sha256, report.manifest_sha256)
            dispose_portable_backup_materialization(materialized, owned_parent=disposable_parent)
            self.assertFalse(materialized.exists())
            with self.assertRaises(RecoveryError):
                inspect_installed_current_backup(
                    store=self.store, backup_id=backup.manifest.backup_id,
                    mission_id="mission.wrong", project_id=self.project_id,
                    installed_release_root=release_root, executing_release_sha=release_sha,
                )
            self.assertEqual(backup.manifest.store.project_commit_id, cut_commit)
            self.assertEqual(len(live_commit), 1)
            self.assertGreater(live_commit[0], report.database_project_commit)
            self.assertEqual(
                self.store.read_metadata()["current_writer_epoch"],
                lease.epoch,
            )
            self.assertEqual(report.checkpoint_id, checkpoint.document["checkpoint_id"])
            self.assertEqual(report.checkpoint_sha256, checkpoint.digest_sha256)
            self.assertEqual(report.closure_id, self.closure.closure_id)
            self.assertNotEqual(report.canonical_source_commit, release_sha)
            self.assertEqual(report.cas_inventory_contract, _COMMITTED_BLOB_CAS_INVENTORY)
            self.assertEqual(
                (
                    report.writer_leases_created,
                    report.mission_mutations,
                    report.lifecycle_mutations,
                    report.host_effects,
                    report.provider_effects,
                ),
                (0, 0, 0, 0, 0),
            )
            self.assertEqual(
                active_goal_marker.read_text(encoding="utf-8"),
                "must remain irrelevant",
            )
            self.assertEqual(
                verify_backup_set(backup.path).manifest.manifest_sha256,
                report.manifest_sha256,
            )
        finally:
            self.release_writer(lease)

    def test_backup_binds_direct_mission_mode_and_root_digest_version(self) -> None:
        backup = self.create_backup("mode-binding")

        self.assertEqual(backup.manifest.store.operating_mode, "mission_runtime")
        self.assertEqual(backup.manifest.store.root_digest_version, 6)
        verified = verify_backup_set(backup.path)
        self.assertEqual(verified.manifest.store.operating_mode, "mission_runtime")
        self.assertEqual(verified.manifest.store.root_digest_version, 6)

    def test_manifest_written_tree_is_not_publishable_until_protected(self) -> None:
        backup = self.create_backup("physical-seal")
        expected_manifest = backup.manifest.manifest_sha256
        self.unlock_fixture_tree(backup.path)

        with self.assertRaises(RecoveryError) as unsealed:
            verify_backup_set(backup.path)
        self.assertEqual(
            unsealed.exception.code,
            (
                "restore_not_physically_read_only"
                if os.name == "nt"
                else "recovery_tree_mutable"
            ),
        )

        _remove_windows_write_deny(backup.path, recursive=True)
        _protect_closed_tree(backup.path, deny_delete=False)
        self.assertEqual(
            verify_backup_set(backup.path).manifest.manifest_sha256,
            expected_manifest,
        )

    def test_historical_mode_binding_is_version_gated_and_never_infers_card11(self) -> None:
        self.assertEqual(
            _store_mode_binding_from_metadata({}, schema_version=2),
            ("inactive_foundation", 1),
        )
        with self.assertRaises(RecoveryError) as historical_columns:
            _store_mode_binding_from_metadata(
                {
                    "operating_mode": "pre_cutover_observer",
                    "root_digest_version": 2,
                },
                schema_version=2,
            )
        self.assertEqual(
            historical_columns.exception.code,
            "backup_store_binding_invalid",
        )
        with self.assertRaises(RecoveryError) as missing_current_binding:
            _store_mode_binding_from_metadata({}, schema_version=4)
        self.assertEqual(
            missing_current_binding.exception.code,
            "backup_store_binding_invalid",
        )

    def test_backup_rejects_an_unauthorized_mode_version_pair(self) -> None:
        backup = self.create_backup("mode-version-mismatch")
        self.rewrite_manifest(
            backup.path,
            lambda value: value["store"].__setitem__(
                "operating_mode", "pre_cutover_observer"
            ),
        )

        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(backup.path)
        self.assertEqual(captured.exception.code, "backup_manifest_invalid")

    def test_historical_observer_backup_is_inspection_only(self) -> None:
        backup = self.create_backup("historical-observer-classification")
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
        )
        card11_store = replace(
            backup.manifest.store,
            operating_mode="pre_cutover_observer",
            root_digest_version=2,
        )
        card11_manifest = replace(backup.manifest, store=card11_store)
        card11_restored = replace(
            restored,
            backup=replace(backup, manifest=card11_manifest),
        )

        self.assertEqual(
            card11_manifest.takeover_classification,
            "inspection_only_historical_workspace",
        )
        with patch(
            "research_core.workspace_recovery.verify_restored_workspace",
            return_value=None,
        ):
            with self.assertRaises(RecoveryError) as captured:
                prepare_takeover(card11_restored, fence_proof=self.fence_reference)
        self.assertEqual(captured.exception.code, "backup_inspection_only")

    def rewrite_manifest(self, backup_path: Path, mutate) -> dict:
        self.unlock_fixture_tree(backup_path)
        path = backup_path / "manifest.json"
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600)
        payload = json.loads(path.read_text(encoding="utf-8"))
        mutate(payload)
        body = {key: value for key, value in payload.items() if key != "manifest_sha256"}
        payload["manifest_sha256"] = digest(canonical_json_bytes(body))
        path.write_bytes(canonical_json_bytes(payload))
        return payload

    def unlock_fixture_tree(self, root: Path) -> None:
        _remove_windows_write_deny(root)
        for directory in (root, *(item for item in root.rglob("*") if item.is_dir())):
            os.chmod(directory, stat.S_IMODE(directory.stat().st_mode) | stat.S_IWUSR)

    def test_remove_tree_deletes_a_sealed_plain_child_without_changing_parent(self) -> None:
        owner = self.root / "cleanup-owner"
        target = owner / "sealed-child"
        nested = target / "nested"
        nested.mkdir(parents=True)
        (nested / "read_only_seal.json").write_text("sealed", encoding="utf-8")
        parent_mode = stat.S_IMODE(owner.stat().st_mode)
        _protect_closed_tree(target)

        _remove_tree(target, owned_parent=owner)

        self.assertFalse(target.exists())
        self.assertEqual(stat.S_IMODE(owner.stat().st_mode), parent_mode)

    def test_remove_tree_rejects_root_and_nested_links_without_touching_target(self) -> None:
        owner = self.root / "cleanup-link-owner"
        target = owner / "plain-child"
        external = self.root / "cleanup-external"
        target.mkdir(parents=True)
        external.mkdir()
        external_file = external / "preserved.txt"
        external_file.write_text("preserve me", encoding="utf-8")
        nested_link = target / "external-link"
        root_link = owner / "root-link"
        try:
            nested_link.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        self.addCleanup(nested_link.unlink, missing_ok=True)
        try:
            root_link.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"second symlink creation unavailable: {exc}")
        self.addCleanup(root_link.unlink, missing_ok=True)

        with self.assertRaises(RecoveryError) as nested_error:
            _remove_tree(target, owned_parent=owner)
        self.assertEqual(nested_error.exception.code, "recovery_cleanup_unsafe")
        with self.assertRaises(RecoveryError) as root_error:
            _remove_tree(root_link, owned_parent=owner, ignore_errors=True)
        self.assertEqual(root_error.exception.code, "recovery_cleanup_unsafe")
        self.assertEqual(external_file.read_text(encoding="utf-8"), "preserve me")
        self.assertTrue(target.exists())

        nested_link.unlink()
        root_link.unlink()
        _remove_tree(target, owned_parent=owner)

    def test_remove_tree_reprotects_plain_residue_after_failed_disposal(self) -> None:
        owner = self.root / "cleanup-failure-owner"
        target = owner / "sealed-child"
        target.mkdir(parents=True)
        payload = target / "payload.txt"
        payload.write_text("sealed", encoding="utf-8")
        _protect_closed_tree(target)

        failure = PermissionError("forced cleanup failure")
        with patch(
            "research_core.workspace_recovery.shutil.rmtree",
            side_effect=failure,
        ):
            with self.assertRaises(PermissionError):
                _remove_tree(target, owned_parent=owner)

        self.assertTrue(target.exists())
        self.assertFalse(stat.S_IMODE(target.stat().st_mode) & stat.S_IWUSR)
        self.assertFalse(stat.S_IMODE(payload.stat().st_mode) & stat.S_IWUSR)
        with patch(
            "research_core.workspace_recovery.shutil.rmtree",
            side_effect=failure,
        ):
            _remove_tree(target, owned_parent=owner, ignore_errors=True)
        self.assertFalse(stat.S_IMODE(target.stat().st_mode) & stat.S_IWUSR)
        self.assertFalse(stat.S_IMODE(payload.stat().st_mode) & stat.S_IWUSR)
        _remove_tree(target, owned_parent=owner)

    def test_remove_tree_requires_an_exact_direct_child_boundary(self) -> None:
        owner = self.root / "cleanup-boundary-owner"
        middle = owner / "middle"
        target = middle / "nested-child"
        target.mkdir(parents=True)

        with self.assertRaises(RecoveryError) as captured:
            _remove_tree(target, owned_parent=owner, ignore_errors=True)

        self.assertEqual(captured.exception.code, "recovery_cleanup_unsafe")
        self.assertTrue(target.exists())
        _remove_tree(target, owned_parent=middle)

    def test_backup_is_bound_to_real_store_live_authority_exact_closure_and_actual_restore(self) -> None:
        before = self.canonical_path.read_bytes()
        backup = self.create_backup()
        manifest = backup.manifest
        metadata = self.store.read_metadata()
        self.assertEqual(manifest.store.project_id, self.store.project_id)
        self.assertEqual(manifest.store.root_identity, self.paths.root_identity)
        self.assertEqual(manifest.store.project_root_digest, metadata["current_root_digest"])
        self.assertEqual(manifest.canonical.sha256, self.snapshot.raw_sha256)
        self.assertEqual(manifest.closure.manifest_sha256, self.closure.manifest_sha256)
        self.assertRegex(manifest.evidence_metadata_sha256, r"^[0-9a-f]{64}$")
        self.assertEqual(
            tuple(item.version for item in manifest.store.migration_history),
            tuple(range(1, manifest.store.schema_version + 1)),
        )
        self.assertEqual(
            tuple(item.sha256 for item in manifest.evidence_inventory),
            tuple(sorted(self.closure.blob_sha256s)),
        )
        self.assertEqual(
            manifest.cas_inventory_contract,
            _COMMITTED_BLOB_CAS_INVENTORY,
        )
        self.assertEqual(manifest.closure.blob_sha256s, (self.blob.sha256,))
        self.assertTrue((backup.path / self.blob.logical_path).is_file())
        self.assertEqual(manifest.restore_test.status, "passed")
        self.assertEqual(manifest.restore_test.sqlite_integrity, "passed")
        self.assertRegex(manifest.restore_test.receipt_sha256, r"^[0-9a-f]{64}$")
        self.assertFalse(
            stat.S_IMODE((backup.path / "workspace.sqlite3").stat().st_mode)
            & stat.S_IWUSR
        )
        if os.name == "nt":
            with self.assertRaises(PermissionError):
                (backup.path / "forbidden-new-file").write_bytes(b"forbidden")
        self.assertFalse(any(self.paths.backups.glob(".restore-test-*")))
        self.assertEqual(self.canonical_path.read_bytes(), before)
        with self.assertRaises(RecoveryError) as wrong_store:
            create_bound_backup(
                store="toy sqlite",  # type: ignore[arg-type]
                cas=self.cas,
                backup_id="toy",
                authority_repo_root=REPO_ROOT,
                closure_id=self.closure.closure_id,
            )
        self.assertEqual(wrong_store.exception.code, "workspace_store_required")
        with self.assertRaises(RecoveryError) as absent:
            create_bound_backup(
                store=self.store,
                cas=self.cas,
                backup_id="absent-closure",
                authority_repo_root=REPO_ROOT,
                closure_id="closure.caller-assertion-does-not-exist",
            )
        self.assertEqual(absent.exception.code, "persisted_closure_absent")

    def test_strong_backup_authority_binds_database_tree_and_rejects_tamper(self) -> None:
        backup = self.create_backup("strong-authority")
        authority = _issue_verified_backup_integrity_authority(backup)

        binding = _verify_recovery_snapshot_semantics(authority)
        self.assertEqual(binding, backup.manifest.store)
        for field_name, value in (
            ("database_sha256", "f" * 64),
            ("database_length", authority.database_length + 1),
            ("snapshot_tree_sha256", "e" * 64),
            ("source_backup_manifest_sha256", "d" * 64),
        ):
            with self.subTest(field_name=field_name):
                with self.assertRaises(ValueError):
                    replace(authority, **{field_name: value})

        self.unlock_fixture_tree(backup.path)
        database = backup.path / "workspace.sqlite3"
        os.chmod(
            database,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )
        raw = database.read_bytes()
        database.write_bytes(raw + b"stale")
        with self.assertRaises(RecoveryError) as captured:
            _verify_recovery_snapshot_semantics(authority)
        self.assertEqual(
            captured.exception.code,
            "backup_integrity_authority_stale",
        )

    def test_existing_legacy_closure_inventory_remains_readable_only(self) -> None:
        backup = self.create_backup("legacy-readback")
        self.unlock_fixture_tree(backup.path)

        payload = json.loads(
            (backup.path / "manifest.json").read_text(encoding="utf-8")
        )
        payload.pop("cas_inventory_contract")
        payload["evidence_inventory"] = [
            item
            for item in payload["evidence_inventory"]
            if item["sha256"] in self.closure.blob_sha256s
        ]
        payload["evidence_root_sha256"] = digest(
            canonical_json_bytes(payload["evidence_inventory"])
        )
        legacy_persisted = _load_persisted_backup_evidence(
            backup.path / "workspace.sqlite3",
            closure_id=self.closure.closure_id,
            cas=EvidenceCAS(WorkspacePaths.from_root(backup.path)),
            cas_inventory_contract=_LEGACY_CLOSURE_CAS_INVENTORY,
        )
        payload["evidence_metadata_sha256"] = legacy_persisted.metadata_sha256
        restore_root = self.paths.recovery / ".legacy-readback-restore"
        verification = _execute_restore_copy(
            source_root=backup.path,
            target_root=restore_root,
            owned_parent=self.paths.recovery,
            sqlite_sha256=backup.manifest.sqlite_sha256,
            sqlite_length=backup.manifest.sqlite_length,
            inventory=(self.blob,),
            directives=backup.manifest.deletion_directives,
            tombstones=backup.manifest.tombstones,
        )
        payload["restore_test"] = _restore_test_record(verification).to_payload()
        _remove_tree(restore_root, owned_parent=self.paths.recovery)
        body = {
            key: value
            for key, value in payload.items()
            if key != "manifest_sha256"
        }
        payload["manifest_sha256"] = digest(canonical_json_bytes(body))
        manifest_path = backup.path / "manifest.json"
        os.chmod(
            manifest_path,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )
        manifest_path.write_bytes(canonical_json_bytes(payload))
        _protect_closed_tree(backup.path, deny_delete=False)

        verified = verify_backup_set(backup.path)

        self.assertEqual(
            verified.manifest.cas_inventory_contract,
            _LEGACY_CLOSURE_CAS_INVENTORY,
        )
        self.assertEqual(
            tuple(item.sha256 for item in verified.manifest.evidence_inventory),
            self.closure.blob_sha256s,
        )
        self.assertNotIn("cas_inventory_contract", verified.manifest.body_payload())

    def test_canonical_binding_separates_backup_commit_from_live_authority_origin(self) -> None:
        source_commit, _archive_bound = resolve_verified_test_source_commit(REPO_ROOT)
        authority = self.snapshot.authority_vector.to_mapping()
        binding = CanonicalBinding(
            path=str(authority["canonical_state_path"]),
            sha256=str(authority["canonical_state_sha256"]),
            source_commit=source_commit,
            authority_vector=authority,
        )
        self.assertEqual(binding.authority_payload(), authority)
        self.assertNotIn("validation_contract_sha256", binding.to_payload())
        authority_raw = canonical_json_bytes(authority)
        from_metadata = _canonical_binding_from_metadata(
            {
                "canonical_authority_json": authority_raw.decode("utf-8"),
                "canonical_authority_digest": digest(authority_raw),
            },
            source_commit=source_commit,
        )
        self.assertEqual(from_metadata, binding)

        legacy_authority = {
            "source_class": "live_canonical",
            "canonical_state_path": authority["canonical_state_path"],
            "canonical_state_sha256": authority["canonical_state_sha256"],
            "canonical_schema_version": 2,
            "validation_contract_sha256": "1" * 64,
            "campaign_path": None,
            "campaign_sha256": None,
            "protocol_path": None,
            "protocol_sha256": None,
            "state_schema_path": "legacy/state.schema.json",
            "state_schema_sha256": "2" * 64,
            "workbench_schema_path": None,
            "workbench_schema_sha256": None,
            "architecture_sha256": "3" * 64,
            "contracts_sha256": "4" * 64,
            "status_sha256": "5" * 64,
            "testing_sha256": "6" * 64,
            "workbench_sha256": None,
            "workbench_record_revisions": [],
            "renderer_contract_version": None,
            "source_commit": None,
        }
        legacy = CanonicalBinding(
            path=str(legacy_authority["canonical_state_path"]),
            sha256=str(legacy_authority["canonical_state_sha256"]),
            source_commit=source_commit,
            authority_vector=legacy_authority,
            validation_contract_sha256="1" * 64,
        )
        legacy_authority["workbench_record_revisions"].append(
            {"ref": "forged.after.decode", "revision": 99}
        )
        self.assertEqual(
            deep_thaw(legacy.authority_vector)["workbench_record_revisions"],
            [],
        )
        self.assertIn("validation_contract_sha256", legacy.to_payload())

        installed_digest = _verify_installed_release_canonical_binding(
            legacy,
            REPO_ROOT,
            exact_source_commit=source_commit,
        )
        self.assertEqual(
            installed_digest,
            digest(canonical_json_bytes(legacy.to_payload())),
        )
        with self.assertRaises(RecoveryError) as live_contract_mismatch:
            verify_live_canonical_binding(legacy, REPO_ROOT)
        self.assertEqual(live_contract_mismatch.exception.code, "canonical_binding_stale")
        self.assertEqual(
            str(live_contract_mismatch.exception),
            "legacy validation-contract bytes changed",
        )
        with self.assertRaises(RecoveryError) as source_release_mismatch:
            _verify_installed_release_canonical_binding(
                legacy,
                REPO_ROOT,
                exact_source_commit="f" * 40,
            )
        self.assertEqual(source_release_mismatch.exception.code, "canonical_binding_stale")
        source_bound_authority = deep_thaw(legacy.authority_vector)
        source_bound_authority["source_commit"] = source_commit
        source_bound_legacy = CanonicalBinding(
            path=legacy.path,
            sha256=legacy.sha256,
            source_commit=source_commit,
            authority_vector=source_bound_authority,
            validation_contract_sha256=legacy.validation_contract_sha256,
        )
        with self.assertRaises(RecoveryError) as source_bound_contract_mismatch:
            _verify_installed_release_canonical_binding(
                source_bound_legacy,
                REPO_ROOT,
                exact_source_commit=source_commit,
            )
        self.assertEqual(
            str(source_bound_contract_mismatch.exception),
            "legacy validation-contract bytes changed",
        )
        with tempfile.TemporaryDirectory() as temporary:
            installed_root = Path(temporary).resolve()
            canonical_path = installed_root / legacy.path
            canonical_path.parent.mkdir(parents=True)
            canonical_path.write_bytes(b"different canonical state")
            with self.assertRaises(RecoveryError) as canonical_mismatch:
                _verify_installed_release_canonical_binding(
                    legacy,
                    installed_root,
                    exact_source_commit=source_commit,
                )
            self.assertEqual(canonical_mismatch.exception.code, "canonical_binding_stale")

        for malformed in (
            {**authority, "binding_version": 3},
            {**authority, "source_class": "synthetic_fixture"},
            {**authority, "source_commit": None},
            {**authority, "extra": "receipt"},
        ):
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    CanonicalBinding(
                        path=str(authority["canonical_state_path"]),
                        sha256=str(authority["canonical_state_sha256"]),
                        source_commit=source_commit,
                        authority_vector=malformed,
                    )

    def test_backup_rejects_non_live_copied_store_without_publish(self) -> None:
        source_commit, _archive_bound = resolve_verified_test_source_commit(REPO_ROOT)

        def forge_non_live_authority(stage_name, stage, _backup_report) -> None:
            if stage_name != "after_sqlite_snapshot":
                return
            authority = self.snapshot.authority_vector.to_mapping()
            authority.update(
                {
                    "source_class": "synthetic_fixture",
                    "source_commit": source_commit,
                }
            )
            authority_raw = canonical_json_bytes(authority)
            connection = sqlite3.connect(stage / "workspace.sqlite3")
            try:
                connection.execute(
                    "UPDATE workspace_metadata SET canonical_authority_json = ?, "
                    "canonical_authority_digest = ? WHERE singleton = 1",
                    (authority_raw.decode("utf-8"), digest(authority_raw)),
                )
                connection.commit()
            finally:
                connection.close()

        backup_id = "non-live-canonical-authority"
        with self.assertRaises(RecoveryError) as captured:
            create_bound_backup(
                store=self.store,
                cas=self.cas,
                backup_id=backup_id,
                authority_repo_root=REPO_ROOT,
                closure_id=self.closure.closure_id,
                fault_hook=forge_non_live_authority,
            )
        self.assertEqual(captured.exception.code, "workspace_canonical_binding_invalid")
        self.assertFalse((self.paths.backups / backup_id).exists())

    def test_backup_uses_copied_store_and_evidence_snapshot_under_concurrent_ingest(self) -> None:
        snapshot_commit = int(self.store.read_metadata()["current_project_commit"])
        claimed = []
        unreferenced = []

        def mutate_live_after_snapshot(stage, backup_report) -> None:
            del stage
            self.assertEqual(backup_report.project_commit, snapshot_commit)
            metadata = self.store.read_metadata()
            claimed.append(
                self.store.claim_writer(
                    owner="concurrent-writer",
                    creation_basis="online backup concurrency test",
                    expected_project_commit=int(metadata["current_project_commit"]),
                    expected_root_digest=str(metadata["current_root_digest"]),
                    expected_canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )
            )
            unreferenced.append(
                self.cas.ingest_bytes(
                    b"concurrent unreferenced Evidence",
                    original_name="unreferenced.txt",
                ).record
            )

        def hook(stage_name, stage, value) -> None:
            if stage_name == "after_sqlite_snapshot":
                mutate_live_after_snapshot(stage, value)

        try:
            backup = create_bound_backup(
                store=self.store,
                cas=self.cas,
                backup_id="concurrent-snapshot",
                authority_repo_root=REPO_ROOT,
                closure_id=self.closure.closure_id,
                fault_hook=hook,
            )
            self.assertEqual(backup.manifest.store.project_commit_id, snapshot_commit)
            self.assertIsNone(backup.manifest.store.current_writer_epoch)
            self.assertEqual(
                tuple(item.sha256 for item in backup.manifest.evidence_inventory),
                tuple(sorted(self.closure.blob_sha256s)),
            )
            self.assertNotIn(
                unreferenced[0].sha256,
                {item.sha256 for item in backup.manifest.evidence_inventory},
            )
            self.assertFalse((backup.path / unreferenced[0].logical_path).exists())
            self.assertTrue(self.cas.path_for_digest(unreferenced[0].sha256).exists())
            self.assertEqual(
                self.store.read_metadata()["current_writer_epoch"],
                claimed[0].epoch,
            )
        finally:
            if claimed and self.store.read_metadata()["current_writer_epoch"] == claimed[0].epoch:
                metadata = self.store.read_metadata()
                self.store.release_writer(
                    claimed[0],
                    expected_project_commit=int(metadata["current_project_commit"]),
                    expected_root_digest=str(metadata["current_root_digest"]),
                    expected_canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )

    def test_bound_backup_captures_active_writer_without_auto_resume(self) -> None:
        metadata = self.store.read_metadata()
        lease = self.store.claim_writer(
            owner="active-backup-writer",
            creation_basis="online bound-backup test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        try:
            backup = create_bound_backup(
                store=self.store,
                cas=self.cas,
                backup_id="active-writer-snapshot",
                authority_repo_root=REPO_ROOT,
                closure_id=self.closure.closure_id,
            )
            self.assertEqual(backup.manifest.store.current_writer_epoch, lease.epoch)
            self.assertEqual(backup.manifest.store.writer_lifecycle, "active")
            self.assertEqual(
                backup.manifest.takeover_classification,
                "inspection_only_active_writer",
            )
            self.assertEqual(backup.manifest.restore_test.status, "passed")
            observer = CaptureWorkspaceObserver()
            restored = prepare_side_by_side_restore(
                backup=backup,
                authority_repo_root=REPO_ROOT,
                observer=observer,
                observation_environment=ObservationEnvironment.CI,
            )
            self.assertEqual(restored.lifecycle, RecoveryLifecycle.VERIFIED_READ_ONLY)
            self.assertFalse(restored.mission_auto_resume)
            self.assertFalse(restored.selected_live_root)
            self.assertIn(EventKind.RESTORE_CHANGED, tuple(item.kind for item in observer.events))
            with self.assertRaises(RecoveryError) as takeover:
                prepare_takeover(restored, fence_proof=self.fence_reference)
            self.assertEqual(takeover.exception.code, "backup_inspection_only")
        finally:
            metadata = self.store.read_metadata()
            if metadata["current_writer_epoch"] == lease.epoch:
                self.store.release_writer(
                    lease,
                    expected_project_commit=int(metadata["current_project_commit"]),
                    expected_root_digest=str(metadata["current_root_digest"]),
                    expected_canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )


    def test_backup_fails_if_snapshot_referenced_blob_disappears_before_copy(self) -> None:
        source = self.cas.path_for_digest(self.blob.sha256)
        held = self.paths.staging / "temporarily-held-required-blob"

        def hook(stage_name, _stage, _value) -> None:
            if stage_name == "after_sqlite_snapshot":
                source.rename(held)

        try:
            with self.assertRaises(RecoveryError) as captured:
                create_bound_backup(
                    store=self.store,
                    cas=self.cas,
                    backup_id="missing-required-during-copy",
                    authority_repo_root=REPO_ROOT,
                    closure_id=self.closure.closure_id,
                    fault_hook=hook,
                )
            self.assertEqual(captured.exception.code, "backup_cas_invalid")
        finally:
            if held.exists():
                held.rename(source)
        self.assertFalse(
            (self.paths.backups / "missing-required-during-copy").exists()
        )

    def test_backup_rejects_copied_closure_with_tampered_authority_at_write(self) -> None:
        def corrupt_copied_store(stage_name, stage, _backup_report, *, corruption) -> None:
            if stage_name != "after_sqlite_snapshot":
                return
            database = stage / "workspace.sqlite3"
            connection = sqlite3.connect(database)
            try:
                journals = tuple(
                    connection.execute(
                        "SELECT sequence_no, project_commit_no, auxiliary_writes_json "
                        "FROM transition_journal ORDER BY sequence_no"
                    )
                )
                origin = next(
                    row
                    for row in journals
                    if any(
                        item.get("table") == "closure_manifest"
                        and item.get("primary_key")
                        == {"closure_id": self.closure.closure_id}
                        for item in json.loads(str(row[2]))
                    )
                )
                if corruption == "origin_authority":
                    connection.execute(
                        "UPDATE project_commit SET canonical_authority_digest = ? "
                        "WHERE commit_no = ?",
                        ("f" * 64, int(origin[1])),
                    )
                else:
                    tail = journals[-1]
                    connection.execute(
                        "UPDATE transition_journal SET predecessor_digest = ? "
                        "WHERE sequence_no = ?",
                        ("f" * 64, int(tail[0])),
                    )
                connection.commit()
            finally:
                connection.close()

        for corruption in ("origin_authority", "journal_tail"):
            with self.subTest(corruption=corruption):
                backup_id = f"tampered-closure-origin-{corruption}"
                with self.assertRaises(RecoveryError) as captured:
                    create_bound_backup(
                        store=self.store,
                        cas=self.cas,
                        backup_id=backup_id,
                        authority_repo_root=REPO_ROOT,
                        closure_id=self.closure.closure_id,
                        fault_hook=lambda *args, _corruption=corruption: corrupt_copied_store(
                            *args,
                            corruption=_corruption,
                        ),
                    )
                self.assertEqual(captured.exception.code, "backup_closure_invalid")
                self.assertFalse((self.paths.backups / backup_id).exists())

    def test_restore_seals_direct_evidence_without_automatic_deletion(self) -> None:
        backup = self.create_backup()
        self.assertTrue((backup.path / self.blob.logical_path).is_file())
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
        )
        self.assertEqual(restored.lifecycle, RecoveryLifecycle.VERIFIED_READ_ONLY)
        self.assertFalse(restored.selected_live_root)
        self.assertFalse(restored.mission_auto_resume)
        self.assertEqual(restored.root.parent, self.paths.recovery)
        self.assertTrue((restored.root / "read_only_seal.json").is_file())
        self.assertFalse(
            stat.S_IMODE((restored.root / "workspace.sqlite3").stat().st_mode)
            & stat.S_IWUSR
        )
        with self.assertRaises(sqlite3.OperationalError):
            connection = sqlite3.connect(restored.root / "workspace.sqlite3")
            try:
                connection.execute("CREATE TABLE forbidden_mutation(id TEXT PRIMARY KEY)")
            finally:
                connection.close()
        if os.name == "nt":
            with self.assertRaises(PermissionError):
                (restored.root / "forbidden-new-file").write_bytes(b"forbidden")
        fence = json.loads((restored.root / "deletion_fence.json").read_text(encoding="utf-8"))
        self.assertEqual(fence["deletion_directives"], [])
        self.assertEqual(fence["tombstones"], [])
        self.assertFalse(fence["automatic_byte_deletion"])
        self.assertTrue((restored.root / self.blob.logical_path).exists())
        self.assertEqual(
            restored.verification.evidence_count,
            len(self.closure.blob_sha256s),
        )
        self.assertTrue(self.cas.path_for_digest(self.blob.sha256).exists())
        self.assertEqual(self.canonical_path.read_bytes(), self.canonical_bytes)

    def test_incomplete_corrupt_missing_unsafe_or_fabricated_backup_fails_closed(self) -> None:
        incomplete = self.create_backup("incomplete")
        self.rewrite_manifest(incomplete.path, lambda value: value.__setitem__("complete", False))
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(incomplete.path)
        self.assertEqual(captured.exception.code, "backup_incomplete")

        corrupt_db = self.create_backup("corrupt-db")
        self.unlock_fixture_tree(corrupt_db.path)
        db_path = corrupt_db.path / "workspace.sqlite3"
        os.chmod(db_path, stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600)
        db_path.write_bytes(b"not sqlite")
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(corrupt_db.path)
        self.assertEqual(captured.exception.code, "backup_sqlite_corrupt")

        missing_blob = self.create_backup("missing-blob")
        self.unlock_fixture_tree(missing_blob.path)
        blob_path = missing_blob.path / self.blob.logical_path
        os.chmod(blob_path, stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600)
        blob_path.unlink()
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(missing_blob.path)
        self.assertEqual(captured.exception.code, "backup_cas_invalid")

        unsafe = self.create_backup("unsafe-path")
        def mutate(value):
            value["evidence_inventory"][0]["logical_path"] = "../../escape"
            value["evidence_root_sha256"] = digest(
                canonical_json_bytes(value["evidence_inventory"])
            )
        self.rewrite_manifest(unsafe.path, mutate)
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(unsafe.path)
        self.assertEqual(captured.exception.code, "backup_manifest_invalid")

        fabricated_restore = self.create_backup("fabricated-restore")
        self.rewrite_manifest(
            fabricated_restore.path,
            lambda value: value["restore_test"].__setitem__("status", "passed-without-test"),
        )
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(fabricated_restore.path)
        self.assertEqual(captured.exception.code, "backup_not_restore_tested")

        forged_restore_binding = self.create_backup("forged-restore-binding")

        def forge_restore_receipt(value):
            receipt = value["restore_test"]
            receipt["evidence_count"] = 999
            receipt_body = {
                key: item for key, item in receipt.items() if key != "receipt_sha256"
            }
            receipt["receipt_sha256"] = digest(canonical_json_bytes(receipt_body))

        self.rewrite_manifest(forged_restore_binding.path, forge_restore_receipt)
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(forged_restore_binding.path)
        self.assertEqual(captured.exception.code, "backup_not_restore_tested")

        forged_store = self.create_backup("forged-store-binding")
        self.rewrite_manifest(
            forged_store.path,
            lambda value: value["store"].__setitem__(
                "root_identity", digest("fabricated store root")
            ),
        )
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(forged_store.path)
        self.assertEqual(captured.exception.code, "backup_store_binding_invalid")

        forged_metadata = self.create_backup("forged-evidence-metadata")
        self.rewrite_manifest(
            forged_metadata.path,
            lambda value: value.__setitem__("evidence_metadata_sha256", "0" * 64),
        )
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(forged_metadata.path)
        self.assertEqual(captured.exception.code, "backup_evidence_metadata_invalid")

        forged_migration = self.create_backup("forged-migration-history")

        def forge_migration_history(value):
            history = value["store"]["migration_history"]
            history[0]["name"] = "caller-asserted-migration"
            value["store"]["migration_history_sha256"] = digest(
                canonical_json_bytes(history)
            )

        self.rewrite_manifest(forged_migration.path, forge_migration_history)
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(forged_migration.path)
        self.assertEqual(captured.exception.code, "backup_store_binding_invalid")

        displaced = self.root / "outside-workspace-paths" / "displaced"
        shutil.copytree(self.create_backup("displaced").path, displaced)
        with self.assertRaises(RecoveryError) as captured:
            verify_backup_set(displaced)
        self.assertEqual(captured.exception.code, "backup_path_invalid")

    def test_unclean_restart_and_takeover_pending_have_no_generic_active_transition(self) -> None:
        state = begin_recovery(
            RecoveryLifecycle.ACTIVE,
            writer_epoch=7,
            clean_shutdown_observed=False,
        )
        self.assertEqual(state.lifecycle, RecoveryLifecycle.RECOVERING)
        self.assertFalse(state.mission_auto_resume)
        verified = transition_recovery(
            state,
            RecoveryLifecycle.VERIFIED_READ_ONLY,
            reason="closure checks passed",
        )
        pending = transition_recovery(
            verified,
            RecoveryLifecycle.TAKEOVER_PENDING,
            reason="explicit fencing review",
        )
        with self.assertRaises(RecoveryError) as captured:
            transition_recovery(pending, RecoveryLifecycle.ACTIVE, reason="shortcut")
        self.assertEqual(captured.exception.code, "invalid_recovery_transition")


    def test_takeover_rejects_direct_evidence_that_is_not_a_writer_fence(self) -> None:
        backup = self.create_backup()
        self.assertEqual(backup.manifest.store.writer_epoch_high_watermark, 1)
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
        )
        with self.assertRaises(RecoveryError) as captured:
            prepare_takeover(restored, fence_proof=self.fence_reference)
        self.assertEqual(captured.exception.code, "writer_fence_evidence_invalid")
        self.assertTrue((restored.root / "read_only_seal.json").is_file())
        self.assertFalse((restored.root / ".takeover-unseal.json").exists())
        source_metadata = self.store.read_metadata()
        self.assertEqual(source_metadata["lifecycle"], "quiesced")
        self.assertIsNone(source_metadata["current_writer_epoch"])

    def test_offline_migration_requires_the_verified_backup_object(self) -> None:
        backup = self.create_backup()
        with self.assertRaises(RecoveryError) as captured:
            prepare_offline_migration(
                backup=backup.manifest.manifest_sha256,  # type: ignore[arg-type]
                target_schema_version=backup.manifest.store.schema_version + 1,
                lifecycle=RecoveryLifecycle.OFFLINE,
            )
        self.assertEqual(captured.exception.code, "verified_backup_required")
        with self.assertRaises(RecoveryError) as captured:
            prepare_offline_migration(
                backup=backup,
                target_schema_version=backup.manifest.store.schema_version - 1,
                lifecycle=RecoveryLifecycle.OFFLINE,
            )
        self.assertEqual(captured.exception.code, "automatic_downgrade_forbidden")
        with self.assertRaises(RecoveryError) as captured:
            prepare_offline_migration(
                backup=backup,
                target_schema_version=backup.manifest.store.schema_version,
                lifecycle=RecoveryLifecycle.OFFLINE,
            )
        self.assertEqual(captured.exception.code, "migration_not_required")
        with self.assertRaises(RecoveryError) as captured:
            prepare_offline_migration(
                backup=backup,
                target_schema_version=backup.manifest.store.schema_version + 1,
                lifecycle=RecoveryLifecycle.OFFLINE,
            )
        self.assertEqual(captured.exception.code, "migration_target_unregistered")


if __name__ == "__main__":
    unittest.main()
