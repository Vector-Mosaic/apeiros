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
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.attempt_contract import (  # noqa: E402
    inactive_inbox_record,
    validate_attempt_result_envelope,
    validate_session_execution_intent,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
    prepare_evidence_security_disposition,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.migration_executor import execute_offline_migration  # noqa: E402
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.observability import (  # noqa: E402
    CaptureWorkspaceObserver,
    EventKind,
    ObservationEnvironment,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
    _has_sealed_compatible_busy_retry_profile,
    _iter_statements,
    connection_profile,
    load_migrations,
    open_snapshot_connection,
    schema_object_digest,
)
from research_core.workspace_recovery import (  # noqa: E402
    CanonicalBinding,
    ExternalReconciliation,
    RecoveryError,
    RecoveryLifecycle,
    TakeoverPermit,
    WriterFenceProof,
    _LEGACY_CLOSURE_CAS_INVENTORY,
    _SNAPSHOT_REFERENCE_CAS_INVENTORY,
    _acquire_rebackup_lease,
    _canonical_binding_from_metadata,
    _committed_blob_digests,
    _derive_external_reconciliation,
    _execute_restore_copy,
    _existing_rebackup_stage,
    _issue_verified_backup_integrity_authority,
    _history_set_digest,
    _load_persisted_backup_evidence,
    _migration_history,
    _protect_closed_tree,
    _require_migrated_backup_match,
    _rebackup_stage_document,
    _rebackup_stage_path,
    _restore_test_record,
    _remove_tree,
    _remove_windows_write_deny,
    _sqlite_integrity,
    _store_mode_binding_from_metadata,
    _verify_recovery_snapshot_semantics,
    begin_recovery,
    confirm_explicit_takeover,
    create_bound_backup,
    prepare_offline_migration,
    prepare_side_by_side_restore,
    prepare_takeover,
    rebackup_verified_offline_migration,
    transition_recovery,
    verify_backup_set,
)
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    RevisionWrite,
    WorkspaceStore,
    _issue_revision_command_authority,
    _verify_historical_schema7_snapshot,
)
from research_core_test_support import (  # noqa: E402
    StoreBoundMissionSemanticOutputFixture,
    intent_document,
    mission_bundle_document,
    resolve_verified_test_source_commit,
    result_document,
)


def digest(value: bytes | str) -> str:
    raw = value if isinstance(value, bytes) else value.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def structured_digest(payload) -> str:
    return digest(canonical_json_bytes(payload))


_REBACKUP_CRASH_WORKER_ENV = "RESEARCH_CORE_REBACKUP_CRASH_WORKER"


def _run_rebackup_crash_worker() -> None:
    configuration = json.loads(os.environ[_REBACKUP_CRASH_WORKER_ENV])
    source_commit = str(configuration["source_commit"])
    with patch(
        "research_core.workspace_recovery._git_head",
        return_value=source_commit,
    ):
        backup = verify_backup_set(Path(configuration["backup_path"]))
        debug_connection = open_snapshot_connection(
            backup.path / "workspace.sqlite3"
        )
        try:
            debug_profile = connection_profile(debug_connection)
            debug_attached = tuple(
                tuple(row)
                for row in debug_connection.execute("PRAGMA database_list")
            )
            debug_temporary = int(
                debug_connection.execute(
                    "SELECT COUNT(*) FROM sqlite_temp_master"
                ).fetchone()[0]
            )
            print(
            repr(
                (
                    debug_profile,
                    debug_attached,
                    debug_temporary,
                    _has_sealed_compatible_busy_retry_profile(debug_profile),
                    (
                        len(debug_attached) != 1,
                        str(debug_attached[0][1]) != "main",
                        bool(debug_temporary),
                        not debug_profile.foreign_keys,
                        debug_profile.journal_mode != "delete",
                        debug_profile.synchronous != 2,
                        not _has_sealed_compatible_busy_retry_profile(debug_profile),
                        debug_profile.trusted_schema,
                    ),
                )
            ),
            file=sys.stderr,
            flush=True,
        )
            _verify_historical_schema7_snapshot(debug_connection)
        finally:
            debug_connection.close()
        plan = prepare_offline_migration(
            backup=backup,
            target_schema_version=8,
            lifecycle=RecoveryLifecycle(backup.manifest.store.writer_lifecycle),
        )
        result = execute_offline_migration(
            plan=plan,
            backup=backup,
            migration_id=str(configuration["migration_id"]),
            actor="test.rebackup-crash-worker",
        )

        def crash(point, _stage, _value):
            if point == configuration.get("crash_point"):
                os._exit(86)

        rebackup_verified_offline_migration(
            source_backup=backup,
            migration_result=result,
            backup_id=str(configuration["rebackup_id"]),
            authority_repo_root=Path(configuration["repo_root"]),
            fault_hook=crash,
        )
    os._exit(0)




def build_valid_closure(
    cas: EvidenceCAS,
    record,
    canonical_pre_state,
    *,
    evidence_digests,
    provenance_digests,
    independence_digests,
):
    members = (
        ClosureMember(
            "candidate",
            "candidate.1",
            1,
            digest("candidate"),
            references=(
                ClosureReference("evidence", "evidence", "evidence.1", 1),
                ClosureReference("evidence", "evidence", "evidence.fence", 1),
                ClosureReference("dependency", "dependency", "dependency.1", 1),
            ),
        ),
        ClosureMember(
            "evidence",
            "evidence.1",
            1,
            evidence_digests["evidence.1"],
            references=(
                ClosureReference("blob", "blob", record.sha256),
                ClosureReference("provenance", "provenance", "provenance.1", 1),
                ClosureReference(
                    "independence_disclosure",
                    "independence_disclosure",
                    "independence.1",
                    1,
                ),
            ),
        ),
        ClosureMember(
            "evidence",
            "evidence.fence",
            1,
            evidence_digests["evidence.fence"],
            references=(
                ClosureReference("blob", "blob", record.sha256),
                ClosureReference("provenance", "provenance", "provenance.fence", 1),
                ClosureReference(
                    "independence_disclosure",
                    "independence_disclosure",
                    "independence.fence",
                    1,
                ),
            ),
        ),
        ClosureMember(
            "provenance", "provenance.1", 1, provenance_digests["provenance.1"]
        ),
        ClosureMember(
            "provenance",
            "provenance.fence",
            1,
            provenance_digests["provenance.fence"],
        ),
        ClosureMember(
            "independence_disclosure",
            "independence.1",
            1,
            independence_digests["independence.1"],
        ),
        ClosureMember(
            "independence_disclosure",
            "independence.fence",
            1,
            independence_digests["independence.fence"],
        ),
        ClosureMember("dependency", "dependency.1", 1, digest("dependency")),
        ClosureMember("blob", record.sha256, None, record.sha256),
    )
    return build_closure_manifest(
        closure_id="closure.1",
        root=ClosureReference("candidate", "candidate", "candidate.1", 1),
        members=members,
        blobs={record.sha256: record},
        cas=cas,
        canonical_pre_state=canonical_pre_state,
    )


