"""Exact interrupted-source reconciliation, qualified on staging only.

Real temporary files and writer rows exercise custody and transition decisions;
the native snapshot/copy and schema boundary have their separate native cases.
"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from research_core import operational_recovery_source as operation
from research_core import workspace_store as ws
from research_core import workspace_recovery as recovery
from research_core.workspace_operation_lease import KernelLeaseError


class RecoverySourceReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="recovery-source-reconcile-")))
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.addCleanup(self.connection.close)
        self.connection.execute("""CREATE TABLE writer_epoch (
            epoch INTEGER PRIMARY KEY, project_id TEXT, owner TEXT, lifecycle TEXT,
            creation_basis TEXT, predecessor_epoch INTEGER, takeover_evidence_json TEXT,
            created_at TEXT, closed_at TEXT, row_digest TEXT)""")
        self.original = {"epoch": 9, "project_id": "project.fixture", "owner": "fixture-owner",
            "lifecycle": "active", "creation_basis": "original-host", "predecessor_epoch": 8,
            "takeover_evidence_json": None, "created_at": "2026-10-29T00:00:00.000000Z", "closed_at": None}
        self.original["row_digest"] = ws._writer_digest(self.original)
        self._put_writer(self.original)
        self.cut = {"project_commit": 7, "root_digest": "5" * 64,
            "canonical_authority_digest": "4" * 64, "source_root_identity": "3" * 64}
        self.metadata = {"schema_version": 13, "root_digest_version": 6,
            "project_id": "project.fixture", "root_identity": "3" * 64,
            "canonical_authority_digest": "4" * 64, "current_project_commit": 7,
            "current_root_digest": "5" * 64, "current_writer_epoch": 9, "lifecycle": "active"}
        self.request = {"operation_id": "a" * 32, "mission_id": "mission.fixture",
            "expected_release_sha": "b" * 40, "expected_workspace_root_identity": "3" * 64,
            "protected_cut": None, "protected_position": None}
        self.state = {"schema_version": operation._SCHEMA, "request": self.request,
            "recovery_cut": self.cut, "phase": "admitted", "result": None,
            "original_writer": self.original, "publication_ready": None}
        self.stage = self.root / ws._CHECKPOINT_SOURCE_STAGE
        self.latest = self.root / ws._CHECKPOINT_SOURCE_LATEST
        self.claimed = self.root / "claimed-preserved.sqlite3"
        self.claimed.write_bytes(b"unrelated existing claim")
        self.published = None

        @contextmanager
        def snapshot():
            yield self.connection

        @contextmanager
        def held(*_args, **_kwargs):
            yield True

        self.store = SimpleNamespace(project_id="project.fixture",
            paths=SimpleNamespace(root_identity="3" * 64, recovery=self.root,
                                  revalidate_physical=Mock()),
            snapshot_connection=snapshot, _metadata=lambda _connection: self.metadata,
            _assert_writer=Mock(),
            _verify_current_generation_if_required=Mock(return_value=True),
            _checkpoint_source_operation=held,
            _checkpoint_source_path=lambda *, claimed: self.claimed if claimed else self.latest,
            _checkpoint_source_pin=ws.WorkspaceStore._checkpoint_source_pin,
            _require_plain_checkpoint_source_file=ws.WorkspaceStore._require_plain_checkpoint_source_file,
            _checkpoint_source_file_identity=ws.WorkspaceStore._checkpoint_source_file_identity,
            _fsync_checkpoint_source_directory=Mock(),
            _checkpoint_source_metadata_from_file=Mock(side_effect=self._source_metadata),
            _require_checkpoint_source_safe_in_live_store=Mock(),
            _claim_writer_without_checkpoint_source_lock=Mock(side_effect=self._claim),
            publish_recovery_source_handoff=Mock(side_effect=AssertionError("copy cannot run during reconciliation")))
        self.interface = SimpleNamespace(_store=self.store, _mission_id="mission.fixture",
                                        _writer_lease=Mock(side_effect=self._lease))
        self.enterContext(patch.object(operation, "acquire_kernel_lease", held))
        self.enterContext(patch("research_core.workspace_paths.stable_principal_owner_binding", return_value="fixture-owner"))

    def _put_writer(self, row):
        keys = (*ws._WRITER_DIGEST_COLUMNS, "row_digest")
        self.connection.execute("INSERT OR REPLACE INTO writer_epoch VALUES (?,?,?,?,?,?,?,?,?,?)",
                                tuple(row[key] for key in keys))
        self.connection.commit()

    def _lease(self):
        if self.metadata["lifecycle"] != "active":
            raise RuntimeError("writer is not active")
        return SimpleNamespace(owner="fixture-owner", epoch=self.metadata["current_writer_epoch"])

    def _release(self):
        row = {**self.original, "lifecycle": "quiesced", "closed_at": "2026-10-29T00:01:00.000000Z"}
        row["row_digest"] = ws._writer_digest(row)
        self._put_writer(row)
        self.metadata.update(current_writer_epoch=None, lifecycle="quiesced")

    def _claim(self, **arguments):
        self.assertEqual(arguments["expected_project_commit"], self.cut["project_commit"])
        self.assertEqual(arguments["expected_root_digest"], self.cut["root_digest"])
        self.assertEqual(arguments["expected_canonical_authority_digest"], self.cut["canonical_authority_digest"])
        self.assertIsNone(arguments["expected_current_epoch"])
        row = {**self.original, "epoch": 10, "predecessor_epoch": 9,
            "creation_basis": arguments["creation_basis"], "created_at": "2026-10-29T00:02:00.000000Z"}
        row["row_digest"] = ws._writer_digest(row)
        self._put_writer(row)
        self.metadata.update(current_writer_epoch=10, lifecycle="active")
        return self._lease()

    def _successor(self):
        self._release()
        self._claim(owner="fixture-owner", creation_basis="operational recovery source " + self.request["operation_id"],
            expected_project_commit=7, expected_root_digest="5" * 64,
            expected_canonical_authority_digest="4" * 64, expected_current_epoch=None)

    def _source_metadata(self, path, **_arguments):
        if Path(path) == self.claimed:
            return SimpleNamespace(prior_writer_epoch=8)
        self.assertEqual(Path(path).stat().st_size, 4096)
        return self.published

    def _publication(self):
        self._successor()
        self.stage.write_bytes(b"s" * 4096)
        os.chmod(self.stage, 0o400)
        source = ws.WorkspaceCheckpointSourceMetadata(path=self.stage.absolute(), state="latest_unclaimed",
            claim_id=None, mission_id="mission.fixture", checkpoint_id=None, checkpoint_sha256=None,
            checkpoint_project_commit=None, project_id="project.fixture", source_root_identity="3" * 64,
            canonical_authority_digest="4" * 64, prior_writer_epoch=9, prior_writer_owner="fixture-owner",
            project_commit=7, root_digest="5" * 64, transition_head_digest=None,
            schema_version=13, operating_mode="mission_runtime", root_digest_version=6,
            migration_digest="6" * 64, schema_object_digest="7" * 64,
            byte_length=4096, source_kind="recovery")
        self.published = source
        bound = source.bind_database_digest(hashlib.sha256(b"s" * 4096).hexdigest())
        pin = ws.WorkspaceStore._checkpoint_source_pin(self.stage)
        self.state.update(phase="acquired", publication_ready={
            "source_binding": bound.source_binding_payload(), "stage_identity": list(pin[:2]),
            "stage_pin": list(pin), "old_latest_pin": None})

    def _save(self):
        operation._save_state(self.store, self.state)

    def _reconcile(self):
        result = operation.reconcile_recovery_source(self.interface, self.request)
        self.store.publish_recovery_source_handoff.assert_not_called()
        self.assertEqual(self.claimed.read_bytes(), b"unrelated existing claim")
        return result

    def test_before_release_closes_original_abandoned_without_a_copy(self):
        self._save()
        result = self._reconcile()
        self.assertEqual(result["status"], "safe_skip")
        self.assertEqual(result["failure"]["code"], "recovery_source_abandoned")
        self.assertEqual(self._reconcile(), result)
        self.store._claim_writer_without_checkpoint_source_lock.assert_not_called()

    def test_host_original_not_admitted_closes_without_replacing_a_prior_terminal(self):
        for prior in (False, True):
            with self.subTest(prior_terminal=prior):
                path = self.root / operation._STATE_NAME
                if path.exists():
                    path.unlink()
                if prior:
                    old_request = {**self.request, "operation_id": "c" * 32}
                    old_result = {"operation_id": old_request["operation_id"], "status": "no_newer_cut", "recovery_cut": self.cut}
                    operation._save_state(self.store, {**self.state, "request": old_request,
                        "phase": "terminal", "result": old_result})
                    before = path.read_bytes()
                result = self._reconcile()
                self.assertEqual(result["status"], "safe_skip")
                self.assertEqual(result["recovery_cut"], self.cut)
                self.assertEqual(result["failure"], {"code": "recovery_source_not_admitted",
                    "source_effect_started": False, "source_publication_state": "not_started",
                    "recovery_cut_scope": "observed_at_reconciliation"})
                if prior:
                    self.assertEqual(path.read_bytes(), before)
                    self.assertEqual(operation.read_recovery_source(self.interface, old_request), old_result)
                else:
                    self.assertEqual(operation.read_recovery_source(self.interface, self.request), result)
                self.store._claim_writer_without_checkpoint_source_lock.assert_not_called()
                self.assertFalse(self.stage.exists())

    def test_not_admitted_requires_positive_uncontested_writer_and_source_proof(self):
        for conflict in ("pending", "unsafe", "foreign", "scratch", "writer", "source"):
            with self.subTest(conflict=conflict):
                path = self.root / operation._STATE_NAME
                if path.exists():
                    path.unlink()
                if self.stage.exists():
                    self.stage.unlink()
                self._put_writer(self.original)
                self.connection.execute("DELETE FROM writer_epoch WHERE epoch=10")
                self.metadata["current_writer_epoch"] = 9
                old_request = {**self.request, "operation_id": "c" * 32}
                old_result = {"operation_id": old_request["operation_id"], "status": "no_newer_cut", "recovery_cut": self.cut}
                prior = {**self.state, "request": old_request, "phase": "terminal", "result": old_result}
                if conflict == "pending":
                    prior.update(phase="admitted", result=None)
                elif conflict == "unsafe":
                    prior["result"] = {**old_result, "status": "unsafe_failure", "failure": {"code": "unknown"}}
                elif conflict == "foreign":
                    prior["request"] = {**old_request, "mission_id": "mission.other"}
                elif conflict == "scratch":
                    self.stage.write_bytes(b"unresolved original source")
                elif conflict in {"writer", "source"}:
                    row = {**self.original, "creation_basis": "operational recovery source " + self.request["operation_id"]}
                    row["row_digest"] = ws._writer_digest(row)
                    self._put_writer(row)
                    if conflict == "source":
                        # The current tail is innocent, but the fixed claimed
                        # source still points to this original transition.
                        successor = {**self.original, "epoch": 10, "predecessor_epoch": 9}
                        successor["row_digest"] = ws._writer_digest(successor)
                        self._put_writer(successor)
                        self.metadata["current_writer_epoch"] = 10
                operation._save_state(self.store, prior)
                before = path.read_bytes()
                with self.assertRaises(operation.RecoverySourceOperationError):
                    self._reconcile()
                self.assertEqual(path.read_bytes(), before)
                self.store._claim_writer_without_checkpoint_source_lock.assert_not_called()
                self.store.publish_recovery_source_handoff.assert_not_called()
                self.assertEqual(self.claimed.read_bytes(), b"unrelated existing claim")

    def test_original_writer_record_comes_from_its_authenticated_row(self):
        self.assertEqual(operation._record_original_writer(self.interface, self._lease(), self.cut), self.original)
        self.store._assert_writer.assert_called_once()
        self.connection.execute("UPDATE writer_epoch SET row_digest=? WHERE epoch=9", ("0" * 64,))
        with self.assertRaises(operation.RecoverySourceOperationError):
            operation._record_original_writer(self.interface, self._lease(), self.cut)

    def test_after_release_recovers_only_exact_original_successor(self):
        self._release()
        self._save()
        result = self._reconcile()
        self.assertEqual(result["status"], "safe_skip")
        self.assertEqual(self.metadata["current_writer_epoch"], 10)
        self.assertEqual(self.store._claim_writer_without_checkpoint_source_lock.call_count, 1)

    def test_ambiguous_reclaim_reads_the_original_commit_instead_of_retrying(self):
        self._release()
        def ambiguous(**arguments):
            self._claim(**arguments)
            raise OSError("lost original claim response")
        self.store._claim_writer_without_checkpoint_source_lock.side_effect = ambiguous
        self._save()
        self.assertEqual(self._reconcile()["status"], "safe_skip")
        self.assertEqual(self.store._claim_writer_without_checkpoint_source_lock.call_count, 1)

    def test_during_copy_discards_only_abandoned_unpublished_scratch(self):
        self._successor()
        self.state["phase"] = "acquired"
        self.stage.write_bytes(b"unfinished")
        self._save()
        self.assertEqual(self._reconcile()["status"], "safe_skip")
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.latest.exists())

    @unittest.skipUnless(os.name == "posix", "protected snapshot publication is Linux-only")
    def test_verified_stage_finishes_original_rename_without_hash_or_copy(self):
        self._publication()
        original_identity = self.stage.stat().st_ino
        self._save()
        result = self._reconcile()
        self.assertEqual(result["status"], "published")
        self.assertEqual(self.latest.stat().st_ino, original_identity)
        self.assertFalse(self.stage.exists())
        self.assertEqual(result["source_binding"], self.state["publication_ready"]["source_binding"])

    @unittest.skipUnless(os.name == "posix", "protected snapshot publication is Linux-only")
    def test_publication_before_terminal_recognizes_original_renamed_file(self):
        self._publication()
        self._save()
        os.replace(self.stage, self.latest)
        identity = self.latest.stat().st_ino
        self.assertEqual(self._reconcile()["status"], "published")
        self.assertEqual(self.latest.stat().st_ino, identity)

    @unittest.skipUnless(os.name == "posix", "protected snapshot publication is Linux-only")
    def test_cleaned_verified_stage_does_not_get_copied_again(self):
        self._publication()
        self.stage.unlink()
        self._save()
        self.assertEqual(self._reconcile()["status"], "safe_skip")
        self.assertFalse(self.latest.exists())

    @unittest.skipUnless(os.name == "posix", "protected snapshot publication is Linux-only")
    def test_changed_protected_stage_is_not_published(self):
        self._publication()
        self._save()
        os.chmod(self.stage, 0o600)
        with self.assertRaises(operation.RecoverySourceOperationError):
            self._reconcile()
        self.assertFalse(self.latest.exists())
        self.assertEqual(operation.read_recovery_source(self.interface, self.request)["status"], "outcome_unresolved")

    def test_wrong_successor_and_changed_quiesced_cut_remain_unresolved(self):
        for kind in ("successor", "cut"):
            with self.subTest(kind=kind):
                if kind == "successor":
                    self._successor()
                    row = dict(self.connection.execute("SELECT * FROM writer_epoch WHERE epoch=10").fetchone())
                    row["creation_basis"] = "unrelated transition"
                    row["row_digest"] = ws._writer_digest(row)
                    self._put_writer(row)
                else:
                    self.connection.execute("DELETE FROM writer_epoch WHERE epoch=10")
                    self._release()
                    self.metadata["current_root_digest"] = "e" * 64
                self._save()
                with self.assertRaises(operation.RecoverySourceOperationError):
                    self._reconcile()
                self.assertEqual(operation.read_recovery_source(self.interface, self.request)["status"], "outcome_unresolved")

    def test_live_operation_lease_is_read_only_unresolved(self):
        self._save()
        @contextmanager
        def busy(*_args, **_kwargs):
            raise KernelLeaseError("kernel_lease_busy", "live original", path=self.root)
            yield
        before = (self.root / operation._STATE_NAME).read_bytes()
        with patch.object(operation, "acquire_kernel_lease", busy):
            self.assertEqual(self._reconcile()["status"], "outcome_unresolved")
        self.assertEqual((self.root / operation._STATE_NAME).read_bytes(), before)
        self.store._claim_writer_without_checkpoint_source_lock.assert_not_called()

    def test_live_source_lease_does_not_restore_or_publish(self):
        self._release()
        self._save()
        @contextmanager
        def busy():
            raise ws.CheckpointSourceError("checkpoint_source_busy", "live source")
            yield
        self.store._checkpoint_source_operation = busy
        self.assertEqual(self._reconcile()["status"], "outcome_unresolved")
        self.store._claim_writer_without_checkpoint_source_lock.assert_not_called()
        self.assertEqual(self.metadata["lifecycle"], "quiesced")

    def test_other_request_cannot_reconcile_the_original(self):
        self._save()
        with self.assertRaises(operation.RecoverySourceOperationError):
            operation.reconcile_recovery_source(self.interface, {**self.request, "expected_release_sha": "d" * 40})
        self.assertEqual(operation.read_recovery_source(self.interface, self.request)["status"], "outcome_unresolved")

    def test_unsafe_terminal_keeps_original_result_separate_from_safe_reconciliation(self):
        self._release()
        original = {"operation_id": self.request["operation_id"], "status": "unsafe_failure",
            "recovery_cut": self.cut, "failure": {"code": "writer_reply_lost", "source_publication_state": "unknown"}}
        self.state.update(phase="terminal", result=original)
        self._save()
        reconciled = self._reconcile()
        self.assertEqual(reconciled["status"], "safe_skip")
        self.assertEqual(reconciled["failure"]["original_failure"], original["failure"])
        self.assertEqual(operation.read_recovery_source(self.interface, self.request), original)
        self.assertEqual(operation.prepare_recovery_source(self.interface, self.request), original)
        self.assertEqual(self._reconcile(), reconciled)
        self.assertEqual(operation._read_state(self.store)["result"], original)


if __name__ == "__main__":
    unittest.main()
