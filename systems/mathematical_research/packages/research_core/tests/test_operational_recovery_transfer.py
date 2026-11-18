"""One genuine schema13 recovery cut through the native-free receiver.

The small migrated organization fixture supplies actual Store/CAS history. Its
Candidate is explicitly unverified test material: OPEN A1 preservation creates
the real closure required by the existing export owner, not a scientific result
or an invented checkpoint. Execute this focused case on RH staging only.
"""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core import native_store as native
from research_core import workspace_backup_transfer as transfer
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.candidate_revision import prepare_candidate_revision, commit_candidate_revision
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.participant_authority import authority_actor
from research_core.participant_operations import participant_operation_scope
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
from test_workspace_organization_store import organization_store_fixture


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class OperationalRecoveryTransferTests(unittest.TestCase):
    def test_cancel_unpublished_claim_preserves_live_cut_and_requires_original_file(self):
        h = organization_store_fixture(self)
        store = h.store
        before = store.read_metadata()
        expected = {"expected_project_commit": before["current_project_commit"],
            "expected_root_digest": before["current_root_digest"],
            "expected_canonical_authority_digest": before["canonical_authority_digest"]}
        store.release_writer(h.lease, **expected)
        h.lease = store.claim_writer(owner=stable_principal_owner_binding(attest_current_principal()),
            creation_basis="cancelled ordinary backup fixture", **expected)
        def acquired():
            h.lease = store.reissue_writer_lease(attest_current_principal())
        handoff = store.publish_recovery_source_handoff(lease=h.lease, mission_id=h.mission_id,
            recovery_source_acquired=acquired, **expected)
        self.assertEqual(handoff.status, "published")
        claim_id = store._checkpoint_source_claim_id(handoff.source)
        admission = store.claim_checkpoint_source_admission_for_pending(mission_id=h.mission_id, claim_id=claim_id)
        pin = list(admission.file_identity)
        with self.assertRaises(store_module.CheckpointSourceError):
            store.cancel_checkpoint_source_claim(mission_id=h.mission_id, claim_id=claim_id,
                expected_file_identity=[pin[0], pin[1] + 1, *pin[2:]])
        self.assertTrue(admission.metadata.path.is_file())
        with patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                          side_effect=AssertionError("cancellation rehashed the immutable database")):
            self.assertEqual(store.cancel_checkpoint_source_claim(mission_id=h.mission_id,
                claim_id=claim_id, expected_file_identity=pin), "cancelled")
            self.assertEqual(store.cancel_checkpoint_source_claim(mission_id=h.mission_id,
                claim_id=claim_id, expected_file_identity=pin), "already_absent")
        self.assertFalse(admission.metadata.path.exists())
        observed = store.read_metadata()
        self.assertEqual(observed["current_root_digest"], before["current_root_digest"])
        self.assertEqual(observed["current_project_commit"], before["current_project_commit"])
        self.assertEqual(observed["current_writer_epoch"], h.lease.epoch)

    def test_schema13_operational_cut_receives_and_finalizes_without_checkpoint(self):
        h = organization_store_fixture(self)
        store, paths = h.store, h.store.paths
        cas = EvidenceCAS(paths)
        authority = h.authority(h.role1)
        candidate = prepare_candidate_revision(authority=authority,
            candidate_id="candidate.operational-recovery.fixture", proposal_kind="mathematical_statement",
            exact_statement="UNVERIFIED TEST FIXTURE: a purported complete RH proof, preserved for recovery testing only.",
            scope_and_reach="Fixture input exercising OPEN A1 preservation; no accepted mathematical claim.",
            complete_target_claim={"target": "riemann_hypothesis", "disposition": "proof"},
            standing={"status": "open", "basis": "Unverified recovery test material, not an accepted proof."},
            non_inferences=("No conclusion about RH or scientific validity follows from this backup test.",),
            repo_root=REPO_ROOT)
        with participant_operation_scope(mission_id=h.mission_id,
                operation_id="operational-recovery.candidate", binding=h.role1,
                request={"operation": "record_candidate", "input": {
                    "candidate_id": candidate.document["candidate_id"], "payload": candidate.document}}):
            commit_candidate_revision(store, authority=authority, record=candidate,
                lease=h.lease, actor=authority_actor(authority))
        stored_candidate = store.read_candidate_revision(mission_id=h.mission_id,
            candidate_id=candidate.document["candidate_id"])
        self.assertEqual(stored_candidate["payload"]["standing"]["status"], "open")
        self.assertEqual(stored_candidate["payload"]["canonical_effect"], "none")
        with store.snapshot_connection() as connection:
            self.assertGreater(connection.execute("SELECT count(*) FROM closure_manifest").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM continuation_checkpoint").fetchone()[0], 0)

        # Use the actual principal-bound writer for the snapshot's writer
        # release/reclaim. The continuing Role1 does not end or transfer.
        metadata = store.read_metadata()
        store.release_writer(h.lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=h.fixture.authority_digest)
        h.lease = store.claim_writer(owner=stable_principal_owner_binding(attest_current_principal()),
            creation_basis="operational recovery transfer fixture",
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=h.fixture.authority_digest)
        acquired = []

        def acquired_source():
            h.lease = store.reissue_writer_lease(attest_current_principal())
            acquired.append(h.lease)

        handoff = store.publish_recovery_source_handoff(lease=h.lease, mission_id=h.mission_id,
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=h.fixture.authority_digest,
            recovery_source_acquired=acquired_source)
        self.assertEqual(handoff.status, "published")
        self.assertFalse(handoff.checkpoint_completed)
        self.assertEqual(len(acquired), 1)
        reference_source = handoff.source
        self.assertIsNotNone(reference_source)
        self.assertEqual(reference_source.source_kind, "recovery")
        self.assertIsNone(reference_source.historical_checkpoint)
        claim_id = store._checkpoint_source_claim_id(reference_source)
        self.assertEqual(claim_id, f"asr0a.recovery-{metadata['current_project_commit']}-{metadata['current_root_digest']}")
        admission = store.claim_checkpoint_source_admission_for_pending(mission_id=h.mission_id, claim_id=claim_id)

        case_root = Path(h.fixture.temporary.name) / "operational-transfer"
        case_root.mkdir(mode=0o700)
        self.addCleanup(recovery._remove_tree, case_root, owned_parent=case_root.parent, ignore_errors=False)
        source_operation, receive_operation, backup_parent = (
            case_root / "source", case_root / "receive", case_root / "backups")
        for directory in (source_operation, receive_operation, backup_parent):
            directory.mkdir(mode=0o700)
        # Reuse the existing lightweight installed-release fixture with the
        # genuine canonical snapshot/bytes of this Store. This is fixture
        # provenance, not a production installation or release qualification.
        snapshot = h.fixture.canonical_snapshot
        release_fixture = SimpleNamespace(root=case_root, snapshot=snapshot,
                                          canonical_bytes=snapshot.authorized_path.read_bytes())
        from test_workspace_recovery import WorkspaceRecoveryTests
        release_root, release_sha = WorkspaceRecoveryTests.installed_release_fixture(release_fixture)
        with closing(sqlite3.connect(":memory:", isolation_level=None,
                factory=schema._WorkspaceConnection)) as hashes:
            hashes._native_store_bridge = native.NativeConnection(hashes,
                library_binding=(os.environ["RH_NATIVE_INDEX_LIBRARY"], os.environ["RH_NATIVE_INDEX_SHA256"]))
            preparation = transfer.ClaimedCheckpointPreparation(store=store, cas=cas,
                checkpoint_admission=admission, operation_root=source_operation,
                installed_release_root=release_root, executing_release_sha=release_sha,
                operation_id=uuid.uuid4().hex, hash_connection=hashes)
            for _ in range(2 + admission.metadata.byte_length // transfer.MAX_CHUNK):
                if preparation.step()["phase"] == "complete":
                    break
            else:
                self.fail("tiny operational source preparation did not complete")
            source, export = preparation.source, preparation.export
        source_binding = source.source_binding_payload()
        self.assertEqual(source_binding["schema_version"], "mathematical_research.recovery_source.v1")
        self.assertIsNone(source_binding["historical_checkpoint"])
        self.assertNotIn("checkpoint_id", source_binding)
        self.assertEqual(source_binding, reference_source.source_binding_payload())
        self.assertEqual(export["backup"]["store"]["schema_version"], 13)
        self.assertEqual(export["checkpoint_source"], source_binding)
        export_sha = hashlib.sha256(canonical_json_bytes(export)).hexdigest()
        sender = transfer.ClaimedCheckpointExport(store=store, operation_root=source_operation,
                                                 expected_export_sha256=export_sha)

        # The actual off-host receiver cannot use native/SQL readers to earn its
        # copy proof. Only the source metadata owner above used those readers.
        with (patch.object(sqlite3, "connect", side_effect=AssertionError("receiver opened SQLite")),
              patch.object(native, "NativeConnection", side_effect=AssertionError("receiver loaded native")),
              patch.object(recovery, "inspect_portable_backup_set",
                           side_effect=AssertionError("receiver invoked native-capable inspection"))):
            receiver = transfer.PortableBackupReceiver(export=export, expected_export_sha256=export_sha,
                operation_root=receive_operation, backup_root=backup_parent)
            bound = 16 + sum(1 + item["length"] // transfer.MAX_CHUNK
                             for item in receiver.restore_files + receiver.extra_files)
            for _ in range(bound):
                if receiver.step(sender.read_chunk)["phase"] == "complete":
                    break
            else:
                self.fail("tiny operational receiver did not complete")
            receipt = loads_strict_json_object((receive_operation / "receipt.json").read_bytes())
            manifest = transfer.complete_checkpoint_manifest(export, receipt)
            self.assertEqual(manifest.store.schema_version, 13)
            self.assertEqual(manifest.checkpoint_source.to_payload(), source_binding)
            self.assertEqual(manifest.restore_test.status, "passed")
            self.assertEqual(manifest.restore_test.sqlite_integrity, "not_run")
            self.assertEqual(receipt["source_export_sha256"], export_sha)
            self.assertEqual(receipt["copied_bytes"], receipt["total_bytes"])
            self.assertEqual(receipt["backup_manifest_sha256"], manifest.manifest_sha256)
            self.assertEqual(loads_strict_json_object((receiver.final / "manifest.json").read_bytes()),
                             manifest.to_payload())
        self.assertTrue(source.path.is_file())
        with patch.object(store_module.WorkspaceStore, "_checkpoint_source_digest",
                          side_effect=AssertionError("finalization repeated source hashing")):
            accepted, disposition = transfer.finalize_claimed_checkpoint_export(
                store=store, export=export, receipt=receipt)
        self.assertEqual(disposition, "finalized")
        self.assertEqual(accepted.manifest_sha256, manifest.manifest_sha256)
        self.assertFalse(source.path.exists())
        self.assertIsNone(store.inspect_checkpoint_source_preflight(
            mission_id=h.mission_id, pending_claim_id=None)["claimed_source"])
        current = store.read_metadata()
        self.assertEqual(current["current_project_commit"], metadata["current_project_commit"])
        self.assertEqual(current["current_root_digest"], metadata["current_root_digest"])
        with store.snapshot_connection() as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM continuation_checkpoint").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
