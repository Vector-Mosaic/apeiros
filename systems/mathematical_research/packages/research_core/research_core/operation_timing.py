"""Optional, invocation-local numeric timings for ordinary Mission operations.

This is not a logger, profiler service or source-content observer. The bridge
owns whether to collect and publish one snapshot. All stage totals are inclusive:
nested stages overlap and must not be added together as an operation duration.
CPU seconds measure this Python process, not its children or the whole server.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import math
import time
from typing import Iterator


OPERATION_TIMING_STAGES = frozenset({
    "bridge_dispatch", "owner_open", "host_binding", "capture_cas",
    "semantic_dispatch", "transaction", "current_boundary",
    "research_snapshot", "read_authority", "read_selection", "read_records",
    "read_snapshot_open", "read_snapshot_held", "read_discovery_wait",
    "read_discovery_project", "read_discovery_library", "read_discovery_archive",
    "read_discovery", "read_history", "read_navigation", "read_search",
    "scientific_validation", "interpreted_evidence_validation", "exact_source",
    "context_prepare", "index_prepare", "capture_projection", "index_update",
    "index_event_preimages", "index_page_pack", "index_page_persist", "index_lifetime_edges",
    "page_retirement", "publication_readback", "history_checkpoint",
    "history_page", "history_origin", "history_materialize",
    "native_apply", "native_finalize", "native_read",
    "checkpoint_source_handoff", "checkpoint_source_copy",
    "checkpoint_source_readback", "checkpoint_source_verify",
})

# A private, bounded numeric subset of the writer's existing close snapshot.
# The reader uses this same projection. Never accept arbitrary numeric labels
# from a native library, a request or a retained observation.
_WORK_STATE = ("apply_calls", "successful_finalizations", "stats_snapshots", "observation_errors")
_CLOSE_STATE = ("at_connection_close", "staged", "connection_in_transaction")
_NATIVE_COUNTERS = frozenset({
    "qualified_input_records", "save_fact_gram_leaves", "save_gram_resident_rows", "save_gram_spill_rows",
    "sqlite_cache_write_pages", "sqlite_cache_write_pages_available",
    "save_sqlite_cache_hits", "save_sqlite_cache_misses",
    "save_sqlite_cache_used_start_bytes", "save_sqlite_cache_used_end_bytes",
    "save_sqlite_cache_samples", "save_sqlite_cache_unavailable",
    "ordinary_inventory_bytes_checked", "ordinary_inventory_wall_ns",
    "ordinary_inventory_decodes", "ordinary_inventory_decode_reuses",
    "ordinary_inventory_scope_rejections", "ordinary_inventory_rejection_reuses",
    "page_read_requests", "page_callback_cache_hits", "page_loads", "page_bytes_loaded",
    "page_writes_staged", "page_bytes_staged", "page_retirements_staged",
    "page_rows_flushed", "page_body_bytes_flushed", "blob_body_bytes_flushed", "blob_body_bytes_staged",
    "ordinary_write_page_decodes", "ordinary_write_page_decoded_bytes", "ordinary_write_page_expanded_bytes",
    "ordinary_write_page_cache_hits", "ordinary_write_page_cache_misses", "ordinary_write_page_cache_evictions",
    "sqlite_cache_spill_pages", "sqlite_cache_spill_pages_available",
    "sqlite_tempbuf_spill_bytes", "sqlite_tempbuf_spill_bytes_available",
    "temporal_plan_resident_rows", "temporal_plan_spill_rows", "temporal_scratch_peak_bytes",
    "temporal_scratch_read_bytes", "temporal_scratch_write_bytes",
    "temporal_catalogue_wall_ns", "temporal_catalogue_page_loads", "temporal_catalogue_page_bytes_loaded",
    "temporal_catalogue_page_writes_staged", "temporal_catalogue_terms_selected", "temporal_catalogue_terms_inserted",
    "temporal_catalogue_owner_keys_selected", "temporal_catalogue_owner_keys_inserted",
    "temporal_catalogue_targets_selected", "temporal_catalogue_targets_inserted",
    "temporal_predecessor_absent_new_identity", "temporal_predecessor_segments", "temporal_predecessor_both",
    "temporal_head_history_wall_ns", "temporal_head_history_page_loads", "temporal_head_history_page_bytes_loaded",
    "temporal_head_history_scopes", "temporal_head_history_cuts", "temporal_head_history_incomplete",
    "temporal_overlay_wall_ns", "temporal_overlay_page_loads", "temporal_overlay_page_bytes_loaded",
    "temporal_overlay_excluded_cut_windows", "temporal_overlay_scoped_normal_windows", "temporal_overlay_scoped_scalar_keys",
    "temporal_overlay_probes", "temporal_overlay_values", "temporal_overlay_tombstones",
    "temporal_resolution_wall_ns", "temporal_resolution_page_loads", "temporal_resolution_page_bytes_loaded",
    "temporal_frozen_lookups", "temporal_frozen_opens", "temporal_frozen_body_loads", "temporal_frozen_node_cache_hits",
    "temporal_ordered_page_reads", "temporal_ordered_overlay_gap_hits",
    *(f"save_apply_{phase}_wall_ns" for phase in (
        "sources", "actions", "used_sources", "plan", "positive_refs", "old_successors",
        "old_targets", "old_heads", "occurrences", "new_heads", "new_targets", "build_facts",
        "current", "events", "ordinary", "temporal", "negative_refs", "cleanup")),
    *(f"save_content_{action}_wall_ns" for action in (
        "begin", "source_begin", "field_begin", "field_chunk", "field_step",
        "source_finish", "scope_action", "finish", "apply_step")),
    "save_finalize_wall_ns", "save_content_apply_step_calls",
    *(f"save_apply_{phase}_{metric}" for phase in ("current", "events", "ordinary", "temporal")
      for metric in ("page_bytes_loaded", "page_bytes_staged", "page_writes_staged", "sqlite_cache_spill_pages")),
    *(f"ordinary_{role}_{metric}" for role in ("current", "events") for metric in (
        "publish_wall_ns", "frozen_census_admitted_applies", "frozen_census_unavailable_applies",
        "frozen_census_absent_keys", "frozen_physical_keys", "normal_census_gaps",
        "normal_census_windows", "bloom_probes", "bloom_rejections",
        "hint_restored_runs", "hint_probes", "hint_rejections",
        "identity_restored_runs", "identity_covered_runs", "identity_eligible_keys",
        "identity_proved_keys", "identity_skipped_keys", "identity_shadow_keys",
        "identity_unproved_keys", "identity_excluded_windows", "identity_mixed_windows",
        "identity_overlay_hits", "identity_base_hits",
        "normal_windows", "scalar_keys", "wide_fallback_keys")),
})


def merge_native_work_counters(first: dict, following: dict) -> dict:
    """Combine only understood counters from consecutive, complete writers.

    Native activity counters are sparse. SQLite gauges and optional samples
    have explicit availability semantics and are not additive work.
    """
    result = {}
    for key in _NATIVE_COUNTERS:
        if key not in first and key not in following:
            continue
        if key == "save_sqlite_cache_used_start_bytes":
            if key in first:
                result[key] = first[key]
        elif key == "save_sqlite_cache_used_end_bytes":
            if key in following:
                result[key] = following[key]
        elif key == "temporal_scratch_peak_bytes":
            result[key] = max(part[key] for part in (first, following) if key in part)
        elif key.endswith("_available"):
            if key in first and key in following:
                result[key] = min(first[key], following[key])
        elif key.startswith("sqlite_"):
            if all(key in part and part.get(key + "_available") == 1 for part in (first, following)):
                result[key] = first[key] + following[key]
        else:
            result[key] = first.get(key, 0) + following.get(key, 0)
    if any(n >= 2**53 for n in result.values()):
        raise ValueError("native counter total outside exact transport range")
    return result


def native_work_projection(snapshot: object) -> dict | None:
    """Omit nonwriters. Never attribute partial or ambiguous work to a complete writer."""
    if not isinstance(snapshot, dict):
        return None
    state = {key: snapshot.get(key) for key in _WORK_STATE}
    if any(type(v) is not int or not 0 <= v < 2**53 for v in state.values()):
        return None
    if (not state["apply_calls"] or state["successful_finalizations"] > state["apply_calls"]
            or state["stats_snapshots"] > state["apply_calls"]):
        return None
    if state["observation_errors"] or not state["stats_snapshots"]:
        return state
    close = {key: snapshot.get(key) for key in _CLOSE_STATE}
    counters = snapshot.get("counters")
    if (any(type(v) is not int or v not in (0, 1) for v in close.values())
            or not close["at_connection_close"] or not isinstance(counters, dict)):
        return None
    if state["stats_snapshots"] > 1 and (
            state["stats_snapshots"] != state["apply_calls"]
            or state["successful_finalizations"] != state["apply_calls"]
            or close["staged"] or close["connection_in_transaction"]):
        return None
    selected = {k: v for k, v in counters.items() if k in _NATIVE_COUNTERS}
    if any(type(v) is not int or not 0 <= v < 2**53 for v in selected.values()):
        return None
    return {**state, **close, "counters": selected}


_current: ContextVar[OperationTimings | None] = ContextVar(
    "research_core_operation_timings", default=None,
)


class OperationTimings:
    """Fixed stages and numeric aggregates only; no operation identifiers.

    ``failed_calls`` counts exceptions escaping the measured block. A normally
    returned semantic rejection is still owned by the operation's actual result,
    not reclassified by this timer.
    """

    def __init__(self) -> None:
        self._stages: dict[str, dict[str, int | float]] = {}

    def snapshot(self) -> dict[str, dict[str, int | float]]:
        """Return a detached snapshot; absent stages were not measured, not zero."""
        return {name: dict(values) for name, values in sorted(self._stages.items())}

    def _record(self, stage: str, wall: float, cpu: float, failed: bool) -> None:
        if not all(math.isfinite(value) and value >= 0 for value in (wall, cpu)):
            return
        row = self._stages.setdefault(stage, {
            "calls": 0, "failed_calls": 0,
            "wall_inclusive_seconds": 0.0, "cpu_inclusive_seconds": 0.0,
        })
        row["calls"] += 1
        row["failed_calls"] += int(failed)
        row["wall_inclusive_seconds"] += wall
        row["cpu_inclusive_seconds"] += cpu


@contextmanager
def capture_operation_timing() -> Iterator[OperationTimings]:
    """Collect this scope only; nested captures restore the enclosing recorder."""
    timings = OperationTimings()
    token = _current.set(timings)
    try:
        yield timings
    finally:
        _current.reset(token)


@contextmanager
def operation_timing_stage(stage: str) -> Iterator[None]:
    """Measure a fixed stage without changing its result or exception.

    Without an active capture this does not read either clock. Unknown labels and
    unavailable/invalid clock measurements are omitted, never recorded as zero or
    allowed to prevent the underlying owner operation.
    """
    timings = _current.get()
    if timings is None or type(stage) is not str or stage not in OPERATION_TIMING_STAGES:
        yield
        return
    try:
        wall_started, cpu_started = time.perf_counter(), time.process_time()
    except Exception:
        yield
        return
    completed = False
    try:
        yield
        completed = True
    finally:
        try:
            timings._record(
                stage,
                time.perf_counter() - wall_started,
                time.process_time() - cpu_started,
                not completed,
            )
        except Exception:
            # Optional measurement must never replace an owner result/failure.
            pass


__all__ = [
    "OPERATION_TIMING_STAGES", "OperationTimings",
    "capture_operation_timing", "operation_timing_stage", "native_work_projection",
]