def build_retired_closure(
    cas: EvidenceCAS,
    record,
    canonical_pre_state,
    *,
    evidence_digest: str,
    provenance_digest: str,
    independence_digest: str,
):
    members = (
        ClosureMember(
            "candidate",
            "candidate.retired",
            1,
            digest("candidate.retired"),
            references=(
                ClosureReference("evidence", "evidence", "evidence.retired", 1),
                ClosureReference("dependency", "dependency", "dependency.retired", 1),
            ),
        ),
        ClosureMember(
            "evidence",
            "evidence.retired",
            1,
            evidence_digest,
            references=(
                ClosureReference("blob", "blob", record.sha256),
                ClosureReference(
                    "provenance", "provenance", "provenance.retired", 1
                ),
                ClosureReference(
                    "independence_disclosure",
                    "independence_disclosure",
                    "independence.retired",
                    1,
                ),
            ),
        ),
        ClosureMember(
            "provenance", "provenance.retired", 1, provenance_digest
        ),
        ClosureMember(
            "independence_disclosure",
            "independence.retired",
            1,
            independence_digest,
        ),
        ClosureMember(
            "dependency", "dependency.retired", 1, digest("dependency.retired")
        ),
        ClosureMember("blob", record.sha256, None, record.sha256),
    )
    return build_closure_manifest(
        closure_id="closure.retired",
        root=ClosureReference("candidate", "candidate", "candidate.retired", 1),
        members=members,
        blobs={record.sha256: record},
        cas=cas,
        canonical_pre_state=canonical_pre_state,
    )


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

    def test_complete_blob_inventory_includes_unreferenced_committed_rows(self) -> None:
        with sqlite3.connect(":memory:") as connection:
            connection.executescript(
                """
                CREATE TABLE blob(sha256 TEXT PRIMARY KEY);
                CREATE TABLE evidence_blob(
                    blob_sha256 TEXT REFERENCES blob(sha256)
                );
                CREATE TABLE card11_activation_binding(
                    source_blob_sha256 TEXT REFERENCES blob(sha256)
                );
                CREATE TABLE card11_campaign_observation(
                    source_blob_sha256 TEXT REFERENCES blob(sha256)
                );
                CREATE TABLE raw_capture_artifact(
                    capture_blob_sha256 TEXT REFERENCES blob(sha256)
                );
                """
            )
            referenced = tuple(digest(f"referenced-{index}") for index in range(4))
            orphan = digest("true-orphan")
            connection.executemany(
                "INSERT INTO blob(sha256) VALUES (?)",
                ((value,) for value in (*referenced, orphan)),
            )
            for table, column, value in (
                ("evidence_blob", "blob_sha256", referenced[0]),
                (
                    "card11_activation_binding",
                    "source_blob_sha256",
                    referenced[1],
                ),
                (
                    "card11_campaign_observation",
                    "source_blob_sha256",
                    referenced[2],
                ),
                (
                    "raw_capture_artifact",
                    "capture_blob_sha256",
                    referenced[3],
                ),
            ):
                connection.execute(
                    f"INSERT INTO {table}({column}) VALUES (?)",
                    (value,),
                )

            self.assertEqual(
                _committed_blob_digests(connection),
                tuple(sorted((*referenced, orphan))),
            )

    def test_complete_blob_inventory_does_not_depend_on_child_fk_schema(self) -> None:
        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE TABLE blob(sha256 TEXT PRIMARY KEY)")
            committed = (digest("first"), digest("second"))
            connection.executemany(
                "INSERT INTO blob(sha256) VALUES (?)",
                ((value,) for value in committed),
            )
            self.assertEqual(
                _committed_blob_digests(connection),
                tuple(sorted(committed)),
            )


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

    def stage_document(
        self,
        *,
        source_manifest_sha256: str | None = None,
    ) -> dict:
        return _rebackup_stage_document(
            backup_id=self.backup_id,
            source_manifest_sha256=(
                source_manifest_sha256 or self.source_manifest_sha256
            ),
            migration_result_sha256=self.migration_result_sha256,
        )

    def crash_stage_process(self, state: str, *, source_sha256: str | None = None) -> None:
        source_digest = source_sha256 or self.source_manifest_sha256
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
    _write_exclusive,
)

