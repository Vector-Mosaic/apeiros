"""Closed complete-save Store comparison on disposable frozen-corpus imports.

The controller owns retained-source custody and the sealed Rust build. This
fixture reuses the neutral six-save requests/oracles, not a page-engine factory.
It reports this implemented connection lifetime honestly; it does not constrain
the destination architecture or claim a persistent native Store already exists.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import resource
import sys
import time

TEST_ROOT = Path(__file__).resolve().parent
PACKAGE_ROOT = TEST_ROOT.parent
REPO_ROOT = PACKAGE_ROOT.parents[3]
sys.path[:0] = [str(TEST_ROOT), str(PACKAGE_ROOT), str(REPO_ROOT),
               str(REPO_ROOT / "systems/workstation_control/packages")]

from research_core.json_support import canonical_json_bytes
from full_store_adapter import MissionStoreAdapter, SixSaveOracle, storage_accounting, _failure_detail
from full_store_workload import CASES, COMMITTED, ReadRequest, Seed, SixSaveWorkload, drive_saves, synthetic_schedule
from rust_index_engine_adapter import _admitted_library
from rust_source_relation_audit import audit_native_source_relation
from rust_store_temporal_source import audit_native_temporal_source_relation
from rust_store_profile import ExperimentalStoreProfile
from full_corpus_store_fixture import ROOT_THREAD, Progress, StorageSamples, descriptor as _descriptor, read_json as _json, logical_clock as _logical_clock, prepare as _prepare, write_json as _write


ARMS = ("serial", "native_store")


def _hash(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _query_checks(adapter, workload, known, expected):
    identity = workload.namespace + ".context"
    base = {"kinds": ["context"], "fields": ["id"], "query": identity, "page_size": 25}
    for scope, revisions in (("current_at_cut", (2,)), ("retained_history", (1, 2))):
        observed = adapter.read(ReadRequest.make("fixture-query:" + scope, workload.seed.mission_id,
            "root", "search", {**base, "revision_scope": scope})).result()
        if not observed.complete:
            raise AssertionError("complete current/retained read unavailable")
        rows = [json.loads(item.value) for item in observed.items]
        refs = [item["reference"] for item in rows]
        wanted = [{"kind": "context", "identity": identity, "revision": revision,
            "payload_sha256": _hash(expected["context_create" if revision == 1 else "context_revision"]["document"])}
            for revision in revisions]
        if refs != wanted:
            raise AssertionError("source-derived exact search order/reference differs")
    held = adapter.read(ReadRequest.make("held-cut-current", workload.seed.mission_id, "root", "search",
        base, known["context_create"].outcome.cut)).result()
    if (not held.complete or len(held.items) != 1
            or json.loads(held.items[0].value)["reference"] != {
                "kind": "context", "identity": identity, "revision": 1,
                "payload_sha256": _hash(expected["context_create"]["document"])}):
        raise AssertionError("source-derived held-cut read differs")
    later_only = adapter.read(ReadRequest.make("held-cut-later-only", workload.seed.mission_id,
        "root", "search", {"kinds": ["context"], "fields": ["content"],
            "query": "comparison revised"}, known["context_create"].outcome.cut)).result()
    if not later_only.complete or later_only.items:
        raise AssertionError("held cut includes later-only content")
    return {"current_search_passed": 1, "retained_search_passed": 1,
            "held_cut_current_supported": 1, "held_cut_later_content_excluded": 1}


def run_comparison(descriptor):
    _library, build = _admitted_library()
    scratch = Path(descriptor["scratch_root"])
    clock = datetime.now(timezone.utc).isoformat()
    arms, coverage, control_semantics = {}, {}, None
    progress = Progress(scratch)
    for ordinal, arm in enumerate(ARMS):
        progress.phase(ordinal, 1)  # authenticated import and bound disposable Epoch
        started = time.perf_counter()
        with ExitStack() as clocks:
            _logical_clock(clocks, clock)
            workspace, interface, epoch, scientific, document = _prepare(descriptor, clock)
        import_seconds = time.perf_counter() - started
        seed = Seed(descriptor["mission_id"], descriptor["seed"]["strategy_handle"],
            scientific.record.document["context_id"], scientific.revision, scientific.payload_digest,
            canonical_json_bytes(document))
        workload = SixSaveWorkload(seed, "native-store-full-corpus", clock)
        oracle = SixSaveOracle(interface, epoch=epoch, root_thread_id=ROOT_THREAD,
                              seed=seed, scientific=scientific)
        source_identity = _hash({"seed": descriptor["seed"], "scientific": document,
                                 "epoch": epoch, "clock": clock})
        with ExitStack() as stack:
            samples = stack.enter_context(StorageSamples(interface._store.paths.database, scratch))
            profile, intro, conversion_audit = None, {}, {}
            before_conversion = storage_accounting(interface._store)
            if arm == "native_store":
                progress.phase(ordinal, 2)  # native conversion
                profile = stack.enter_context(ExperimentalStoreProfile(interface._store.paths.database))
                started = time.perf_counter()
                profile.introduce(interface._store, lease=interface._writer_lease(),
                    command_id="native-store-full-corpus.introduction", created_at=clock, progress=progress.update)
                intro["wall_seconds"] = time.perf_counter() - started
                progress.phase(ordinal, 3)  # independent conversion source relation
                conversion_audit = audit_native_source_relation(interface._store, profile,
                    scratch_file=scratch / "native-conversion-audit.sqlite", progress=progress.update)
                conversion_history = audit_native_temporal_source_relation(interface._store, profile,
                    scratch_file=scratch / "native-conversion-history.sqlite", progress=progress.update)
            before = storage_accounting(interface._store)
            conversion_samples = samples.snapshot()
            start_cut = interface._store.read_metadata()["current_project_commit"]
            adapter = stack.enter_context(MissionStoreAdapter(interface, executive_epoch_id=epoch,
                                                             root_thread_id=ROOT_THREAD))
            offered = synthetic_schedule((workload,), cycle_seconds=0, case_offsets=(0,) * len(CASES))
            progress.phase(ordinal, 4)  # actual six complete Store operations
            started, cpu = time.perf_counter(), time.process_time()
            report = drive_saves(adapter, offered, observation_seconds=7200)
            burst_wall, burst_cpu = time.perf_counter() - started, time.process_time() - cpu
            adapter.raise_recorded_failure()
            if report["pending_requests"] or report["not_submitted"] or report["unknown_outcomes"]:
                raise AssertionError("full Store comparison has unresolved operations")
            known = {item.operation.case: item for item in report["measurements"]}
            if set(known) != set(CASES) or any(item.outcome.state != COMMITTED for item in known.values()):
                raise AssertionError("full Store comparison is missing complete saves")
            if interface._store.read_metadata()["current_project_commit"] != start_cut + 6:
                raise AssertionError("six complete saves did not produce six atomic commits")
            expected, operations = {}, {}
            measurements = adapter.measurements()
            for case_ordinal, case in enumerate(CASES):
                item = known[case]
                expected[case] = oracle.verify(item.operation, item.outcome)
                measured = measurements[item.operation.operation_id]
                if measured["owner_acknowledged"] != 1:
                    raise AssertionError("save lacks owner acknowledgment")
                operations[case] = {"ordinal": case_ordinal, "owner_result_passed": 1,
                    "semantic_oracle_passed": 1, "request_utf8_bytes": len(item.operation.payload),
                    "offered_to_observed_seconds": item.offered_to_observed_seconds,
                    "eligibility_and_dispatch_delay_seconds": item.eligibility_and_dispatch_delay_seconds,
                    **measured}
            progress.phase(ordinal, 5)  # semantic and query readback, outside save timers
            query = _query_checks(adapter, workload, known, expected)
            after = storage_accounting(interface._store)
            if profile is not None:
                progress.phase(ordinal, 6)  # final independent qualification
                final_audit = audit_native_source_relation(interface._store, profile,
                    scratch_file=scratch / "native-final-audit.sqlite", progress=progress.update)
                final_history = audit_native_temporal_source_relation(interface._store, profile,
                    scratch_file=scratch / "native-final-history.sqlite", progress=progress.update)
                if not (conversion_history["complete_source_timeline_checked"]
                        and final_history["complete_source_timeline_checked"]):
                    raise AssertionError("complete native temporal-source qualification is absent")
                if after["legacy_index_payload_bytes_still_required"] != before["legacy_index_payload_bytes_still_required"]:
                    raise AssertionError("native saves changed retained legacy index bytes")
                audit = {"conversion_wall_seconds": conversion_audit["qualification_wall_seconds"],
                    "conversion_scratch_bytes": conversion_audit["qualification_scratch_bytes"],
                    "final_wall_seconds": final_audit["qualification_wall_seconds"],
                    "final_scratch_bytes": final_audit["qualification_scratch_bytes"],
                    "role_rows": final_audit["role_rows"], "complete_source_relation_passed": 1,
                    "temporal_conversion_wall_seconds": conversion_history["qualification_wall_seconds"],
                    "temporal_conversion_scratch_bytes": conversion_history["qualification_scratch_bytes"],
                    "temporal_final_wall_seconds": final_history["qualification_wall_seconds"],
                    "temporal_final_scratch_bytes": final_history["qualification_scratch_bytes"],
                    "temporal_logical_intervals": final_history["logical_intervals"],
                    "complete_source_timeline_passed": 1}
            else:
                progress.phase(ordinal, 6)
                started = time.perf_counter()
                interface._store.verify_integrity()
                audit = {"final_wall_seconds": time.perf_counter() - started,
                         "complete_store_integrity_passed": 1}
            semantic_hashes = {case: _hash(expected[case]) for case in CASES}
            if control_semantics is None:
                control_semantics = (source_identity, semantic_hashes)
            elif control_semantics != (source_identity, semantic_hashes):
                raise AssertionError("arms differ in original scope or complete scientific meaning")
            coverage[arm] = {"source_identity_sha256": source_identity,
                "semantic_sha256": semantic_hashes, "complete_save_count": 6,
                "current_and_retained_queries_passed": True,
                "historical_current_supported": True,
                "native_complete_source_audit_passed": profile is not None,
                "native_complete_timeline_audit_passed": profile is not None}
            arms[arm] = {"arm_ordinal": ordinal, "import_wall_seconds": import_seconds,
                "conversion": intro, "burst_wall_seconds": burst_wall, "burst_process_cpu_seconds": burst_cpu,
                "operations": operations, "query": query, "audit": audit,
                "storage_before_conversion": before_conversion, "storage_before_saves": before,
                "storage_after_saves": after,
                "sampled_conversion_peak": conversion_samples, "sampled_arm_peak": samples.snapshot(),
                "process_cumulative_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024}
        progress.phase(ordinal, 7)  # arm complete; no crash or sustained-growth promotion
    return {"build": build, "coverage": {"contract": "rhx.full_store_comparison.v2", "arms": coverage,
            "unsupported": ["process_crash_recovery", "sustained_storage_growth"]},
        "metrics": {"arms_completed": 2, "same_input_corpus": 1, "complete_save_oracles_passed": 1,
            "synthetic_offered_burst": 1, "host_goal_queue_exercised": 0,
            "production_speedup_established": 0, "main_process_startup_in_save_timer": 0,
            "owner_stage_cpu_is_process_inclusive": 1, "arms": arms}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--descriptor", required=True)
    args = parser.parse_args()
    descriptor = _descriptor(_json(args.descriptor))
    try:
        value = run_comparison(descriptor)
    except Exception as error:
        # Fixed source-line/category diagnostics only; no exception message,
        # raw corpus material or paths are returned to the controller.
        cause, seen = error, set()
        for _ in range(16):
            if id(cause) in seen:
                break
            seen.add(id(cause))
            detail = _failure_detail(cause, "owner_call")
            following = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
            if following is None:
                break
            cause = following
        code = f"full_save_c{detail['error_class']}_o{detail['source_owner']}_l{detail['source_line']}"
        _write(Path(descriptor["scratch_root"]) / "failure.json", {"error_code": code})
        return 1
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
