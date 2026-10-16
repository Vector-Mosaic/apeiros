"""Two genuine private-C recovery cases; RH staging only.

The inherited fixture actually builds, normalizes and catches up a small store.
Only root admission custody is substituted for the unprivileged test principal.
Whole-file/table comparisons here are small-fixture oracles, not operator scans
or proof of a 63-GB copy's runtime. No retained real database is opened.
"""
from contextlib import closing
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import signal
import sqlite3
from unittest.mock import patch
import uuid

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import retained_migration_protection as protection
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.retained_rebuild_input import _identity
from research_core.retained_rebuild_job import StopControl
from research_core.workspace_operation_lease import acquire_kernel_lease, KernelLeaseError
from research_core.workspace_paths import WorkspacePaths, WorkspacePathError
from test_retained_migration_publication import RetainedMigrationPublicationTests as _Fixture


class RetainedMigrationProtectionTests(_Fixture):
    """Select these two methods explicitly, not the inherited fixture suites."""

    def _clean_private_snapshot(self, database):
        # This fixture owns an already-stopped, sidecar-free database. Unlike
        # the publication fixture's ordinary WAL reader, this oracle must not
        # create WAL/SHM files before protection's exact clean admission.
        protection.clean(database)
        before = _identity(database.stat())
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
            connection.execute("BEGIN")
            objects = tuple(connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master "
                "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"))
            tables = [row[1] for row in objects if row[0] == "table"]
            snapshot = objects, {name: sorted(connection.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '"'), key=repr) for name in tables}
        protection.clean(database)
        self.assertEqual(_identity(database.stat()), before)
        return snapshot

    def _protection_binding(self, paths, *, action="protect", prior=None):
        state_root = self.case_root / (action + "-state-" + uuid.uuid4().hex)
        state_root.mkdir(mode=0o700)
        if prior is None:
            image_root = self.case_root / ("private-c-image-" + uuid.uuid4().hex)
            image_root.mkdir(mode=0o700)
            checkpoint = protection.complete_boundary(paths.database, paths)
            references = [{"path": str(self.catchup_source_paths.root), "directory": True,
                "identity": _identity(self.catchup_source_paths.root.stat())[:2]}]
            receipt = None
        else:
            old, receipt = prior
            image_root = Path(old["image_root"])
            checkpoint, references = old["checkpoint"], old["retained_references"]
        source = paths.database if action == "protect" else image_root / "workspace.sqlite3"
        return {"schema": protection.SCHEMA, "action": action,
            "target_root": str(paths.root), "mission_id": self.fixture.mission_id,
            "project_id": self.fixture.project_id,
            "database_identity": _identity(paths.database.stat())[:2],
            "target_directory_identity": _identity(paths.root.stat())[:2],
            "image_root": str(image_root), "state_root": str(state_root),
            "image_directory_identity": _identity(image_root.stat())[:2],
            "state_directory_identity": _identity(state_root.stat())[:2],
            "source_identity": _identity(source.stat()), "checkpoint": checkpoint,
            "retained_references": references, "byte_budget": 256 * 1024,
            "disk_reserve_bytes": 2 * 1024 ** 3, "image_receipt": receipt,
            "restore_from": None if action == "protect" else protection.stopped_boundary(
                paths.database, paths, self.fixture.project_id)}

    def _protection_attempt(self, binding, *, admitted=None, **kwargs):
        attempt = uuid.uuid4().hex
        binding_path, digest = self._sealed_record("protection-binding-" + attempt + ".json", binding)
        state = Path(binding["state_root"]) / "state.json"
        value = {"schema": protection.ADMISSION, "status": "admitted", "attempt_id": attempt,
            "binding_sha256": digest, "cursor_sha256": None if not state.exists() else
                protection.sha(protection.small(state)["cursor"]),
            "target_identity": _identity((Path(binding["target_root"]) / "workspace.sqlite3").stat()),
            "target_directory_identity": binding["target_directory_identity"],
            "process_free": True, "readers_absent": True,
            "eligibility_evidence_sha256": "e" * 64, "qualification_sha256": "a" * 64}
        if admitted:
            value.update(admitted)
        admission_path, admission_sha = self._sealed_record("protection-admission-" + attempt + ".json", value)
        return protection.run(binding_path=binding_path, binding_sha256=digest,
            admission_path=admission_path, admission_sha256=admission_sha,
            attempt_id=attempt, **kwargs)

    def _publish_and_save(self, paths, binding, result):
        with closing(schema.open_immutable_snapshot_connection(self.catchup_source_paths.database)) as source:
            source.execute("BEGIN")
            source_schema = schema.verify_schema_contract(source, schema_version=12, allow_sealed_delete=True)
        with closing(sqlite3.connect(paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
            epoch = connection.execute("SELECT MAX(epoch)+1 FROM writer_epoch").fetchone()[0]
        with self._publication_executor(paths):
            with closing(schema._connect_workspace(paths.database)) as connection:
                connection.execute("BEGIN IMMEDIATE")
                profile.publish_migrated_profile(connection, source_metadata=metadata, source_schema=source_schema,
                    catchup_binding=binding, catchup_result=result, command_id="protection.publish",
                    actor="protection-fixture", writer_epoch=epoch,
                    created_at=store_module._utc_now(), target_paths=paths)
                connection.execute("COMMIT")
            ordinary = store_module.WorkspaceStore.open(paths)
            prior = ordinary.read_context_revision(self.context_id)
            metadata = ordinary.read_metadata()
            lease = ordinary.claim_writer(owner="protection-fixture", creation_basis="disposable publication rehearsal",
                expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            outcome = ordinary.commit_context_revision(executive_epoch_id=self.fixture.epoch_id,
                context_id=self.context_id, payload={"mission_id": self.fixture.mission_id,
                    "purpose": "private protection disposable successor"},
                expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                lease=lease, command_id="protection.successor", actor="protection-fixture",
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            self.assertEqual(outcome.project_commit, result["native_cut"] + 2)
            metadata = ordinary.read_metadata()
            ordinary.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            self.assertTrue(self._ordinary_matches(ordinary, outcome.project_commit, "disposable successor"))
            # The final ordinary WAL reader can leave sidecars even after its
            # connection closes. Finish the genuine exact-cut checkpoint owner
            # after all such reads; never unlink sidecars to satisfy admission.
            stopped = ordinary.read_metadata()
            checkpoint = ordinary.checkpoint_wal(mode="TRUNCATE",
                expected_project_commit=stopped["current_project_commit"],
                expected_root_digest=stopped["current_root_digest"],
                expected_canonical_authority_digest=stopped["canonical_authority_digest"])
            self.assertEqual(checkpoint[0], 0)
            self.assertGreaterEqual(checkpoint[2], checkpoint[1])
        protection.clean(paths.database)
        return ordinary

    def test_private_c_image_signal_crash_resume_and_same_inode_restore(self):
        paths, _backup, binding, result = self._caught_up()
        protection.clean(paths.database)
        original = paths.database.read_bytes()
        original_identity = _identity(paths.database.stat())[:2]
        baseline = self._clean_private_snapshot(paths.database)
        protected = self._protection_binding(paths)
        image = Path(protected["image_root"]) / "workspace.sqlite3"
        stop = StopControl()
        actual_copy = protection.ByteJob.copy
        def stop_after_chunk(job):
            actual_copy(job)
            os.kill(os.getpid(), signal.SIGTERM)
        with self._candidate(paths):
            with patch.object(protection.ByteJob, "copy", stop_after_chunk):
                first = self._protection_attempt(protected, stop=stop)
            self.assertEqual(first["status"], "stopped")
            self.assertGreater(first["completed_bytes"], 0)
            self.assertLess(first["completed_bytes"], first["total_bytes"])
            actual_write = protection.ResumableFileTarget._write_chunk
            def lose_rename_ack(owner, *args, **kwargs):
                actual_write(owner, *args, **kwargs)
                if kwargs["final"]:
                    raise RuntimeError("fixture final rename acknowledgment lost")
            with patch.object(protection.ResumableFileTarget, "_write_chunk", lose_rename_ack):
                with self.assertRaisesRegex(RuntimeError, "rename acknowledgment"):
                    self._protection_attempt(protected)
            self.assertTrue(image.exists())
            published_identity = _identity(image.stat())[:2]
            complete = self._protection_attempt(protected)
            self.assertEqual(complete["status"], "complete")
            self.assertEqual(_identity(image.stat())[:2], published_identity)
        self.assertEqual(image.read_bytes(), original)
        self.assertEqual(paths.database.read_bytes(), original)
        receipt = protection.small(Path(protected["state_root"]) / "receipt.json")
        self.assertEqual(receipt["database_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(receipt["same_target_incarnation"], original_identity)
        self.assertFalse(receipt["ordinary_store_eligible"])
        for path in Path(protected["state_root"]).glob("*.progress.json"):
            public = protection.small(path)
            self.assertFalse({"hash", "cursor", "receipt", "descriptor"} & public.keys())

        ordinary = self._publish_and_save(paths, binding, result)
        self.assertNotEqual(paths.database.read_bytes(), original)
        # Root sealing changes ctime/mode, not bytes/inode/mtime. The next
        # binding names this exact protected image incarnation and new custody.
        image.chmod(0o444)
        Path(protected["image_root"]).chmod(0o555)
        self.addCleanup(Path(protected["image_root"]).chmod, 0o700)
        restoring = self._protection_binding(paths, action="restore", prior=(protected, receipt))
        marker = paths.root / protection.MARKER
        with self._candidate(paths):
            prepared = self._protection_attempt(restoring, max_units=1)
            self.assertEqual(prepared["phase"], "copy")
            self.assertTrue(marker.exists())
            # Construction stays available only to the validated recovery owner;
            # ordinary existing and fresh handles cannot open a partial restore.
            self.assertEqual(WorkspacePaths.from_root(paths.root).root_identity, paths.root_identity)
            for read in (paths.revalidate_physical, ordinary.read_metadata,
                         lambda: schema._connect_workspace(paths.database),
                         lambda: store_module.WorkspaceStore.open(paths)):
                with self.assertRaises(WorkspacePathError):
                    read()
            actual_save = protection.ByteJob.save
            def lose_chunk_ack(job):
                if job.state["phase"] == "copy" and job.state["offset"]:
                    raise RuntimeError("fixture restore chunk acknowledgment lost")
                return actual_save(job)
            with patch.object(protection.ByteJob, "save", lose_chunk_ack):
                with self.assertRaisesRegex(RuntimeError, "chunk acknowledgment"):
                    self._protection_attempt(restoring)
            self.assertEqual(protection.small(Path(restoring["state_root"]) / "state.json")["cursor"]["offset"], 0)
            stop = StopControl()
            with patch.object(protection.ByteJob, "copy", stop_after_chunk):
                interrupted = self._protection_attempt(restoring, stop=stop)
            self.assertEqual(interrupted["status"], "stopped")
            self.assertTrue(interrupted["restore_fenced"])
            actual_fsync = recovery._fsync_directory
            failed = []
            def lose_clear_ack(path):
                if Path(path) == paths.root and not marker.exists() and not failed:
                    failed.append(True)
                    raise RuntimeError("fixture marker clearance acknowledgment lost")
                return actual_fsync(path)
            with patch.object(recovery, "_fsync_directory", lose_clear_ack):
                with self.assertRaisesRegex(RuntimeError, "clearance acknowledgment"):
                    self._protection_attempt(restoring)
            self.assertFalse(marker.exists())
            self.assertEqual(protection.small(Path(restoring["state_root"]) / "state.json")["cursor"]["phase"], "complete")
            with patch.object(recovery, "_fsync_directory", wraps=actual_fsync) as flushed:
                restored = self._protection_attempt(restoring)
            self.assertIn(paths.root, [call.args[0] for call in flushed.call_args_list])
            self.assertEqual(restored["status"], "complete")
            self.assertFalse(restored["restore_fenced"])
            self.assertEqual(_identity(paths.database.stat())[:2], original_identity)
            self.assertEqual(paths.database.read_bytes(), original)
            self.assertEqual(self._clean_private_snapshot(paths.database), baseline)
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
                store_module.WorkspaceStore.open(paths)
            with closing(self._open_native(paths)[0]) as connection:
                bridge = native.bridge_for(connection)
                self.assertTrue(self._matches(bridge, result["descriptor"], self.request["source"]["project_commit"], "strasse"))
                self.assertTrue(self._matches(bridge, result["descriptor"], result["native_cut"], "replacement"))
        self.assertEqual(image.read_bytes(), original)

    def test_private_c_guards_fail_closed(self):
        paths, _backup, _binding, _result = self._caught_up()
        protection.clean(paths.database)
        original = paths.database.read_bytes()
        protected = self._protection_binding(paths)
        with self._candidate(paths):
            for changed in ({"readers_absent": False}, {"process_free": False},
                            {"target_identity": [0] * 7}, {"cursor_sha256": "0" * 64}):
                with self.assertRaises(recovery.RecoveryError):
                    self._protection_attempt(protected, admitted=changed)
            self.assertFalse((Path(protected["state_root"]) / "state.json").exists())
            sidecar = Path(str(paths.database) + "-wal")
            sidecar.write_bytes(b"")
            try:
                with self.assertRaises(Exception):
                    self._protection_attempt(protected)
            finally:
                sidecar.unlink()  # Exact fixture-owned empty sentinel only.
            lock = paths.root.parent / f".{paths.root.name}{store_module._CHECKPOINT_SOURCE_LOCK}"
            with acquire_kernel_lease(lock, format_name="research-workspace-checkpoint-source-lock-v1",
                    scope={"project_id": self.fixture.project_id, "root_identity": paths.root_identity}):
                with self.assertRaises(KernelLeaseError):
                    self._protection_attempt(protected)
            first = self._protection_attempt(protected, max_units=2)
            self.assertEqual(first["status"], "stopped")
            saved = (Path(protected["state_root"]) / "state.json").read_bytes()
            with self.assertRaisesRegex(recovery.RecoveryError, "exact durable cursor"):
                self._protection_attempt(protected, admitted={"cursor_sha256": "0" * 64})
            self.assertEqual((Path(protected["state_root"]) / "state.json").read_bytes(), saved)
            self.assertEqual(self._protection_attempt(protected)["status"], "complete")
            image = Path(protected["image_root"]) / "workspace.sqlite3"
            image.rename(image.with_suffix(".retained-original"))
            image.write_bytes(original)
            image.chmod(0o444)
            with self.assertRaisesRegex(recovery.RecoveryError, "destination custody"):
                self._protection_attempt(protected)
        self.assertEqual(paths.database.read_bytes(), original)
        damaged = deepcopy(protected)
        damaged["retained_references"].append({"path": str(self.case_root), "directory": True,
            "identity": _identity(self.case_root.stat())[:2]})
        with self.assertRaisesRegex(recovery.RecoveryError, "overlaps"):
            protection.validate_binding(damaged)
        marker = paths.root / protection.MARKER
        marker.symlink_to(self.case_root / "missing-marker-target")
        alias = self.case_root / "database-alias.sqlite3"
        alias.symlink_to(paths.database)
        try:
            for read in (paths.revalidate_physical, lambda: schema._connect_workspace(paths.database),
                         lambda: schema._connect_workspace(alias, read_only=True)):
                with self.assertRaises(WorkspacePathError):
                    read()
        finally:
            marker.unlink()  # Only this fixture-created dangling sentinel.
            alias.unlink()
        self.assertEqual(paths.database.read_bytes(), original)
