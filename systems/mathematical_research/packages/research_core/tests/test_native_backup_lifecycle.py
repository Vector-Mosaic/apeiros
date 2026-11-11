"""Focused migrated-v2 checkpoint and stopped-transfer lifecycles; staging only.

The inherited small fixture builds and catches up real data. Only admission-file
custody and the stopped systemd readback are substituted; checkpoint capture,
source write exclusion, byte verification, takeover and ordinary writes are real.
No full corpus audit, performance campaign or real retained database is opened.
"""
from contextlib import closing, contextmanager
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import unittest
import uuid
from unittest.mock import patch

from research_core import native_store_profile as profile
from research_core import native_store as native
from research_core import release_native_runtime as runtime
from research_core import workspace_backup_transfer as transfer
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.owner_content_projection import projection_profile_digest
from research_core.workspace_paths import (
    WorkspacePaths, attest_current_principal, stable_principal_owner_binding,
)
from test_retained_migration_publication import RetainedMigrationPublicationTests as _Fixture


class NativeBackupLifecycleTests(_Fixture):
    """Select these lifecycle methods explicitly, not inherited fixture tests."""

    @classmethod
    def setUpClass(cls):
        from test_workspace_schema13_native_transition import _initialize_schema12_fixture

        # This retained build/catch-up starts at its actual schema12 contract.
        # Current construction creates schema13, where legacy Epoch writes are
        # correctly rejected. The current-generation case migrates explicitly.
        with patch.object(store_module.WorkspaceStore, "initialize_direct_mission_workspace",
                          side_effect=_initialize_schema12_fixture):
            super().setUpClass()

    @contextmanager
    def _same_producer_runtime(self):
        environment = dict(os.environ)
        for name in (
            "RH_NATIVE_INDEX_READER_ADMISSION", "RH_NATIVE_INDEX_READER_ADMISSION_SHA256",
            "RH_NATIVE_INDEX_WRITER_ADMISSION", "RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256",
        ):
            environment.pop(name, None)
        environment.update(
            RH_NATIVE_INDEX_LIBRARY=os.environ["RH_NATIVE_INDEX_WRITER_TEST_LIBRARY"],
            RH_NATIVE_INDEX_SHA256=os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"],
        )
        with patch.dict(os.environ, environment, clear=True):
            yield

    @contextmanager
    def _installed_compatible_runtime(self, published):
        """Use an actual replacement binary through the sealed release owner."""
        replacement = Path(os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_LIBRARY"])
        replacement_sha = os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_SHA256"]
        qualification_sha = os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_QUALIFICATION_SHA256"]
        self.assertNotEqual(replacement_sha, published["native_sha256"])
        release_root, release_sha = self.fixture.installed_release_fixture()
        library = release_root / runtime.LIBRARY_NAME
        library.parent.mkdir()
        shutil.copyfile(replacement, library)
        library.chmod(0o444)
        record = release_root / runtime.BINDING_NAME
        record.write_bytes(canonical_json_bytes({
            "schema": runtime.COMPATIBLE_SCHEMA,
            "release_sha": release_sha,
            "library": runtime.LIBRARY_NAME,
            "library_sha256": replacement_sha,
            "qualification_sha256": qualification_sha,
            "compatibility": {
                "mode": native.INSTALLED_COMPATIBILITY_MODE,
                "producer_native_sha256": published["native_sha256"],
                "format_id": published["format_id"],
                "projection_digest": projection_profile_digest(),
                "projection_profile_digest": published["initial_index_descriptor"]["projection_profile_digest"],
                "qualification_sha256": qualification_sha,
            },
        }))
        record.chmod(0o444)
        library.parent.chmod(0o555)
        release_root.chmod(0o555)
        environment = dict(os.environ)
        for name in (*runtime._LIBRARY_ENV, *runtime._ADMISSION_ENV):
            environment.pop(name, None)
        try:
            # As in the existing unprivileged admission fixtures, only issuer
            # root custody is substituted; sealed bytes, paths, hashes, actual
            # loading, format and profile validation remain genuine.
            # The checkpoint fixture asks for its installed release again;
            # reuse this sealed instance instead of rewriting fixture files.
            with patch.dict(os.environ, environment, clear=True), \
                    patch.object(self.fixture, "installed_release_fixture", return_value=(release_root, release_sha)), \
                    patch.object(native, "_admission_custody"), \
                    runtime.release_native_environment(release_root):
                self.assertEqual(os.environ["RH_NATIVE_INDEX_LIBRARY"], str(library))
                self.assertEqual(os.environ["RH_NATIVE_INDEX_SHA256"], replacement_sha)
                self.assertFalse(any(name in os.environ for name in runtime._ADMISSION_ENV))
                yield release_root, release_sha
        finally:
            release_root.chmod(0o755)
            library.parent.chmod(0o755)
            record.chmod(0o600)
            library.chmod(0o600)

    def _assert_installed_bridge(self, connection, published):
        bridge = native.bridge_for(connection)
        self.assertEqual(bridge.library_sha256, os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_SHA256"])
        self.assertNotEqual(bridge.library_sha256, published["native_sha256"])
        self.assertIsNone(bridge.reader_admission)
        self.assertIsNone(bridge.writer_admission)
        self.assertEqual(bridge.installed_compatibility.producer_native_sha256, published["native_sha256"])
        self.assertEqual(bridge.installed_compatibility.qualification_sha256,
                         os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_QUALIFICATION_SHA256"])

    def _publish_for_backup(self):
        paths, _backup, binding, result = self._caught_up()
        with closing(schema.open_immutable_snapshot_connection(self.catchup_source_paths.database)) as source:
            source.execute("BEGIN")
            source_schema = schema.verify_schema_contract(source, schema_version=12, allow_sealed_delete=True)
        with closing(sqlite3.connect(paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
            next_writer = connection.execute("SELECT MAX(epoch)+1 FROM writer_epoch").fetchone()[0]
        with self._publication_executor(paths), closing(schema._connect_workspace(paths.database)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            published = profile.publish_migrated_profile(connection,
                source_metadata=metadata, source_schema=source_schema,
                catchup_binding=binding, catchup_result=result,
                command_id="native-backup.publish", actor="native-backup-fixture",
                writer_epoch=next_writer, created_at=store_module._utc_now(), target_paths=paths)
            connection.execute("COMMIT")
        self.assertEqual(published["contract_version"], 2)
        return paths, result["native_cut"], published

    @contextmanager
    def _changed_small_file(self, path):
        # Only this small authored fixture, never an operator-sized database.
        original, mode = path.read_bytes(), stat.S_IMODE(path.stat().st_mode)
        path.chmod(mode | stat.S_IWUSR)
        path.write_bytes(original + b"changed")
        path.chmod(mode)
        try:
            yield
        finally:
            path.chmod(mode | stat.S_IWUSR)
            path.write_bytes(original)
            path.chmod(mode)

    @unittest.skipUnless(os.name == "posix", "requires the Linux staging filesystem contract")
    def test_stopped_native_transfer_grant_takeover_and_successor_save(self):
        self._stopped_native_transfer(current_schema13=False)

    @unittest.skipUnless(os.name == "posix", "requires the Linux staging filesystem contract")
    def test_stopped_schema13_transfer_grant_takeover_and_participant_admission(self):
        self._stopped_native_transfer(current_schema13=True)

    @contextmanager
    def _reject_takeover_sqlite_audits(self):
        snapshot = recovery._takeover_state_snapshot
        attempted = []

        @contextmanager
        def guarded_snapshot(*args, **kwargs):
            with snapshot(*args, **kwargs) as connection:
                def authorize(action, name, _argument, _database, _trigger):
                    if action == sqlite3.SQLITE_PRAGMA and name.lower() in {
                        "integrity_check", "foreign_key_check",
                    }:
                        attempted.append(name)
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                # Guard actual SQLite execution: the schema verifier is a
                # separate audit route from Recovery's _sqlite_integrity.
                connection.set_authorizer(authorize)
                try:
                    yield connection
                finally:
                    connection.set_authorizer(None)

        with patch.object(recovery, "_takeover_state_snapshot", guarded_snapshot):
            yield
        self.assertEqual(attempted, [])

    def _stopped_native_transfer(self, *, current_schema13):
        paths, endpoint, published = self._publish_for_backup()
        owner = stable_principal_owner_binding(attest_current_principal())
        authority = self.case_root / "transfer-authority"
        source_operation = self.case_root / "stopped-export"
        receiver_operation = self.case_root / "stopped-receiver"
        backup_parent = self.case_root / "received-backups"
        target = self.case_root / "transferred-native"
        for directory in (authority, source_operation, receiver_operation, backup_parent, target):
            directory.mkdir(mode=0o700)

        def sealed_record(name, value):
            path = authority / name
            raw = canonical_json_bytes(value)
            path.write_bytes(raw)
            path.chmod(0o444)
            return path, hashlib.sha256(raw).hexdigest()

        with self._same_producer_runtime():
            original = store_module.WorkspaceStore.open(paths)
            with patch.object(self.fixture, "store", original), patch.object(self.fixture, "paths", paths):
                source_lease, checkpoint = self.fixture.complete_checkpoint_and_keep_writer(
                    writer_owner="native-transfer-fixture-source")
                self.fixture.release_writer(source_lease)
            if current_schema13:
                request = original.prepare_stopped_schema13_transition(
                    mission_id=self.fixture.mission_id, operation_id="native-transfer.schema13",
                    attempt_id="native-transfer.schema13.attempt")
                transition = original.transition_stopped_schema13(request=request)
                self.assertEqual(original.transition_stopped_schema13(request=request, mode="verify"), transition)
                original = store_module.WorkspaceStore.open(paths)
            self.assertNotEqual(source_lease.owner, owner)
            metadata = original.read_metadata()
            self.assertEqual(metadata["schema_version"], 13 if current_schema13 else 12)
            base = self.request["source"]["project_commit"]
            cases = ((base, "strasse", "current_at_cut"),
                     (endpoint, "replacement", "current_at_cut"),
                     (endpoint, "strasse", "retained_history"))
            expected = {case: self._ordinary_matches(original, *case) for case in cases}
            with original.snapshot_connection() as connection:
                source_tail = store_module._validated_writer_epoch_tail(connection, project_id=original.project_id)
                source_epoch, source_owner = source_tail["epoch"], source_tail["owner"]
                self.assertEqual(source_tail["lifecycle"], "quiesced")
                # Include the real checkpoint and, for schema13, its migration
                # transition. Comparing only the earlier native cut would miss
                # loss or rewriting of this newer retained source history.
                history_cut = metadata["current_project_commit"]
                history = self._source_history(connection, history_cut)
                construction = connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0]
            wal = original.checkpoint_wal(mode="TRUNCATE",
                expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            self.assertEqual(wal[0], 0)
            recovery._protect_closed_tree(paths.root, deny_delete=False)
            source = {"root": str(paths.root), "root_identity": paths.root_identity,
                "directory_identity": [paths.root.stat().st_dev, paths.root.stat().st_ino],
                "database_identity": [paths.database.stat().st_dev, paths.database.stat().st_ino],
                "prior_writer_epoch": source_epoch, "prior_writer_owner": source_owner}
            operation_id = uuid.uuid4().hex
            admission_path, admission_sha = sealed_record("export-admission.json", {
                "schema": transfer.ADMISSION_SCHEMA, "operation_id": operation_id,
                "backup_id": "native-stopped-transfer", "mission_id": self.fixture.mission_id,
                "project_id": original.project_id, "source": source,
                "source_exclusion_verified": True, "source_wal_clean_verified": True,
                "canonical_effect": "none"})
            release_root, release_sha = self.fixture.installed_release_fixture()
            with (
                patch.object(transfer, "_require_root_custody", return_value=None),
                patch.object(recovery, "_require_stopped_transfer_root_custody", return_value=None),
                patch.object(store_module.WorkspaceStore, "verify_integrity",
                    side_effect=AssertionError("stopped transfer ran a full Store audit")),
                patch.object(store_module.WorkspaceStore, "export_verified_backup",
                    side_effect=AssertionError("stopped transfer used full-create fallback")),
                patch.object(recovery, "_sqlite_integrity",
                    side_effect=AssertionError("stopped transfer ran full SQLite audit")),
                patch.object(recovery, "_verify_recovery_snapshot_semantics",
                    side_effect=AssertionError("stopped transfer promoted copy verification to audit")),
                self._reject_takeover_sqlite_audits(),
                closing(sqlite3.connect(":memory:", isolation_level=None, factory=schema._WorkspaceConnection)) as hashes,
            ):
                hashes._native_store_bridge = native.NativeConnection(hashes,
                    library_binding=(os.environ["RH_NATIVE_INDEX_LIBRARY"], os.environ["RH_NATIVE_INDEX_SHA256"]))
                transfer.prepare_stopped_export(store=original, cas=EvidenceCAS(paths),
                    operation_root=source_operation, admission_path=admission_path, admission_sha256=admission_sha)
                def source_session():
                    return transfer.StoppedExport(operation_root=source_operation,
                        admission_path=admission_path, admission_sha256=admission_sha, hash_connection=hashes)

                @contextmanager
                def fail_first_chunk_cursor(cursor_path, counter):
                    save = transfer._save
                    failed = []
                    def interrupted(path, value):
                        if Path(path) == cursor_path and value.get(counter, 0) > 0 and not failed:
                            failed.append(True)
                            raise RuntimeError("fixture interruption after chunk before cursor publication")
                        return save(path, value)
                    with patch.object(transfer, "_save", side_effect=interrupted):
                        yield
                    self.assertEqual(failed, [True])

                sender = source_session()
                with fail_first_chunk_cursor(source_operation / "hash-cursor.json", "offset"):
                    with self.assertRaisesRegex(RuntimeError, "fixture interruption"):
                        sender.step(byte_budget=4096)
                sender = source_session()
                self.assertEqual(sender.step(byte_budget=4096)["completed_bytes"], 4096)
                sender = source_session()
                for _ in range(2 + paths.database.stat().st_size // transfer.MAX_CHUNK):
                    if sender.step()["phase"] == "complete":
                        break
                else:
                    self.fail("finite fixture source hash did not complete")
                export_path = source_operation / "export.json"
                export = loads_strict_json_object(export_path.read_bytes())
                export_sha = hashlib.sha256(export_path.read_bytes()).hexdigest()
                def receiver_session():
                    return transfer.BackupReceiver(export=export, expected_export_sha256=export_sha,
                        operation_root=receiver_operation, backup_root=backup_parent,
                        target_root=target, hash_connection=hashes)
                receiver = receiver_session()
                read_chunk = lambda path, offset, length: sender.read_chunk(
                    path, offset, length, expected_export_sha256=export_sha)
                with fail_first_chunk_cursor(receiver_operation / "receiver-cursor.json", "completed_bytes"):
                    with self.assertRaisesRegex(RuntimeError, "fixture interruption"):
                        receiver.step(read_chunk, byte_budget=4096)
                receiver = receiver_session()
                self.assertEqual(receiver.step(read_chunk, byte_budget=4096)["completed_bytes"], 4096)
                receiver = receiver_session()
                step_bound = 8 + sum(1 + item["length"] // transfer.MAX_CHUNK
                                     for item in receiver.files + receiver.restore_files)
                for _ in range(step_bound):
                    if receiver.step(read_chunk)["phase"] == "restore_verification":
                        break
                else:
                    self.fail("finite fixture copy did not reach final verification")
                copied = transfer._small(receiver_operation / "receiver-cursor.json")["completed_bytes"]
                # Every actual final hash loop exposes a useful byte total and
                # supports cooperative interruption without repeating copies.
                # The publish boundary deliberately repeats its verification,
                # up to two payload reads, rather than claiming chunk recovery.
                for subphase, saved_phase in (("restore_verify", "restore_verification"),
                                             ("backup_verify", "publish"), ("target_verify", "publish")):
                    receiver = receiver_session()
                    def stop_after_actual_read():
                        observed = receiver._verification
                        return bool(observed and observed["verification_phase"] == subphase
                                    and observed["verification_completed_bytes"] > 0)
                    with self.assertRaises(transfer.TransferStopped):
                        receiver.step(read_chunk, stop_requested=stop_after_actual_read)
                    cursor = transfer._small(receiver_operation / "receiver-cursor.json")
                    progress = transfer._small(receiver_operation / "progress.json")
                    self.assertEqual(cursor["phase"], saved_phase)
                    self.assertEqual(cursor["completed_bytes"], copied)
                    self.assertEqual(progress["verification_phase"], subphase)
                    self.assertGreater(progress["verification_completed_bytes"], 0)
                    self.assertEqual(progress["verification_remaining_bytes"],
                        progress["verification_total_bytes"] - progress["verification_completed_bytes"])
                    if saved_phase == "restore_verification":
                        receiver = receiver_session()
                        self.assertEqual(receiver.step(read_chunk)["phase"], "publish")
                receiver = receiver_session()
                self.assertEqual(receiver.step(read_chunk)["phase"], "complete")
                receipt_path = receiver_operation / "receipt.json"
                receipt = loads_strict_json_object(receipt_path.read_bytes())
                receipt_sha = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
                backup, report = recovery.inspect_portable_backup_set(receiver.final,
                    expected_manifest_sha256=receipt["backup_manifest_sha256"])
                self.assertEqual(backup.manifest.integrity_result, "stopped_copy_verified")
                self.assertIsNone(backup.manifest.checkpoint_source)
                self.assertFalse(report.structural_verification_passed)
                self.assertFalse(report.semantic_verification_passed)
                self.assertEqual(backup.manifest.restore_test.sqlite_integrity, "not_run")
                self.assertEqual(receipt["source"], source)
                _binding, bundle_sha, record_sha = recovery._verify_installed_release_canonical_archive(
                    backup.manifest.canonical, release_root, executing_release_sha=release_sha)
                grant = {"schema": "research_core.stopped_transfer_activation.v1",
                    "operation_id": operation_id, "command_id": "native-transfer.takeover",
                    "mission_id": self.fixture.mission_id, "project_id": original.project_id,
                    "backup_manifest_sha256": backup.manifest.manifest_sha256,
                    "source_export": {"path": str(export_path), "sha256": export_sha},
                    "receiver_receipt": {"path": str(receipt_path), "sha256": receipt_sha},
                    "source": source, "destination": {**receipt["destination"], "principal_owner": owner},
                    "release": {"sha": release_sha, "bundle_sha256": bundle_sha, "record_sha256": record_sha},
                    "source_exclusion_verified": True, "cross_principal_transition_authorized": True}
                grant_path, grant_sha = sealed_record("activation.json", grant)
                arguments = dict(backup_directory=receiver.final, target_root=target,
                    installed_release_root=release_root, executing_release_sha=release_sha,
                    expected_manifest_sha256=backup.manifest.manifest_sha256,
                    mission_id=self.fixture.mission_id, command_id="native-transfer.takeover",
                    grant_path=grant_path, grant_sha256=grant_sha)
                manifest_path, manifest_record_sha = sealed_record("completed-manifest.json", backup.manifest.to_payload())
                observation_arguments = {key: value for key, value in arguments.items() if key != "backup_directory"}
                observation_arguments.update(manifest_path=manifest_path, manifest_record_sha256=manifest_record_sha)
                # A real completed copy and root-issued grant still do not
                # establish a committed takeover before its writer transaction.
                with self.assertRaises((recovery.RecoveryError, store_module.WorkspaceIntegrityError)):
                    recovery.inspect_portable_stopped_transfer_from_owner(**observation_arguments)
                with self.assertRaises(recovery.RecoveryError):
                    recovery.activate_portable_stopped_transfer_from_owner(**{**arguments, "grant_sha256": "0" * 64})
                for name, invalid in (
                    ("source", {**grant, "source": {**source, "prior_writer_owner": "another-source"}}),
                    ("destination", {**grant, "destination": {**grant["destination"], "principal_owner": "another-owner"}}),
                    ("authority", {**grant, "cross_principal_transition_authorized": False}),
                ):
                    bad_path, bad_sha = sealed_record(f"invalid-{name}.json", invalid)
                    with self.subTest(grant=name), self.assertRaises(recovery.RecoveryError):
                        recovery.activate_portable_stopped_transfer_from_owner(
                            **{**arguments, "grant_path": bad_path, "grant_sha256": bad_sha})
                conflict, _lock = recovery._fixed_target_restore_artifacts(target)
                conflict.mkdir()
                try:
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.activate_portable_stopped_transfer_from_owner(**arguments)
                finally:
                    conflict.rmdir()
                with self._changed_small_file(target / "workspace.sqlite3"):
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.activate_portable_stopped_transfer_from_owner(**arguments)
                for interrupted_phase in ("backup_verify", "target_verify"):
                    seen = []

                    def stop_after_read(phase, count):
                        seen.append((phase, count))
                        if phase == interrupted_phase and count > 0:
                            raise transfer.TransferStopped("requested activation stop")

                    with self.subTest(interrupted_phase=interrupted_phase):
                        with self.assertRaises(transfer.TransferStopped):
                            recovery.activate_portable_stopped_transfer_from_owner(
                                **arguments, on_verification_bytes=stop_after_read)
                        self.assertTrue(any(phase == interrupted_phase and count > 0
                                            for phase, count in seen))
                        self.assertTrue((target / recovery._READ_ONLY_SEAL).is_file())
                        self.assertFalse((target / recovery.TAKEOVER_UNSEAL_MARKER).exists())
                        self.assertFalse(target.stat().st_mode & stat.S_IWUSR)
                        self.assertFalse((target / "workspace.sqlite3").stat().st_mode & stat.S_IWUSR)
                        with closing(schema.open_immutable_snapshot_connection(target / "workspace.sqlite3")) as connection:
                            tail = store_module._validated_writer_epoch_tail(
                                connection, project_id=original.project_id)
                            self.assertEqual((tail["epoch"], tail["owner"], tail["lifecycle"]),
                                             (source_epoch, source_owner, "quiesced"))
                        self.assertEqual(hashlib.sha256((target / "workspace.sqlite3").read_bytes()).hexdigest(),
                                         backup.manifest.sqlite_sha256)
                activation_reads = []
                activated = recovery.activate_portable_stopped_transfer_from_owner(
                    **arguments, on_verification_bytes=lambda phase, count: activation_reads.append((phase, count)))
                for phase, files in (("backup_verify", receiver.files), ("target_verify", receiver.restore_files)):
                    self.assertEqual(sum(count for observed, count in activation_reads if observed == phase),
                                     sum(item["length"] for item in files))
                self.assertEqual(activated["disposition"], "sealed_target")
                self.assertEqual(activated["writer_owner"], owner)
                self.assertEqual(activated["writer_epoch"], source_epoch + 1)
                self.assertEqual(activated["project_commit"], metadata["current_project_commit"])
                replayed = recovery.activate_portable_stopped_transfer_from_owner(**arguments)
                self.assertEqual(replayed["disposition"], "active_replay")
                self.assertEqual(replayed["writer_epoch"], activated["writer_epoch"])
                # Bounded lineage readback must not replay activation, re-hash
                # payloads or depend on reaching the retired source. Only its
                # independently sealed records and committed target are used.
                hidden_source = paths.root.with_name(paths.root.name + "-unavailable")
                hidden_backup = receiver.final.with_name(receiver.final.name + "-unavailable")
                os.rename(paths.root, hidden_source)
                os.rename(receiver.final, hidden_backup)
                try:
                    with (
                        patch.object(recovery, "activate_portable_stopped_transfer_from_owner",
                            side_effect=AssertionError("observation replayed activation")),
                        patch.object(recovery, "inspect_portable_backup_set",
                            side_effect=AssertionError("observation reverified the backup payload")),
                        patch.object(recovery, "_verify_committed_takeover_non_database_closure",
                            side_effect=AssertionError("observation reverified the CAS payload")),
                    ):
                        observed = recovery.inspect_portable_stopped_transfer_from_owner(**observation_arguments)
                    self.assertEqual(observed["status"], "committed")
                    self.assertEqual(observed["source_root_identity"], source["root_identity"])
                    self.assertEqual(observed["target_root_identity"], receipt["destination"]["root_identity"])
                    self.assertEqual(observed["writer_epoch"], activated["writer_epoch"])
                    self.assertEqual(observed["accepted_cut"]["project_commit"], metadata["current_project_commit"])
                    self.assertFalse(observed["activation_performed"])
                    self.assertFalse(observed["payload_verified"])
                    self.assertFalse(observed["mission_auto_resume"])
                    # A second validly sealed authorization cannot relabel the
                    # writer that actually committed under the original grant.
                    other_grant = {**grant, "command_id": "native-transfer.not-committed"}
                    other_path, other_sha = sealed_record("uncommitted-grant.json", other_grant)
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.inspect_portable_stopped_transfer_from_owner(**{
                            **observation_arguments, "command_id": other_grant["command_id"],
                            "grant_path": other_path, "grant_sha256": other_sha})
                finally:
                    os.rename(hidden_backup, receiver.final)
                    os.rename(hidden_source, paths.root)
                cold = store_module.WorkspaceStore.open(WorkspacePaths.from_root(target))
                for case, matches in expected.items():
                    self.assertEqual(self._ordinary_matches(cold, *case), matches)
                lease = cold.reissue_writer_lease(attest_current_principal())
                if current_schema13:
                    admitted = cold.admit_mission_participant_writer(
                        mission_id=self.fixture.mission_id, principal_attestation=attest_current_principal(),
                        expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                    self.assertEqual(admitted["writer_epoch"], lease.epoch)
                    self.assertEqual(admitted["writer_owner"], owner)
                    self.assertIsNone(cold.read_active_executive_epoch(self.fixture.mission_id))
                else:
                    with patch.object(self.fixture, "store", cold), patch.object(self.fixture, "paths", cold.paths):
                        epoch_id = self.fixture.start_successor_epoch(lease, checkpoint)
                    prior = cold.read_context_revision(self.context_id)
                    current = cold.read_metadata()
                    saved = cold.commit_context_revision(executive_epoch_id=epoch_id, context_id=self.context_id,
                        payload={"mission_id": self.fixture.mission_id, "purpose": "stopped transfer successor sentinel"},
                        expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                        lease=lease, command_id="native-transfer.save", actor=owner,
                        expected_canonical_authority_digest=current["canonical_authority_digest"])
                current = cold.read_metadata()
                cold.release_writer(lease, expected_project_commit=current["current_project_commit"],
                    expected_root_digest=current["current_root_digest"],
                    expected_canonical_authority_digest=current["canonical_authority_digest"])
                reopened = store_module.WorkspaceStore.open(cold.paths)
                # Readback also retains its exact original cut after ordinary
                # writes/quiescence and a later writer succession.
                observed = recovery.inspect_portable_stopped_transfer_from_owner(**observation_arguments)
                self.assertEqual(observed["writer_lifecycle"], "quiesced")
                self.assertEqual(observed["accepted_cut"]["project_commit"], metadata["current_project_commit"])
                self.assertEqual(observed["current_cut"]["project_commit"], current["current_project_commit"])
                later = reopened.claim_writer(owner=owner, creation_basis="native-transfer.observer-successor",
                    expected_project_commit=current["current_project_commit"],
                    expected_root_digest=current["current_root_digest"],
                    expected_canonical_authority_digest=current["canonical_authority_digest"])
                observed_later = recovery.inspect_portable_stopped_transfer_from_owner(**observation_arguments)
                self.assertEqual(observed_later["writer_epoch"], activated["writer_epoch"])
                self.assertEqual(observed_later["writer_row_digest"], observed["writer_row_digest"])
                reopened.release_writer(later, expected_project_commit=current["current_project_commit"],
                    expected_root_digest=current["current_root_digest"],
                    expected_canonical_authority_digest=current["canonical_authority_digest"])
                if current_schema13:
                    self.assertEqual(reopened.read_metadata()["current_project_commit"], metadata["current_project_commit"])
                else:
                    self.assertEqual(self._ordinary_matches(reopened, saved.project_commit, "stopped transfer successor"),
                        [(self.context_id, prior["revision"] + 1)])
                    self.assertEqual(self._ordinary_matches(reopened, saved.project_commit - 1, "stopped transfer successor"), [])
                for case, matches in expected.items():
                    self.assertEqual(self._ordinary_matches(reopened, *case), matches)
                with reopened.snapshot_connection() as connection:
                    self.assertEqual(profile.witness(connection), published)
                    self.assertEqual(self._source_history(connection, history_cut), history)
                    self.assertEqual(connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0], construction)
                with closing(schema.open_immutable_snapshot_connection(paths.database)) as connection:
                    self.assertEqual(connection.execute("SELECT current_project_commit FROM workspace_metadata").fetchone()[0],
                        metadata["current_project_commit"])
                    self.assertEqual(profile.witness(connection), published)
                    self.assertEqual(self._source_history(connection, history_cut), history)

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid")
        and os.geteuid() != 0 and Path("/usr/bin/test").is_file(),
        "requires the unprivileged Linux staging principal")
    def test_migrated_checkpoint_backup_pinned_restore_takeover_and_save(self):
        self._checkpoint_backup_restore_and_save(installed=False)

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid")
        and os.geteuid() != 0 and Path("/usr/bin/test").is_file(),
        "requires the unprivileged Linux staging principal")
    def test_installed_compatible_runtime_checkpoint_backup_restore_and_cold_save(self):
        for name in ("RH_NATIVE_INDEX_INSTALLED_TEST_LIBRARY", "RH_NATIVE_INDEX_INSTALLED_TEST_SHA256",
                     "RH_NATIVE_INDEX_INSTALLED_TEST_QUALIFICATION_SHA256"):
            self.assertTrue(os.environ.get(name), f"the selected installed-runtime fixture requires {name}")
        self._checkpoint_backup_restore_and_save(installed=True)

    def _checkpoint_backup_restore_and_save(self, *, installed):
        paths, endpoint, published = self._publish_for_backup()
        principal = attest_current_principal()
        owner = stable_principal_owner_binding(principal)
        target = self.case_root / "restored-native"
        portable = self.case_root / "portable-native-backup"
        selected_runtime = (self._installed_compatible_runtime(published) if installed
                            else self._same_producer_runtime())
        with selected_runtime as installed_release:
            original = store_module.WorkspaceStore.open(paths)
            base = self.request["source"]["project_commit"]
            cases = ((base, "strasse", "current_at_cut"),
                     (endpoint, "replacement", "current_at_cut"),
                     (endpoint, "strasse", "retained_history"))
            expected = {case: self._ordinary_matches(original, *case) for case in cases}
            with original.snapshot_connection() as connection:
                if installed:
                    self._assert_installed_bridge(connection, published)
                history = self._source_history(connection, endpoint)
                construction = connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0]

            if installed:
                # The audited backup owner writes only its new copy while
                # normalizing WAL to DELETE. Installed format compatibility
                # must work there without a copied derivative target grant.
                before = original.read_metadata()
                audited_path = self.case_root / "installed-audited-copy.sqlite3"
                audited = original.export_verified_backup(audited_path)
                self.assertEqual(audited.project_commit, before["current_project_commit"])
                self.assertEqual(audited.root_digest, before["current_root_digest"])
                self.assertEqual(original.read_metadata(), before)
                with closing(schema.open_immutable_snapshot_connection(audited_path)) as connection:
                    self._assert_installed_bridge(connection, published)
                    self.assertEqual(str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "delete")
                    self.assertEqual(profile.witness(connection), published)
                    self.assertEqual(self._source_history(connection, endpoint), history)
                    self.assertEqual(connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0], construction)

            # Reuse the real checkpoint/source fixture methods on this native
            # store; preserve the class's original serial fixture unchanged.
            with (
                patch.object(self.fixture, "store", original),
                patch.object(self.fixture, "paths", paths),
                patch.object(self.fixture, "cas", EvidenceCAS(paths)),
                patch.object(store_module.WorkspaceStore, "verify_integrity",
                    side_effect=AssertionError("checkpoint lifecycle ran a full Store audit")),
                patch.object(store_module.WorkspaceStore, "export_verified_backup",
                    side_effect=AssertionError("checkpoint lifecycle used the full-create fallback")),
                patch.object(recovery, "_sqlite_integrity",
                    side_effect=AssertionError("checkpoint lifecycle ran a full SQLite audit")),
                patch.object(recovery, "_verify_recovery_snapshot_semantics",
                    side_effect=AssertionError("pinned restore promoted a copy into a semantic audit")),
            ):
                successor, checkpoint, claimed, backup, created = (
                    self.fixture.create_claimed_current_backup(writer_owner=owner)
                )
                self.fixture.release_writer(successor)
                source_metadata = original.read_metadata()
                release_root, release_sha = (installed_release if installed_release is not None
                                             else self.fixture.installed_release_fixture())
                self.assertEqual(backup.manifest.integrity_result, "checkpoint_copy_verified")
                self.assertEqual(backup.manifest.restore_test.sqlite_integrity, "not_run")
                self.assertEqual(backup.manifest.sqlite_sha256, claimed.database_sha256)
                shutil.copytree(backup.path, portable)
                recovery._protect_closed_tree(portable, deny_delete=False)
                accepted, inspected = recovery.inspect_portable_backup_set(portable,
                    expected_manifest_sha256=created.manifest_sha256)
                self.assertFalse(inspected.structural_verification_passed)
                self.assertFalse(inspected.semantic_verification_passed)
                self.assertTrue(inspected.read_only_tree_verified)
                arguments = dict(backup_directory=portable, target_root=target,
                    installed_release_root=release_root, executing_release_sha=release_sha)
                with self.assertRaises(recovery.RecoveryError):
                    recovery.prepare_portable_fixed_target_restore(**arguments,
                        expected_manifest_sha256="0" * 64)
                self.assertFalse(target.exists())
                restored = recovery.prepare_portable_fixed_target_restore(**arguments,
                    expected_manifest_sha256=created.manifest_sha256)
                self.assertEqual(restored.verification.sqlite_integrity, "not_run")
                for forged in (
                    replace(restored, _fixed_target_token=object()),
                    replace(restored, _pinned_source_seal="0" * 64),
                    replace(restored, _pinned_manifest_sha256="0" * 64),
                    replace(restored, verification=replace(restored.verification, sqlite_integrity="passed")),
                ):
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.verify_restored_workspace(forged)
                with self._changed_small_file(portable / "workspace.sqlite3"):
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.verify_restored_workspace(restored)
                with self._changed_small_file(target / "workspace.sqlite3"):
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.verify_restored_workspace(restored)
                recovery.verify_restored_workspace(restored)
                self.assertEqual(accepted.manifest.manifest_sha256, created.manifest_sha256)

                controller = self.case_root / "fixture-systemctl"
                expected_argv = ["show", "vector-mosaic-rh-mission.service",
                    "--property=LoadState,UnitFileState,ActiveState,SubState,MainPID,User,ControlGroup,TasksCurrent",
                    "--no-pager"]
                controller.write_text("#!/usr/bin/env python3\nimport sys\n"
                    f"assert sys.argv[1:] == {expected_argv!r}\n"
                    "print('LoadState=loaded\\nUnitFileState=disabled\\nActiveState=inactive\\nSubState=dead\\nMainPID=0')\n"
                    "print('ControlGroup=/system.slice/vector-mosaic-rh-mission.service\\nTasksCurrent=0')\n"
                    f"print('User=' + {principal.principal_name!r})\n", encoding="utf-8")
                controller.chmod(0o755)
                wal = original.checkpoint_wal(mode="TRUNCATE",
                    expected_project_commit=source_metadata["current_project_commit"],
                    expected_root_digest=source_metadata["current_root_digest"],
                    expected_canonical_authority_digest=source_metadata["canonical_authority_digest"])
                self.assertEqual(wal[0], 0)
                recovery._protect_closed_tree(paths.root, deny_delete=False)
                parent_mode = stat.S_IMODE(paths.root.parent.stat().st_mode)
                self.addCleanup(paths.root.parent.chmod, parent_mode)
                paths.root.parent.chmod(parent_mode & ~0o222)
                takeover = dict(**arguments, source_root=paths.root,
                    expected_manifest_sha256=created.manifest_sha256,
                    mission_id=self.fixture.mission_id, command_id="native-backup.takeover",
                    reuse_completed_verification=True)
                # A checkpoint-source restore is published takeover-pending:
                # its marker gates Store access before any permissions change.
                # It is not the ordinary read_only_seal-only restore branch.
                marker = target / recovery.TAKEOVER_UNSEAL_MARKER
                self.assertTrue(marker.is_file())
                self.assertFalse((target / recovery._READ_ONLY_SEAL).exists())
                with patch.object(recovery, "_SYSTEMCTL", controller):
                    activated = recovery.activate_portable_checkpoint_source_takeover_from_owner(**takeover)
                    self.assertEqual(activated["disposition"], "incomplete_activation_replay")
                    self.assertEqual(activated["status"], "active")
                    self.assertFalse(marker.exists())
                    replayed = recovery.activate_portable_checkpoint_source_takeover_from_owner(
                        **{**takeover, "source_root": None})
                    self.assertEqual(replayed["disposition"], "active_replay")
                    self.assertEqual(replayed["writer_epoch"], activated["writer_epoch"])
                cold = store_module.WorkspaceStore.open(WorkspacePaths.from_root(target))
                self.assertNotEqual(cold.paths.root_identity, paths.root_identity)
                for case, matches in expected.items():
                    self.assertEqual(self._ordinary_matches(cold, *case), matches)
                with cold.snapshot_connection() as connection:
                    if installed:
                        self._assert_installed_bridge(connection, published)
                    self.assertEqual(profile.witness(connection), published)
                    self.assertEqual(self._source_history(connection, endpoint), history)
                    self.assertEqual(connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0], construction)
                lease = cold.reissue_writer_lease(principal)
                with patch.object(self.fixture, "store", cold), patch.object(self.fixture, "paths", cold.paths):
                    epoch_id = self.fixture.start_successor_epoch(lease, checkpoint)
                prior = cold.read_context_revision(self.context_id)
                metadata = cold.read_metadata()
                saved = cold.commit_context_revision(executive_epoch_id=epoch_id,
                    context_id=self.context_id,
                    payload={"mission_id": self.fixture.mission_id, "purpose": "restored native successor sentinel"},
                    expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                    lease=lease, command_id="native-backup.save", actor=owner,
                    expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                metadata = cold.read_metadata()
                cold.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
                    expected_root_digest=metadata["current_root_digest"],
                    expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                reopened = store_module.WorkspaceStore.open(cold.paths)
                self.assertEqual(reopened.read_context_revision(self.context_id)["revision"], prior["revision"] + 1)
                self.assertEqual(self._ordinary_matches(reopened, saved.project_commit, "restored native successor"),
                    [(self.context_id, prior["revision"] + 1)])
                self.assertEqual(self._ordinary_matches(reopened, saved.project_commit - 1, "restored native successor"), [])
                for case, matches in expected.items():
                    self.assertEqual(self._ordinary_matches(reopened, *case), matches)
                with reopened.snapshot_connection() as connection:
                    if installed:
                        self._assert_installed_bridge(connection, published)
                    self.assertEqual(profile.witness(connection), published)
                    self.assertEqual(self._source_history(connection, endpoint), history)
                    self.assertEqual(connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0], construction)
                # Read the now-protected source without creating WAL sidecars.
                with closing(schema.open_immutable_snapshot_connection(paths.database)) as connection:
                    self.assertEqual(connection.execute("SELECT current_project_commit FROM workspace_metadata").fetchone()[0],
                        source_metadata["current_project_commit"])
                    self.assertEqual(self._source_history(connection, endpoint), history)
                    self.assertEqual(profile.witness(connection), published)
