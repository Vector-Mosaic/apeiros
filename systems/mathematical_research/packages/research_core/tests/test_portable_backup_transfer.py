"""One actual claimed native source and native-free portable receiver; staging only.

Select the named method explicitly: the small native fixture is inherited only
to prepare real source history, not to add another qualification matrix.
"""
import hashlib
from contextlib import closing
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid
from unittest.mock import Mock, patch

from research_core import native_store as native
from research_core import workspace_backup_transfer as transfer
from research_core import workspace_recovery as recovery
from research_core import workspace_store as store_module
from research_core import workspace_schema as schema
from research_core.evidence_store import EvidenceCAS, cas_relative_path
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
from test_native_backup_lifecycle import NativeBackupLifecycleTests as _NativeFixture


class PortableReceiverFailureStageTests(unittest.TestCase):
    """Tiny real copy boundaries, not another native source qualification."""

    def _receiver(self, root):
        # Constructor/export authentication is unchanged. Isolate the actual
        # native-free copy owner using eight fixture bytes and private roots.
        receiver = object.__new__(transfer.PortableBackupReceiver)
        receiver.root = root / "operation"
        receiver.backup_root = root / "backups"
        receiver.stage = receiver.backup_root / "stage"
        receiver.final = receiver.backup_root / "final"
        for path in (receiver.root, receiver.backup_root, receiver.stage):
            path.mkdir(mode=0o700)
        receiver.reserve = transfer.RESERVE
        receiver._hasher, receiver._hash_key, receiver._hash_offset = None, None, 0
        receiver._copy_failure = None
        receiver.export = {"operation_id": "a" * 32}
        receiver.root_identity = transfer._private_root(receiver.root)
        receiver.parent_identity = transfer._pair(receiver.backup_root, directory=True)
        receiver.total, receiver.maximum_repeated = 8, transfer.MAX_CHUNK
        return receiver

    @staticmethod
    def _input():
        raw = b"fixture!"
        return raw, {"path": "payload", "length": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}, {
            "phase": "restore_copy", "index": 0, "file": None, "pins": {}, "copied_bytes": 0,
        }

    def test_copy_boundaries_identify_original_failure(self):
        for stage in ("target_open", "target_metadata", "prefix_read", "source_read",
                      "source_validation", "target_write_publish", "target_readback", "cursor_save"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory(prefix="portable-stage-") as directory:
                receiver = self._receiver(Path(directory))
                raw, item, state = self._input()
                reader = Mock(side_effect=lambda _path, offset, length: raw[offset:offset + length])
                failure = OSError(5, "private fixture body/path must not be projected")
                if stage == "prefix_read":
                    receiver._copy_step(state, item, reader, 4)
                    receiver._hasher, receiver._hash_key, receiver._hash_offset = None, None, 0
                if stage == "target_open":
                    failing = patch.object(transfer.ResumableFileTarget, "_open_part", side_effect=failure)
                elif stage == "target_metadata":
                    failing = patch.object(transfer, "_identity", side_effect=failure)
                elif stage in {"prefix_read", "target_readback"}:
                    failing = patch.object(transfer, "_read_chunk", side_effect=failure)
                elif stage == "source_read":
                    failing = patch.object(reader, "side_effect", failure)
                elif stage == "source_validation":
                    reader.side_effect = None
                    reader.return_value = b"wrong-length"
                    failing = patch.object(transfer, "_fail", side_effect=failure)
                elif stage == "target_write_publish":
                    failing = patch.object(transfer.ResumableFileTarget, "_write_chunk", side_effect=failure)
                else:
                    failing = patch.object(transfer, "_save", side_effect=failure)
                with failing, self.assertRaises(OSError) as caught:
                    receiver._copy_step(state, item, reader, 8)
                self.assertIs(caught.exception, failure)
                self.assertEqual(receiver.failure_stage(failure), stage)
                self.assertEqual(receiver.failure_stage(OSError(5, "different instance")), "unclassified")

    def test_cursor_failure_preserves_durable_prefix_and_resumes(self):
        with tempfile.TemporaryDirectory(prefix="portable-cursor-stage-") as directory:
            receiver = self._receiver(Path(directory))
            raw, item, state = self._input()
            reader = lambda _path, offset, length: raw[offset:offset + length]
            save = transfer._save
            failure = PermissionError(13, "private fixture metadata path")

            def interrupted(path, value):
                if value.get("copied_bytes", 0):
                    raise failure
                return save(path, value)

            with patch.object(transfer, "_save", side_effect=interrupted), self.assertRaises(PermissionError) as caught:
                receiver._copy_step(state, item, reader, 8)
            self.assertIs(caught.exception, failure)
            self.assertEqual(receiver.failure_stage(failure), "cursor_save")
            durable = transfer._small(receiver.root / "portable-cursor.json")
            self.assertEqual(durable["copied_bytes"], 0)
            self.assertEqual(durable["file"]["offset"], 0)
            published = receiver.stage / item["path"]
            before = transfer._identity(transfer._plain(published))
            self.assertEqual(before[:2], durable["file"]["target_identity"])
            self.assertEqual(published.read_bytes(), raw)
            self.assertFalse(recovery._write_bit_present((before[5],)))
            receiver._hasher, receiver._hash_key, receiver._hash_offset = None, None, 0
            self.assertFalse(receiver._copy_step(durable, item, reader, 8))
            self.assertEqual(transfer._identity(transfer._plain(published)), before)
            self.assertEqual(transfer._small(receiver.root / "portable-cursor.json")["copied_bytes"], 8)
            self.assertEqual(published.read_bytes(), raw)

    def test_failure_stage_is_exception_scoped_and_resets_before_step(self):
        with tempfile.TemporaryDirectory(prefix="portable-reset-stage-") as directory:
            receiver = self._receiver(Path(directory))
            previous = OSError(5, "previous failure")
            with self.assertRaises(OSError), receiver._copy_boundary("cursor_save"):
                raise previous
            with self.assertRaises(recovery.RecoveryError) as caught:
                receiver.step(Mock(), byte_budget=0)
            self.assertEqual(receiver.failure_stage(previous), "unclassified")
            self.assertEqual(receiver.failure_stage(caught.exception), "unclassified")
            state = {"phase": "complete", "stage_identity": transfer._pair(receiver.stage, directory=True),
                     "completed_pins": {}, "copied_bytes": 0, "file": None, "manifest": None}
            failure = PermissionError(13, "private progress path")
            with patch.object(receiver, "_state", return_value=state), patch.object(
                    transfer, "_save", side_effect=failure), self.assertRaises(PermissionError) as caught:
                receiver.step(Mock())
            self.assertIs(caught.exception, failure)
            self.assertEqual(receiver.failure_stage(failure), "progress_save")
            # An exception from a subsequent lease release must not inherit the
            # stage of another exception, even when that exception was chained.
            cleanup = RuntimeError("private lease failure")
            cleanup.__cause__ = failure
            self.assertEqual(receiver.failure_stage(cleanup), "unclassified")

    def test_metadata_phase_callbacks_preserve_errors_and_stop_before_work(self):
        for phase, method in (("seal_restore", "_seal"), ("convert", "_convert"),
                              ("publish", "_publish_portable")):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory(prefix="portable-phase-") as directory:
                receiver = self._receiver(Path(directory))
                state = {"phase": phase, "stage_identity": transfer._pair(receiver.stage, directory=True)}
                failure = OSError(5, "fixture callback failure")
                receiver.progress = Mock(side_effect=failure)
                operation = Mock(side_effect=lambda _state: list(receiver._entries("fixture_entries", (1, 2))))
                with patch.object(receiver, "_state", return_value=state), patch.object(receiver, method, operation):
                    with self.assertRaises(OSError) as caught:
                        receiver.step(Mock())
                self.assertIs(caught.exception, failure)
                self.assertEqual(receiver.failure_stage(failure), phase)
                self.assertEqual(receiver.progress.call_args.args, ("fixture_entries", 0, 2))
                receiver.cancel_requested = lambda: True
                with patch.object(receiver, "_state", return_value=state), patch.object(receiver, method) as body:
                    with self.assertRaises(transfer.TransferStopped):
                        receiver.step(Mock())
                body.assert_not_called()
                self.assertEqual(receiver.failure_stage(failure), "unclassified")
                # A caller-owned cancellation exception is never converted into
                # a Core/local failure or replaced by a different instance.
                receiver.cancel_requested = Mock(side_effect=failure)
                with self.assertRaises(OSError) as caught:
                    receiver.step(Mock())
                self.assertIs(caught.exception, failure)

        with tempfile.TemporaryDirectory(prefix="portable-complete-stage-") as directory:
            receiver = self._receiver(Path(directory))
            receiver.stage.rename(receiver.final)
            state = {"phase": "complete", "stage_identity": transfer._pair(receiver.final, directory=True),
                     "completed_pins": {"missing": []}}
            with patch.object(receiver, "_state", return_value=state), self.assertRaises(Exception) as caught:
                receiver.step(Mock())
            self.assertEqual(receiver.failure_stage(caught.exception), "completed_validation")

    @unittest.skipUnless(os.name == "posix", "POSIX protection path runs on Linux staging")
    def test_closed_tree_progress_cancels_between_entries_and_replays(self):
        with tempfile.TemporaryDirectory(prefix="portable-permission-progress-") as directory:
            root = Path(directory)
            receiver = self._receiver(root)
            child = receiver.stage / "child"
            child.mkdir(mode=0o700)
            payloads = (child / "one", child / "two")
            for payload in payloads:
                payload.write_bytes(b"fixture")
            identities = {path: transfer._identity(transfer._plain(path))[:4] for path in payloads}
            events, stop = [], [False]

            def observe(phase, completed, total):
                events.append((phase, completed, total))
                if phase == "portable_restore_protect_entries" and completed == 1:
                    stop[0] = True

            receiver.progress, receiver.cancel_requested = observe, lambda: stop[0]
            try:
                with self.assertRaises(transfer.TransferStopped):
                    receiver._protect(receiver.stage, "portable_restore")
                self.assertEqual(events[0], ("portable_restore_protect_entries", 0, 4))
                self.assertEqual(events[-1], ("portable_restore_protect_entries", 1, 4))
                self.assertFalse((receiver.root / "receipt.json").exists())
                stop[0] = False
                receiver.progress = lambda *event: events.append(event)
                receiver._protect(receiver.stage, "portable_restore")
                self.assertEqual(events[-1], ("portable_restore_verify_entries", 4, 4))
                self.assertEqual({path: transfer._identity(transfer._plain(path))[:4] for path in payloads}, identities)
                self.assertTrue(all(not recovery._write_bit_present((path.stat().st_mode,))
                                    for path in (*payloads, child, receiver.stage)))
                failure = OSError(5, "fixture progress callback")
                with self.assertRaises(OSError) as caught:
                    recovery._verify_closed_tree_protection(receiver.stage,
                        entry_progress=Mock(side_effect=failure))
                self.assertIs(caught.exception, failure)
            finally:
                for path in (receiver.stage, child, *payloads):
                    recovery._make_owner_writable(path)

    def test_windows_acl_batch_reuses_principal_and_preserves_callback_failure(self):
        paths = (Path("fixture-root"), Path("fixture-root/child"))
        for deny_delete, mask in ((False, 0x116), (True, 0x10156)):
            with self.subTest(deny_delete=deny_delete), patch.object(recovery.os, "name", "nt"), patch.object(
                    recovery, "_WindowsRecoveryAcl") as adapter, patch.object(recovery.subprocess, "run",
                    side_effect=AssertionError("per-entry ACL process")):
                progress = Mock()
                recovery._apply_windows_paths_write_deny(paths, deny_delete=deny_delete, after_entry=progress)
                adapter.assert_called_once_with()
                self.assertEqual(adapter.return_value.edit.call_args_list,
                    [unittest.mock.call(path, deny_mask=mask) for path in paths])
                self.assertEqual(progress.call_args_list,
                    [unittest.mock.call(0, 2), unittest.mock.call(1, 2), unittest.mock.call(2, 2)])
        failure = OSError(5, "fixture callback must not become ACL failure")
        with patch.object(recovery.os, "name", "nt"), patch.object(recovery, "_WindowsRecoveryAcl") as adapter:
            progress = Mock(side_effect=(None, failure))
            with self.assertRaises(OSError) as caught:
                recovery._apply_windows_paths_write_deny(paths, after_entry=progress)
            self.assertIs(caught.exception, failure)
            adapter.return_value.edit.assert_called_once_with(paths[0], deny_mask=0x10156)


def small_file_receiver_fixture(root, *, module=transfer, count=5, length=41, phase="restore_copy"):
    """Real copy owner/private cursor, deliberately not a claimed-source proof.

    The measurement harness also uses this fixture with the exact admitted old
    module. Reopening the same root reconstructs all volatile receiver state.
    """
    receiver = object.__new__(module.PortableBackupReceiver)
    receiver.root, receiver.backup_root = root / "operation", root / "backups"
    receiver.stage, receiver.final = receiver.backup_root / "stage", receiver.backup_root / "final"
    for path in (receiver.root, receiver.backup_root, receiver.stage):
        path.mkdir(mode=0o700, exist_ok=True)
    receiver.reserve = module.RESERVE
    receiver._hasher, receiver._hash_key, receiver._hash_offset = None, None, 0
    receiver._copy_failure = None
    receiver.cancel_requested, receiver.progress = None, None
    receiver.export = {"operation_id": "b" * 32}
    receiver.root_identity = module._private_root(receiver.root)
    receiver.parent_identity = module._pair(receiver.backup_root, directory=True)
    payloads, items = {}, []
    for index in range(count):
        seed = hashlib.sha256(str(index).encode("ascii")).digest()
        raw = (seed * ((length + len(seed) - 1) // len(seed)))[:length]
        digest = hashlib.sha256(raw).hexdigest()
        relative = cas_relative_path(digest)
        payloads[relative] = raw
        items.append({"path": relative, "length": len(raw), "sha256": digest})
    receiver.files = items
    receiver.restore_files = items if phase == "restore_copy" else []
    receiver.extra_files = items if phase == "extra_copy" else []
    receiver.total = sum(item["length"] for item in items)
    receiver.maximum_repeated = max(module.MAX_CHUNK, length)
    receiver.binding = {"fixture": "small-file-copy-only", "phase": phase,
                        "count": count, "length": length, "state_identity": receiver.root_identity,
                        "backup_parent_identity": receiver.parent_identity}
    cursor = receiver.root / "portable-cursor.json"
    if not cursor.exists():
        module._save(cursor, {"binding": receiver.binding,
            "stage_identity": module._pair(receiver.stage, directory=True),
            "phase": phase, "index": 0, "file": None, "pins": {}, "copied_bytes": 0,
            "restore_test": None, "manifest": None})
    return receiver, payloads


class PortableReceiverBatchTests(unittest.TestCase):
    """Native-free bounded-copy durability; no BackupSet/source-auth claim."""

    @staticmethod
    def _reader(payloads):
        return lambda path, offset, length: payloads[path][offset:offset + length]

    def _assert_complete_copy(self, receiver, payloads):
        state = transfer._small(receiver.root / "portable-cursor.json")
        self.assertEqual(state["index"], len(payloads))
        self.assertEqual(state["copied_bytes"], sum(map(len, payloads.values())))
        self.assertIsNone(state["file"])
        self.assertEqual(set(state["pins"]), set(payloads))
        self.assertEqual(state["phase"], receiver.binding["phase"])
        self.assertIsNone(state["restore_test"])
        self.assertFalse((receiver.root / "receipt.json").exists())
        for path, raw in payloads.items():
            actual = receiver.stage / path
            self.assertEqual(actual.read_bytes(), raw)
            self.assertEqual(transfer._identity(transfer._plain(actual)), state["pins"][path])
            self.assertFalse(recovery._write_bit_present((actual.stat().st_mode,)))

    def test_batch_binds_all_targets_before_payload_and_obeys_both_limits(self):
        for phase in ("restore_copy", "extra_copy"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory(prefix="portable-batch-limits-") as directory:
                receiver, payloads = small_file_receiver_fixture(Path(directory), count=129, phase=phase)
                calls, write = [], transfer.ResumableFileTarget._write_chunk

                def checked_write(copier, relative, cursor, raw, offset, *, final):
                    intent = transfer._small(receiver.root / "portable-cursor.json")["file"]
                    self.assertEqual(intent["kind"], receiver.BATCH_KIND)
                    self.assertNotIn("offset", intent)
                    self.assertEqual(len(intent["targets"]), 128)
                    self.assertEqual(intent["phase"], phase)
                    for target in intent["targets"]:
                        destination = receiver.stage / target["path"]
                        part = copier._part(target["path"])
                        current = destination if destination.exists() else part
                        self.assertEqual(transfer._identity(transfer._plain(current))[:2],
                                         target["target_identity"])
                    calls.append(relative)
                    return write(copier, relative, cursor, raw, offset, final=final)

                with patch.object(transfer.ResumableFileTarget, "_write_chunk", new=checked_write):
                    progress = receiver.step(self._reader(payloads))
                self.assertEqual(len(calls), 128)
                self.assertEqual(progress["copied_bytes"], 128 * 41)
                receiver.step(self._reader(payloads))  # The last file uses the unchanged single-file path.
                self._assert_complete_copy(receiver, payloads)
        with tempfile.TemporaryDirectory(prefix="portable-batch-budget-") as directory:
            receiver, payloads = small_file_receiver_fixture(Path(directory), count=5)
            self.assertEqual(receiver.step(self._reader(payloads), byte_budget=82)["copied_bytes"], 82)
            self.assertEqual(receiver.step(self._reader(payloads), byte_budget=82)["copied_bytes"], 164)
            receiver.step(self._reader(payloads), byte_budget=82)
            self._assert_complete_copy(receiver, payloads)

    def test_interrupted_batch_replays_same_published_inode_and_counts_once(self):
        for cut in ("after_publish", "after_readback", "before_commit", "after_commit"):
            with self.subTest(cut=cut), tempfile.TemporaryDirectory(prefix="portable-batch-crash-") as directory:
                root = Path(directory)
                receiver, payloads = small_file_receiver_fixture(root)
                first = next(iter(payloads))
                failure = OSError(5, "bounded injected interruption")
                write, read, save = transfer.ResumableFileTarget._write_chunk, transfer._read_chunk, transfer._save

                def interrupted_write(copier, relative, cursor, raw, offset, *, final):
                    result = write(copier, relative, cursor, raw, offset, final=final)
                    if cut == "after_publish" and relative == first:
                        raise failure
                    return result

                def interrupted_read(path, *args, **kwargs):
                    result = read(path, *args, **kwargs)
                    if cut == "after_readback" and path == receiver.stage / first:
                        raise failure
                    return result

                def interrupted_save(path, value):
                    completion = path.name == "portable-cursor.json" and value["index"] == len(payloads)
                    if cut == "before_commit" and completion:
                        raise failure
                    result = save(path, value)
                    if cut == "after_commit" and completion:
                        raise failure
                    return result

                with patch.object(transfer.ResumableFileTarget, "_write_chunk", new=interrupted_write), patch.object(
                        transfer, "_read_chunk", new=interrupted_read), patch.object(
                        transfer, "_save", new=interrupted_save), self.assertRaises(OSError) as caught:
                    receiver.step(self._reader(payloads))
                self.assertIs(caught.exception, failure)
                published = receiver.stage / first
                pin = transfer._identity(transfer._plain(published))
                durable = transfer._small(receiver.root / "portable-cursor.json")
                self.assertEqual(durable["index"], len(payloads) if cut == "after_commit" else 0)
                resumed, resumed_payloads = small_file_receiver_fixture(root)
                if cut != "after_commit":
                    resumed.step(self._reader(resumed_payloads))
                else:
                    # Lost successful return is already committed; replaying it
                    # as a fresh transfer would be an operator error.
                    self.assertIsNone(durable["file"])
                self.assertEqual(transfer._identity(transfer._plain(published)), pin)
                self._assert_complete_copy(resumed, resumed_payloads)

    def test_cancel_or_callback_error_keeps_batch_intent_recoverable(self):
        for callback_error in (False, True):
            with self.subTest(callback_error=callback_error), tempfile.TemporaryDirectory(
                    prefix="portable-batch-cancel-") as directory:
                root = Path(directory)
                receiver, payloads = small_file_receiver_fixture(root)
                first = next(iter(payloads))
                failure = OSError(5, "original cancellation callback error")

                def cancel():
                    if (receiver.stage / first).exists():
                        if callback_error:
                            raise failure
                        return True
                    return False

                receiver.cancel_requested = cancel
                with self.assertRaises(OSError if callback_error else transfer.TransferStopped) as caught:
                    receiver.step(self._reader(payloads))
                if callback_error:
                    self.assertIs(caught.exception, failure)
                durable = transfer._small(receiver.root / "portable-cursor.json")
                self.assertEqual((durable["index"], durable["copied_bytes"]), (0, 0))
                self.assertEqual(durable["file"]["kind"], receiver.BATCH_KIND)
                resumed, resumed_payloads = small_file_receiver_fixture(root)
                resumed.step(self._reader(resumed_payloads))
                self._assert_complete_copy(resumed, resumed_payloads)

    def test_batch_rejects_changed_intent_custody_or_payload_without_cursor_advance(self):
        for corruption in ("unknown_field", "wrong_phase", "wrong_index", "wrong_bytes", "wrong_path",
                           "duplicate_target", "substituted_inode", "conflicting_names",
                           "smaller_budget", "bad_source"):
            with self.subTest(corruption=corruption), tempfile.TemporaryDirectory(
                    prefix="portable-batch-invalid-") as directory:
                root = Path(directory)
                receiver, payloads = small_file_receiver_fixture(root)
                failure = OSError(5, "stop after intent")
                with self.assertRaises(OSError):
                    receiver.step(Mock(side_effect=failure))
                cursor_path = receiver.root / "portable-cursor.json"
                state = transfer._small(cursor_path)
                intent = state["file"]
                if corruption == "unknown_field":
                    intent["offset"] = 0
                elif corruption == "wrong_phase":
                    intent["phase"] = "extra_copy"
                elif corruption == "wrong_index":
                    intent["index"] = 1
                elif corruption == "wrong_bytes":
                    intent["copied_bytes"] = 1
                elif corruption == "wrong_path":
                    intent["targets"][0]["path"] = "another"
                elif corruption == "duplicate_target":
                    intent["targets"][1] = dict(intent["targets"][0])
                elif corruption == "substituted_inode":
                    part = receiver.stage / (intent["targets"][0]["path"] + ".retained-part")
                    replacement = part.with_name("replacement")
                    replacement.write_bytes(b"")
                    os.replace(replacement, part)
                elif corruption == "conflicting_names":
                    (receiver.stage / intent["targets"][0]["path"]).write_bytes(b"x" * 41)
                transfer._save(cursor_path, state)
                before = cursor_path.read_bytes()
                resumed, _ = small_file_receiver_fixture(root)
                reader = Mock(side_effect=(lambda _path, _offset, length: b"x" * length)
                              if corruption == "bad_source" else self._reader(payloads))
                with self.assertRaises(Exception):
                    resumed.step(reader, byte_budget=41 if corruption == "smaller_budget" else transfer.MAX_CHUNK)
                self.assertEqual(cursor_path.read_bytes(), before)
                if corruption != "bad_source":
                    reader.assert_not_called()

    def test_legacy_partial_cursor_finishes_before_new_batch(self):
        with tempfile.TemporaryDirectory(prefix="portable-batch-legacy-") as directory:
            root = Path(directory)
            receiver, payloads = small_file_receiver_fixture(root, count=3, length=41)
            receiver.step(self._reader(payloads), byte_budget=17)
            durable = transfer._small(receiver.root / "portable-cursor.json")
            self.assertEqual(durable["file"]["offset"], 17)
            self.assertNotIn("kind", durable["file"])
            resumed, _ = small_file_receiver_fixture(root, count=3, length=41)
            rehash = resumed.step(self._reader(payloads))
            self.assertEqual(rehash["phase"], "rehash_prefix")
            self.assertEqual(rehash["copied_bytes"], 17)
            resumed.step(self._reader(payloads))
            self.assertEqual(transfer._small(resumed.root / "portable-cursor.json")["index"], 1)
            resumed.step(self._reader(payloads))
            self._assert_complete_copy(resumed, payloads)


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
                reference_source = handoff.source
                with patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                        side_effect=AssertionError("metadata claim hashed the database")):
                    admission = store.claim_checkpoint_source_admission_for_pending(
                        mission_id=self.fixture.mission_id, claim_id=claim_id)
                self.fixture.release_writer(handoff.successor_lease)
                release_root, release_sha = self.fixture.installed_release_fixture()

            source_pin = transfer._identity(transfer._plain(admission.metadata.path, protected=True))
            # The tested source owner must borrow the real claim, never invoke
            # either prior source-side database-copy route or a broad audit.
            with (patch.object(store_module.WorkspaceStore, "export_checkpoint_source",
                    side_effect=AssertionError("borrowed source made a redundant database copy")),
                  patch.object(store_module.WorkspaceStore, "export_verified_backup",
                    side_effect=AssertionError("borrowed source invoked full backup/audit")),
                  patch.object(store_module.WorkspaceStore, "verify_integrity",
                    side_effect=AssertionError("borrowed source ran a full Store audit")),
                  patch.object(recovery, "_sqlite_integrity",
                    side_effect=AssertionError("borrowed source ran SQLite integrity audit")),
                  patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                    side_effect=AssertionError("borrowed prepare repeated whole-file hashing")),
                  closing(sqlite3.connect(":memory:", isolation_level=None,
                    factory=schema._WorkspaceConnection)) as hashes):
                hashes._native_store_bridge = native.NativeConnection(hashes,
                    library_binding=(os.environ["RH_NATIVE_INDEX_LIBRARY"], os.environ["RH_NATIVE_INDEX_SHA256"]))
                operation_id = uuid.uuid4().hex

                def prepare_session():
                    return transfer.ClaimedCheckpointPreparation(store=store, cas=cas,
                        checkpoint_admission=admission, operation_root=source_operation,
                        installed_release_root=release_root, executing_release_sha=release_sha,
                        operation_id=operation_id, hash_connection=hashes)

                hash_step = transfer.sha256_step
                hashed_bytes = []

                def counted_step(connection, state, chunk, final):
                    hashed_bytes.append(len(chunk))
                    return hash_step(connection, state, chunk, final)

                with patch.object(transfer, "sha256_step", side_effect=counted_step):
                    preparation = prepare_session()
                    initial = loads_strict_json_object((source_operation / "progress.json").read_bytes())
                    self.assertEqual((initial["phase"], initial["completed_bytes"]), ("source_hash", 0))
                    self.assertEqual(initial["repeated_work_scope"], "one_source_hash_chunk")
                    self.assertNotIn("hash_state", initial)
                    with self.assertRaises(recovery.RecoveryError):
                        _ = preparation.source
                    with self.assertRaises(recovery.RecoveryError):
                        preparation.step(byte_budget=transfer.MAX_CHUNK + 1)
                    first_hash = preparation.step(byte_budget=4096)
                    self.assertEqual(first_hash["completed_bytes"], 4096)
                    self.assertEqual(first_hash["total_bytes"], admission.metadata.byte_length)
                    with self.assertRaises(store_module.CheckpointSourceError):
                        store.verify_checkpoint_source_admission(replace(admission,
                            file_identity=(admission.file_identity[0], admission.file_identity[1] + 1,
                                *admission.file_identity[2:])))
                    cursor_path = source_operation / "hash-cursor.json"
                    saved_cursor = loads_strict_json_object(cursor_path.read_bytes())
                    transfer._save(cursor_path, {**saved_cursor, "binding_sha256": "0" * 64})
                    with self.assertRaises(recovery.RecoveryError):
                        preparation.step(byte_budget=4096)
                    transfer._save(cursor_path, saved_cursor)
                    with self.assertRaises(recovery.RecoveryError):
                        transfer.ClaimedCheckpointPreparation(store=store, cas=cas,
                            checkpoint_admission=admission, operation_root=source_operation,
                            installed_release_root=release_root, executing_release_sha=release_sha,
                            operation_id=uuid.uuid4().hex, hash_connection=hashes)
                    save = transfer._save
                    interrupted_hash = []

                    def interrupt_hash(path, value):
                        if (Path(path) == source_operation / "hash-cursor.json"
                                and value.get("offset", 0) > 4096 and not interrupted_hash):
                            interrupted_hash.append(True)
                            raise RuntimeError("fixture hash interruption before cursor")
                        return save(path, value)

                    with patch.object(transfer, "_save", side_effect=interrupt_hash):
                        with self.assertRaisesRegex(RuntimeError, "fixture hash interruption"):
                            preparation.step(byte_budget=4096)
                    self.assertEqual(interrupted_hash, [True])
                    preparation = prepare_session()
                    progress_records = []

                    def observe_progress(path, value):
                        if Path(path) == source_operation / "progress.json":
                            progress_records.append(dict(value))
                        return save(path, value)

                    with patch.object(transfer, "_save", side_effect=observe_progress):
                        for _ in range(2 + admission.metadata.byte_length // transfer.MAX_CHUNK):
                            if preparation.step()["phase"] == "complete":
                                break
                        else:
                            self.fail("finite claimed source hash did not complete")
                    metadata_progress = [item for item in progress_records if item["phase"] == "source_metadata"]
                    self.assertEqual(len(metadata_progress), 1)
                    self.assertIsNone(metadata_progress[0]["maximum_repeated_bytes"])
                    self.assertEqual(metadata_progress[0]["repeated_work_scope"], "closure_and_cas_verification_phase")
                    source, export = preparation.source, preparation.export
                    # One source pass, plus only the interrupted 4-KiB unit.
                    self.assertEqual(sum(hashed_bytes), source.byte_length + 4096)
                    self.assertEqual(source.source_binding_payload(), reference_source.source_binding_payload())
                    self.assertEqual(source.database_sha256, reference_source.database_sha256)
                    self.assertEqual(prepare_session().step()["phase"], "complete")
                    self.assertEqual(sum(hashed_bytes), source.byte_length + 4096)
            export_sha = hashlib.sha256(canonical_json_bytes(export)).hexdigest()
            sender = transfer.ClaimedCheckpointExport(store=store, operation_root=source_operation,
                expected_export_sha256=export_sha)

            metadata_events, stopped_phases, stop_requested = [], set(), [False]
            from systems.mathematical_research.packages.operational_backup.tests.test_failure_diagnostics import load_entrypoint
            scheduled = load_entrypoint("rh_asr0a_scheduled_backup")
            scheduled_progress_path = self.case_root / "portable-scheduled-progress.jsonl"
            stop_at = {"portable_restore_protect_entries": "seal_restore",
                       "portable_convert_permissions_entries": "convert",
                       "portable_publish_protect_entries": "publish",
                       "portable_publish_commit": "publish"}

            def metadata_progress(phase, completed, total):
                scheduled_progress.report(phase, completed, total)
                metadata_events.append((phase, completed, total))
                if phase in stop_at and phase not in stopped_phases and completed == 1:
                    stopped_phases.add(phase)
                    stop_requested[0] = True

            def receiver_session():
                return transfer.PortableBackupReceiver(export=export, expected_export_sha256=export_sha,
                    operation_root=receive_operation, backup_root=backup_parent,
                    progress=metadata_progress, cancel_requested=lambda: stop_requested[0])

            # This is the exact portable data-custody path used off host. No
            # SQLite/native reader can accidentally satisfy its copy proof.
            with (scheduled._ProgressLog(scheduled_progress_path, run_id=operation_id,
                    source_commit="1" * 40) as scheduled_progress,
                  patch.object(sqlite3, "connect", side_effect=AssertionError("portable receiver opened SQLite")),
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
                bound = 16 + sum(1 + item["length"] // transfer.MAX_CHUNK for item in receiver.restore_files + receiver.extra_files)
                for _ in range(bound):
                    before_step_copied = transfer._small(receive_operation / "portable-cursor.json")["copied_bytes"]
                    try:
                        observed = receiver.step(sender.read_chunk)
                    except transfer.TransferStopped as exc:
                        event = metadata_events[-1][0]
                        self.assertEqual(receiver.failure_stage(exc), stop_at[event])
                        retained = transfer._small(receive_operation / "portable-cursor.json")
                        self.assertEqual(retained["phase"], stop_at[event])
                        self.assertEqual(retained["copied_bytes"], before_step_copied)
                        self.assertFalse((receive_operation / "receipt.json").exists())
                        if event == "portable_publish_commit":
                            self.assertTrue(receiver.final.is_dir())
                            self.assertFalse(receiver.stage.exists())
                        stop_requested[0] = False
                        receiver = receiver_session()
                        continue
                    if observed["phase"] == "complete":
                        break
                else:
                    self.fail("finite portable receive did not complete")
                self.assertEqual(stopped_phases, set(stop_at))
                self.assertTrue(all(0 <= done <= total for _phase, done, total in metadata_events))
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
                self.assertEqual((receive_operation / "receipt.json").read_bytes(), canonical_json_bytes(receipt))
                self.assertEqual((receiver.final / "manifest.json").read_bytes(), canonical_json_bytes(manifest.to_payload()))
                observed_phases = {phase for phase, _done, _total in metadata_events}
                self.assertEqual(observed_phases, {
                    "portable_restore_validate_entries", "portable_restore_closure_entries",
                    "portable_restore_protect_entries", "portable_restore_verify_entries", "portable_restore_pin_entries",
                    "portable_convert_validate_entries", "portable_convert_permissions_entries",
                    "portable_convert_metadata_entries", "portable_convert_pin_entries",
                    "portable_publish_validate_entries", "portable_publish_closure_entries",
                    "portable_publish_protect_entries", "portable_publish_verify_entries", "portable_publish_pin_entries",
                    "portable_publish_commit", "portable_complete_verify_entries", "portable_complete_closure_entries",
                })
                logged = [loads_strict_json_object(line) for line in scheduled_progress_path.read_bytes().splitlines()]
                self.assertEqual({item["phase"] for item in logged}, observed_phases)
                self.assertTrue(all(item["unit"] == ("steps" if item["phase"] == "portable_publish_commit" else "entries")
                                    for item in logged))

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
                with self.assertRaises(recovery.RecoveryError):
                    transfer.finalize_claimed_checkpoint_export(store=store, export=export, receipt=forged)
                with self._changed_small_file(receiver.final / "workspace.sqlite3"):
                    with self.assertRaises(recovery.RecoveryError):
                        receiver.step(sender.read_chunk)
            self.assertEqual(transfer._identity(transfer._plain(source.path, protected=True)), source_pin)
            # Source finalization deliberately uses Core metadata readers; the
            # portable receiver's no-SQLite restriction above does not apply.
            with patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                    side_effect=AssertionError("finalization repeated full source hashing")):
                wrong_pin = [*source_pin]
                wrong_pin[1] += 1
                with self.assertRaises(store_module.CheckpointSourceError):
                    store.finalize_claimed_checkpoint_source_from_verified_export(
                        mission_id=source.mission_id, claim_id=source.claim_id,
                        source_binding=source.source_binding_payload(), expected_file_identity=wrong_pin)

                def interrupt_finalize(_phase, _path, _source):
                    raise RuntimeError("fixture interruption before source unlink")

                with self.assertRaisesRegex(RuntimeError, "before source unlink"):
                    store.finalize_claimed_checkpoint_source_from_verified_export(
                        mission_id=source.mission_id, claim_id=source.claim_id,
                        source_binding=source.source_binding_payload(), expected_file_identity=source_pin,
                        fault_hook=interrupt_finalize)
                self.assertTrue(source.path.exists())
                sync_directory = store._fsync_checkpoint_source_directory

                def fail_deletion_sync(directory):
                    self.assertEqual(directory, paths.recovery)
                    self.assertFalse(source.path.exists())
                    raise OSError("fixture interruption after source unlink before directory sync")

                with patch.object(store_module.WorkspaceStore, "_fsync_checkpoint_source_directory",
                        side_effect=fail_deletion_sync) as failed_sync:
                    # The accepted source is unlinked, but success is withheld
                    # until the containing directory has actually been synced.
                    with self.assertRaisesRegex(OSError, "after source unlink"):
                        transfer.finalize_claimed_checkpoint_export(
                            store=store, export=export, receipt=receipt)
                    self.assertFalse(source.path.exists())
                    failed_sync.assert_called_once_with(paths.recovery)
                    # An absent-file replay must retry durability, not turn
                    # the same failed sync into an already_absent success.
                    with self.assertRaisesRegex(OSError, "after source unlink"):
                        transfer.finalize_claimed_checkpoint_export(
                            store=store, export=export, receipt=receipt)
                    self.assertEqual(failed_sync.call_count, 2)

                with patch.object(store_module.WorkspaceStore, "_fsync_checkpoint_source_directory",
                        wraps=sync_directory) as replay_sync:
                    accepted, disposition = transfer.finalize_claimed_checkpoint_export(
                        store=store, export=export, receipt=receipt)
                    self.assertEqual(accepted.manifest_sha256, manifest.manifest_sha256)
                    self.assertEqual(disposition, "already_absent")
                    replay_sync.assert_called_once_with(paths.recovery)
                    self.assertEqual(transfer.finalize_claimed_checkpoint_export(
                        store=store, export=export, receipt=receipt)[1], "already_absent")
                    self.assertEqual(replay_sync.call_count, 2)
            self.assertFalse(source.path.exists())
