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
    "capture_operation_timing", "operation_timing_stage",
]
