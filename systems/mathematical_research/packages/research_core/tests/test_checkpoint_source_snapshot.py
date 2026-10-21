"""Focused pinned checkpoint-source qualification; execute on RH staging only.

The loaded cases reuse the existing small genuine native build/catch-up fixture.
They are API, snapshot-isolation and protection checks, not a production-scale
throughput, filesystem-admission or whole-corpus assurance claim.
"""
from contextlib import closing, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import checkpoint_source_snapshot as snapshot
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import (
    CHECKPOINT, RECORD_STRATEGY, MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
)
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
import test_native_backup_lifecycle as native_fixture
import test_native_writer_admission as native_admission


@unittest.skipUnless(os.name == "posix", "requires the Linux staging FD contract")
class CheckpointSourceWitnessTests(unittest.TestCase):
    def test_witness_exact_bytes_and_corruption(self):
        # Independent expected records, including a partial final block and a
        # second readback chunk. Never derive expected hashes from the output.
        body = bytes(range(251)) * 4200 + b"partial-tail"
        witness = b"".join(
            struct.pack("<Q", index + 1)
            + hashlib.sha256(body[offset:offset + 4096].ljust(4096, b"\0")).digest()
            for index, offset in enumerate(range(0, len(body), 4096))
        )
        self.assertGreater(len(body), snapshot.READBACK_BYTES)
        self.assertNotEqual(len(body) % 4096, 0)
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory) / "image"
            records = Path(directory) / "witness"
            cases = (
                ("valid", body, witness),
                ("changed-byte", body[:19] + bytes([body[19] ^ 1]) + body[20:], witness),
                ("wrong-index", body, b"\0" * 8 + witness[8:]),
                ("wrong-digest", body, witness[:8] + bytes([witness[8] ^ 1]) + witness[9:]),
                ("short-image", body[:-1], witness),
                ("short-witness", body, witness[:-1]),
            )
            for name, image_bytes, record_bytes in cases:
                with self.subTest(name=name):
                    stage.write_bytes(image_bytes)
                    records.write_bytes(record_bytes)
                    with stage.open("rb") as image, records.open("rb") as hashes:
                        progress = []
                        arguments = dict(database_bytes=len(body), cancelled=lambda: False,
                                         progress=lambda *event: progress.append(event))
                        if name == "valid":
                            actual = snapshot.verify_write_witness(image.fileno(), hashes.fileno(), **arguments)
                            self.assertEqual(actual, hashlib.sha256(body).hexdigest())
                            self.assertEqual(progress[0], ("readback", 0, len(body)))
                            self.assertEqual(progress[-1], ("readback", len(body), len(body)))
                            with self.assertRaises(snapshot.CheckpointSourceCancelled):
                                snapshot.verify_write_witness(image.fileno(), hashes.fileno(),
                                    database_bytes=len(body), cancelled=lambda: True, progress=lambda *event: None)
                        else:
                            with self.assertRaises(store_module.CheckpointSourceError) as error:
                                snapshot.verify_write_witness(image.fileno(), hashes.fileno(), **arguments)
                            self.assertEqual(error.exception.code, "checkpoint_source_copy_mismatch")

    def test_capacity_remaining_bytes_and_reserve(self):
        database_bytes = 1024 * 1024
        witness_bytes = 256 * 40
        reserve = 2 * 1024 ** 3
        self.assertEqual(store_module._CHECKPOINT_SOURCE_CAPACITY_RESERVE_BYTES, reserve)
        # Logical extent may be full while allocation is sparse or cached.
        # Only the independently specified allocated blocks are credited.
        for stage_blocks, witness_blocks in ((0, 0), (8, 1), (4096, 256)):
            remaining = max(0, database_bytes - stage_blocks * 512)
            remaining += max(0, witness_bytes - witness_blocks * 512)
            descriptor_stats = {
                101: SimpleNamespace(st_size=database_bytes, st_blocks=stage_blocks),
                102: SimpleNamespace(st_size=witness_bytes, st_blocks=witness_blocks),
            }
            with self.subTest(stage_blocks=stage_blocks, witness_blocks=witness_blocks), \
                    patch.object(snapshot.os, "fstat", side_effect=descriptor_stats.__getitem__):
                with patch.object(snapshot.shutil, "disk_usage",
                                  return_value=SimpleNamespace(free=remaining + reserve)):
                    snapshot.require_copy_capacity(Path("/fixture"), database_bytes, 101, 102)
                with patch.object(snapshot.shutil, "disk_usage",
                                  return_value=SimpleNamespace(free=remaining + reserve - 1)):
                    with self.assertRaises(OSError) as error:
                        snapshot.require_copy_capacity(Path("/fixture"), database_bytes, 101, 102)
                    self.assertEqual(error.exception.errno, errno.ENOSPC)