paths = WorkspacePaths.from_root(Path(sys.argv[2]).resolve())
backup_id = sys.argv[3]
source_digest = sys.argv[4]
result_digest = sys.argv[5]
state = sys.argv[6]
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
    stage = _rebackup_stage_path(
        paths,
        stage_document=document,
        owner_lease_id=lease.lease_id,
    )
    stage.mkdir(mode=0o700)
    _fsync_directory(paths.backups)
    if state == "manifest":
        _write_exclusive(stage / "manifest.json", b"{}", read_only=True)
        _fsync_directory(stage)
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
                source_digest,
                self.migration_result_sha256,
                state,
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

    def test_unowned_and_foreign_stage_directories_fail_closed(self) -> None:
        document = self.stage_document()
        operation_prefix = (
            f".stage-{self.backup_id}-{document['binding_sha256'][:32]}"
        )
        cases = (
            self.paths.backups / operation_prefix,
            _rebackup_stage_path(
                self.paths,
                stage_document=document,
                owner_lease_id="lease-" + "f" * 32,
            ),
        )
        for candidate in cases:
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
                shutil.rmtree(candidate)

    def test_abandoned_predecessor_with_different_scope_cannot_be_adopted(self) -> None:
        different_source = "c" * 64
        self.crash_stage_process("mkdir", source_sha256=different_source)
        document = self.stage_document()
        stale_stage = next(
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
            self.assertTrue(stale_stage.exists())

        _remove_tree(stale_stage, owned_parent=self.paths.backups)
        self.crash_stage_process("mkdir")
        unsafe_stage = next(
            self.paths.backups.glob(f".stage-{self.backup_id}-*")
        )
        outside = self.root / "outside-stage-tree"
        outside.mkdir()
        unsafe_child = unsafe_stage / "foreign-tree"
        try:
            unsafe_child.symlink_to(outside, target_is_directory=True)
        except OSError:
            _remove_tree(unsafe_stage, owned_parent=self.paths.backups)
            unsafe_stage.write_text("not a directory", encoding="utf-8")
            self.addCleanup(unsafe_stage.unlink, missing_ok=True)
        else:
            self.addCleanup(unsafe_child.unlink, missing_ok=True)

        predecessor_name = unsafe_stage.name
        with _acquire_rebackup_lease(
            self.paths,
            backup_id=self.backup_id,
            source_manifest_sha256=self.source_manifest_sha256,
            migration_result_sha256=self.migration_result_sha256,
        ) as lease:
            self.assertTrue(lease.prior_abandoned)
            self.assertEqual(lease.predecessor_scope_sha256, lease.scope_sha256)
            with self.assertRaises(RecoveryError) as unsafe:
                _existing_rebackup_stage(
                    self.paths,
                    backup_id=self.backup_id,
                    stage_document=document,
                    inventory=(),
                    lease=lease,
                )
            self.assertEqual(unsafe.exception.code, "rebackup_stage_invalid")
            self.assertTrue(unsafe_stage.exists())
            self.assertEqual(unsafe_stage.name, predecessor_name)
            self.assertFalse(
                _rebackup_stage_path(
                    self.paths,
                    stage_document=document,
                    owner_lease_id=lease.lease_id,
                ).exists()
            )

    def test_exact_current_owner_classifies_partial_and_copied_states(self) -> None:
        document = self.stage_document()
        with _acquire_rebackup_lease(
            self.paths,
            backup_id=self.backup_id,
            source_manifest_sha256=self.source_manifest_sha256,
            migration_result_sha256=self.migration_result_sha256,
        ) as lease:
            stage = _rebackup_stage_path(
                self.paths,
                stage_document=document,
                owner_lease_id=lease.lease_id,
            )
            stage.mkdir()
            observed_stage, state = _existing_rebackup_stage(
                self.paths,
                backup_id=self.backup_id,
                stage_document=document,
                inventory=(),
                lease=lease,
            )
            self.assertEqual((observed_stage, state), (stage, "partial"))
            (stage / "workspace.sqlite3").write_bytes(b"copied")
            observed_stage, state = _existing_rebackup_stage(
                self.paths,
                backup_id=self.backup_id,
                stage_document=document,
                inventory=(),
                lease=lease,
            )
            self.assertEqual((observed_stage, state), (stage, "copied"))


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
        loaded = load_canonical_snapshot(
            REPO_ROOT,
            source_commit=source_commit,
        )
        self.assertTrue(loaded.ok, loaded.failure)
        self.snapshot = loaded.value
        assert self.snapshot is not None
        self.canonical_path = self.snapshot.authorized_path
        self.canonical_bytes = self.canonical_path.read_bytes()
        self.store = WorkspaceStore.initialize(
            self.paths,
            project_id="riemann_hypothesis",
            canonical_authority=self.snapshot.authority_vector.to_mapping(),
            actor="test.fixture",
        )
        self.paths = self.store.paths
        self.cas = EvidenceCAS(self.paths)
        installed = self.cas.ingest_bytes(
            b"sealed exact Evidence", original_name="evidence.txt"
        ).record
        self.blob = replace(installed, availability_state="verified_available")
        self.retired_blob = self.cas.ingest_bytes(
            b"security-retired Evidence", original_name="retired.txt"
        ).record
        metadata = self.store.read_metadata()
        lease = self.store.claim_writer(
            owner="source-writer",
            creation_basis="persist recovery fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(metadata["canonical_authority_digest"]),
        )
        fence_scope = {
            "project_id": self.store.project_id,
            "root_identity": self.paths.root_identity,
            "prior_epoch": lease.epoch,
            "prior_owner": lease.owner,
            "old_writer_cannot_write": True,
            "fence_method": "quiesced epoch plus external host fence",
            "verification_reference": "fixture://writer-fence/1",
        }
        evidence = EvidenceItemRevision(
            evidence_id="evidence.1",
            revision=1,
            subtype="derivation",
            subject={"candidate_id": "candidate.1"},
            exact_scope="recovery fixture",
            rigor="exact_symbolic",
            limitations=("fixture only",),
            non_inferences=("does not establish RH",),
            security_classification="internal",
            retention="retain",
            blob_roles=(("primary", self.blob.sha256),),
            availability_state="verified_available",
        )
        fence_evidence = EvidenceItemRevision(
            evidence_id="evidence.fence",
            revision=1,
            subtype="writer_fence_proof",
            subject={"workspace": self.store.project_id},
            exact_scope=fence_scope,  # type: ignore[arg-type]
            rigor="operational_readback",
            limitations=("fixture only",),
            non_inferences=("does not establish mathematics",),
            security_classification="internal",
            retention="retain",
            blob_roles=(("supporting", self.blob.sha256),),
            availability_state="verified_available",
        )
        evidence_digests = {
            evidence.evidence_id: structured_digest(evidence.to_payload()),
            fence_evidence.evidence_id: structured_digest(fence_evidence.to_payload()),
        }
        provenance_payloads = {
            "provenance.1": {
                "provenance_id": "provenance.1",
                "evidence_id": "evidence.1",
                "evidence_revision": 1,
                "origin": {"source": "fixture"},
                "activity": {"kind": "seal"},
                "agent": {"id": "agent"},
                "tool": {"id": "unittest"},
                "input": {"digest": self.blob.sha256},
                "transformation": {"kind": "none"},
                "custody": {"state": "sealed"},
            },
            "provenance.fence": {
                "provenance_id": "provenance.fence",
                "evidence_id": "evidence.fence",
                "evidence_revision": 1,
                "origin": {"source": "fixture"},
                "activity": {"kind": "fence-readback"},
                "agent": {"id": "agent"},
                "tool": {"id": "unittest"},
                "input": {"epoch": lease.epoch},
                "transformation": {"kind": "none"},
                "custody": {"state": "sealed"},
            },
        }
        independence_payloads = {
            "independence.1": {
                "disclosure_id": "independence.1",
                "evidence_id": "evidence.1",
                "evidence_revision": 1,
                "model": {"model": "fixture"},
                "exposure": {"context": "minimal"},
                "method": {"method": "test"},
                "sources": [],
                "implementation": {"shared": False},
                "environment": {"kind": "temporary"},
                "correlation": {"known": []},
            },
            "independence.fence": {
                "disclosure_id": "independence.fence",
                "evidence_id": "evidence.fence",
                "evidence_revision": 1,
                "model": {"model": "fixture"},
                "exposure": {"context": "minimal"},
                "method": {"method": "operational-readback"},
                "sources": [],
                "implementation": {"shared": False},
                "environment": {"kind": "temporary"},
                "correlation": {"known": []},
            },
        }
        self.closure = build_valid_closure(
            self.cas,
            self.blob,
            self.snapshot.authority_vector.to_mapping(),
            evidence_digests=evidence_digests,
            provenance_digests={
                key: structured_digest(value) for key, value in provenance_payloads.items()
            },
            independence_digests={
                key: structured_digest(value) for key, value in independence_payloads.items()
            },
        )
        retired_available_evidence = EvidenceItemRevision(
            evidence_id="evidence.retired",
            revision=1,
            subtype="security_retired",
            subject={"fixture": True},
            exact_scope="retired source before security disposition",
            rigor="operational",
            limitations=("fixture",),
            non_inferences=("not usable",),
            security_classification="restricted",
            retention="tombstone",
            blob_roles=(("retired_source", self.retired_blob.sha256),),
            availability_state="verified_available",
        )
        retired_evidence = EvidenceItemRevision(
            evidence_id="evidence.retired",
            revision=2,
            subtype="security_retired",
            subject={"fixture": True},
            exact_scope="retired by separately authorized security disposition",
            rigor="operational",
            limitations=("fixture",),
            non_inferences=("not usable",),
            security_classification="restricted",
            retention="tombstone",
            blob_roles=(("retired_source", self.retired_blob.sha256),),
            availability_state="unavailable",
        )
        retired_provenance = {
            "provenance_id": "provenance.retired",
            "evidence_id": "evidence.retired",
            "evidence_revision": 1,
            "origin": {"source": "fixture"},
            "activity": {"kind": "seal-before-security-disposition"},
            "agent": {"id": "agent"},
            "tool": {"id": "unittest"},
            "input": {"digest": self.retired_blob.sha256},
            "transformation": {"kind": "none"},
            "custody": {"state": "sealed"},
        }
        retired_independence = {
            "disclosure_id": "independence.retired",
            "evidence_id": "evidence.retired",
            "evidence_revision": 1,
            "model": {"model": "fixture"},
            "exposure": {"context": "minimal"},
            "method": {"method": "security-disposition-recovery-test"},
            "sources": [],
            "implementation": {"shared": False},
            "environment": {"kind": "temporary"},
            "correlation": {"known": []},
        }
        self.retired_closure = build_retired_closure(
            self.cas,
            self.retired_blob,
            self.snapshot.authority_vector.to_mapping(),
            evidence_digest=structured_digest(retired_available_evidence.to_payload()),
            provenance_digest=structured_digest(retired_provenance),
            independence_digest=structured_digest(retired_independence),
        )
        self.security_authorization = {
            "actor": "test.security-authority",
            "basis": "disposable recovery qualification fixture",
            "scope": {
                "project_id": self.store.project_id,
                "evidence_id": retired_evidence.evidence_id,
                "evidence_revision": retired_evidence.revision,
                "blob_sha256s": [self.retired_blob.sha256],
            },
        }
        self.security_disposition = prepare_evidence_security_disposition(
            evidence=retired_evidence,
            authorization=self.security_authorization,
            reason="security deletion fixture",
            blob_sha256s=(self.retired_blob.sha256,),
            directive_id="deletion.1",
            tombstone_id="tombstone.1",
        )
        self.directive = self.security_disposition.directive
        self.tombstone = self.security_disposition.tombstone
        auxiliary: list[AuxiliaryWrite] = [
            AuxiliaryWrite(
                AuxiliaryTable.BLOB,
                {
                    "sha256": self.blob.sha256,
                    "byte_length": self.blob.length,
                    "media_type": self.blob.media_type,
                    "encoding": self.blob.encoding,
                    "integrity_state": "verified",
                    "availability_state": "verified_available",
                    "logical_cas_path": self.blob.logical_path,
                    "first_verified_at": self.blob.first_verified_at,
                    "last_verified_at": self.blob.last_verified_at,
                    "quarantine_state": "clear",
                },
            ),
        ]
        for item, exact_scope in ((evidence, {"scope": evidence.exact_scope}), (fence_evidence, fence_scope)):
            auxiliary.extend(
                [
                    AuxiliaryWrite(
                        AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                        {
                            "evidence_id": item.evidence_id,
                            "revision": item.revision,
                            "subtype": item.subtype,
                            "subject_json": dict(item.subject),
                            "exact_scope_json": exact_scope,
                            "rigor": item.rigor,
                            "limitations_json": list(item.limitations),
                            "non_inferences_json": list(item.non_inferences),
                            "security_json": {"classification": item.security_classification},
                            "retention_json": {"policy": item.retention},
                            "availability_state": "verified_available",
                            "payload_digest": evidence_digests[item.evidence_id],
                        },
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.EVIDENCE_BLOB,
                        {
                            "evidence_id": item.evidence_id,
                            "evidence_revision": item.revision,
                            "ordinal": 0,
                            "role": item.blob_roles[0][0],
                            "blob_sha256": self.blob.sha256,
                        },
                    ),
                ]
            )
        for payload in provenance_payloads.values():
            auxiliary.append(
                AuxiliaryWrite(
                    AuxiliaryTable.PROVENANCE_EVENT,
                    {
                        "provenance_id": payload["provenance_id"],
                        "evidence_id": payload["evidence_id"],
                        "evidence_revision": payload["evidence_revision"],
                        "origin_json": payload["origin"],
                        "activity_json": payload["activity"],
                        "agent_json": payload["agent"],
                        "tool_json": payload["tool"],
                        "input_json": payload["input"],
                        "transformation_json": payload["transformation"],
                        "custody_json": payload["custody"],
                    },
                )
            )
        for payload in independence_payloads.values():
            auxiliary.append(
                AuxiliaryWrite(
                    AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                    {
                        "disclosure_id": payload["disclosure_id"],
                        "evidence_id": payload["evidence_id"],
                        "evidence_revision": payload["evidence_revision"],
                        "model_json": payload["model"],
                        "exposure_json": payload["exposure"],
                        "method_json": payload["method"],
                        "sources_json": payload["sources"],
                        "implementation_json": payload["implementation"],
                        "environment_json": payload["environment"],
                        "correlation_json": payload["correlation"],
                    },
                )
            )
        auxiliary.extend(
            [
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_RELATION,
                    {
                        "relation_id": "relation.1",
                        "source_evidence_id": "evidence.1",
                        "source_revision": 1,
                        "target_evidence_id": "evidence.fence",
                        "target_revision": 1,
                        "relation_kind": "consumer_use",
                        "scope_json": {"scope": "recovery"},
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.CLOSURE_MANIFEST,
                    {
                        "closure_id": self.closure.closure_id,
                        "root_kind": self.closure.root.target_kind,
                        "root_digest": self.closure.manifest_sha256,
                        "members_json": [item.to_payload() for item in self.closure.members],
                        "contract_json": self.closure.to_payload(),
                    },
                ),
            ]
        )
        closure_auxiliary = tuple(auxiliary)
        command_envelope = {
            "command_id": "command.persist.recovery-fixture",
            "actor": lease.owner,
            "command_kind": "commit_verified_evidence_bundle",
            "request": {"closure_id": self.closure.closure_id},
            "writes": (),
            "auxiliary_writes": closure_auxiliary,
            "evidence_head_advances": (
                EvidenceHeadAdvance("evidence.1", 1, evidence_digests["evidence.1"]),
                EvidenceHeadAdvance(
                    "evidence.fence", 1, evidence_digests["evidence.fence"]
                ),
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }
        command_authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.EVIDENCE,
            source=self.closure,
            project_id=self.store.project_id,
            root_identity=self.store.paths.root_identity,
            **command_envelope,
        )
        self.store.apply_revision_command(
            lease=lease,
            command_authority=command_authority,
            **command_envelope,
        )
        retired_closure_auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.BLOB,
                {
                    "sha256": self.retired_blob.sha256,
                    "byte_length": self.retired_blob.length,
                    "media_type": self.retired_blob.media_type,
                    "encoding": self.retired_blob.encoding,
                    "integrity_state": "verified",
                    "availability_state": "verified_available",
                    "logical_cas_path": self.retired_blob.logical_path,
                    "first_verified_at": self.retired_blob.first_verified_at,
                    "last_verified_at": self.retired_blob.last_verified_at,
                    "quarantine_state": "clear",
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": retired_available_evidence.evidence_id,
                    "revision": retired_available_evidence.revision,
                    "subtype": retired_available_evidence.subtype,
                    "subject_json": dict(retired_available_evidence.subject),
                    "exact_scope_json": {
                        "scope": retired_available_evidence.exact_scope
                    },
                    "rigor": retired_available_evidence.rigor,
                    "limitations_json": list(retired_available_evidence.limitations),
                    "non_inferences_json": list(
                        retired_available_evidence.non_inferences
                    ),
                    "security_json": {
                        "classification": retired_available_evidence.security_classification
                    },
                    "retention_json": {
                        "policy": retired_available_evidence.retention
                    },
                    "availability_state": retired_available_evidence.availability_state,
                    "payload_digest": structured_digest(
                        retired_available_evidence.to_payload()
                    ),
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_BLOB,
                {
                    "evidence_id": retired_available_evidence.evidence_id,
                    "evidence_revision": retired_available_evidence.revision,
                    "ordinal": 0,
                    "role": retired_available_evidence.blob_roles[0][0],
                    "blob_sha256": self.retired_blob.sha256,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.PROVENANCE_EVENT,
                {
                    "provenance_id": retired_provenance["provenance_id"],
                    "evidence_id": retired_provenance["evidence_id"],
                    "evidence_revision": retired_provenance["evidence_revision"],
                    "origin_json": retired_provenance["origin"],
                    "activity_json": retired_provenance["activity"],
                    "agent_json": retired_provenance["agent"],
                    "tool_json": retired_provenance["tool"],
                    "input_json": retired_provenance["input"],
                    "transformation_json": retired_provenance["transformation"],
                    "custody_json": retired_provenance["custody"],
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                {
                    "disclosure_id": retired_independence["disclosure_id"],
                    "evidence_id": retired_independence["evidence_id"],
                    "evidence_revision": retired_independence["evidence_revision"],
                    "model_json": retired_independence["model"],
                    "exposure_json": retired_independence["exposure"],
                    "method_json": retired_independence["method"],
                    "sources_json": retired_independence["sources"],
                    "implementation_json": retired_independence["implementation"],
                    "environment_json": retired_independence["environment"],
                    "correlation_json": retired_independence["correlation"],
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.CLOSURE_MANIFEST,
                {
                    "closure_id": self.retired_closure.closure_id,
                    "root_kind": self.retired_closure.root.target_kind,
                    "root_digest": self.retired_closure.manifest_sha256,
                    "members_json": [
                        item.to_payload() for item in self.retired_closure.members
                    ],
                    "contract_json": self.retired_closure.to_payload(),
                },
            ),
        )
        retired_metadata = self.store.read_metadata()
        retired_envelope = {
            "command_id": "command.persist.retired-recovery-source",
            "actor": lease.owner,
            "command_kind": "commit_verified_evidence_bundle",
            "request": {"closure_id": self.retired_closure.closure_id},
            "writes": (),
            "auxiliary_writes": retired_closure_auxiliary,
            "evidence_head_advances": (
                EvidenceHeadAdvance(
                    retired_available_evidence.evidence_id,
                    retired_available_evidence.revision,
                    structured_digest(retired_available_evidence.to_payload()),
                ),
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            "expected_project_commit": int(
                retired_metadata["current_project_commit"]
            ),
            "expected_root_digest": str(retired_metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                retired_metadata["canonical_authority_digest"]
            ),
        }
        retired_authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.EVIDENCE,
            source=self.retired_closure,
            project_id=self.store.project_id,
            root_identity=self.store.paths.root_identity,
            **retired_envelope,
        )
        self.store.apply_revision_command(
            lease=lease,
            command_authority=retired_authority,
            **retired_envelope,
        )
        security_auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": retired_evidence.evidence_id,
                    "revision": retired_evidence.revision,
                    "subtype": retired_evidence.subtype,
                    "subject_json": dict(retired_evidence.subject),
                    "exact_scope_json": {"scope": retired_evidence.exact_scope},
                    "rigor": retired_evidence.rigor,
                    "limitations_json": list(retired_evidence.limitations),
                    "non_inferences_json": list(retired_evidence.non_inferences),
                    "security_json": {
                        "classification": retired_evidence.security_classification
                    },
                    "retention_json": {"policy": retired_evidence.retention},
                    "availability_state": retired_evidence.availability_state,
                    "payload_digest": structured_digest(retired_evidence.to_payload()),
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_BLOB,
                {
                    "evidence_id": retired_evidence.evidence_id,
                    "evidence_revision": retired_evidence.revision,
                    "ordinal": 0,
                    "role": retired_evidence.blob_roles[0][0],
                    "blob_sha256": self.retired_blob.sha256,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.DELETION_DIRECTIVE,
                {
                    "directive_id": self.directive.directive_id,
                    "authorization_json": {
                        "authorization_sha256": self.directive.authorization_sha256
                    },
                    "exact_scope_json": {
                        "reason": self.directive.reason,
                        "blob_sha256s": list(self.directive.blob_sha256s),
                        "evidence_references": [
                            list(item) for item in self.directive.evidence_references
                        ],
                    },
                    "lifecycle": self.directive.lifecycle,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_TOMBSTONE,
                {
                    "tombstone_id": self.tombstone.tombstone_id,
                    "evidence_id": self.tombstone.evidence_id,
                    "evidence_revision": self.tombstone.evidence_revision,
                    "directive_id": self.tombstone.directive_id,
                    "reason_json": {"reason_sha256": self.tombstone.reason_sha256},
                },
            ),
        )
        security_metadata = self.store.read_metadata()
        security_envelope = {
            "command_id": "command.persist.security-disposition",
            "actor": lease.owner,
            "command_kind": "commit_evidence_security_disposition",
            "request": {
                "evidence_id": "evidence.retired",
                "revision": 2,
                "directive_id": self.directive.directive_id,
                "tombstone_id": self.tombstone.tombstone_id,
            },
            "writes": (),
            "auxiliary_writes": security_auxiliary,
            "evidence_head_advances": (),
            "result": {"accepted": True, "canonical_effect": "none"},
            "expected_project_commit": int(
                security_metadata["current_project_commit"]
            ),
            "expected_root_digest": str(security_metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                security_metadata["canonical_authority_digest"]
            ),
            "authorization": self.security_authorization,
        }
        security_source = (
            retired_evidence,
            self.security_disposition,
        )
        security_authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.EVIDENCE,
            source=security_source,
            project_id=self.store.project_id,
            root_identity=self.store.paths.root_identity,
            **security_envelope,
        )
        self.store.apply_revision_command(
            lease=lease,
            command_authority=security_authority,
            **security_envelope,
        )
        post = self.store.read_metadata()
        self.store.release_writer(
            lease,
            expected_project_commit=int(post["current_project_commit"]),
            expected_root_digest=str(post["current_root_digest"]),
            expected_canonical_authority_digest=str(post["canonical_authority_digest"]),
        )
        self.fence_reference = WriterFenceProof(
            "evidence.fence", 1, evidence_digests["evidence.fence"]
        )

    def create_backup(self, backup_id: str = "backup-1"):
        return create_bound_backup(
            store=self.store,
            cas=self.cas,
            backup_id=backup_id,
            authority_repo_root=REPO_ROOT,
            closure_id=self.closure.closure_id,
        )

    def create_schema7_mission_backup(self, backup_id: str):
        fixture = StoreBoundMissionSemanticOutputFixture(self, repo_root=REPO_ROOT)
        fixture_paths = fixture.store.paths
        self.addCleanup(
            _remove_tree,
            fixture_paths.root,
            owned_parent=fixture.root,
            ignore_errors=True,
        )
        with closing(sqlite3.connect(fixture_paths.database)) as connection:
            closure_ids = tuple(
                str(row[0])
                for row in connection.execute(
                    "SELECT closure_id FROM closure_manifest ORDER BY closure_id"
                )
            )
        self.assertEqual(len(closure_ids), 1)
        fixture.store.release_writer(
            fixture.lease,
            **fixture.preconditions(),
        )
        backup = create_bound_backup(
            store=fixture.store,
            cas=EvidenceCAS(fixture_paths),
            backup_id=backup_id,
            authority_repo_root=REPO_ROOT,
            closure_id=closure_ids[0],
        )
        self.unlock_fixture_tree(backup.path)
        database = backup.path / "workspace.sqlite3"
        manifest_path = backup.path / "manifest.json"
        os.chmod(
            database,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )
        os.chmod(
            manifest_path,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )

        with closing(sqlite3.connect(database, isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            migration7_statements = tuple(
                _iter_statements(load_migrations()[6].sql)
            )
            self.assertEqual(
                str(
                    connection.execute(
                        "PRAGMA journal_mode = DELETE"
                    ).fetchone()[0]
                ).casefold(),
                "delete",
            )
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("BEGIN EXCLUSIVE")
            try:
                for table in (
                    "attempt_reference",
                    "session_attempt_binding",
                    "prepared_attempt_receipt",
                ):
                    historical_name = f"{table}_v7"
                    if table == "prepared_attempt_receipt":
                        ddl = next(
                            statement
                            for statement in migration7_statements
                            if statement.startswith(
                                "CREATE TABLE prepared_attempt_receipt "
                            )
                        ).replace(
                            "CREATE TABLE prepared_attempt_receipt ",
                            "CREATE TABLE prepared_attempt_receipt_v7 ",
                            1,
                        )
                    else:
                        ddl = next(
                            statement
                            for statement in migration7_statements
                            if f"CREATE TABLE {historical_name} " in statement
                        )
                    connection.execute(ddl)
                    connection.execute(
                        f"INSERT INTO {historical_name} SELECT * FROM {table}"
                    )
                    connection.execute(f"DROP TABLE {table}")
                    connection.execute(
                        f"ALTER TABLE {historical_name} RENAME TO {table}"
                    )
                connection.execute(
                    "DELETE FROM schema_migration WHERE version = 8"
                )
                connection.execute(
                    "UPDATE workspace_metadata SET schema_version = 7 "
                    "WHERE singleton = 1"
                )
                connection.execute("PRAGMA user_version = 7")
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            finally:
                connection.execute("PRAGMA foreign_keys = ON")
            self.assertEqual(tuple(connection.execute("PRAGMA foreign_key_check")), ())
            history = _migration_history(connection)
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            revision_count = sum(
                int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {kind}_revision"
                    ).fetchone()[0]
                )
                for kind in (
                    "mission",
                    "branch",
                    "strategy",
                    "context",
                    "session",
                    "candidate",
                )
            )
            command_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM command_result"
                ).fetchone()[0]
            )
            journal_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM transition_journal"
                ).fetchone()[0]
            )
            object_digest = schema_object_digest(connection)

        integrity_payload = {
            "project_id": str(metadata["project_id"]),
            "schema_version": 7,
            "current_writer_epoch": metadata["current_writer_epoch"],
            "current_project_commit": int(metadata["current_project_commit"]),
            "current_root_digest": str(metadata["current_root_digest"]),
            "transition_head_digest": metadata["transition_head_digest"],
            "revision_count": revision_count,
            "command_count": command_count,
            "journal_count": journal_count,
        }
        store_binding = replace(
            backup.manifest.store,
            schema_version=7,
            migration_digest=_history_set_digest(history),
            migration_history=history,
            migration_history_sha256=structured_digest(
                [item.to_payload() for item in history]
            ),
            schema_object_digest=object_digest,
            integrity_report_sha256=structured_digest(integrity_payload),
        )
        persisted = _load_persisted_backup_evidence(
            database,
            closure_id=backup.manifest.closure.closure_id,
            cas=EvidenceCAS(WorkspacePaths.from_root(backup.path)),
            cas_inventory_contract=_SNAPSHOT_REFERENCE_CAS_INVENTORY,
        )
        sqlite_raw = database.read_bytes()
        sqlite_sha256 = digest(sqlite_raw)
        sqlite_length = len(sqlite_raw)
        restore_target = fixture_paths.recovery / f".restore-test-{backup_id}"
        restore_verification = _execute_restore_copy(
            source_root=backup.path,
            target_root=restore_target,
            owned_parent=fixture_paths.recovery,
            sqlite_sha256=sqlite_sha256,
            sqlite_length=sqlite_length,
            inventory=persisted.inventory,
            directives=persisted.deletion_directives,
            tombstones=persisted.tombstones,
        )
        restore_test = _restore_test_record(restore_verification)
        _remove_tree(restore_target, owned_parent=fixture_paths.recovery)
        provisional = replace(
            backup.manifest,
            store=store_binding,
            closure=persisted.closure,
            cas_inventory_contract=_SNAPSHOT_REFERENCE_CAS_INVENTORY,
            sqlite_sha256=sqlite_sha256,
            sqlite_length=sqlite_length,
            evidence_inventory=persisted.inventory,
            evidence_root_sha256=structured_digest(
                [item.to_payload() for item in persisted.inventory]
            ),
            evidence_metadata_sha256=persisted.metadata_sha256,
            deletion_directives=persisted.deletion_directives,
            tombstones=persisted.tombstones,
            restore_test=restore_test,
            manifest_sha256="0" * 64,
        )
        manifest = replace(
            provisional,
            manifest_sha256=structured_digest(provisional.body_payload()),
        )
        manifest_path.write_bytes(canonical_json_bytes(manifest.to_payload()))
        _protect_closed_tree(backup.path)
        snapshot_connection = open_snapshot_connection(database)
        try:
            profile = connection_profile(snapshot_connection)
        finally:
            snapshot_connection.close()
        self.assertEqual(profile.journal_mode, "delete")
        self.assertEqual(profile.synchronous, 2)
        self.assertTrue(profile.foreign_keys)
        self.assertFalse(profile.trusted_schema)
        return fixture, verify_backup_set(backup.path)

    def run_rebackup_process(
        self,
        *,
        backup,
        migration_id: str,
        rebackup_id: str,
        crash_point: str | None,
    ) -> subprocess.CompletedProcess[str]:
        environment = dict(os.environ)
        environment[_REBACKUP_CRASH_WORKER_ENV] = json.dumps(
            {
                "backup_path": str(backup.path),
                "source_commit": backup.manifest.canonical.source_commit,
                "migration_id": migration_id,
                "rebackup_id": rebackup_id,
                "repo_root": str(REPO_ROOT),
                "crash_point": crash_point,
            }
        )
        return subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            cwd=PACKAGE_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_production_rebackup_crash_recovers(
        self,
        *,
        source_backup_id: str,
        migration_id: str,
        rebackup_id: str,
        crash_point: str,
    ):
        fixture, backup = self.create_schema7_mission_backup(source_backup_id)
        crashed = self.run_rebackup_process(
            backup=backup,
            migration_id=migration_id,
            rebackup_id=rebackup_id,
            crash_point=crash_point,
        )
        self.assertEqual(
            crashed.returncode,
            86,
            f"production rebackup did not crash at {crash_point}: "
            f"stdout={crashed.stdout!r} stderr={crashed.stderr!r}",
        )
        stages = tuple(
            fixture.store.paths.backups.glob(f".stage-{rebackup_id}-*")
        )
        self.assertEqual(len(stages), 1)
        self.assertFalse((fixture.store.paths.backups / rebackup_id).exists())

        recovered = self.run_rebackup_process(
            backup=backup,
            migration_id=migration_id,
            rebackup_id=rebackup_id,
            crash_point=None,
        )
        self.assertEqual(
            recovered.returncode,
            0,
            "the very next production rebackup invocation did not recover: "
            f"stdout={recovered.stdout!r} stderr={recovered.stderr!r}",
        )
        self.assertEqual(
            tuple(fixture.store.paths.backups.glob(f".stage-{rebackup_id}-*")),
            (),
        )
        final = verify_backup_set(fixture.store.paths.backups / rebackup_id)
        self.assertEqual(final.manifest.store.schema_version, 8)
        self.assertEqual(
            final.manifest.cas_inventory_contract,
            _SNAPSHOT_REFERENCE_CAS_INVENTORY,
        )
        return backup, final

    def test_production_rebackup_recovers_next_invocation_after_mkdir_crash(
        self,
    ) -> None:
        self.assert_production_rebackup_crash_recovers(
            source_backup_id="rebackup-mkdir-source",
            migration_id="rebackup-mkdir-migration",
            rebackup_id="rebackup-mkdir-final",
            crash_point="after_rebackup_stage_mkdir",
        )

    def test_production_rebackup_recovers_next_invocation_after_manifest_crash(
        self,
    ) -> None:
        source, final = self.assert_production_rebackup_crash_recovers(
            source_backup_id="rebackup-manifest-source",
            migration_id="rebackup-manifest-migration",
            rebackup_id="rebackup-manifest-final",
            crash_point="after_manifest_write_before_protection",
        )
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=8,
            lifecycle=RecoveryLifecycle(source.manifest.store.writer_lifecycle),
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="rebackup-manifest-migration",
            actor="test.current-result-boundary",
        )
        legacy_manifest = SimpleNamespace(
            **{
                **final.manifest.__dict__,
                "cas_inventory_contract": _LEGACY_CLOSURE_CAS_INVENTORY,
            }
        )
        with self.assertRaises(RecoveryError) as legacy:
            _require_migrated_backup_match(
                backup=SimpleNamespace(manifest=legacy_manifest),
                binding=final.manifest.store,
                source_backup=source,
                migration_result=result,
            )
        self.assertEqual(legacy.exception.code, "rebackup_collision")

    def test_backup_binds_inactive_operating_mode_and_root_digest_version(self) -> None:
        backup = self.create_backup("mode-binding")

        self.assertEqual(backup.manifest.store.operating_mode, "inactive_foundation")
        self.assertEqual(backup.manifest.store.root_digest_version, 1)
        verified = verify_backup_set(backup.path)
        self.assertEqual(verified.manifest.store.operating_mode, "inactive_foundation")
        self.assertEqual(verified.manifest.store.root_digest_version, 1)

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

    def test_card11_backup_is_inspection_only_and_cannot_prepare_takeover(self) -> None:
        backup = self.create_backup("card11-inspection-classification")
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
            "inspection_only_card11_observer",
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
            tuple(sorted((self.blob.sha256, self.retired_blob.sha256))),
        )
        self.assertEqual(
            manifest.cas_inventory_contract,
            _SNAPSHOT_REFERENCE_CAS_INVENTORY,
        )
        self.assertEqual(manifest.closure.blob_sha256s, (self.blob.sha256,))
        self.assertTrue((backup.path / self.retired_blob.logical_path).is_file())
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
        retired_path = backup.path / self.retired_blob.logical_path
        os.chmod(
            retired_path,
            stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
        )
        retired_path.unlink()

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
        base_authority = self.snapshot.authority_vector.to_mapping()

        for authority_source_commit in (None, source_commit):
            with self.subTest(authority_source_commit=authority_source_commit):
                authority = self.snapshot.authority_vector.to_mapping()
                authority["source_commit"] = authority_source_commit
                binding = CanonicalBinding(
                    path=str(authority["canonical_state_path"]),
                    sha256=str(authority["canonical_state_sha256"]),
                    source_commit=source_commit,
                    validation_contract_sha256=str(
                        authority["validation_contract_sha256"]
                    ),
                    authority_vector=authority,
                )
                self.assertEqual(binding.source_commit, source_commit)
                self.assertEqual(deep_thaw(binding.authority_vector), authority)
                issued_payload_sha256 = structured_digest(binding.to_payload())

                nested_alias = authority["workbench_record_revisions"]
                assert isinstance(nested_alias, list)
                nested_alias.append({"ref": "forged.after.issue", "revision": 99})
                self.assertNotEqual(deep_thaw(binding.authority_vector), authority)
                self.assertEqual(
                    structured_digest(binding.to_payload()),
                    issued_payload_sha256,
                )
                self.assertNotIn(
                    {"ref": "forged.after.issue", "revision": 99},
                    deep_thaw(binding.authority_vector)["workbench_record_revisions"],
                )

                authority_raw = canonical_json_bytes(
                    {
                        **self.snapshot.authority_vector.to_mapping(),
                        "source_commit": authority_source_commit,
                    }
                )
                from_metadata = _canonical_binding_from_metadata(
                    {
                        "canonical_authority_json": authority_raw.decode("utf-8"),
                        "canonical_authority_digest": digest(authority_raw),
                    },
                    source_commit=source_commit,
                )
                self.assertEqual(from_metadata.source_commit, source_commit)
                self.assertEqual(
                    from_metadata.authority_payload()["source_commit"],
                    authority_source_commit,
                )

        mismatched_commit = ("0" if source_commit[0] != "0" else "1") + source_commit[1:]
        for invalid_source_commit in (mismatched_commit, "not-a-commit", 7):
            with self.subTest(invalid_source_commit=invalid_source_commit):
                authority = {**base_authority, "source_commit": invalid_source_commit}
                with self.assertRaises(ValueError):
                    CanonicalBinding(
                        path=str(authority["canonical_state_path"]),
                        sha256=str(authority["canonical_state_sha256"]),
                        source_commit=source_commit,
                        validation_contract_sha256=str(
                            authority["validation_contract_sha256"]
                        ),
                        authority_vector=authority,
                    )

        for source_class, authority_source_commit in (
            ("historical_fixture", None),
            ("historical_fixture", source_commit),
            ("synthetic_fixture", source_commit),
            ("caller_asserted", source_commit),
        ):
            with self.subTest(
                source_class=source_class,
                authority_source_commit=authority_source_commit,
            ):
                non_live_authority = {
                    **base_authority,
                    "source_class": source_class,
                    "source_commit": authority_source_commit,
                }
                with self.assertRaisesRegex(ValueError, "live canonical"):
                    CanonicalBinding(
                        path=str(non_live_authority["canonical_state_path"]),
                        sha256=str(non_live_authority["canonical_state_sha256"]),
                        source_commit=source_commit,
                        validation_contract_sha256=str(
                            non_live_authority["validation_contract_sha256"]
                        ),
                        authority_vector=non_live_authority,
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
                tuple(sorted((self.blob.sha256, self.retired_blob.sha256))),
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

    def test_contract7_receipt_observation_generation_is_exact_across_restore(
        self,
    ) -> None:
        fixture = StoreBoundMissionSemanticOutputFixture(self, repo_root=REPO_ROOT)
        fixture.arrange_output(fixture.exact_output())
        fixture.execute()
        attempt = fixture.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(attempt.attempt_reference)
        self.assertIsNotNone(attempt.evidence_binding)
        self.assertEqual(attempt.attempt_reference["reference_contract_version"], 8)
        self.assertEqual(len(attempt.result_receipts), 1)
        current_envelope = attempt.result_receipts[0]["envelope"]
        self.assertEqual(current_envelope["schema_version"], 5)
        self.assertEqual(
            current_envelope["termination_observation_contract"],
            "wc.research_attempt_termination_observation.v2",
        )

        current_reconciliation = _derive_external_reconciliation(
            fixture.store.paths.database
        )
        self.assertFalse(current_reconciliation.blocks_takeover)
        backup = create_bound_backup(
            store=fixture.store,
            cas=EvidenceCAS(fixture.store.paths),
            backup_id="current-attempt-observation-generation",
            authority_repo_root=REPO_ROOT,
            closure_id=str(attempt.evidence_binding["closure_id"]),
        )
        self.addCleanup(
            _remove_tree,
            backup.path,
            owned_parent=fixture.store.paths.backups,
            ignore_errors=True,
        )
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
        )
        self.addCleanup(
            _remove_tree,
            restored.root,
            owned_parent=fixture.store.paths.recovery,
            ignore_errors=True,
        )
        self.assertEqual(restored.lifecycle, RecoveryLifecycle.VERIFIED_READ_ONLY)
        self.assertFalse(restored.selected_live_root)
        self.assertFalse(restored.mission_auto_resume)
        self.assertEqual(restored.reconciliation, current_reconciliation)

        from research_attempt_adapter import (
            canonical_json_bytes as workstation_canonical_json_bytes,
        )

        def copy_database(name: str) -> Path:
            target = self.root / f"{name}.sqlite3"
            source_connection = sqlite3.connect(str(fixture.store.paths.database))
            target_connection = sqlite3.connect(str(target))
            try:
                source_connection.backup(target_connection)
            finally:
                target_connection.close()
                source_connection.close()
            return target

        def observation_digest(envelope: dict) -> str:
            observation = envelope["termination_observation"]
            self.assertIsInstance(observation, dict)
            return digest(
                workstation_canonical_json_bytes(
                    {
                        "schema": envelope["termination_observation_contract"],
                        **observation,
                    }
                )
            )

        def rewrite_receipt(database: Path, mutate) -> None:
            connection = sqlite3.connect(str(database))
            connection.row_factory = sqlite3.Row
            try:
                row = connection.execute(
                    "SELECT receipt_id, envelope_json FROM inbox_receipt "
                    "WHERE receipt_contract_version = 7"
                ).fetchone()
                self.assertIsNotNone(row)
                envelope = json.loads(str(row["envelope_json"]))
                mutate(envelope)
                envelope_raw = canonical_json_bytes(envelope)
                connection.execute(
                    "UPDATE inbox_receipt SET envelope_json = ?, "
                    "envelope_digest = ?, termination_observation_sha256 = ? "
                    "WHERE receipt_id = ?",
                    (
                        envelope_raw.decode("utf-8"),
                        digest(envelope_raw),
                        envelope["termination_observation_sha256"],
                        row["receipt_id"],
                    ),
                )
                connection.commit()
            finally:
                connection.close()

        def rewrite_historical_generation(database: Path) -> None:
            connection = sqlite3.connect(str(database))
            try:
                connection.execute("PRAGMA foreign_keys = OFF")
                connection.execute(
                    "UPDATE attempt_reference SET reference_contract_version = 7, "
                    "journal_schema_version = 5"
                )
                connection.execute(
                    "UPDATE session_attempt_binding SET binding_contract_version = 7, "
                    "workstation_journal_schema_version = 5"
                )
                connection.execute(
                    "UPDATE prepared_attempt_receipt SET receipt_contract_version = 1"
                )
                connection.commit()
            finally:
                connection.close()

            def historical_envelope(envelope: dict) -> None:
                envelope["schema_version"] = 4
                envelope["termination_observation_contract"] = (
                    "wc.research_attempt_termination_observation.v1"
                )
                for key in ("provider_profile", "model_profile", "reasoning_effort"):
                    envelope.pop(key)
                observation = envelope["termination_observation"]
                for key in (
                    "provider_id",
                    "provider_profile",
                    "model_profile",
                    "reasoning_effort",
                ):
                    observation.pop(key)
                observation["journal_schema_version"] = 5
                envelope["termination_observation_sha256"] = observation_digest(
                    envelope
                )

            rewrite_receipt(database, historical_envelope)

        def assert_invalid(database: Path, message: str) -> None:
            with self.assertRaises(RecoveryError) as captured:
                _derive_external_reconciliation(database)
            self.assertEqual(captured.exception.code, "external_reconciliation_invalid")
            self.assertIn(message, str(captured.exception))

        missing_attempt = copy_database("contract7-missing-attempt")
        connection = sqlite3.connect(str(missing_attempt))
        try:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("DELETE FROM attempt_reference")
            connection.commit()
        finally:
            connection.close()
        assert_invalid(missing_attempt, "identity generation")

        wrong_current_schema = copy_database("contract7-current-wrong-schema")
        rewrite_receipt(
            wrong_current_schema,
            lambda envelope: envelope.__setitem__("schema_version", 4),
        )
        assert_invalid(wrong_current_schema, "generation-exact observation binding")

        wrong_current_contract = copy_database("contract7-current-wrong-contract")

        def cross_wire_current_contract(envelope: dict) -> None:
            envelope["termination_observation_contract"] = (
                "wc.research_attempt_termination_observation.v1"
            )
            envelope["termination_observation_sha256"] = observation_digest(envelope)

        rewrite_receipt(wrong_current_contract, cross_wire_current_contract)
        assert_invalid(wrong_current_contract, "generation-exact observation binding")

        wrong_current_digest = copy_database("contract7-current-wrong-digest")
        rewrite_receipt(
            wrong_current_digest,
            lambda envelope: envelope.__setitem__(
                "termination_observation_sha256", "0" * 64
            ),
        )
        assert_invalid(wrong_current_digest, "digest differs from its exact fact")

        historical = copy_database("contract7-historical-observation-generation")
        rewrite_historical_generation(historical)
        historical_reconciliation = _derive_external_reconciliation(historical)
        self.assertFalse(historical_reconciliation.blocks_takeover)

        wrong_historical_contract = copy_database(
            "contract7-historical-wrong-contract"
        )
        rewrite_historical_generation(wrong_historical_contract)

        def cross_wire_historical_contract(envelope: dict) -> None:
            envelope["termination_observation_contract"] = (
                "wc.research_attempt_termination_observation.v2"
            )
            envelope["termination_observation_sha256"] = observation_digest(envelope)

        rewrite_receipt(wrong_historical_contract, cross_wire_historical_contract)
        assert_invalid(
            wrong_historical_contract,
            "generation-exact observation binding",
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
            self.assertEqual(captured.exception.code, "backup_closure_invalid")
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

    def test_restore_reapplies_deletion_fence_without_deleting_source_bytes(self) -> None:
        backup = self.create_backup()
        self.assertTrue((backup.path / self.retired_blob.logical_path).is_file())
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
        self.assertEqual(fence["deletion_directives"][0]["directive_id"], "deletion.1")
        self.assertEqual(fence["tombstones"][0]["tombstone_id"], "tombstone.1")
        self.assertFalse(fence["automatic_byte_deletion"])
        self.assertFalse((restored.root / self.retired_blob.logical_path).exists())
        self.assertEqual(restored.verification.evidence_count, 1)
        self.assertTrue(self.cas.path_for_digest(self.retired_blob.sha256).exists())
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
        self.assertEqual(captured.exception.code, "backup_closure_invalid")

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

    def test_takeover_requires_fresh_internal_checks_and_external_fence(self) -> None:
        backup = self.create_backup()
        self.assertEqual(backup.manifest.store.writer_epoch_high_watermark, 1)
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
        )
        invalid_reference = replace(
            self.fence_reference,
            evidence_payload_sha256="0" * 64,
        )
        with self.assertRaises(RecoveryError) as captured:
            prepare_takeover(restored, fence_proof=invalid_reference)
        self.assertEqual(captured.exception.code, "writer_fence_evidence_invalid")

        plan = prepare_takeover(restored, fence_proof=self.fence_reference)
        stale_authority = dict(plan.canonical.authority_vector)
        stale_authority["canonical_state_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "issuer binding"):
            replace(
                plan,
                canonical=replace(
                    plan.canonical,
                    sha256="0" * 64,
                    authority_vector=stale_authority,
                ),
            )
        with self.assertRaisesRegex(ValueError, "issued only"):
            TakeoverPermit(
                plan=plan,
                command_id="command.takeover.forged",
                actor="caller",
                explicit=True,
                canonical_freshness_sha256=plan.canonical.sha256,
                canonical_authority_root=REPO_ROOT,
            )

        self.assertEqual(plan.prior_epoch, 1)
        self.assertEqual(plan.prior_owner, "source-writer")
        self.assertEqual(plan.proposed_epoch, 2)
        with self.assertRaises(RecoveryError) as stale_manifest:
            confirm_explicit_takeover(
                plan,
                restored=restored,
                command_id="command.takeover.1",
                actor="research operator",
                expected_manifest_sha256="0" * 64,
                authority_repo_root=REPO_ROOT,
            )
        self.assertEqual(stale_manifest.exception.code, "stale_takeover_plan")

        with self.assertRaises(RecoveryError) as unavailable:
            confirm_explicit_takeover(
                plan,
                restored=restored,
                command_id="command.takeover.1",
                actor="research operator",
                expected_manifest_sha256=plan.backup_manifest_sha256,
                authority_repo_root=REPO_ROOT,
            )
        self.assertEqual(
            unavailable.exception.code,
            "takeover_external_fence_unavailable",
        )
        self.assertTrue((restored.root / "read_only_seal.json").is_file())
        self.assertFalse((restored.root / ".takeover-unseal.json").exists())
        source_metadata = self.store.read_metadata()
        self.assertEqual(source_metadata["lifecycle"], "quiesced")
        self.assertIsNone(source_metadata["current_writer_epoch"])

    def test_reconciliation_is_persisted_and_unknown_effects_cannot_be_hidden(self) -> None:
        metadata = self.store.read_metadata()
        lease = self.store.claim_writer(
            owner="unknown-effect-writer",
            creation_basis="persist unknown external effect",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
            expected_current_epoch=None,
        )
        mission_result = validate_mission_bundle(mission_bundle_document())
        self.assertTrue(mission_result.ok, mission_result.failure)
        mission = mission_result.value
        identity_payloads = (
            (IdentityKind.MISSION, "mission.1", mission.document["missions"][0]),
            (IdentityKind.BRANCH, "branch.theta", mission.document["branches"][0]),
            (
                IdentityKind.STRATEGY,
                "strategy.theta.1",
                mission.document["strategies"][0],
            ),
            (IdentityKind.CONTEXT, "context.1", mission.document["contexts"][0]),
            (IdentityKind.SESSION, "session.1", mission.document["sessions"][0]),
            (
                IdentityKind.CANDIDATE,
                "candidate.1",
                mission.document["candidates"][0],
            ),
        )
        topology_envelope = {
            "command_id": "command.persist.unknown-topology",
            "actor": lease.owner,
            "command_kind": "persist_validated_inactive_topology",
            "request": {"bundle_digest": mission.digest_sha256},
            "writes": tuple(
                RevisionWrite(TypedWorkspaceId(kind, identity), deep_thaw(payload))
                for kind, identity, payload in identity_payloads
            ),
            "auxiliary_writes": tuple(
                AuxiliaryWrite(
                    AuxiliaryTable.RESERVATION,
                    {
                        "reservation_id": reservation["reservation_id"],
                        "mission_id": "mission.1",
                        "mission_revision": 1,
                        "session_id": reservation["session_id"],
                        "ceiling_json": {
                            "resource_kind": reservation["resource_kind"],
                            "amount": reservation["amount"],
                        },
                        "lifecycle": reservation["status"],
                        "command_id": "command.persist.unknown-topology",
                    },
                )
                for reservation in mission.document["reservations"]
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }
        topology_authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.MISSION,
            source=mission,
            project_id=self.store.project_id,
            root_identity=self.store.paths.root_identity,
            **topology_envelope,
        )
        self.store.apply_revision_command(
            lease=lease,
            command_authority=topology_authority,
            **topology_envelope,
        )

        intent_result = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        )
        self.assertTrue(intent_result.ok, intent_result.failure)
        intent = intent_result.value
        attempt_result = validate_attempt_result_envelope(
            result_document(lifecycle="unknown", attempt_id="attempt.unknown"),
            repo_root=REPO_ROOT,
            intent=intent,
        )
        self.assertTrue(attempt_result.ok, attempt_result.failure)
        attempt = attempt_result.value
        inbox = inactive_inbox_record(attempt)
        attempt_metadata = self.store.read_metadata()
        attempt_envelope = {
            "command_id": "command.persist.unknown-effect",
            "actor": lease.owner,
            "command_kind": "persist_inactive_attempt_result",
            "request": {
                "intent": intent.digest_sha256,
                "result": attempt.digest_sha256,
            },
            "writes": (),
            "auxiliary_writes": (
                AuxiliaryWrite(
                    AuxiliaryTable.OUTBOX_INTENT,
                    {
                        "intent_id": intent.document["intent_id"],
                        "session_id": intent.document["session_id"],
                        "session_revision": intent.document["session_revision"],
                        "envelope_digest": intent.digest_sha256,
                        "envelope_json": deep_thaw(intent.document),
                        "lifecycle": "inactive",
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.ATTEMPT_REFERENCE,
                    {
                        "attempt_id": "attempt.unknown",
                        "reference_contract_version": 1,
                        "session_id": attempt.document["session_id"],
                        "session_revision": 1,
                        "intent_sha256": intent.digest_sha256,
                        "attempt_owner": "workstation_control",
                        "result_digest": attempt.digest_sha256,
                        "observed_lifecycle": "unknown",
                        "settlement_state": "blocked_unknown",
                        "unknown_effect": True,
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.INBOX_RECEIPT,
                    {
                        "receipt_id": inbox.record_id,
                        "receipt_contract_version": 1,
                        "attempt_id": attempt.document["attempt_id"],
                        "envelope_digest": attempt.digest_sha256,
                        "envelope_json": deep_thaw(attempt.document),
                        "lifecycle": "inactive",
                    },
                ),
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            "expected_project_commit": int(
                attempt_metadata["current_project_commit"]
            ),
            "expected_root_digest": str(attempt_metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                attempt_metadata["canonical_authority_digest"]
            ),
        }
        attempt_authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.ATTEMPT,
            source=(intent, attempt),
            project_id=self.store.project_id,
            root_identity=self.store.paths.root_identity,
            **attempt_envelope,
        )
        outcome = self.store.apply_revision_command(
            lease=lease,
            command_authority=attempt_authority,
            **attempt_envelope,
        )
        post = self.store.read_metadata()
        self.assertEqual(outcome.project_commit, int(post["current_project_commit"]))
        self.store.release_writer(
            lease,
            expected_project_commit=int(post["current_project_commit"]),
            expected_root_digest=str(post["current_root_digest"]),
            expected_canonical_authority_digest=str(
                post["canonical_authority_digest"]
            ),
        )
        backup = self.create_backup("unknown-effect")
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
        )
        self.assertEqual(restored.reconciliation.unresolved_attempt_ids, ("attempt.unknown",))
        self.assertEqual(
            restored.reconciliation.unknown_effect_attempt_ids,
            ("attempt.unknown",),
        )
        self.assertEqual(
            restored.reconciliation.unsettled_reservation_ids,
            tuple(
                sorted(
                    reservation["reservation_id"]
                    for reservation in mission.document["reservations"]
                )
            ),
        )
        self.assertTrue(restored.reconciliation.blocks_takeover)
        with self.assertRaises(RecoveryError) as captured:
            prepare_takeover(restored, fence_proof=self.fence_reference)
        self.assertEqual(captured.exception.code, "external_effects_unresolved")

        hidden = replace(restored, reconciliation=ExternalReconciliation())
        with self.assertRaises(RecoveryError) as captured:
            prepare_takeover(hidden, fence_proof=self.fence_reference)
        self.assertEqual(captured.exception.code, "external_reconciliation_stale")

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
    if _REBACKUP_CRASH_WORKER_ENV in os.environ:
        _run_rebackup_crash_worker()
    unittest.main()
