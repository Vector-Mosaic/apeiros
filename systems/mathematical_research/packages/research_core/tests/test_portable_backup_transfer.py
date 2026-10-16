"""One actual claimed native source and native-free portable receiver; staging only.

Select the named method explicitly: the small native fixture is inherited only
to prepare real source history, not to add another qualification matrix.
"""
import hashlib
import os
from pathlib import Path
import sqlite3
import unittest
import uuid
from unittest.mock import patch

from research_core import native_store as native
from research_core import workspace_backup_transfer as transfer
from research_core import workspace_recovery as recovery
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
from test_native_backup_lifecycle import NativeBackupLifecycleTests as _NativeFixture


class PortableBackupTransferTests(_NativeFixture):
    @unittest.skipUnless(os.name == "posix", "actual source fixture runs on Linux staging")
    def test_claimed_native_source_and_native_free_portable_resume(self):
        paths, _endpoint, _publication = self._publish_for_backup()
        source_operation = self.case_root / "borrowed-source"
        receive_operation = self.case_root / "portable-receive"
        backup_parent = self.case_root / "portable-backups"
        for directory in (source_operation, receive_operation, backup_parent):
            directory.mkdir(mode=0o700)
        with self._same_producer_runtime():
            store = store_module.WorkspaceStore.open(paths)
            cas = EvidenceCAS(paths)
            owner = stable_principal_owner_binding(attest_current_principal())
            with (patch.object(self.fixture, "store", store), patch.object(self.fixture, "paths", paths),
                  patch.object(self.fixture, "cas", cas)):
                writer, checkpoint = self.fixture.complete_checkpoint_and_keep_writer(writer_owner=owner)
                handoff = self.fixture.publish_checkpoint_source(writer, checkpoint)
                self.assertIsNotNone(handoff.source)
                claim_id = self.fixture.checkpoint_source_claim_id(handoff.source)
                source = store.claim_checkpoint_source_for_pending(mission_id=self.fixture.mission_id,
                    claim_id=claim_id)
                self.fixture.release_writer(handoff.successor_lease)
                release_root, release_sha = self.fixture.installed_release_fixture()

            source_pin = transfer._identity(transfer._plain(source.path, protected=True))
            # The tested source owner must borrow the real claim, never invoke
            # either prior source-side database-copy route or a broad audit.
            with (patch.object(store_module.WorkspaceStore, "export_checkpoint_source",
                    side_effect=AssertionError("borrowed source made a redundant database copy")),
                  patch.object(store_module.WorkspaceStore, "export_verified_backup",
                    side_effect=AssertionError("borrowed source invoked full backup/audit")),
                  patch.object(store_module.WorkspaceStore, "verify_integrity",
                    side_effect=AssertionError("borrowed source ran a full Store audit")),
                  patch.object(recovery, "_sqlite_integrity",
                    side_effect=AssertionError("borrowed source ran SQLite integrity audit"))):
                export = transfer.prepare_claimed_checkpoint_export(store=store, cas=cas,
                    checkpoint_source=source, operation_root=source_operation,
                    installed_release_root=release_root, executing_release_sha=release_sha,
                    operation_id=uuid.uuid4().hex)
            export_sha = hashlib.sha256(canonical_json_bytes(export)).hexdigest()
            sender = transfer.ClaimedCheckpointExport(store=store, operation_root=source_operation,
                expected_export_sha256=export_sha)

            def receiver_session():
                return transfer.PortableBackupReceiver(export=export, expected_export_sha256=export_sha,
                    operation_root=receive_operation, backup_root=backup_parent)

            # This is the exact portable data-custody path used off host. No
            # SQLite/native reader can accidentally satisfy its copy proof.
            with (patch.object(sqlite3, "connect", side_effect=AssertionError("portable receiver opened SQLite")),
                  patch.object(native, "NativeConnection", side_effect=AssertionError("portable receiver loaded native")),
                  patch.object(recovery, "inspect_portable_backup_set",
                    side_effect=AssertionError("portable receiver invoked native-capable inspection"))):
                receiver = receiver_session()
                save = transfer._save
                failed = []

                def interrupted(path, value):
                    if (Path(path) == receive_operation / "portable-cursor.json"
                            and value.get("copied_bytes", 0) > 0 and not failed):
                        failed.append(True)
                        raise RuntimeError("fixture interruption after fsync before cursor")
                    return save(path, value)

                with patch.object(transfer, "_save", side_effect=interrupted):
                    with self.assertRaisesRegex(RuntimeError, "fixture interruption"):
                        receiver.step(sender.read_chunk, byte_budget=4096)
                self.assertEqual(failed, [True])
                receiver = receiver_session()
                first = receiver.step(sender.read_chunk, byte_budget=4096)
                self.assertEqual(first["copied_bytes"], 4096)
                receiver = receiver_session()
                rehash = receiver.step(sender.read_chunk, byte_budget=4096)
                self.assertEqual(rehash["phase"], "rehash_prefix")
                self.assertEqual(rehash["copied_bytes"], 4096)
                self.assertEqual(rehash["current_file_hash_bytes"], 4096)
                bound = 12 + sum(1 + item["length"] // transfer.MAX_CHUNK for item in receiver.restore_files + receiver.extra_files)
                for _ in range(bound):
                    if receiver.step(sender.read_chunk)["phase"] == "complete":
                        break
                else:
                    self.fail("finite portable receive did not complete")
                receipt = loads_strict_json_object((receive_operation / "receipt.json").read_bytes())
                manifest = transfer.complete_checkpoint_manifest(export, receipt)
                self.assertEqual(manifest.restore_test.status, "passed")
                self.assertEqual(manifest.restore_test.sqlite_integrity, "not_run")
                self.assertEqual(manifest.sqlite_sha256, source.database_sha256)
                self.assertEqual(manifest.checkpoint_source.to_payload(), source.source_binding_payload())
                self.assertEqual(loads_strict_json_object((receiver.final / "manifest.json").read_bytes()), manifest.to_payload())
                self.assertEqual(receipt["copied_bytes"], receipt["total_bytes"])
                self.assertFalse((receiver.final / "deletion_fence.json").exists())
                self.assertFalse((receiver.final / recovery._READ_ONLY_SEAL).exists())
                receiver = receiver_session()
                self.assertEqual(receiver.step(sender.read_chunk)["phase"], "complete")

                # A self-consistent receipt for another closure is not enough
                # to earn source-claim completion or deletion authority.
                forged = dict(receipt)
                forged["restore_test"] = {**receipt["restore_test"], "restored_root_sha256": "0" * 64}
                proof_body = {key: value for key, value in forged["restore_test"].items() if key != "receipt_sha256"}
                forged["restore_test"]["receipt_sha256"] = hashlib.sha256(canonical_json_bytes(proof_body)).hexdigest()
                forged_body = {**export["backup"], "restore_test": forged["restore_test"], "complete": True}
                forged["backup_manifest_sha256"] = hashlib.sha256(canonical_json_bytes(forged_body)).hexdigest()
                with self.assertRaises(recovery.RecoveryError):
                    transfer.complete_checkpoint_manifest(export, forged)
                with self._changed_small_file(receiver.final / "workspace.sqlite3"):
                    with self.assertRaises(recovery.RecoveryError):
                        receiver.step(sender.read_chunk)
            self.assertEqual(transfer._identity(transfer._plain(source.path, protected=True)), source_pin)