@unittest.skipUnless(
    os.name == "posix" and all(os.environ.get(key) for key in native_admission._LOADED_KEYS),
    "requires the exact original/candidate staging natives and qualification seed",
)
class NativeCheckpointSourceSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Compose the genuine fixture without exposing all its inherited tests
        # through this focused test class. Its tiny sealed source is built once.
        class Fixture(native_fixture.NativeBackupLifecycleTests):
            pass
        cls.fixture_type = Fixture
        def cleanup_fixture():
            Fixture.doClassCleanups()
            if Fixture.tearDown_exceptions:
                _kind, error, traceback = Fixture.tearDown_exceptions[0]
                for _kind, additional, _traceback in Fixture.tearDown_exceptions[1:]:
                    error.add_note("additional native fixture cleanup failure: " + repr(additional))
                raise error.with_traceback(traceback)
        cls.addClassCleanup(cleanup_fixture)
        Fixture.setUpClass()

    def setUp(self):
        self.harness = self.fixture_type(methodName="runTest")
        def cleanup_harness():
            self.assertTrue(self.harness.doCleanups(), "native fixture cleanup/source-preservation assertion failed")
        self.addCleanup(cleanup_harness)
        self.harness.setUp()
        self.paths, _cut, _published = self.harness._publish_for_backup()
        self.enterContext(self.harness._same_producer_runtime())
        self.store = store_module.WorkspaceStore.open(self.paths)
        self.fixture = self.harness.fixture
        self.enterContext(patch.object(self.fixture, "store", self.store))
        self.enterContext(patch.object(self.fixture, "paths", self.paths))
        self.lease, self.checkpoint = self.fixture.complete_checkpoint_and_keep_writer(
            writer_owner="anchored-checkpoint-fixture")
        self.addCleanup(lambda: self.fixture.release_writer(self.lease))

    @contextmanager
    def anchored(self, *, cancelled=None, progress=None, fault_hook=None):
        metadata = self.store.read_metadata()
        request = dict(
            mission_id=self.fixture.mission_id,
            checkpoint_id=self.checkpoint.document["checkpoint_id"],
            checkpoint_sha256=self.checkpoint.digest_sha256,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.fixture.authority_digest,
        )
        with self.store._checkpoint_source_operation():
            self.fixture.release_writer(self.lease)
            image = snapshot.AnchoredSource(self.store, **request, cancelled=cancelled,
                                            progress=progress, fault_hook=fault_hook)
            try:
                image.acquire()
                self.lease = self.store._claim_writer_without_checkpoint_source_lock(
                    owner=self.lease.owner, creation_basis="anchored checkpoint fixture successor",
                    expected_project_commit=request["expected_project_commit"],
                    expected_root_digest=request["expected_root_digest"],
                    expected_canonical_authority_digest=self.fixture.authority_digest,
                    expected_current_epoch=None,
                )
                image.successor = self.lease
                yield image
            finally:
                image.close()

    def assert_scratch_removed(self):
        for name in (store_module._CHECKPOINT_SOURCE_STAGE,
                     snapshot._WITNESS_NAME, snapshot._INTENT_NAME,
                     snapshot._INTENT_STAGE_NAME):
            self.assertFalse((self.paths.recovery / name).exists(), name)

    @staticmethod
    def protected_file(path):
        observed = path.stat()
        return (
            observed.st_dev, observed.st_ino, observed.st_size, observed.st_mode,
            observed.st_nlink, observed.st_mtime_ns, observed.st_ctime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    def test_pinned_cut_excludes_successor_writes(self):
        events = []
        phases = []
        with self.anchored(progress=lambda *event: events.append(event)) as image:
            self.assertTrue(image.connection.in_transaction)
            cut = image.metadata
            intent = json.loads(image.intent.read_bytes())
            self.assertEqual(intent["state"], "pending_unpublished")
            self.assertEqual(intent["project_commit"], cut.project_commit)
            self.assertEqual(intent["stage_identity"], list(image.identities[image.stage]))
            self.assertEqual(self.store.read_metadata()["current_writer_epoch"], self.lease.epoch)
            self.assertGreater(self.lease.epoch, cut.prior_writer_epoch)
            # The read transaction is already pinned. These genuine later
            # scientific commits must not appear in the copied checkpoint.
            epoch = self.fixture.start_successor_epoch(self.lease, self.checkpoint)
            later_commit = self.fixture.advance_live_branch(self.lease, epoch)
            self.assertGreater(later_commit, cut.project_commit)
            self.assertEqual(image.connection.execute(
                "SELECT current_project_commit FROM workspace_metadata WHERE singleton=1"
            ).fetchone()[0], cut.project_commit)
            bridge = image.bridge
            original_begin = bridge.checkpoint_backup_begin
            original_step = bridge.checkpoint_backup_step
            original_finish = bridge.checkpoint_backup_finish
            original_verify = snapshot.verify_write_witness

            def begin(*arguments):
                phases.append("begin")
                return original_begin(*arguments)

            def step(*arguments):
                state = original_step(*arguments)
                phases.append("done" if state["done"] else "step")
                return state

            def finish():
                self.assertEqual(phases[-1], "done")
                result = original_finish()
                self.assertTrue(result["completed"])
                phases.append("finish")
                return result

            def verify(*arguments, **keywords):
                self.assertIsNone(image.connection)
                self.assertIsNone(image.bridge)
                self.assertFalse(image.native_started)
                self.assertEqual(phases[-1], "finish")
                phases.append("readback")
                # SQLite backup normalizes the standalone image's WAL header;
                # the native write witness must include that rewrite.
                self.assertEqual(os.pread(arguments[0], 2, 18), b"\x01\x01")
                return original_verify(*arguments, **keywords)

            def fault(phase, stage, _value):
                if phase == "before_checkpoint_source_publication":
                    self.assertNotIn(stage, image.fds)
                    self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o400)
                    self.assertIsNone(image.connection)
                    phases.append("sealed")

            image.fault_hook = fault
            with patch.object(bridge, "checkpoint_backup_begin", side_effect=begin), \
                    patch.object(bridge, "checkpoint_backup_step", side_effect=step), \
                    patch.object(bridge, "checkpoint_backup_finish", side_effect=finish), \
                    patch.object(snapshot, "verify_write_witness", side_effect=verify), \
                    patch.object(self.store, "_checkpoint_source_digest",
                                 side_effect=AssertionError("same-object publication must not rehash the full file")):
                source = image.copy_and_publish()
            self.assertTrue(image.published)
            self.assertEqual(source.project_commit, cut.project_commit)
            self.assertEqual(source.root_digest, cut.root_digest)
            self.assertEqual(source.prior_writer_epoch, cut.prior_writer_epoch)
            self.assertEqual(source.database_sha256, hashlib.sha256(source.path.read_bytes()).hexdigest())
            self.assertEqual(source.byte_length, source.path.stat().st_size)
            self.assertEqual(stat.S_IMODE(source.path.stat().st_mode), 0o400)
            self.assertEqual(phases.count("begin"), 1)
            self.assertEqual(phases.count("finish"), 1)
            self.assertEqual(phases[-2:], ["readback", "sealed"])
            for phase in ("copy", "readback"):
                self.assertIn((phase, 0, source.byte_length), events)
                self.assertIn((phase, source.byte_length, source.byte_length), events)
            with closing(schema.open_immutable_snapshot_connection(source.path)) as connection:
                copied = connection.execute(
                    "SELECT current_project_commit,current_writer_epoch,lifecycle FROM workspace_metadata WHERE singleton=1"
                ).fetchone()
                self.assertEqual(tuple(copied), (cut.project_commit, None, "quiesced"))
                self.assertIsNone(connection.execute(
                    "SELECT 1 FROM project_commit WHERE commit_no=?", (later_commit,)).fetchone())
            self.assertEqual(self.store.read_metadata()["current_project_commit"], later_commit)
            self.assertEqual(self.store.read_metadata()["current_writer_epoch"], self.lease.epoch)
            self.assertFalse(any(Path(str(source.path) + suffix).exists()
                                 for suffix in ("-wal", "-shm", "-journal")))
        self.assert_scratch_removed()

    def test_cancel_and_seal_failure_preserve_existing_sources(self):
        with self.anchored() as image:
            first = image.copy_and_publish()
        claimed = self.store.claim_checkpoint_source_for_pending(
            mission_id=self.fixture.mission_id,
            claim_id=self.fixture.checkpoint_source_claim_id(first))
        with self.anchored() as image:
            latest = image.copy_and_publish()
        retained = {path: self.protected_file(path) for path in (claimed.path, latest.path)}
        cut = self.store.read_metadata()["current_project_commit"]
        # A crash while writing the private temporary intent leaves no usable
        # snapshot authority. The next acquisition discards this partial file.
        abandoned_intent = self.paths.recovery / snapshot._INTENT_STAGE_NAME
        abandoned_intent.write_bytes(b'{"schema_version":')
        abandoned_intent.chmod(0o600)

        # Reuse one tiny native workspace; no repeated build, retry of a failed
        # image, or reopening of an old snapshot. Each attempt acquires anew.
        for scenario in ("cancel-copy", "cancel-readback", "failed-finish", "mutated-seal"):
            with self.subTest(scenario=scenario):
                cancelled = [False]
                steps = []
                finish_calls = []
                reached = []
                def progress(phase, completed, _total):
                    if scenario == "cancel-readback" and phase == "readback" and completed == 0:
                        cancelled[0] = True

                with self.anchored(cancelled=lambda: cancelled[0], progress=progress) as image:
                    bridge = image.bridge
                    original_step = bridge.checkpoint_backup_step
                    original_finish = bridge.checkpoint_backup_finish

                    def step(pages):
                        state = original_step(pages)
                        steps.append(state)
                        if scenario == "cancel-copy":
                            self.assertFalse(state["done"], "fixture must require more than one SQLite page")
                            cancelled[0] = True
                        return state

                    def finish():
                        result = original_finish()
                        finish_calls.append(result)
                        if scenario == "failed-finish":
                            raise OSError(errno.EIO, "injected native finish acknowledgement failure")
                        return result

                    def fault(phase, stage, _value):
                        if scenario == "mutated-seal" and phase == "before_checkpoint_source_publication":
                            reached.append(phase)
                            self.assertNotIn(stage, image.fds)
                            self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o400)
                            # Exercise post-readback protected-object rejection.
                            stage.chmod(0o600)

                    image.fault_hook = fault
                    expected = (snapshot.CheckpointSourceCancelled if scenario.startswith("cancel-")
                                else OSError if scenario == "failed-finish"
                                else store_module.CheckpointSourceError)
                    with patch.object(snapshot, "COPY_STEP_BYTES", 4096), \
                            patch.object(bridge, "checkpoint_backup_step", side_effect=step), \
                            patch.object(bridge, "checkpoint_backup_finish", side_effect=finish):
                        with self.assertRaises(expected):
                            image.copy_and_publish()
                    self.assertFalse(image.published)
                    self.assertTrue(steps)
                    if scenario == "cancel-copy":
                        self.assertEqual(len(steps), 1)
                        self.assertEqual(finish_calls, [])
                    else:
                        self.assertTrue(steps[-1]["done"])
                        self.assertEqual(len(finish_calls), 1)
                    if scenario == "mutated-seal":
                        self.assertEqual(reached, ["before_checkpoint_source_publication"])
                self.assert_scratch_removed()
                self.assertEqual({path: self.protected_file(path) for path in retained}, retained)
                metadata = self.store.read_metadata()
                self.assertEqual(metadata["current_project_commit"], cut)
                self.assertEqual(metadata["current_writer_epoch"], self.lease.epoch)
                self.assertEqual(metadata["lifecycle"], "active")


    def test_store_acquired_callback_reclaims_and_preserves_writer(self):
        principal = attest_current_principal()
        owner = stable_principal_owner_binding(principal)
        calls = []
        progress = []
        successor_epoch = None
        later_commits = []
        latest = self.paths.recovery / store_module._CHECKPOINT_SOURCE_LATEST

        class CallbackTransportFailure(RuntimeError):
            pass

        def handoff(scenario):
            nonlocal successor_epoch
            before = self.store.read_metadata()
            predecessor = self.lease

            def acquired():
                nonlocal successor_epoch
                self.lease = self.store.reissue_writer_lease(principal)
                self.assertGreater(self.lease.epoch, predecessor.epoch)
                self.assertEqual(self.lease.owner, owner)
                intent = json.loads((self.paths.recovery / snapshot._INTENT_NAME).read_bytes())
                self.assertEqual(intent["state"], "pending_unpublished")
                self.assertEqual(intent["project_commit"], before["current_project_commit"])
                self.assertEqual(intent["prior_writer_epoch"], predecessor.epoch)
                self.assertEqual(progress, [], "copy cannot start before the acquired callback")
                calls.append(scenario)
                if successor_epoch is None:
                    successor_epoch = self.fixture.start_successor_epoch(self.lease, self.checkpoint)
                saved = self.store.commit_context_revision(
                    executive_epoch_id=successor_epoch,
                    context_id="context.acquired-" + scenario,
                    payload={"mission_id": self.fixture.mission_id, "purpose": "real acquired callback " + scenario},
                    expected_head_revision=None, expected_head_payload_digest=None,
                    lease=self.lease, command_id="acquired-callback." + scenario,
                    actor="test.checkpoint-source-acquired",
                    expected_canonical_authority_digest=self.fixture.authority_digest)
                later_commits.append(saved.project_commit)
                if scenario == "callback-failure":
                    raise CallbackTransportFailure("injected acquired transport failure after a real save")

            def fault(phase, _stage, _value):
                if scenario == "acquisition-failure" and phase == "after_checkpoint_source_anchor":
                    raise OSError(errno.ENOSPC, "injected pre-ack acquisition failure")

            try:
                result = self.store.publish_checkpoint_source_handoff(
                    lease=predecessor, mission_id=self.fixture.mission_id,
                    checkpoint_id=self.checkpoint.document["checkpoint_id"],
                    checkpoint_sha256=self.checkpoint.digest_sha256,
                    expected_project_commit=int(before["current_project_commit"]),
                    expected_root_digest=str(before["current_root_digest"]),
                    expected_canonical_authority_digest=self.fixture.authority_digest,
                    successor_owner=owner, successor_creation_basis="real Store acquired callback fixture",
                    checkpoint_source_acquired=acquired,
                    checkpoint_source_cancelled=lambda: False,
                    checkpoint_source_progress=lambda *event: progress.append(event),
                    fault_hook=fault)
                return result, before
            finally:
                # Public, actual-principal reissue also proves the writer is
                # usable after either a normal result or typed failure.
                self.lease = self.store.reissue_writer_lease(principal)

        failed, original = handoff("acquisition-failure")
        self.assertEqual(failed.status, "capture_failed_writer_reacquired")
        self.assertEqual(failed.successor_lease, self.lease)
        self.assertIsNone(failed.source)
        self.assertTrue(failed.checkpoint_completed)
        self.assertEqual(calls, [])
        self.assertEqual(progress, [])
        self.assertFalse(latest.exists())
        self.assertEqual(self.store.read_metadata()["current_project_commit"], original["current_project_commit"])
        self.assert_scratch_removed()

        published, pinned = handoff("successful-save")
        self.assertEqual(published.status, "published")
        self.assertEqual(calls, ["successful-save"])
        self.assertEqual(published.successor_lease, self.lease)
        self.assertEqual(published.source.project_commit, pinned["current_project_commit"])
        self.assertGreater(later_commits[-1], published.source.project_commit)
        self.assertEqual(self.store.read_metadata()["current_project_commit"], later_commits[-1])
        with closing(schema.open_immutable_snapshot_connection(published.source.path)) as connection:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM project_commit WHERE commit_no=?", (later_commits[-1],)).fetchone())
        retained = self.protected_file(published.source.path)
        self.assert_scratch_removed()

        progress.clear()
        with self.assertRaises(store_module.CheckpointSourceFailureWithSafeWriterError) as failure:
            handoff("callback-failure")
        self.assertIsInstance(failure.exception.__cause__, CallbackTransportFailure)
        self.assertEqual(failure.exception.successor_lease, self.lease)
        self.assertTrue(failure.exception.writer_reacquired)
        self.assertIsNone(failure.exception.published_source)
        self.assertEqual(calls, ["successful-save", "callback-failure"])
        self.assertEqual(progress, [], "callback failure must not start the copy")
        self.assertGreater(later_commits[-1], later_commits[-2])
        self.assertEqual(self.store.read_metadata()["current_project_commit"], later_commits[-1])
        self.assertEqual(self.store.read_metadata()["current_writer_epoch"], self.lease.epoch)
        self.assertEqual(self.protected_file(published.source.path), retained)
        self.assert_scratch_removed()


    def test_mission_checkpoint_forwards_acquired_semantic_result(self):
        principal = attest_current_principal()
        self.fixture.release_writer(self.lease)
        metadata = self.store.read_metadata()
        self.lease = self.store.claim_writer(
            owner=stable_principal_owner_binding(principal),
            creation_basis="actual principal for Mission acquired response fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.fixture.authority_digest)
        epoch = self.fixture.start_successor_epoch(self.lease, self.checkpoint)
        interface = MissionInterface(store=self.store, cas=EvidenceCAS(self.paths),
            expected_mission_id=self.fixture.mission_id, canonical_snapshot=self.fixture.snapshot)
        candidate = "candidate:" + self.fixture.candidate_payload["candidate_id"]

        def request(operation, value):
            return {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                    "operation": operation, "input": value}

        # The existing recovery fixture has an OPEN Candidate A1. Preserve its
        # real semantic prerequisite and make genuine work in the new epoch.
        continued = interface.execute_semantic_operation(request(RECORD_STRATEGY, {
            "mission_continuation": "continue",
            "integrated_comparison": (
                "The fixture Candidate remains unresolved; continue independent reconstruction without inferring RH."),
            "causal_inputs": [{
                "source": {"id": candidate},
                "decision_consequence": "Independently reconstruct or falsify this exact unresolved Candidate.",
            }],
            "reconsideration_conditions": [{
                "condition": (
                    "Reconsider only after this exact Candidate has been independently reconstructed or falsified."),
                "owner_refs": [{"id": candidate}],
            }],
        }), executive_epoch_id=epoch)
        self.assertEqual(continued["status"], "completed", continued)
        acquired_results = []
        progress = []
        cancellation_reads = []
        latest = self.paths.recovery / store_module._CHECKPOINT_SOURCE_LATEST

        def acquired(result):
            self.assertEqual(result["status"], "completed", result)
            self.assertNotIn("checkpoint_source", result)
            self.assertEqual(result["result"]["executive_epoch_id"], epoch)
            self.assertEqual(result["result"]["state"], "checkpointed")
            checkpoint = self.store.read_continuation_checkpoint(executive_epoch_id=epoch)
            self.assertIsNotNone(checkpoint)
            self.assertEqual(checkpoint["checkpoint_id"], result["result"]["checkpoint_id"])
            intent = json.loads((self.paths.recovery / snapshot._INTENT_NAME).read_bytes())
            self.assertEqual(intent["checkpoint_id"], checkpoint["checkpoint_id"])
            self.assertEqual(intent["checkpoint_sha256"], checkpoint["payload_digest"])
            self.assertEqual(intent["state"], "pending_unpublished")
            self.assertFalse(latest.exists())
            self.assertEqual(progress, [], "semantic response precedes native copy")
            self.lease = self.store.reissue_writer_lease(principal)
            acquired_results.append(result)

        def cancelled():
            cancellation_reads.append(True)
            return False

        try:
            result = interface.execute_semantic_operation(
                request(CHECKPOINT, {}), executive_epoch_id=epoch,
                checkpoint_source_acquired=acquired,
                checkpoint_source_cancelled=cancelled,
                checkpoint_source_progress=lambda *event: progress.append(event))
        finally:
            self.lease = self.store.reissue_writer_lease(principal)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(acquired_results, [result])
        self.assertTrue(cancellation_reads)
        self.assertEqual({event[0] for event in progress}, {"copy", "readback"})
        self.assertTrue(latest.exists())
        published = self.store._checkpoint_source_metadata_from_file(
            latest, state="latest_unclaimed", mission_id=self.fixture.mission_id, claim_id=None)
        self.assertEqual(published.checkpoint_id, result["result"]["checkpoint_id"])
        self.assertEqual(self.store.read_metadata()["current_writer_epoch"], self.lease.epoch)
        self.assert_scratch_removed()


if __name__ == "__main__":
    unittest.main()
