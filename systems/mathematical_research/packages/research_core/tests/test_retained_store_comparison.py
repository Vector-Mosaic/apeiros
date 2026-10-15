"""Focused fixture journal/recovery guards; execute only on RH staging.

The real Store tests exercise ordinary atomic writes. Descriptor/path tests use
tiny files and do not establish full-corpus save duration or native throughput.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parent)]

from research_core.context_revision import read_context_revision
from research_core.json_support import canonical_json_bytes
from research_core.mission_frontier import read_mission_strategy_head
from research_core import workspace_store
from full_store_adapter import SixSaveOracle
from full_store_workload import COMMITTED, UNKNOWN, Operation, Seed, SixSaveWorkload
import retained_store_comparison as runner
import test_scientific_publication as scientific_fixture


class ComparisonJournalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="retained-comparison-journal-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def fixture(self):
        fixture = scientific_fixture.ScientificPublicationTests(methodName="runTest")
        fixture.setUpClass()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture._open(bound=True)
        scientific = read_context_revision(fixture.store, context_id="science")
        strategy = read_mission_strategy_head(fixture.store, mission_id="mission.1")
        seed = Seed("mission.1", f"strategy:{strategy.record.document['strategy_id']}@{strategy.revision}",
            "science", scientific.revision, scientific.payload_digest, canonical_json_bytes(scientific.record.document))
        workload = SixSaveWorkload(seed, "retained-journal", datetime.now(timezone.utc).isoformat())
        return fixture, seed, scientific, workload

    def test_journal_reopen_binds_exact_descriptor_request_and_command(self):
        journal = runner.Journal(self.root, "serial", {"run_id": "a" * 32})
        operation = Operation.make("operation", "context_create", "2026-10-15T12:00:00+00:00",
                                   {"operation": "record_context", "value": {"a": 1}})
        journal.prepare(operation)
        journal.dispatched(operation)
        binding = runner.CommandBinding("command", "actor", "b" * 64, 4)
        journal.command(operation.operation_id, binding)
        cold = runner.Journal(self.root, "serial", {"run_id": "a" * 32})
        self.assertEqual(cold.value["operations"]["operation"]["command"], asdict(binding))
        self.assertEqual(stat.S_IMODE(cold.path.stat().st_mode), 0o600)
        with self.assertRaisesRegex(ValueError, "different inputs"):
            runner.Journal(self.root, "serial", {"run_id": "b" * 32})
        changed = Operation.make("operation", "context_create", operation.logical_time,
                                 {"operation": "record_context", "value": {"a": 2}})
        with self.assertRaisesRegex(ValueError, "different exact request"):
            cold.prepare(changed)
        with self.assertRaisesRegex(ValueError, "proven unsubmitted"):
            cold.dispatched(operation)
        with self.assertRaisesRegex(ValueError, "different command"):
            cold.command(operation.operation_id, runner.CommandBinding("other", "actor", "b" * 64, 4))

    def test_exact_precommit_binding_survives_lost_outcome_and_reconciles_without_replay(self):
        fixture, seed, scientific, workload = self.fixture()
        operation = workload.request("context_create", {})
        journal = runner.Journal(self.root, "serial", {"run_id": "a" * 32})
        journal.prepare(operation)
        journal.dispatched(operation)
        before = fixture.store.read_metadata()["current_project_commit"]
        observed = []
        original = workspace_store.WorkspaceStore._insert_command_result
        def see_bound(owner, connection, **kwargs):
            retained = runner.read_json(journal.path)["operations"][operation.operation_id]
            self.assertEqual(retained["command"]["command_id"], kwargs["command_id"])
            self.assertTrue(connection.in_transaction)
            observed.append(kwargs["command_id"])
            return original(owner, connection, **kwargs)
        with patch.object(workspace_store.WorkspaceStore, "_insert_command_result", see_bound):
            with runner.DurableAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                    root_thread_id=fixture.goal_thread_id, journal=journal) as adapter:
                outcome = adapter.submit(operation).result(timeout=60)
                self.assertEqual(outcome.state, COMMITTED)
        self.assertEqual(len(observed), 1)
        # Simulates a process exit after owner COMMIT but before journal.outcome.
        cold = runner.Journal(self.root, "serial", {"run_id": "a" * 32})
        item = cold.value["operations"][operation.operation_id]
        with runner.DurableAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                root_thread_id=fixture.goal_thread_id, journal=cold) as adapter:
            with patch.object(adapter, "submit", side_effect=AssertionError("must not replay")):
                recovered = runner.reconcile_saved(adapter, cold, operation, item)
            self.assertEqual(recovered, outcome)
        self.assertEqual(fixture.store.read_metadata()["current_project_commit"], before + 1)
        self.assertIsNone(item["measurement"])
        self.assertEqual(cold.value["completed_saves"], 1)
        SixSaveOracle(fixture.interface, epoch=fixture.epoch, root_thread_id=fixture.goal_thread_id,
                      seed=seed, scientific=scientific).verify(operation, recovered)

    def test_precommit_checkpoint_failure_rolls_back_and_missing_binding_stays_unknown(self):
        fixture, _seed, _scientific, workload = self.fixture()
        operation = workload.request("context_create", {})
        journal = runner.Journal(self.root, "serial", {"run_id": "a" * 32})
        journal.prepare(operation)
        journal.dispatched(operation)
        before = fixture.store.read_metadata()["current_project_commit"]
        with runner.DurableAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                root_thread_id=fixture.goal_thread_id, journal=journal) as adapter:
            with patch.object(journal, "command", side_effect=sqlite3.OperationalError("private injected durable write failure")):
                outcome = adapter.submit(operation).result(timeout=60)
            self.assertEqual(outcome.state, UNKNOWN)
            item = journal.value["operations"][operation.operation_id]
            runner.retain_adapter_failure(adapter, journal, item)
            diagnostic = json.dumps(item["failure_evidence"])
            self.assertIn("NativeSqlite_", diagnostic)
            self.assertIn("OperationalError", diagnostic)
            self.assertNotIn("private injected", diagnostic)
        self.assertEqual(fixture.store.read_metadata()["current_project_commit"], before)
        item = journal.value["operations"][operation.operation_id]
        self.assertNotIn("command", item)
        adapter = Mock()
        self.assertIsNone(runner.reconcile_saved(adapter, journal, operation, item))
        adapter.submit.assert_not_called()
        adapter.restore.assert_not_called()
        self.assertEqual(journal.value["status"], "needs_reconciliation")

    def test_changed_command_authenticated_by_owner_is_not_replayed(self):
        fixture, _seed, _scientific, workload = self.fixture()
        operation = workload.request("context_create", {})
        journal = runner.Journal(self.root, "serial", {"run_id": "a" * 32})
        journal.prepare(operation)
        journal.dispatched(operation)
        with runner.DurableAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                root_thread_id=fixture.goal_thread_id, journal=journal) as adapter:
            outcome = adapter.submit(operation).result(timeout=60)
            self.assertEqual(outcome.state, COMMITTED)
        journal.value["operations"][operation.operation_id]["command"]["request_digest"] = "0" * 64
        with runner.DurableAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                root_thread_id=fixture.goal_thread_id, journal=journal) as adapter:
            with self.assertRaises(Exception), patch.object(adapter, "submit", side_effect=AssertionError("no replay")):
                runner.reconcile_saved(adapter, journal, operation, journal.value["operations"][operation.operation_id])

    def test_actual_signal_stops_between_saves_then_resumes_remaining_and_cold_reads(self):
        fixture, seed, _scientific, workload = self.fixture()
        spec = {"run_id": "a" * 32, "state_root": str(self.root), "root_thread_id": fixture.goal_thread_id,
            "namespace": workload.namespace, "base_time": workload.base_time,
            "seed": {**asdict(seed), "scientific_document": json.loads(seed.scientific_document)},
            "arms": {"serial": {"epoch_id": fixture.epoch,
                "starting_commit": fixture.store.read_metadata()["current_project_commit"]}}}
        stop = threading.Event()
        previous = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, lambda _signum, _frame: stop.set())
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        original = runner.Journal.outcome
        def after_first(journal, operation, outcome, *args, **kwargs):
            original(journal, operation, outcome, *args, **kwargs)
            if operation.case == "context_create":
                os.kill(os.getpid(), signal.SIGTERM)
        # Descriptor physical validation has its own tests; this tests actual
        # Store writes and the retained state machine without copying a corpus.
        with patch.object(runner, "validate_descriptor", return_value=spec), \
                patch.object(runner, "open_arm", return_value=fixture.interface), \
                patch.object(runner, "protected_observation", return_value=[]):
            with patch.object(runner.Journal, "outcome", after_first):
                first = runner.run_arm(spec, "serial", action="saves", stop=stop)
            self.assertEqual(first["status"], "stopped")
            self.assertEqual(first["completed_saves"], 1)
            second = runner.run_arm(spec, "serial", action="saves")
            self.assertEqual(second["status"], "saves_complete")
            self.assertEqual(second["completed_saves"], 6)
            with self.assertRaisesRegex(ValueError, "fresh process"):
                runner.run_arm(spec, "serial", action="cold-read")
            # New process identity branch; actual fresh-process native opening
            # remains the staging runner's separate cold-read invocation.
            fake_process = {**runner.process_identity(), "pid": os.getpid() + 1}
            with patch.object(runner, "process_identity", return_value=fake_process):
                cold = runner.run_arm(spec, "serial", action="cold-read")
            self.assertEqual(cold["status"], "complete")
            self.assertTrue(all(item["passed"] for item in cold["fresh_process_queries_after_reconciliation"].values()))
            self.assertEqual(fixture.store.read_metadata()["current_project_commit"],
                             spec["arms"]["serial"]["starting_commit"] + 6)

    def completed_comparison(self):
        fixture, seed, _scientific, workload = self.fixture()
        # Physical descriptor checks use the existing tiny-file fixture. Only
        # open_arm is replaced: all six saves, reconciliation, independent
        # scientific derivation and cold queries below use the real Store.
        spec = ComparisonPathTests.descriptor(self)
        spec.update(project_id=fixture.store.project_id, root_thread_id=fixture.goal_thread_id,
                    namespace=workload.namespace, base_time=workload.base_time,
                    seed={**asdict(seed), "scientific_document": json.loads(seed.scientific_document)})
        for arm, target in spec["arms"].items():
            target.update(epoch_id=fixture.epoch,
                          starting_commit=fixture.store.read_metadata()["current_project_commit"])
            path = Path(target["preparation_receipt"])
            receipt = runner.read_json(path)
            receipt.update(seed=spec["seed"], project_id=spec["project_id"],
                           controls={key: spec[key] for key in ("base_time", "root_thread_id")},
                           target={key: target[key] for key in ("workspace_root", "root_identity",
                               "database_identity", "epoch_id", "starting_commit")})
            runner.durable_json(path, receipt)
            path.chmod(0o400)
            target["preparation_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        state = Path(spec["state_root"])
        descriptor = state / "comparison-descriptor.json"
        runner.durable_json(descriptor, spec)
        descriptor.chmod(0o400)
        with patch.object(runner, "open_arm", return_value=fixture.interface):
            saved = runner.run_arm(spec, "serial", action="saves")
            self.assertEqual(saved["completed_saves"], 6)
            # The separate-process admission branch is exercised here; actual
            # fresh-process opening remains the staging CLI's responsibility.
            cold_process = {**runner.process_identity(), "pid": os.getpid() + 1}
            with patch.object(runner, "process_identity", return_value=cold_process):
                cold = runner.run_arm(spec, "serial", action="cold-read")
        # Reuse the genuinely authenticated observation under the other arm
        # label solely to exercise read-only continuation admission against one
        # real scientific document. This is NOT dual-arm/native timing evidence.
        native_observation = deepcopy(cold)
        native_observation["arm"] = "native_store"
        runner.durable_json(state / "native_store.json", native_observation)
        with runner.arm_lock(state, "native_store"):
            pass
        completed = runner.summarize(spec)
        self.assertEqual(completed["status"], "complete")
        return fixture, spec, descriptor, completed

    def continuation_request(self, spec, descriptor):
        state = self.root / "continuation"
        state.mkdir()
        previous_result = Path(spec["state_root"]) / "result.json"
        return {"schema": "rhx.retained_comparison_continuation_request.v1",
            "run_id": "b" * 32, "state_root": str(state),
            "base_time": (datetime.fromisoformat(spec["base_time"]) + timedelta(days=1)).isoformat(),
            "previous_descriptor": str(descriptor),
            "previous_descriptor_sha256": hashlib.sha256(descriptor.read_bytes()).hexdigest(),
            "previous_result": str(previous_result),
            "previous_result_sha256": hashlib.sha256(previous_result.read_bytes()).hexdigest()}

    def test_continuation_derives_compound_seed_and_runs_next_saves_without_control_writes(self):
        fixture, prior, descriptor, completed = self.completed_comparison()
        request = self.continuation_request(prior, descriptor)
        previous_files = {path: path.read_bytes() for path in Path(prior["state_root"]).iterdir()
                          if path.is_file()}
        before = dict(fixture.store.read_metadata())
        epoch_before = deepcopy(fixture.interface.current_epoch())
        with patch.object(runner, "open_arm", return_value=fixture.interface), \
                patch.object(fixture.interface, "authorize_executive_epoch_from_owner",
                             side_effect=AssertionError("continuation cannot reauthorize")), \
                patch.object(fixture.interface, "bind_executive_epoch_from_owner",
                             side_effect=AssertionError("continuation cannot rebind")), \
                patch.object(runner, "prepare_controls", side_effect=AssertionError("no new controls")):
            admitted = runner.prepare_continuation(request)
            self.assertEqual(admitted["database_writes"], 0)
            self.assertEqual(admitted["control_writes"], 0)
            self.assertEqual(dict(fixture.store.read_metadata()), before)
            self.assertEqual(fixture.interface.current_epoch(), epoch_before)
            spec = runner.read_json(admitted["descriptor_path"])
            last = completed["arms"]["serial"]["operations"][prior["namespace"] + ":evidence_context"]
            references = dict(runner.load_outcome(last["outcome"]).references)
            self.assertEqual(spec["namespace"], "rh.retained." + request["run_id"])
            self.assertEqual(spec["seed"]["scientific_revision"],
                             int(references["scientific_context_revision"]))
            self.assertEqual(spec["seed"]["scientific_payload_sha256"],
                             references["scientific_context_payload_sha256"])
            self.assertEqual(spec["seed"]["scientific_revision"], prior["seed"]["scientific_revision"] + 1)
            for arm in runner.ARMS:
                self.assertEqual(spec["arms"][arm], {**prior["arms"][arm],
                    "starting_commit": prior["arms"][arm]["starting_commit"] + 6})
            with patch.object(runner, "open_arm", side_effect=AssertionError("completed request is idempotent")):
                self.assertEqual(runner.prepare_continuation(request), admitted)
            next_saved = runner.run_arm(spec, "serial", action="saves")
            self.assertEqual(next_saved["completed_saves"], 6)
            self.assertEqual(next_saved["status"], "saves_complete")
            self.assertTrue(all(item["semantic_oracle_passed"] for item in next_saved["operations"].values()))
            self.assertEqual(set(next_saved["operations"]),
                             {spec["namespace"] + ":" + case for case in runner.CASES})
            self.assertEqual(fixture.store.read_metadata()["current_project_commit"],
                             before["current_project_commit"] + 6)
            scientific = read_context_revision(fixture.store, context_id="science")
            self.assertEqual(scientific.revision, spec["seed"]["scientific_revision"] + 1)
            # Repeating admission after the next workload has run still returns
            # the original receipt, not another seed or another authorization.
            self.assertEqual(runner.prepare_continuation(request), admitted)
        self.assertEqual({path: path.read_bytes() for path in previous_files}, previous_files)

    def test_continuation_rejects_incomplete_or_changed_previous_evidence_before_dispatch(self):
        fixture, prior, descriptor, completed = self.completed_comparison()
        request = self.continuation_request(prior, descriptor)
        result_path = Path(request["previous_result"])
        before = dict(fixture.store.read_metadata())
        for case in ("digest", "terminal", "cold", "operation"):
            with self.subTest(case=case):
                altered = deepcopy(completed)
                changed = dict(request)
                if case == "digest":
                    changed["previous_result_sha256"] = "0" * 64
                elif case == "terminal":
                    altered["status"] = "stopped"
                elif case == "cold":
                    altered["arms"]["serial"]["cold_process"] = altered["arms"]["serial"]["save_process"]
                else:
                    item = altered["arms"]["serial"]["operations"][prior["namespace"] + ":evidence_context"]
                    item["request"]["request_sha256"] = "0" * 64
                runner.durable_json(result_path, altered)
                runner.durable_json(Path(prior["state_root"]) / "serial.json", altered["arms"]["serial"])
                if case != "digest":
                    changed["previous_result_sha256"] = hashlib.sha256(result_path.read_bytes()).hexdigest()
                with patch.object(runner, "open_arm", side_effect=AssertionError("must reject before opening")), \
                        patch.object(runner.DurableAdapter, "submit", side_effect=AssertionError("must not dispatch")):
                    with self.assertRaises(ValueError):
                        runner.prepare_continuation(changed)
                self.assertFalse((Path(request["state_root"]) / "comparison-descriptor.json").exists())
                self.assertFalse((Path(request["state_root"]) / "continuation.json").exists())
                self.assertEqual(dict(fixture.store.read_metadata()), before)

    def test_continuation_rejects_changed_current_endpoint_or_bound_authority(self):
        fixture, prior, descriptor, _completed = self.completed_comparison()
        request = self.continuation_request(prior, descriptor)
        before = dict(fixture.store.read_metadata())
        changed_metadata = {**before, "current_project_commit": before["current_project_commit"] + 1}
        with patch.object(runner, "open_arm", return_value=fixture.interface), \
                patch.object(runner.DurableAdapter, "submit", side_effect=AssertionError("must not dispatch")):
            with patch.object(fixture.store, "read_metadata", return_value=changed_metadata):
                with self.assertRaisesRegex(ValueError, "advanced beyond"):
                    runner.prepare_continuation(request)
            epoch = deepcopy(fixture.interface.current_epoch())
            epoch["entry"]["goal_thread_id"] = "goal:unrelated"
            with patch.object(fixture.interface, "current_epoch", return_value=epoch):
                with self.assertRaisesRegex(ValueError, "bound Epoch/root authority"):
                    runner.prepare_continuation(request)
        self.assertEqual(dict(fixture.store.read_metadata()), before)
        self.assertFalse((Path(request["state_root"]) / "comparison-descriptor.json").exists())

    def test_continuation_descriptor_rejects_wrong_seed_or_reused_namespace_before_dispatch(self):
        fixture, prior, descriptor, _completed = self.completed_comparison()
        request = self.continuation_request(prior, descriptor)
        with patch.object(runner, "open_arm", return_value=fixture.interface):
            admitted = runner.prepare_continuation(request)
        spec = runner.read_json(admitted["descriptor_path"])
        before = dict(fixture.store.read_metadata())
        for case in ("seed", "namespace", "run_id", "endpoint"):
            with self.subTest(case=case):
                changed = deepcopy(spec)
                if case == "seed":
                    changed["seed"] = deepcopy(prior["seed"])
                elif case == "namespace":
                    changed["namespace"] = prior["namespace"]
                elif case == "run_id":
                    changed["run_id"] = prior["run_id"]
                    changed["namespace"] = "rh.retained." + prior["run_id"]
                else:
                    changed["arms"]["serial"]["starting_commit"] += 1
                with patch.object(runner, "open_arm", side_effect=AssertionError("must reject before opening")), \
                        patch.object(runner.DurableAdapter, "submit", side_effect=AssertionError("must not dispatch")):
                    with self.assertRaises(ValueError):
                        runner.run_arm(changed, "serial", action="saves")
                self.assertEqual(dict(fixture.store.read_metadata()), before)
                self.assertFalse((Path(request["state_root"]) / "serial.json").exists())

    def controls_request(self, fixture, seed, *, terminal=True):
        if terminal:
            # A genuinely terminal seed must exist before either arm is copied.
            # The preparation owner itself may never close inherited live work.
            fixture.interface.record_direct_failed_executive_epoch_from_owner({
                "executiveEpochId": fixture.epoch,
                "reconciliation": {"stage": "goal_runtime", "failure_reason": "goal_terminal_without_checkpoint"}})
        for name in ("state", "goal", "authority", "original", "rebuilt"):
            (self.root / name).mkdir()
        protected = []
        for name in ("original", "rebuilt"):
            path = self.root / name / "workspace.sqlite3"
            path.write_bytes(b"protected fixture")
            path.chmod(0o400)
            info = path.stat()
            protected.append({"path": str(path), "identity": runner.identity(path), "size": info.st_size,
                              "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
                              "mode": stat.S_IMODE(info.st_mode)})
        receipt = self.root / "state" / "copy.json"
        receipt.write_bytes(b'{"fixture":"already prepared derivative"}')
        receipt.chmod(0o400)
        metadata = fixture.store.read_metadata()
        strategy = read_mission_strategy_head(fixture.store, mission_id=seed.mission_id)
        return {"schema": "rhx.retained_comparison_controls.v1", "run_id": "a" * 32, "arm": "serial",
            "state_root": str(self.root / "state"), "goal_root": str(self.root / "goal"),
            "authority_root": str(self.root / "authority"), "project_id": fixture.store.project_id,
            "mission_id": seed.mission_id, "root_thread_id": "goal-thread:retained-comparison",
            "base_time": datetime.now(timezone.utc).isoformat(),
            "source_binding": {"request_sha256": "1" * 64, "completion_sha256": "2" * 64,
                "source_database_sha256": "3" * 64, "source_manifest_sha256": "4" * 64,
                "source_project_commit": 1}, "protected_databases": protected,
            "target": {"workspace_root": str(fixture.store.paths.root),
                "root_identity": fixture.store.paths.root_identity,
                "database_identity": runner.identity(fixture.store.paths.database),
                "starting_commit": metadata["current_project_commit"],
                "root_sha256": metadata["current_root_digest"], "journal_sha256": metadata["transition_head_digest"]},
            "copy_receipt": str(receipt), "copy_receipt_sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(),
            "inherited_terminal": runner.inherited_terminal(fixture.interface) if terminal else {
                "executive_epoch_id": "epoch:absent", "event_kind": "checkpointed", "row_digest": "0" * 64},
            "expected_seed": {"strategy_handle": seed.strategy_handle,
                "strategy_payload_sha256": strategy.record.payload_sha256,
                "scientific_context_id": seed.scientific_context_id, "scientific_revision": seed.scientific_revision,
                "scientific_payload_sha256": seed.scientific_payload_sha256}}

    def test_controls_use_real_epoch_owners_and_completed_request_does_not_repeat_effects(self):
        fixture, seed, _scientific, _workload = self.fixture()
        request = self.controls_request(fixture, seed)
        # Reuse the fixture's canonical snapshot; real Epoch and writer owners
        # run unchanged. Actual installed-authority opening is a staging check.
        with patch.object(runner.MissionInterface, "open", return_value=fixture.interface):
            result = runner.prepare_controls(request)
            self.assertEqual(result["status"], "complete")
            self.assertTrue(result["prepared"])
            self.assertEqual(result["seed"]["scientific_payload_sha256"], seed.scientific_payload_sha256)
            self.assertEqual(fixture.interface.current_epoch()["entry"]["goal_thread_id"], request["root_thread_id"])
            after = fixture.store.read_metadata()["current_project_commit"]
            again = runner.prepare_controls(request)
            self.assertEqual(again, result)
            self.assertEqual(fixture.store.read_metadata()["current_project_commit"], after)

    def test_interrupted_control_setup_does_not_blindly_authorize_again(self):
        fixture, seed, _scientific, _workload = self.fixture()
        request = self.controls_request(fixture, seed)
        with patch.object(runner.MissionInterface, "open", return_value=fixture.interface):
            with patch.object(fixture.interface, "authorize_executive_epoch_from_owner", side_effect=RuntimeError("injected")):
                with self.assertRaises(RuntimeError):
                    runner.prepare_controls(request)
            after = fixture.store.read_metadata()["current_project_commit"]
            with self.assertRaisesRegex(ValueError, "requires exact owner reconciliation"):
                runner.prepare_controls(request)
            self.assertEqual(fixture.store.read_metadata()["current_project_commit"], after)

    def test_control_setup_rejects_inherited_open_epoch_before_any_write(self):
        fixture, seed, _scientific, _workload = self.fixture()
        request = self.controls_request(fixture, seed, terminal=False)
        before = fixture.store.read_metadata()["current_project_commit"]
        with patch.object(runner.MissionInterface, "open", return_value=fixture.interface):
            with self.assertRaisesRegex(ValueError, "pre-existing closed Epoch"):
                runner.prepare_controls(request)
        self.assertEqual(fixture.store.read_metadata()["current_project_commit"], before)
        self.assertFalse((Path(request["state_root"]) / "serial.controls.json").exists())


class ComparisonPathTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="retained-comparison-paths-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def descriptor(self):
        for name in ("state", "authority", "serial", "native_store", "original", "rebuilt"):
            (self.root / name).mkdir()
        source = {"request_sha256": "1" * 64, "completion_sha256": "2" * 64,
                  "source_database_sha256": "3" * 64, "source_manifest_sha256": "4" * 64,
                  "source_project_commit": 12402}
        scientific = {"fixture": "authenticated source"}
        spec = {"schema": runner.SCHEMA, "run_id": "a" * 32, "state_root": str(self.root / "state"),
            "authority_root": str(self.root / "authority"), "project_id": "project.rh", "mission_id": "mission.1",
            "root_thread_id": "goal:test", "namespace": "comparison", "base_time": "2026-10-15T12:00:00+00:00",
            "source_binding": source, "seed": {"mission_id": "mission.1", "strategy_handle": "strategy:a@1",
                "scientific_context_id": "science", "scientific_revision": 1,
                "scientific_payload_sha256": runner.digest(scientific), "scientific_document": scientific},
            "protected_databases": [], "arms": {}}
        for arm in runner.ARMS:
            database = self.root / arm / "workspace.sqlite3"
            database.write_bytes(b"fixture only")
            target = {"workspace_root": str(database.parent), "root_identity": "fixture:" + arm,
                      "database_identity": runner.identity(database), "epoch_id": "epoch:fixture", "starting_commit": 5}
            receipt = {"schema": "rhx.retained_comparison_controls.v1", "run_id": spec["run_id"],
                       "status": "complete", "prepared": True, "project_id": spec["project_id"],
                       "mission_id": spec["mission_id"], "source_binding": source, "arm": arm, "target": target,
                       "seed": spec["seed"], "controls": {key: spec[key] for key in ("base_time", "root_thread_id")},
                       "inherited_terminal": {"executive_epoch_id": "epoch:inherited", "event_kind": "checkpointed", "row_digest": "8" * 64}}
            receipt_path = self.root / "state" / (arm + ".controls.json")
            receipt_path.write_bytes(canonical_json_bytes(receipt))
            receipt_path.chmod(0o400)
            spec["arms"][arm] = {**target, "preparation_receipt": str(receipt_path),
                                 "preparation_sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest()}
        for name in ("original", "rebuilt"):
            database = self.root / name / "workspace.sqlite3"
            database.write_bytes(b"protected fixture")
            database.chmod(0o400)
            info = database.stat()
            spec["protected_databases"].append({"path": str(database), "identity": runner.identity(database),
                "size": info.st_size, "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
                "mode": stat.S_IMODE(info.st_mode)})
        return spec

    def test_exact_descriptor_accepts_then_rejects_receipt_and_original_drift(self):
        spec = self.descriptor()
        self.assertEqual(runner.validate_descriptor(spec), spec)
        wrong = deepcopy(spec)
        wrong["arms"]["serial"]["preparation_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "receipt digest"):
            runner.validate_descriptor(wrong)
        original = Path(spec["protected_databases"][0]["path"])
        original.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "write protection"):
            runner.validate_descriptor(spec)

    def test_paths_reject_hardlink_and_symlink_aliases(self):
        path = self.root / "ordinary"
        path.write_bytes(b"test")
        linked = self.root / "linked"
        os.link(path, linked)
        with self.assertRaisesRegex(ValueError, "single-link"):
            runner.ordinary_path(path)
        symlink = self.root / "symbolic"
        symlink.symlink_to(path)
        with self.assertRaises(ValueError):
            runner.ordinary_path(symlink)

    def test_file_observation_is_constant_file_set_not_corpus_census(self):
        database = self.root / "workspace.sqlite3"
        database.write_bytes(b"database")
        Path(str(database) + "-wal").write_bytes(b"wal")
        with patch.object(Path, "iterdir", side_effect=AssertionError("no directory walk")):
            observed = runner.file_observation(database)
        self.assertEqual(observed["database"]["file_bytes"], 8)
        self.assertEqual(observed["wal"]["file_bytes"], 3)
        self.assertFalse(observed["shm"]["present"])
        self.assertGreaterEqual(observed["database"]["allocated_bytes"], 8)


if __name__ == "__main__":
    unittest.main()
