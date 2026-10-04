"""Actual six-save adapter and complete source-relation qualification.

These are bounded synthetic Store cases, not the protected full corpus. Temporal
coverage is checked independently; these guards do not establish a speedup.
"""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import sqlite3
import threading
import unittest
from unittest.mock import patch

TEST_ROOT = Path(__file__).resolve().parent
for path in (TEST_ROOT, TEST_ROOT.parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core.context_revision import read_context_revision
from research_core.json_support import canonical_json_bytes
from research_core.mission_frontier import read_mission_strategy_head
from research_core import workspace_store
from research_core import mission_interface as mission_module
from full_store_workload import (CASES, COMMITTED, UNKNOWN, Operation, ReadRequest, Seed,
    SixSaveWorkload, drive_saves, synthetic_schedule)
from full_store_adapter import MissionStoreAdapter, SixSaveOracle, storage_accounting
import full_store_adapter as adapter_module
from rust_store_profile import ExperimentalStoreProfile
from rust_index_engine_adapter import RustIndexConnection
from rust_source_relation_audit import audit_native_source_relation
from rust_store_temporal_source import audit_native_temporal_source_relation
import rust_source_relation_audit as audit_module
import test_scientific_publication as scientific_fixture


class FullStoreAdapterTests(unittest.TestCase):
    def _fixture(self):
        fixture = scientific_fixture.ScientificPublicationTests(methodName="runTest")
        fixture.setUpClass()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture._open(bound=True)
        scientific = read_context_revision(fixture.store, context_id="science")
        strategy = read_mission_strategy_head(fixture.store, mission_id="mission.1")
        seed = Seed("mission.1", f"strategy:{strategy.record.document['strategy_id']}@{strategy.revision}",
            "science", scientific.revision, scientific.payload_digest,
            canonical_json_bytes(scientific.record.document))
        return fixture, seed, scientific

    def _six(self, native):
        fixture, seed, scientific = self._fixture()
        workload = SixSaveWorkload(seed, "six-save", datetime.now(timezone.utc).isoformat())
        oracle = SixSaveOracle(fixture.interface, epoch=fixture.epoch,
            root_thread_id=fixture.goal_thread_id, seed=seed, scientific=scientific)
        with ExitStack() as stack:
            profile = None
            if native:
                profile = stack.enter_context(ExperimentalStoreProfile(fixture.store.paths.database))
                profile.introduce(fixture.store, lease=fixture.interface._writer_lease(),
                    command_id="six-save.introduction", created_at=workload.base_time)
                conversion_audit = audit_native_source_relation(fixture.store, profile,
                    scratch_file=Path(fixture.temporary.name) / "conversion-audit.sqlite")
                self.assertTrue(conversion_audit["source_relation_checked"])
                conversion_history = audit_native_temporal_source_relation(fixture.store, profile,
                    scratch_file=Path(fixture.temporary.name) / "conversion-history.sqlite")
                self.assertTrue(conversion_history["complete_source_timeline_checked"])
            start = fixture.store.read_metadata()["current_project_commit"]
            before_storage = storage_accounting(fixture.store)
            completed_measurements = {}
            adapter = stack.enter_context(MissionStoreAdapter(fixture.interface,
                executive_epoch_id=fixture.epoch, root_thread_id=fixture.goal_thread_id,
                native_work_scope=profile.capture_work if profile else None,
                measurement_observer=lambda case, value: completed_measurements.update({case: value})))
            schedule = synthetic_schedule((workload,), cycle_seconds=0, case_offsets=(0,) * len(CASES))
            native_snapshots = {}
            original_stats = RustIndexConnection.stats
            def observe_stats(bridge):
                value = original_stats(bridge)
                active = adapter_module._active.get()
                self.assertIsNotNone(active)
                identity = active[1]
                self.assertNotIn(identity, native_snapshots)
                self.assertFalse(bridge.connection.in_transaction)
                native_snapshots[identity] = json.loads(json.dumps(value))
                return value
            with patch.object(RustIndexConnection, "stats", observe_stats) if native else nullcontext():
                report = drive_saves(adapter, schedule, observation_seconds=300)
            adapter.raise_recorded_failure()
            self.assertFalse(report["pending_requests"] or report["not_submitted"] or report["unknown_outcomes"],
                {identity: values["failure"] for identity, values in adapter.measurements().items()})
            self.assertEqual({item.operation.case for item in report["measurements"]}, set(CASES))
            self.assertTrue(all(item.outcome.state == COMMITTED for item in report["measurements"]))
            known = {item.operation.case: item for item in report["measurements"]}
            expected = {}
            for case in CASES:
                item = known[case]
                expected[case] = oracle.verify(item.operation, item.outcome)
                timing = adapter.measurements()[item.operation.operation_id]
                self.assertEqual(completed_measurements[case], timing)
                self.assertEqual(timing["outcome_committed"], 1)
                self.assertGreater(timing["owner_call_wall_seconds"], 0)
                self.assertEqual(timing["owner_stage_timings"]["transaction"]["failed_calls"], 0)
                self.assertEqual(timing["owner_acknowledged"], 1)
                work = timing["native_writer_work"]
                if native:
                    self.assertEqual({key: work[key] for key in (
                        "apply_calls", "successful_finalizations", "stats_snapshots",
                        "observation_errors", "staged", "connection_in_transaction")}, {
                        "apply_calls": 1, "successful_finalizations": 1, "stats_snapshots": 1,
                        "observation_errors": 0, "staged": 0, "connection_in_transaction": 0})
                    self.assertEqual(work["counters"], native_snapshots[item.operation.operation_id]["counters"])
                    self.assertGreater(work["counters"]["page_bytes_staged"], 0)
                else:
                    self.assertEqual(work, {})
            self.assertEqual(len(native_snapshots), 6 if native else 0)
            self.assertEqual(fixture.store.read_metadata()["current_project_commit"], start + 6)
            compound = known["evidence_context"]
            with patch.object(fixture.interface, "_direct_epoch_authority",
                              side_effect=AssertionError("old publication must not reauthorize its Epoch")):
                reconciled = adapter.reconcile(compound.operation).result(timeout=60)
            self.assertEqual(reconciled, compound.outcome)
            captured = expected["output_capture"]
            capture_read = adapter.read(ReadRequest.make("exact-capture", seed.mission_id, "root", "capture",
                {"reference": {"kind": "capture", "identity": captured["identity"],
                    "revision": captured["revision"],
                    "payload_sha256": hashlib.sha256(canonical_json_bytes(captured["document"])).hexdigest()}})).result(timeout=60)
            self.assertTrue(capture_read.complete)
            self.assertEqual(json.loads(capture_read.items[0].value), captured["document"])
            self.assertEqual(capture_read.items[0].artifact,
                json.loads(known["output_capture"].operation.payload)["value"]["content"].encode())
            # Revisions are read by immutable exact identity, not a relabeled
            # current head or an expected value recovered from the candidate.
            old = read_context_revision(fixture.store, context_id="six-save.context", revision=1)
            self.assertEqual(canonical_json_bytes(old.record.document),
                             canonical_json_bytes(expected["context_create"]["document"]))
            held = known["context_create"].outcome.cut
            # Root owner title is the immutable identity; the authored topical
            # subject belongs to the semantic content projection.
            search = ReadRequest.make("old-cut-query", seed.mission_id, "root", "search",
                {"kinds": ["context"], "fields": ["content"], "query": "Disposable full-corpus save comparison"}, held)
            old_view = adapter.read(search).result(timeout=60)
            self.assertTrue(old_view.complete)
            rows = [json.loads(item.value) for item in old_view.items]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["reference"], {"kind": "context", "identity": "six-save.context",
                "revision": 1, "payload_sha256": hashlib.sha256(
                    canonical_json_bytes(expected["context_create"]["document"])).hexdigest()})
            later_phrase = adapter.read(ReadRequest.make("old-cut-later-phrase", seed.mission_id,
                "root", "search", {"kinds": ["context"], "fields": ["content"],
                "query": "comparison revised"}, held)).result(timeout=60)
            self.assertTrue(later_phrase.complete)
            self.assertEqual(later_phrase.items, ())
            current = adapter.read(ReadRequest.make("current-query", seed.mission_id, "root", "search",
                {"kinds": ["context"], "fields": ["content"], "query": "comparison revised"})).result(timeout=60)
            self.assertTrue(current.complete)
            self.assertEqual(len(current.items), 1)
            self.assertEqual(json.loads(current.items[0].value)["reference"],
                {"kind": "context", "identity": "six-save.context", "revision": 2,
                 "payload_sha256": hashlib.sha256(
                     canonical_json_bytes(expected["context_revision"]["document"])).hexdigest()})
            if native:
                with patch.object(audit_module, "_read_blob", wraps=audit_module._read_blob) as reads:
                    final_audit = audit_native_source_relation(fixture.store, profile,
                        scratch_file=Path(fixture.temporary.name) / "final-audit.sqlite")
                self.assertTrue(final_audit["complete_graph"] and final_audit["source_relation_checked"])
                final_history = audit_native_temporal_source_relation(fixture.store, profile,
                    scratch_file=Path(fixture.temporary.name) / "final-history.sqlite")
                self.assertTrue(final_history["complete_source_timeline_checked"])
                self.assertGreater(final_audit["reused_field_proofs"], 0)
                with sqlite3.connect(Path(fixture.temporary.name) / "final-audit.sqlite") as spool:
                    verified = {row[0] for row in spool.execute("SELECT digest FROM verified_fields")}
                    self.assertEqual(len(verified), final_audit["distinct_field_blocks_verified"])
                    field_reads = [call.args[1] for call in reads.call_args_list if call.args[1] in verified]
                    self.assertEqual(len(field_reads), len(verified))
                    self.assertEqual(set(field_reads), verified)
                    # A native digest previously proved for one occurrence must
                    # not excuse different independently authenticated content.
                    first = next(iter(verified))
                    different = bytes(spool.execute("SELECT folded_text FROM verified_fields WHERE digest=?",
                        (first,)).fetchone()[0]).decode("utf-8") + "\u0000"
                    with self.assertRaisesRegex(AssertionError, "this authenticated source occurrence"):
                        audit_module._verify_field(spool, None, first, different)
                for text in ("", "a", "aa", "aaaa", "Stra\u00dfe\U0001f680\u0301"):
                    positions = audit_module._grams(text)
                    self.assertEqual(audit_module._presence_grams(text),
                        set(positions["short_grams"]) | set(positions["positions"]))
                original_call = RustIndexConnection._call
                def omit_one(bridge, name, *args):
                    value = original_call(bridge, name, *args)
                    if (name == "rhx_read" and args[-1].get("op") == "audit_rows"
                            and args[-1].get("role") == "current" and args[-1].get("after") is None):
                        value["items"] = value["items"][1:]
                    return value
                # A structurally successful native report does not excuse an
                # incomplete exported semantic relation. No source is mutated.
                with patch.object(RustIndexConnection, "_call", omit_one):
                    with self.assertRaisesRegex(AssertionError, "extra or missing"):
                        audit_native_source_relation(fixture.store, profile,
                            scratch_file=Path(fixture.temporary.name) / "omitted-role-audit.sqlite")
                after_storage = storage_accounting(fixture.store)
                self.assertEqual(after_storage["legacy_index_payload_bytes_still_required"],
                                 before_storage["legacy_index_payload_bytes_still_required"])
                self.assertGreater(after_storage["native_live_page_payload_bytes"], 0)

    def test_serial_six_complete_saves_and_semantic_oracle(self):
        self._six(False)

    def test_native_six_complete_saves_and_source_relation(self):
        self._six(True)

    def test_unknown_acknowledgment_reconciles_exact_command_and_reads_independently(self):
        fixture, seed, scientific = self._fixture()
        workload = SixSaveWorkload(seed, "lost-ack", datetime.now(timezone.utc).isoformat())
        operation = workload.request("context_create", {})
        entered, release = threading.Event(), threading.Event()
        original_insert = workspace_store.WorkspaceStore._insert_command_result
        def hold(owner, connection, **kwargs):
            result = original_insert(owner, connection, **kwargs)
            if kwargs["command_id"].startswith("semantic-context:"):
                entered.set()
                if not release.wait(30):
                    raise RuntimeError("fixture coordination failed")
            return result
        def drop(_operation, _outcome):
            raise RuntimeError("lost acknowledgment after actual committed owner result")
        old_cut = fixture.store.read_metadata()["current_project_commit"]
        try:
            with patch.object(workspace_store.WorkspaceStore, "_insert_command_result", hold):
                with MissionStoreAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                        root_thread_id=fixture.goal_thread_id, acknowledgment_hook=drop) as adapter:
                    future = adapter.submit(operation)
                    self.assertTrue(entered.wait(30))
                    self.assertFalse(future.done())
                    reference = {"kind": "context", "identity": "science", "revision": scientific.revision,
                                 "payload_sha256": scientific.payload_digest}
                    request = ReadRequest.make("read-during-save", seed.mission_id, "root", "exact",
                        {"reference": reference}, f"{fixture.store.project_id}@{old_cut}")
                    observed = adapter.read(request).result(timeout=30)
                    self.assertTrue(observed.complete)
                    self.assertEqual(json.loads(observed.items[0].value), json.loads(seed.scientific_document))
                    release.set()
                    uncertain = future.result(timeout=90)
                    self.assertEqual(uncertain.state, UNKNOWN)
                    with self.assertRaises(AssertionError) as diagnostic:
                        adapter.raise_recorded_failure()
                    self.assertIsInstance(diagnostic.exception.__cause__, RuntimeError)
                    self.assertEqual(adapter._outcomes[operation.operation_id].state, UNKNOWN)
                    recovered = adapter.reconcile(operation).result(timeout=60)
                    self.assertEqual(recovered.state, COMMITTED)
                    self.assertEqual(adapter.submit(operation), future)  # no duplicate execution
                    changed = Operation.make(operation.operation_id, operation.case, operation.logical_time,
                                             {"operation": "different", "value": {}})
                    with self.assertRaises(ValueError):
                        adapter.submit(changed)
                    self.assertEqual(fixture.store.read_metadata()["current_project_commit"], old_cut + 1)
                    SixSaveOracle(fixture.interface, epoch=fixture.epoch, root_thread_id=fixture.goal_thread_id,
                                  seed=seed, scientific=scientific).verify(operation, recovered)
        finally:
            release.set()
        # The normal semantic handler translates TypeError into a non-complete
        # owner result. Its private original cause must survive that translation.
        failed_operation = SixSaveWorkload(seed, "owner-error", workload.base_time).request("context_create", {})
        original_error = TypeError("fixture private cause")
        with patch.object(mission_module, "commit_context_revision", side_effect=original_error):
            with MissionStoreAdapter(fixture.interface, executive_epoch_id=fixture.epoch,
                    root_thread_id=fixture.goal_thread_id) as adapter:
                outcome = adapter.submit(failed_operation).result(timeout=60)
                self.assertEqual(outcome.state, UNKNOWN)
                with self.assertRaises(AssertionError) as diagnostic:
                    adapter.raise_recorded_failure()
                self.assertIs(diagnostic.exception.__cause__, original_error)
                self.assertEqual(adapter._outcomes[failed_operation.operation_id].state, UNKNOWN)
                private_sqlite_error = sqlite3.OperationalError("private synthetic failure detail")
                adapter._errors = {failed_operation.operation_id: private_sqlite_error}
                with self.assertRaises(AssertionError) as native_diagnostic:
                    adapter.raise_recorded_failure()
                self.assertEqual(type(native_diagnostic.exception).__name__, "NativeSqlite_" +
                    hashlib.sha256(str(private_sqlite_error).encode("utf-8")).hexdigest())
                self.assertNotIn(str(private_sqlite_error), str(native_diagnostic.exception))
                self.assertIs(native_diagnostic.exception.__cause__, private_sqlite_error)


if __name__ == "__main__":
    unittest.main()
