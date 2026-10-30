"""Recovery-cut compatibility and original-outcome boundaries; staging only.

These cases do not stand in for the real native snapshot/copy qualification.
They cover identity distinctions and the operator-demand journal independently
of the expensive native source preparation.
"""
from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from research_core import operational_recovery_source as operation
from research_core import workspace_recovery as recovery


def legacy_binding():
    return {
        "schema_version": "mathematical_research.checkpoint_source.v1",
        "source_incarnation": "1" * 64, "mission_id": "mission.fixture",
        "checkpoint_id": "checkpoint.fixture", "checkpoint_sha256": "2" * 64,
        "checkpoint_project_commit": 4, "project_id": "project.fixture",
        "source_root_identity": "3" * 64, "canonical_authority_digest": "4" * 64,
        "prior_writer_epoch": 9, "prior_writer_owner": "fixture-owner",
        "project_commit": 7, "root_digest": "5" * 64, "transition_head_digest": None,
        "database_sha256": "6" * 64, "database_length": 4096,
    }


def recovery_binding(*, historical=True):
    value = legacy_binding()
    value["schema_version"] = "mathematical_research.recovery_source.v1"
    checkpoint = {key: value.pop(key) for key in (
        "checkpoint_id", "checkpoint_sha256", "checkpoint_project_commit")}
    value["historical_checkpoint"] = checkpoint if historical else None
    return value


class RecoverySourceBindingTests(unittest.TestCase):
    def test_legacy_roundtrip_does_not_change_retained_binding(self):
        value = legacy_binding()
        parsed = recovery.CheckpointSourceBinding.from_payload(value)
        self.assertEqual(parsed.to_payload(), value)
        self.assertEqual(parsed.source_kind, "checkpoint")
        self.assertEqual(parsed.recovery_cut["project_commit"], 7)
        self.assertEqual(parsed.historical_checkpoint["checkpoint_project_commit"], 4)

    def test_operational_cut_is_not_the_historical_checkpoint_cut(self):
        for has_history in (False, True):
            with self.subTest(historical=has_history):
                value = recovery_binding(historical=has_history)
                parsed = recovery.CheckpointSourceBinding.from_payload(value)
                self.assertEqual(parsed.to_payload(), value)
                self.assertEqual(parsed.source_kind, "recovery")
                self.assertEqual(parsed.recovery_cut["project_commit"], 7)
                metadata = {"project_id": "project.fixture", "root_identity": "3" * 64,
                    "canonical_authority_digest": "4" * 64, "current_project_commit": 7,
                    "current_root_digest": "5" * 64, "transition_head_digest": None,
                    "schema_version": 13}
                checkpoint = ({"checkpoint_id": "checkpoint.fixture", "payload_digest": "2" * 64,
                               "project_commit_no": 4} if has_history else None)
                recovery._require_checkpoint_source_snapshot_binding(parsed, metadata=metadata, checkpoint=checkpoint)
                with self.assertRaises(recovery.RecoveryError):
                    recovery._require_checkpoint_source_snapshot_binding(
                        parsed, metadata={**metadata, "current_project_commit": 4}, checkpoint=checkpoint)
                with self.assertRaises(recovery.RecoveryError):
                    recovery._require_checkpoint_source_snapshot_binding(
                        parsed, metadata={**metadata, "schema_version": 12}, checkpoint=checkpoint)
        with self.assertRaises(recovery.RecoveryError):
            recovery._require_checkpoint_source_snapshot_binding(
                recovery.CheckpointSourceBinding.from_payload(legacy_binding()), metadata=metadata,
                checkpoint={"checkpoint_id": "checkpoint.fixture", "payload_digest": "2" * 64,
                            "project_commit_no": 4})

    def test_legacy_and_recovery_shapes_cannot_be_reinterpreted(self):
        invalid = []
        value = legacy_binding()
        value["schema_version"] = "mathematical_research.recovery_source.v1"
        invalid.append(value)
        value = recovery_binding()
        value["checkpoint_id"] = "checkpoint.injected"
        invalid.append(value)
        value = recovery_binding()
        value["historical_checkpoint"].pop("checkpoint_sha256")
        invalid.append(value)
        value = recovery_binding()
        value["historical_checkpoint"]["checkpoint_project_commit"] = 8
        invalid.append(value)
        value = recovery_binding()
        value["historical_checkpoint"]["checkpoint_project_commit"] = True
        invalid.append(value)
        value = legacy_binding()
        value["checkpoint_id"] = None
        invalid.append(value)
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                recovery.CheckpointSourceBinding.from_payload(value)


class RecoverySourceDemandTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix="recovery-source-demand-"))
        self.root = Path(self.directory)
        paths = SimpleNamespace(root_identity="3" * 64, recovery=self.root,
                                revalidate_physical=Mock())
        self.store = SimpleNamespace(paths=paths, project_id="project.fixture",
            _require_plain_checkpoint_source_file=Mock(), _fsync_checkpoint_source_directory=Mock(),
            read_metadata=Mock(return_value={"schema_version": 13, "root_digest_version": 6,
                "root_identity": "3" * 64, "canonical_authority_digest": "4" * 64,
                "current_project_commit": 7, "current_root_digest": "5" * 64}),
            inspect_checkpoint_source_preflight=Mock(return_value={"claimed_source": None, "unclaimed_source": None}),
            publish_recovery_source_handoff=Mock())
        self.interface = SimpleNamespace(_store=self.store, _mission_id="mission.fixture",
                                        _writer_lease=Mock(return_value=SimpleNamespace(owner="fixture-owner", epoch=2)))
        self.request = {"operation_id": "a" * 32, "mission_id": "mission.fixture",
            "expected_release_sha": "b" * 40, "expected_workspace_root_identity": "3" * 64,
            "protected_cut": None, "protected_position": None}
        self.cut = {"project_commit": 7, "root_digest": "5" * 64,
                    "canonical_authority_digest": "4" * 64, "source_root_identity": "3" * 64}
        from research_core.workspace_store import _writer_digest
        original_writer = {"epoch": 2, "project_id": "project.fixture", "owner": "fixture-owner",
            "lifecycle": "active", "creation_basis": "fixture predecessor", "predecessor_epoch": 1,
            "takeover_evidence_json": None, "created_at": "2026-10-29T00:00:00Z", "closed_at": None}
        original_writer["row_digest"] = _writer_digest(original_writer)
        # These small journal tests isolate original-operation behavior. The
        # native cases below exercise actual Store writer acquisition and save.
        self.enterContext(patch.object(operation, "_record_original_writer", return_value=original_writer))
        @contextmanager
        def held(*_args, **_kwargs):
            yield object()
        self.enterContext(patch.object(operation, "acquire_kernel_lease", held))

    def _publish(self, **arguments):
        arguments["recovery_source_acquired"]()
        return SimpleNamespace(status="published", source=SimpleNamespace(source_binding_payload=recovery_binding),
                               operation_failure_code=None)

    def test_lost_terminal_reply_reads_original_without_a_second_copy(self):
        self.store.publish_recovery_source_handoff.side_effect = self._publish
        failure = OSError("lost observer transport")
        with self.assertRaises(OSError) as caught:
            operation.prepare_recovery_source(self.interface, self.request,
                recovery_source_finalized=Mock(side_effect=failure))
        self.assertIs(caught.exception, failure)
        result = operation.read_recovery_source(self.interface, self.request)
        self.assertEqual(result["status"], "published")
        self.assertEqual(operation.prepare_recovery_source(self.interface, self.request), result)
        self.assertEqual(self.store.publish_recovery_source_handoff.call_count, 1)

    def test_unfinished_original_blocks_a_different_demand(self):
        operation._save_state(self.store, {"schema_version": operation._SCHEMA,
            "request": self.request, "recovery_cut": self.cut, "phase": "acquired", "result": None})
        observed = operation.read_recovery_source(self.interface, self.request)
        self.assertEqual(observed["status"], "outcome_unresolved")
        with self.assertRaises(operation.RecoverySourceOperationError) as caught:
            operation.prepare_recovery_source(self.interface, {**self.request, "operation_id": "c" * 32})
        self.assertEqual(caught.exception.code, "recovery_source_outcome_unresolved")
        self.store.publish_recovery_source_handoff.assert_not_called()

    def test_same_id_cannot_change_its_cut_or_release(self):
        self.store.publish_recovery_source_handoff.side_effect = self._publish
        operation.prepare_recovery_source(self.interface, self.request)
        for change in ({"expected_release_sha": "d" * 40}, {"protected_cut": self.cut}):
            with self.subTest(change=change), self.assertRaises(operation.RecoverySourceOperationError) as caught:
                operation.read_recovery_source(self.interface, {**self.request, **change})
            self.assertEqual(caught.exception.code, "recovery_source_request_conflict")

    def test_existing_source_and_claimed_source_do_not_trigger_another_copy(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                request = {**self.request, "operation_id": ("a" if claimed else "c") * 32}
                self.store.inspect_checkpoint_source_preflight.return_value = {
                    "claimed_source": {"claim_id": "original"} if claimed else None,
                    "unclaimed_source": {"recovery_cut": self.cut} if not claimed else None}
                result = operation.prepare_recovery_source(self.interface, request)
                self.assertEqual(result["status"], "safe_skip" if claimed else "source_available")
        self.store.publish_recovery_source_handoff.assert_not_called()

    def test_equal_protected_cut_is_no_work_and_foreign_cut_rejected(self):
        result = operation.prepare_recovery_source(self.interface, {**self.request, "protected_cut": self.cut})
        self.assertEqual(result["status"], "no_newer_cut")
        for cut in ({**self.cut, "project_commit": 8}, {**self.cut, "root_digest": "e" * 64}):
            with self.subTest(cut=cut), self.assertRaises(operation.RecoverySourceOperationError):
                operation.prepare_recovery_source(self.interface,
                    {**self.request, "operation_id": "c" * 32, "protected_cut": cut})
        self.store.publish_recovery_source_handoff.assert_not_called()

    def test_legacy_position_does_not_reuse_an_older_available_source_forever(self):
        # An old receipt has the actual commit/root but no authority field.
        # Authenticate that exact historical commit, rather than supplying the
        # unrelated current authority or treating protection as absent.
        old_position = {"project_commit": 5, "root_digest": "e" * 64,
                        "source_root_identity": "3" * 64}
        historical = {"root_digest": "e" * 64, "canonical_authority_digest": "f" * 64}
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = historical
        @contextmanager
        def snapshot():
            yield connection
        self.store.snapshot_connection = snapshot
        self.store.inspect_checkpoint_source_preflight.return_value = {
            "claimed_source": None,
            "unclaimed_source": {"recovery_cut": {**self.cut, "project_commit": 4, "root_digest": "d" * 64}}}
        self.store.publish_recovery_source_handoff.side_effect = self._publish
        with patch("research_core.workspace_store._validated_commit_envelope") as authenticate:
            result = operation.prepare_recovery_source(self.interface,
                {**self.request, "protected_position": old_position})
        authenticate.assert_called_once_with(connection, project_id="project.fixture", commit_no=5)
        self.assertEqual(result["status"], "published")
        self.assertEqual(self.store.publish_recovery_source_handoff.call_count, 1)

    def test_current_legacy_position_needs_no_fabricated_authority(self):
        position = {key: self.cut[key] for key in ("project_commit", "root_digest", "source_root_identity")}
        result = operation.prepare_recovery_source(self.interface,
            {**self.request, "protected_position": position})
        self.assertEqual(result["status"], "no_newer_cut")
        self.store.publish_recovery_source_handoff.assert_not_called()


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class NativeOperationalRecoverySourceTests(unittest.TestCase):
    def test_real_participant_save_continues_after_source_acquisition(self):
        from research_core import workspace_schema as schema
        from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
        from test_workspace_organization_store import organization_store_fixture

        h = organization_store_fixture(self)
        before = h.store.read_metadata()
        principal = attest_current_principal()
        acquired, saved = [], []

        def source_acquired():
            # The protected image already owns the earlier cut. The current
            # participant's genuine save must use the restored writer, not a
            # fabricated legacy epoch or the released predecessor lease.
            h.lease = h.store.reissue_writer_lease(principal)
            h.fixture.lease = h.lease
            acquired.append(h.lease.epoch)
            saved.append(h.save_context(h.role1,
                context_id="context.source.successor",
                purpose="A real participant contribution while its earlier recovery source is copied.",
                operation_id="source.successor.write"))

        handoff = h.store.publish_recovery_source_handoff(lease=h.lease, mission_id=h.mission_id,
            expected_project_commit=before["current_project_commit"],
            expected_root_digest=before["current_root_digest"],
            expected_canonical_authority_digest=before["canonical_authority_digest"],
            successor_owner=stable_principal_owner_binding(principal),
            recovery_source_acquired=source_acquired)
        self.assertEqual(handoff.status, "published")
        self.assertEqual(len(acquired), 1)
        self.assertEqual(handoff.successor_lease.epoch, acquired[0])
        self.assertFalse(handoff.checkpoint_completed)
        source = handoff.source
        self.assertEqual(source.source_kind, "recovery")
        self.assertEqual(source.project_commit, before["current_project_commit"])
        self.assertEqual(source.root_digest, before["current_root_digest"])
        self.assertGreater(saved[0].project_commit, source.project_commit)
        current = h.store.read_context_revision("context.source.successor")
        self.assertEqual(current["payload"]["purpose"],
            "A real participant contribution while its earlier recovery source is copied.")
        with closing(schema.open_immutable_snapshot_connection(source.path)) as connection:
            cut = connection.execute(
                "SELECT current_project_commit,current_writer_epoch,lifecycle FROM workspace_metadata").fetchone()
            self.assertEqual(tuple(cut), (source.project_commit, None, "quiesced"))
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM context_revision WHERE object_id=?",
                ("context.source.successor",)).fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM continuation_checkpoint").fetchone()[0], 0)

    def test_real_source_without_scientific_checkpoint_and_exact_claim(self):
        from research_core import workspace_schema as schema
        from research_core import workspace_store as store_module
        from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
        from test_workspace_schema13_native_transition import Schema13NativeTransitionTests

        migration = Schema13NativeTransitionTests(methodName="runTest")
        self.addCleanup(migration.doCleanups)
        _helper, fixture, _introduction = migration._fixture()
        paths = fixture.store.paths
        with closing(schema._connect_workspace(paths.database)) as connection:
            migration._upgrade(connection, paths, migration._execution(connection, label="recovery-source"))
            checkpoints = tuple(tuple(row) for row in connection.execute(
                "SELECT * FROM continuation_checkpoint ORDER BY checkpoint_id"))
        self.assertEqual(checkpoints, ())
        store = store_module.WorkspaceStore.open(paths)
        metadata = store.read_metadata()
        owner = stable_principal_owner_binding(attest_current_principal())
        lease = store.claim_writer(owner=owner, creation_basis="operational-source-fixture",
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        acquired = []

        def source_acquired():
            current = store.read_metadata()
            self.assertEqual(current["current_project_commit"], metadata["current_project_commit"])
            self.assertGreater(current["current_writer_epoch"], lease.epoch)
            acquired.append(store.reissue_writer_lease(attest_current_principal()))

        handoff = store.publish_recovery_source_handoff(lease=lease, mission_id=fixture.mission_id,
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"],
            recovery_source_acquired=source_acquired)
        self.assertEqual(handoff.status, "published")
        self.assertFalse(handoff.checkpoint_completed)
        self.assertEqual(handoff.source_kind, "recovery")
        self.assertEqual(len(acquired), 1)
        source = handoff.source
        self.assertEqual(source.project_commit, metadata["current_project_commit"])
        self.assertEqual(source.root_digest, metadata["current_root_digest"])
        self.assertIsNone(source.historical_checkpoint)
        self.assertEqual(source.database_sha256, hashlib.sha256(source.path.read_bytes()).hexdigest())
        with closing(schema.open_immutable_snapshot_connection(source.path)) as connection:
            self.assertEqual(tuple(tuple(row) for row in connection.execute(
                "SELECT * FROM continuation_checkpoint ORDER BY checkpoint_id")), checkpoints)
            cut = connection.execute("SELECT current_project_commit,current_writer_epoch,lifecycle FROM workspace_metadata").fetchone()
            self.assertEqual(tuple(cut), (source.project_commit, None, "quiesced"))
        claim_id = store._checkpoint_source_claim_id(source)
        self.assertEqual(claim_id, f"asr0a.recovery-{source.project_commit}-{source.root_digest}")
        admission = store.claim_checkpoint_source_admission_for_pending(
            mission_id=fixture.mission_id, claim_id=claim_id)
        bound = admission.metadata.bind_database_digest(source.database_sha256)
        self.assertEqual(bound.source_binding_payload(), source.source_binding_payload())
        self.assertEqual(recovery.CheckpointSourceBinding.from_source(bound).to_payload(), source.source_binding_payload())
        preflight = store.inspect_checkpoint_source_preflight(mission_id=fixture.mission_id, pending_claim_id=claim_id)
        self.assertEqual(preflight["schema_version"], "mathematical_research.asr0a_preflight_owner.v2")
        self.assertEqual(dict(preflight["claimed_source"]["source"]["recovery_cut"]), source.recovery_cut)
        current = store.read_metadata()
        store.release_writer(handoff.successor_lease,
            expected_project_commit=current["current_project_commit"],
            expected_root_digest=current["current_root_digest"],
            expected_canonical_authority_digest=current["canonical_authority_digest"])


if __name__ == "__main__":
    unittest.main()
