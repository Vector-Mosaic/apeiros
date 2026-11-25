"""Qualify the project-bound stopped-transfer path on an installed staging release."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid

from research_core import native_store
from research_core import workspace_backup_transfer as transfer
from research_core import workspace_recovery as recovery
from research_core import workspace_schema
from research_core.canonical_snapshot import canonical_state_path_for_project
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.release_native_runtime import LIBRARY_NAME, release_native_environment
from research_core.scientific_target import BSD, RH
from research_core.workspace_paths import WorkspacePaths, attest_current_principal, stable_principal_owner_binding
from research_core.workspace_store import WorkspaceStore
from current_participant_admission_fixture import current_participant_admission_case_fixture


def _seal(path, data):
    raw = canonical_json_bytes(data)
    with path.open("xb") as stream:
        stream.write(raw)
    path.chmod(0o444)
    return hashlib.sha256(raw).hexdigest()


class ReceiverPinCheckpointTests(unittest.TestCase):
    def test_crash_before_first_group_commit_resumes_from_legacy_cursor(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        items = [{"path": f"item-{index}"} for index in range(128)]
        pins = {item["path"]: [1, index, 3, 4, 5] for index, item in enumerate(items)}

        # Exercise the checkpoint owner itself. The complete BSD fixture below
        # covers the Store, native hashing, manifest, grants, and activation.
        def open_receiver():
            receiver = object.__new__(transfer.BackupReceiver)
            receiver.root = root
            receiver.binding = {"operation_id": "checkpoint-test"}
            receiver.files = items
            receiver.restore_files = items
            receiver._verified_pin_prefixes = {}
            return receiver

        cursor = root / "receiver-cursor.json"
        receiver = open_receiver()
        state = {"binding": receiver.binding, "stage_identity": [1, 2],
                 "phase": "backup_copy", "index": 127, "file": None,
                 "backup_pins": dict(list(pins.items())[:127]), "target_pins": {}}
        receiver._save_state(state)
        prior = cursor.read_bytes()
        state.update(index=128, backup_pins=pins)
        save = transfer._save

        def fail_at_cursor(path, value):
            if path == cursor:
                raise InterruptedError("after pin block, before cursor rename")
            save(path, value)

        with patch.object(transfer, "_save", side_effect=fail_at_cursor), self.assertRaises(InterruptedError):
            receiver._save_state(state)
        self.assertEqual(cursor.read_bytes(), prior)
        block, = root.glob("receiver-pins-*.json")
        inode = block.stat().st_ino
        replay = receiver._state()
        self.assertEqual(replay["index"], 127)
        replay.update(index=128, backup_pins=pins)
        receiver._save_state(replay)
        self.assertEqual(block.stat().st_ino, inode)
        compact = loads_strict_json_object(cursor.read_bytes())
        self.assertEqual(compact["backup_pins"], {})
        self.assertEqual(len(compact["pin_blocks"]["backup_pins"]), 1)
        reopened = open_receiver()._state()
        self.assertEqual(dict(reopened["backup_pins"]), pins)
        block.write_bytes(b"{}")
        with self.assertRaisesRegex(recovery.RecoveryError, "receiver pin block differs"):
            open_receiver()._state()


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_INSTALLED_TEST_LIBRARY"),
                     "requires an actual installed native staging product")
class BSDStoppedTransferTests(unittest.TestCase):
    def test_bsd_source_receiver_and_same_mission_successor(self):
        library = Path(os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_LIBRARY"])
        release = library.parent.parent
        self.assertEqual(library, release / LIBRARY_NAME)
        self.enterContext(release_native_environment(release))
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="bsd-stopped-transfer-")))
        source_operation, receiving, backup_root, target, operational = (
            root / name for name in ("source", "receiver", "backups", "target", "operational"))
        for directory in (source_operation, receiving, backup_root, target, operational):
            directory.mkdir(mode=0o700)
        case = current_participant_admission_case_fixture(
            self, commissioning_project_id=BSD.project_id, disposition="disproof")
        store = case.store
        mission = case.harness.mission_id
        cas = EvidenceCAS(store.paths)
        owner = stable_principal_owner_binding(attest_current_principal())
        before = transfer.inspect_stopped_backup_source(store=store, mission_id=mission)
        closed = transfer.quiesce_stopped_backup_source(store=store, mission_id=mission,
            expected_recovery_cut=before["recovery_cut"], prior_writer_epoch=case.lease.epoch,
            prior_writer_owner=owner)
        # The fixture cleanup reopens the quiesced source to release its harness.
        # Restore its original SQLite/parent modes only after all transfer checks.
        for path in (store.paths.root, store.paths.database):
            self.addCleanup(path.chmod, path.stat().st_mode)
        recovery._protect_closed_tree(store.paths.root, deny_delete=False)
        operation_id = uuid.uuid4().hex
        admission = {"schema": transfer.ADMISSION_SCHEMA, "operation_id": operation_id,
            "backup_id": "bsd-stopped-transfer", "mission_id": mission, "project_id": BSD.project_id,
            "source": closed["source"], "source_exclusion_verified": True,
            "source_wal_clean_verified": True, "canonical_effect": "none"}

        # The fixture principal issues its own otherwise exact sealed operator records.
        self.enterContext(patch.object(transfer, "_require_root_custody"))
        self.enterContext(patch.object(recovery, "_require_stopped_transfer_root_custody"))
        engine = {"source_sha": "a" * 40, "manifest_sha256": "b" * 64}
        op_admission = {**admission, "schema": transfer.STOPPED_ADMISSION_SCHEMA,
            "operation_id": uuid.uuid4().hex, "expected_recovery_cut": closed["recovery_cut"],
            "selected_release_sha": release.name, "backup_engine_release": engine}
        op_path = root / "operational-admission.json"
        op_sha = _seal(op_path, op_admission)
        # The backup-only source uses the same canonical verifier; its offer
        # is intentionally distinct from the migration offer used to activate.
        prepared = transfer.prepare_stopped_export(store=store, cas=cas, operation_root=operational,
            admission_path=op_path, admission_sha256=op_sha, selected_release_root=release,
            selected_release_sha=release.name, backup_engine_release=engine)
        self.assertEqual(prepared["recovery_cut"], closed["recovery_cut"])

        admitted = root / "source-admission.json"
        admission_sha = _seal(admitted, admission)
        source_args = dict(operation_root=source_operation, admission_path=admitted, admission_sha256=admission_sha)
        transfer.prepare_stopped_export(store=store, cas=cas, **source_args)
        hashes = self.enterContext(closing(sqlite3.connect(":memory:", isolation_level=None,
            factory=workspace_schema._WorkspaceConnection)))
        hashes._native_store_bridge = native_store.NativeConnection(hashes)
        sender = transfer.StoppedExport(**source_args, hash_connection=hashes)
        for _ in range(3 + sum(1 + item["length"] // transfer.MAX_CHUNK for item in sender.prepared["files"])):
            if sender.step()["phase"] == "complete":
                break
        else:
            self.fail("stopped fixture export did not complete")
        export_path = source_operation / "export.json"
        export_raw = export_path.read_bytes()
        export = loads_strict_json_object(export_raw)
        export_sha = hashlib.sha256(export_raw).hexdigest()
        receiver = transfer.BackupReceiver(export=export, expected_export_sha256=export_sha,
            operation_root=receiving, backup_root=backup_root, target_root=target, hash_connection=hashes)
        def read(name, offset, length):
            return sender.read_chunk(name, offset, length, expected_export_sha256=export_sha)
        for _ in range(10 + sum(1 + item["length"] // transfer.MAX_CHUNK
                                for item in receiver.files + receiver.restore_files)):
            if receiver.step(read)["phase"] == "complete":
                break
        else:
            self.fail("stopped fixture receiver did not complete")
        receipt_path = receiving / "receipt.json"
        receipt_raw = receipt_path.read_bytes()
        receipt = loads_strict_json_object(receipt_raw)
        backup, _ = recovery.inspect_portable_backup_set(receiver.final,
            expected_manifest_sha256=receipt["backup_manifest_sha256"])
        self.assertEqual(backup.manifest.canonical.path, canonical_state_path_for_project(BSD.project_id))
        self.assertEqual(backup.manifest.store.canonical_authority_digest, case.canonical_authority_digest)
        command_id = "bsd-transfer.takeover"
        grant = {"schema": "research_core.stopped_transfer_activation.v1", "operation_id": operation_id,
            "command_id": command_id, "mission_id": mission, "project_id": BSD.project_id,
            "backup_manifest_sha256": receipt["backup_manifest_sha256"],
            "source_export": {"path": str(export_path), "sha256": export_sha},
            "receiver_receipt": {"path": str(receipt_path), "sha256": hashlib.sha256(receipt_raw).hexdigest()},
            "source": closed["source"], "destination": {**receipt["destination"], "principal_owner": owner},
            "release": prepared["release"], "source_exclusion_verified": True,
            "cross_principal_transition_authorized": True}
        activation = dict(backup_directory=receiver.final, target_root=target, installed_release_root=release,
            executing_release_sha=release.name, expected_manifest_sha256=receipt["backup_manifest_sha256"],
            mission_id=mission, command_id=command_id)
        wrong_path = root / "wrong-project-grant.json"
        wrong_sha = _seal(wrong_path, {**grant, "project_id": RH.project_id})
        with self.assertRaises(recovery.RecoveryError) as wrong:
            recovery.activate_portable_stopped_transfer_from_owner(
                **activation, grant_path=wrong_path, grant_sha256=wrong_sha)
        self.assertEqual(wrong.exception.code, "stopped_transfer_grant_invalid")
        grant_path = root / "activation-grant.json"
        grant_sha = _seal(grant_path, grant)
        # A release record alone cannot attest to the wrong project's bytes.
        altered = root / "altered" / release.name
        bad_charter = altered / canonical_state_path_for_project(BSD.project_id)
        bad_charter.parent.mkdir(parents=True)
        bad_charter.write_bytes((release / canonical_state_path_for_project(RH.project_id)).read_bytes())
        record = ".vector-mosaic-rh-mission-release.json"
        (altered / record).write_bytes((release / record).read_bytes())
        with self.assertRaises(recovery.RecoveryError) as stale:
            recovery.activate_portable_stopped_transfer_from_owner(
                **{**activation, "installed_release_root": altered}, grant_path=grant_path, grant_sha256=grant_sha)
        self.assertEqual(stale.exception.code, "canonical_binding_stale")
        result = recovery.activate_portable_stopped_transfer_from_owner(
            **activation, grant_path=grant_path, grant_sha256=grant_sha)
        self.assertEqual(result["disposition"], "sealed_target")
        self.assertEqual(result["writer_epoch"], case.lease.epoch + 1)
        self.assertEqual(result["project_commit"], closed["recovery_cut"]["project_commit"])
        reopened = WorkspaceStore.open(WorkspacePaths.from_root(target), expected_project_id=BSD.project_id)
        self.assertEqual(reopened.read_metadata()["canonical_authority_digest"], case.canonical_authority_digest)
        candidate = reopened.read_candidate_revision(mission_id=mission, candidate_id=case.candidate_ref.candidate_id)
        self.assertEqual(candidate["payload_digest"], case.candidate_ref.digest_sha256)
