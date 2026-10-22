"""Durable orchestration of the complete native retained-construction graph.

Python chooses bounded native stages and transports opaque native run records.
It does not derive terms, interpret owner selection, allocate dictionaries, encode
pages, or reconstruct the final manifest. Every queue effect, run reference and
assembly continuation shares the target job transaction. An immutable run is
flushed before its reference is committed. Failed/stopped construction is retained.

Native manifest publication finishes construction only. Store B+1 publication,
build-table retirement, immutable database sealing and independent qualification
belong to the calling retained-job owner and are deliberately not performed here.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Mapping

from .owner_content_projection import SEARCH_FIELDS
from .retained_rebuild_contract import (
    RebuildContractError, CONSTRUCTION_PHASES as _STAGES,
    CONSTRUCTION_ORDINARY_ROLES as ORDINARY_ROLES, validate_construction, construction_checkpoint_phase,
)
from .retained_rebuild_native import NativeConstruction
from .retained_rebuild_run_pump import RunPump
from .retained_rebuild_runs import RUN_DDL


# These are native manifest roles, not arbitrary caller-supplied stages. Source
# completion is deliberately distinct from the five ordinary serving maps.
COMPLETED_ROLES = ORDINARY_ROLES + (
    "owner_reduction", "target_reduction", "term_reduction", "temporal",
    "source_closure", "endpoint_closure", "reference_closure",
)
_ORDINARY_INPUT = {
    "current": ("facts", b"role/current/"),
    "events": ("retained_events", b"role/events/"),
    "heads": ("source_index", b"role/heads/"),
    "occurrences": ("source_index", b"role/occurrences/"),
    "ordinary": ("source_index", b"role/ordinary/"),
}
for _kind, _outputs in (("owner", ("by_digest", "by_id", "full")),
                       ("target", ("by_digest", "by_id", "full")),
                       ("term", ("by_canonical", "by_id"))):
    for _output in _outputs:
        _ORDINARY_INPUT[_kind + "_" + _output] = (
            "dictionary_" + _kind,
            ("out/dictionary/" + _kind + "/" + _output.replace("_", "-") + "/").encode(),
        )
_READBACK_STAGE = {
    "prepare": "field_build", "fields": "field_build", "json": "json_build",
    "temporal_collect": "temporal_union", "dictionary_context": "dictionary_term",
    "register": "native_manifest", "native_seal": "native_manifest",
    "native_publish": "native_manifest", "complete": "native_manifest",
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RebuildContractError(message)


class _BatchFull(Exception):
    """The next action needs a fresh transaction time or byte budget."""


def _digest(value: str | bytes) -> bytes:
    if type(value) is bytes:
        _require(len(value) == 32, "construction digest width differs")
        return value
    _require(type(value) is str and len(value) == 64
             and all(char in "0123456789abcdef" for char in value),
             "construction digest is not canonical SHA256")
    return bytes.fromhex(value)


def feedback_stream(prefix: bytes) -> bytes | None:
    """Map only native construction's documented physical feedback lanes."""
    marker = b"/ordinary/in/"
    if marker in prefix:
        head, level = prefix.rsplit(marker, 1)
        _require(head in (b"out", b"X", b"Y") and len(level) == 1,
                 "unknown ordinary feedback stream")
        return head + b"/ordinary/out/" + level
    if prefix in (b"P", b"T", b"Q"):
        return prefix
    if len(prefix) == 2 and prefix[0] == ord("E"):
        return prefix
    return None


def duplicate_policy(stream: bytes) -> str:
    """Native-defined equivalence is applied by native Normalize/Merge only."""
    if stream in (b"grams/", b"selections/", b"lifetimes/", b"temporal-candidates/",
                  b"retained-candidates/", b"union/", b"candidates/",
                  b"dictionary/owner/", b"dictionary/target/", b"dictionary/term/"):
        return "RequireIdentical"
    return "Reject"


def _scope(binding: bytes, label: str, ordinals: tuple[int, ...] = ()) -> bytes:
    _require(type(binding) is bytes and len(binding) == 32, "invalid construction scope binding")
    _require(type(label) is str and bool(label) and label.isascii(), "invalid construction scope label")
    material = binding + label.encode("ascii") + b"\0"
    for ordinal in ordinals:
        _require(type(ordinal) is int and 0 <= ordinal < 1 << 64, "invalid construction ordinal")
        material += ordinal.to_bytes(8, "big")
    return b"build/" + hashlib.sha256(material).digest()


class ConstructionStage:
    """One resumable target writer, consuming a held FrozenExtraction.

    The caller attaches that frozen database as read-only/immutable under the
    fixed alias ``rebuild_source`` before construction. ``step`` performs a
    bounded target transaction, with at most one reduced transaction after a
    verified deadline rollback. ``completed_manifest`` returns only the native
    descriptor read from successful durable native publication; it does not set
    the job's built, sealed or qualified flags.
    """

    def __init__(self, job: Any, layout: Any, frozen_extraction: Any, files: Any, *,
                 casefold_digest: str | bytes, merge_fan_in: int, max_cursor_bytes: int) -> None:
        from .retained_rebuild_extraction import FrozenExtraction
        _require(type(frozen_extraction) is FrozenExtraction,
                 "construction requires the issued frozen extraction owner")
        self.job, self.layout, self.frozen, self.files = job, layout, frozen_extraction, files
        self.connection = job.connection
        self.binding, self.casefold = _digest(job.request_sha256), _digest(casefold_digest)
        closure = self.frozen.validate_open()
        tail = self.frozen.publication_source_tail()
        _require(tail["request_sha256"] == job.request_sha256,
                 "construction source belongs to a different request")
        configured = self.frozen.construction_binding()
        _require(configured == {"casefold_digest": self.casefold.hex(), "request_sha256": job.request_sha256},
                 "construction casefold identity differs from prepared source")
        attached = {row[1]: Path(row[2]) for row in self.connection.execute("PRAGMA database_list") if row[1] != "temp"}
        _require(set(attached) == {"main", "rebuild_source"}
                 and attached["rebuild_source"].resolve() == self.frozen.path.resolve(),
                 "construction source attachment differs from its frozen owner")
        self.closure_sha256 = tail["closure_sha256"]
        self.source_count = closure["work"]["physical_sources"]
        self.field_count = closure["work"]["field_count"]
        self.field_bytes = closure["work"]["field_bytes"]
        self.native = NativeConstruction(self.connection, format_id=job.request["software"]["format_id"])
        self.pump = RunPump(self.connection, files, self.native, frozen=self.frozen, source_files=files,
                            merge_fan_in=merge_fan_in, max_cursor_bytes=max_cursor_bytes)
        self.horizon = job.request["source"]["project_commit"]
        # The new Store profile introduces one eventless, nonsemantic B+1 cut.
        # Source selections remain authenticated only through B. The completed
        # temporal reader must serve that target cut without inventing an event.
        self.target_cut = self.horizon + 1
        _require(self.target_cut <= (1 << 63) - 1, "target publication cut exceeds Store integer domain")
        self._validate_state(job.state["components"].get("assembly"))

    def _scope(self, label: str, *ordinals: int) -> bytes:
        return _scope(self.binding, label, ordinals)

    def _initial(self) -> dict[str, Any]:
        return {"version": 2, "closure_sha256": self.closure_sha256, "phase": "prepare",
                "field_after": [0, -1], "json_after": 0, "fields_done": 0, "json_done": 0,
                "ordinary_index": 0, "register_index": 0, "active": None, "collect": None,
                "normalization": None, "normalization_sequence": 0, "context": None,
                "descriptor": None, "work_units": 0, "read_bytes": 0, "written_bytes": 0}

    def _validate_state(self, saved: Mapping[str, Any] | None) -> dict[str, Any]:
        state = self._initial() if saved is None else copy.deepcopy(saved)
        _require(set(state) == set(self._initial()) and state["version"] == 2
                 and state["closure_sha256"] == self.closure_sha256 and state["phase"] in _STAGES,
                 "construction checkpoint binding or shape differs")
        for name in ("json_after", "fields_done", "json_done", "ordinary_index", "register_index",
                     "normalization_sequence", "work_units", "read_bytes", "written_bytes"):
            _require(type(state[name]) is int and state[name] >= 0, "invalid construction checkpoint counter")
        _require(0 <= state["ordinary_index"] <= len(ORDINARY_ROLES)
                 and 0 <= state["register_index"] <= len(COMPLETED_ROLES),
                 "construction checkpoint stage index differs")
        return state

    def step(self) -> bool:
        from .retained_rebuild_job import RebuildUnitExceeded

        self.frozen.validate_open()
        self.layout.require_disk_headroom(self.job.request)
        state = self._validate_state(self.job.state["components"].get("assembly"))
        if state["phase"] == "complete":
            return True
        try:
            self._observe(state)
        except Exception:
            self.job.diagnostics_complete = False
        saved = copy.deepcopy(self.job.state)
        initial_assembly = copy.deepcopy(state)
        operation_returned = False
        reduced = False

        def unit(connection: sqlite3.Connection, budget: Mapping[str, int | float]) -> Mapping[str, Any]:
            nonlocal operation_returned
            _require(connection is self.connection, "construction checkpoint connection changed")
            # One deadline belongs to the real BEGIN/output/checkpoint owner.
            # Reserve 10% (at most 100ms) for the final scalar checkpoint/COMMIT;
            # this is scheduling headroom, not a measured latency guarantee.
            deadline = budget["deadline_monotonic"] - min(100, budget["unit_target_ms"] / 10) / 1000
            # The caller owns the safety-count ceiling. Useful native work is
            # scheduled by this shared deadline and byte envelope, not a second
            # small per-record quantum in the orchestration layer.
            row_limit = 1 if reduced else budget["max_units"]
            byte_limit = min(budget["max_bytes"], self.files.max_segment_bytes)
            first_rows = state["work_units"]
            first_bytes = state["read_bytes"] + state["written_bytes"]
            phase = state["phase"]
            # Transitions can report zero rows; cap those actions too. No global
            # row/byte allowance is increased to amortize their COMMIT overhead.
            zero_actions = 0
            for _ in range(row_limit):
                remaining_rows = row_limit - (state["work_units"] - first_rows)
                remaining_bytes = byte_limit - (state["read_bytes"] + state["written_bytes"] - first_bytes)
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if self.job.stop.requested or min(remaining_rows, remaining_bytes, remaining_ms) <= 0:
                    break
                bounds = {"max_bytes": remaining_bytes, "byte_limit": byte_limit,
                          "max_rows": remaining_rows,
                          "max_millis": 1 if reduced else max(1, min(5000, remaining_ms // 2)),
                          "deadline_monotonic": deadline,
                          "should_stop": lambda: self.job.stop.requested or time.monotonic() >= deadline}
                before_rows = state["work_units"]
                try:
                    self._advance(state, bounds)
                except _BatchFull:
                    break
                if state["phase"] != phase:
                    break  # Preserve the outer phase boundary and readback.
                if state["work_units"] == before_rows:
                    zero_actions += 1
                    if zero_actions >= 256:
                        break
            successor = dict(self.job.state)
            successor["components"] = {**successor["components"], "assembly": state}
            successor.update(phase=construction_checkpoint_phase(state["phase"]),
                unit="closure_rows", completed_units=state["work_units"],
                completed_bytes=state["written_bytes"])
            operation_returned = True
            return successor

        # The job invokes this best-effort observer after committing and before
        # normal readback emission, so generic checkpoint work cannot hide the
        # selected native stage's actual progress behind the output cadence.
        for reduced in (False, True):
            # A rolled-back closure contains speculative cursors. Reconstruct it
            # from the owner's recovered state, never from the failed call.
            state = self._validate_state(self.job.state["components"].get("assembly"))
            operation_returned = False
            try:
                self.job.run_unit(unit, observation=lambda: self._observe(self.job.state["components"]["assembly"]))
            except BaseException as error:
                # Process residency is never recovery authority. Preserve the
                # primary error even if either invalidation also fails.
                invalidated = True
                for invalidate in (lambda: self.files.invalidate_residency(),
                                   lambda: self.native.control({"action": "discard_assembly"})):
                    try:
                        invalidate()
                    except BaseException:
                        invalidated = False
                        self.job.diagnostics_complete = False
                if reduced:
                    self._deadline_event("stopped" if self.job.stop.requested else "failed")
                if (reduced or type(error) is not RebuildUnitExceeded or operation_returned
                        or not invalidated or not self.job.checkpoint_verified
                        or self.connection.in_transaction or self.job.state != saved):
                    raise
                self.job.stop.check()
                deadline_error = error
                self._deadline_event("reduced")
                continue
            if reduced:
                self.job.stop.check()
                if self._work_state(initial_assembly) == self._work_state(
                        self.job.state["components"]["assembly"]):
                    # A sequence-only checkpoint must not hide an indivisible
                    # action that cannot fit even the floor. No retry loop.
                    self._deadline_event("nonadvancing")
                    raise deadline_error
                self._deadline_event("committed")
            break
        return self.job.state["components"]["assembly"]["phase"] == "complete"

    @staticmethod
    def _work_state(state: Mapping[str, Any]) -> dict[str, Any]:
        value = copy.deepcopy(state)
        if value["active"] is not None:
            value["active"].pop("readback_input", None)
        return value

    def _deadline_event(self, outcome: str) -> None:
        """Small attempt-log evidence; never an alternative recovery cursor."""
        try:
            print(json.dumps({"event": "construction_deadline", "outcome": outcome,
                "attempt_id": self.job.attempt_id, "checkpoint": self.job.state["sequence"],
                "max_actions": 1, "max_units": 1, "max_millis": 1}, sort_keys=True),
                file=sys.stderr, flush=True)
        except Exception:
            self.job.diagnostics_complete = False

    def _context(self, state: Mapping[str, Any]) -> dict[str, Any]:
        """Read only the durable assembly's bounded scalars, never source IDs."""
        active = state["active"] or {}
        progress = active.get("progress", {})
        phase = state["phase"]
        context = {
            "phase": phase, "ordinary_role": None,
            "fields_completed": state["fields_done"], "fields_total": self.field_count,
            "current_field": None, "merge_pass": None, "completed_groups": None,
            "groups_total": None, "temporal_height": None,
            "history_cut": None, "history_horizon": None,
            "input_rows": None, "joined_lifetimes": None, "selection": None, "temporal": None,
        }
        if phase == "fields" and active.get("field") is not None:
            field_no = active["field"][1]
            _require(type(field_no) is int and 0 <= field_no < len(SEARCH_FIELDS),
                     "invalid diagnostic field ordinal")
            context["current_field"] = SEARCH_FIELDS[field_no]
        if phase == "ordinary_pages" and active:
            index = state["ordinary_index"]
            _require(0 <= index < len(ORDINARY_ROLES), "invalid diagnostic ordinary role")
            context["ordinary_role"] = ORDINARY_ROLES[index]
        # Suppress suspended transport context while normalization/collection
        # owns the displayed work. A merge-group count is not a row denominator.
        transport = active.get("readback_input")
        if (state["normalization"] is None and state["collect"] is None
                and transport is not None and transport != "prepared"):
            merge = active["inputs"][transport]["merge"]
            if not merge["done"] and merge["groups_total"]:
                context.update(merge_pass=merge["level"], completed_groups=merge["group"],
                               groups_total=merge["groups_total"])
        if phase == "selection_lifetimes" and progress.get("phase") == "selection_intervals":
            _require(progress["horizon"] == self.horizon, "diagnostic source horizon differs")
            context["history_horizon"] = self.horizon
            context["history_cut"] = (progress["pending_cut"] if progress["pending_cut"] is not None
                                      else progress["last_cut"])
            context["selection"] = {"phase": progress["subphase"], **{name: progress[name] for name in (
                "sources_resolved", "memberships_processed", "old_memberships_remaining", "new_memberships", "catalog_finished")}}
        elif phase == "temporal_union" and progress.get("phase") == "interval_union":
            _require(progress["horizon"] == self.horizon, "diagnostic union horizon differs")
            context["history_horizon"] = self.horizon
        elif phase == "temporal_pages" and progress.get("kind") == "temporal":
            context.update(temporal_height=progress["height"], history_cut=progress["cut"],
                           history_horizon=self.target_cut)
            # Older native progress may omit the additive local context. Do
            # not turn missing frontier information into zero work/occupancy.
            if all(name in progress for name in ("rows", "sealing", "event_input_exhausted", "closing", "window")):
                context["temporal"] = {"phase": progress["phase"], "rows_processed": progress["rows"],
                    **{name: progress[name] for name in ("sealing", "event_input_exhausted", "closing", "window")},
                    **{name: progress.get(name) for name in ("repair_epochs_checked", "expanded_epochs")}}
        if phase in ("facts", "selection_lifetimes") and progress:
            name = "facts" if phase == "facts" else "rows"
            if name in progress:
                lane = active.get("inputs", {}).get(b"input/".hex()) or {}
                context["input_rows"] = {"completed": progress[name],
                    "total": (lane.get("merge") or {}).get("result_records")}
            if phase == "facts" and "joined_lifetimes" in progress:
                context["joined_lifetimes"] = progress["joined_lifetimes"]
        # Retained-union's i64 maximum is a revision-domain sentinel, not a
        # historical horizon. Completion never synthesizes a cut at B or B+1.
        return validate_construction(context)

    def _observe(self, state: Mapping[str, Any]) -> None:
        """Report actual durable native work, not callback count as percentage.

        This reads only the small result already returned by the last native
        callback. It never calls native statistics from a diagnostic callback or
        scans the corpus. The target checkpoint retains a monotonic unit count;
        this within-stage readback selects the native operation's actual unit.
        """
        active = state["active"] or {}
        context = self._context(state)
        progress = active.get("progress", {})
        stage = _READBACK_STAGE.get(state["phase"], state["phase"])
        total = None
        unit = "closure_rows"
        completed = state["work_units"]
        normalization = state["normalization"]
        collection = (state["collect"] or {}).get("cursor")
        transport = active.get("readback_input")

        def input_total(prefix: bytes) -> int | None:
            lane = active.get("inputs", {}).get(prefix.hex()) or {}
            return (lane.get("merge") or {}).get("result_records")

        if normalization is not None:
            stage = "run_normalization"
            progress = normalization["progress"]
            completed, total = progress["rows_removed"], progress["rows_total"]
        elif collection is not None:
            stage, unit = "run_feed", "prepared_chunks"
            completed, total = collection["next_source"], collection["total_segments"]
        elif transport is not None:
            stage = "run_feed"
            if transport == "prepared":
                feed = active["prepared_feed"]
                unit, completed = "prepared_chunks", feed["completed_records"]
                total = active["prepared_segments"]
            else:
                lane = active["inputs"][transport]
                merge = lane["merge"]
                if not merge["done"]:
                    stage = "run_merge"
                    current = merge["current"]
                    if current is not None:
                        progress = current["progress"] or {}
                        completed = sum(progress.get("input_consumed", ()))
                        total = current["total_records"]
                    else:
                        # Between groups no row cursor is active. A merge pass
                        # has a known number of completed output run groups.
                        unit, completed = "prepared_chunks", merge["group"]
                        total = merge["groups_total"] or None
                else:
                    completed = (lane["feed"] or {}).get("completed_records", 0)
                    total = merge["result_records"]
        elif state["phase"] == "fields" and progress.get("kind") == "field":
            field = progress["field"]
            if field["phase"] in ("Prepared", "PreparedEof", "FinishText"):
                stage = "field_text"
                unit, completed, total = "field_bytes", field["raw_bytes_completed"], field["raw_bytes_total"]
            else:
                stage = "field_grams"
                # Short-gram positions collapse identically in native merge;
                # emitted occurrences are not the consumed unique denominator.
                completed, total = field["grams_consumed"], input_total(b"grams/")
        elif progress.get("kind") == "json":
            unit, total = "bytes", progress["total_bytes"]
            completed = progress["validation_bytes"] if progress["validation_bytes"] is not None else progress["bytes"]
        elif state["phase"] in ("source_index", "endpoint") and "sources" in progress:
            unit, completed, total = "source_rows", progress["sources"], self.source_count
        elif progress.get("phase") == "selection_intervals" and progress["subphase"] in ("Resolve", "Finalize"):
            unit, completed = "source_rows", progress["sources_resolved"]
            if progress["subphase"] == "Finalize":
                unit, completed = "processed_memberships", progress["memberships_processed"]
                total = completed + progress["old_memberships_remaining"]
        elif "level_rows" in progress:
            completed, total = progress["level_rows"], progress["level_expected"]
            if total is None:
                total = input_total(bytes(progress["input_stream"]))
        elif progress.get("kind") == "leaf_admission":
            stage, unit = "temporal_leaves", "temporal_records"
            completed, total = progress["rows"], input_total(b"leaves/")
        elif progress.get("kind") == "temporal":
            # Nested directory/root-map construction has its own known level
            # counts; before that the temporal reducer reports consumed events.
            nested = progress.get("roots") or progress.get("directory")
            if nested and not nested["complete"]:
                stage = "temporal_roots" if progress.get("roots") else "temporal_directory"
                completed, total = nested["level_rows"], nested["level_expected"]
                if total is None:
                    total = input_total(bytes(nested["input_stream"]))
            elif progress["phase"] == "Roots":
                stage = "temporal_roots"
                completed, total = progress["root_runs_checked"], progress["root_runs"]
            elif progress["phase"] == "Pack":
                # Native carry rows advance while page/event counters do not.
                # This is the current immutable carry extent, not an inferred
                # whole-build percentage or a count of installed epochs.
                packing = progress.get("packing")
                _require(isinstance(packing, dict)
                         and set(packing) == {"consumed", "total", "groups_completed", "groups_total"}
                         and all(type(value) is int and value >= 0 for value in packing.values())
                         and packing["consumed"] <= packing["total"]
                         and packing["groups_completed"] <= packing["groups_total"],
                         "native temporal packing progress is absent or invalid")
                stage, unit = "temporal_pages", "temporal_records"
                completed, total = packing["consumed"], packing["total"]
            else:
                stage = "temporal_events"
                if progress["phase"] in ("Begin", "Events"):
                    unit, completed = "temporal_records", progress["events"]
                    # Every finished lower-height event input is consumed in
                    # full. Report this height, not a cumulative count against
                    # the current height's unrelated denominator.
                    completed -= sum(input_total(b"E" + bytes([height])) or 0
                                     for height in range(progress["height"]))
                    total = input_total(b"E" + bytes([progress["height"]]))
                else:
                    # Repair/close have not finished when their event
                    # input is exhausted. Do not display a false 100% there.
                    if progress["phase"] == "Close":
                        unit, completed = "temporal_records", progress["rows"]
                    else:
                        name = {"Repair": "repair_epochs_checked", "Expand": "expanded_epochs"}.get(progress["phase"])
                        completed = progress.get(name) if name else None
                        if completed is None:
                            # Old continuations lack a saved processed-work
                            # counter; occupancy cannot fill in that history.
                            unit, completed = "unknown", 0
                        else:
                            unit = "temporal_epochs"
        elif "rows" in progress:
            completed, total = progress["rows"], input_total(b"input/")
        elif "facts" in progress:
            # One admitted fact can still join many selected lifetimes. The
            # input count is not a completion denominator for that nested work.
            unit, completed = "joined_lifetimes", progress["joined_lifetimes"]
        elif "intervals" in progress:
            unit, completed = "temporal_records", progress["intervals"]
            total = input_total(b"input/")
        self.job.observe({"unit": unit, "completed_units": completed, "total_units": total,
                          "pending_units": None if total is None else total - completed,
                          "read_bytes": state["read_bytes"], "written_bytes": state["written_bytes"]},
                         stage=stage, construction=context)

    def completed_manifest(self) -> Mapping[str, Any]:
        state = self._validate_state(self.job.state["components"].get("assembly"))
        _require(state["phase"] == "complete" and isinstance(state["descriptor"], dict),
                 "native construction is not complete")
        return copy.deepcopy(state["descriptor"])

    def _manifest(self, action: str, **values: Any) -> Mapping[str, Any]:
        return self.native.manifest({"action": action, "scope": list(self._scope("manifest")),
                                     "binding": list(self.binding), **values})

    def _component_scope(self, role: str) -> bytes:
        if role in ORDINARY_ROLES:
            return self._scope("ordinary:" + role)
        names = {"owner_reduction": "dictionary_owner", "target_reduction": "dictionary_target",
                 "term_reduction": "dictionary_term", "temporal": "temporal_pages",
                 "source_closure": "source_index", "endpoint_closure": "endpoint",
                 "reference_closure": "references"}
        return self._scope(names[role])

    def _register(self, role: str) -> None:
        self._manifest("register", role=role, component_scope=list(self._component_scope(role)))

    def _next(self, state: dict[str, Any]) -> None:
        state.update(phase=_STAGES[_STAGES.index(state["phase"]) + 1], active=None, collect=None)

    def _start(self, state: dict[str, Any], kind: str, label: str,
               initialization: Mapping[str, Any], *, inputs: Mapping[bytes, tuple[bytes, bytes]] | None = None,
               ordinals: tuple[int, ...] = ()) -> None:
        scope = self._scope(label, *ordinals)
        call = self.native.construct if kind == "construct" else self.native.reduce
        progress = call({"action": "initialize", "scope": list(scope), "binding": list(self.binding),
                         "initialization": dict(initialization)})
        state["active"] = {"kind": kind, "scope": scope.hex(), "progress": progress,
                           "complete": False, "needed": None, "inputs": {}, "leaf_complete": False}
        for prefix, (source_scope, stream) in (inputs or {}).items():
            state["active"]["inputs"][prefix.hex()] = {
                "source_scope": source_scope.hex(), "stream": stream.hex(), "merge": None, "feed": None}

    @staticmethod
    def _required_bytes(required: int, bounds: Mapping[str, Any]) -> None:
        if bounds["max_bytes"] < required <= bounds["byte_limit"]:
            # Feed may have registered its immutable run before discovering
            # this fixed header. That reference/cursor remains valid at COMMIT;
            # no record was consumed and a fresh transaction can admit it.
            raise _BatchFull()

    def _account(self, state: dict[str, Any], result: Any, bounds: Mapping[str, Any]) -> None:
        if result.required_bytes:
            self._required_bytes(result.required_bytes, bounds)
            raise RebuildContractError(
                f"construction transport requires {result.required_bytes} bytes in one execution unit",
                reason="resource_budget", operation="run_read")
        state["read_bytes"] += result.read_bytes
        state["written_bytes"] += result.written_bytes
        state["work_units"] += result.records

    def _normalize(self, state: dict[str, Any], scope: bytes, bounds: Mapping[str, Any]) -> bool:
        """Drain a producer only through native batch sort/duplicate checking."""
        pending = state["normalization"]
        if pending is None:
            row = self.connection.execute(
                "SELECT stream FROM rhx_bulk_output WHERE scope=? ORDER BY seq LIMIT 1", (scope,)).fetchone()
            if row is None:
                return False
            stream = bytes(row[0])
            normalization_scope = self._scope("normalize", state["normalization_sequence"])
            progress = self.native.reduce({"action": "initialize", "scope": list(normalization_scope),
                "binding": list(self.binding), "initialization": {"kind": "normalize",
                "source_scope": list(scope), "stream": list(stream), "duplicate_policy": duplicate_policy(stream)}})
            state["normalization"] = {"scope": normalization_scope.hex(), "producer": scope.hex(),
                                      "complete": False, "progress": progress}
            state["normalization_sequence"] += 1
            return True
        _require(pending["producer"] == scope.hex(), "normalizer belongs to another suspended producer")
        normalized_scope = bytes.fromhex(pending["scope"])
        drained = self.pump.drain(normalized_scope, catalog_scope=scope,
                                  max_bytes=bounds["max_bytes"], max_rows=bounds["max_rows"])
        if drained["required_bytes"]:
            self._required_bytes(drained["required_bytes"], bounds)
            raise RebuildContractError(
                f"normalized record requires {drained['required_bytes']} bytes in one execution unit",
                reason="resource_budget", operation="run_publish")
        state["written_bytes"] += drained["bytes"]
        state["work_units"] += drained["records"]
        if drained["records"]:
            return True
        if pending["complete"]:
            state["normalization"] = None
            return True
        report = self.native.reduce({"action": "step", "scope": list(normalized_scope),
            "binding": list(self.binding), "budget": self._budget(bounds)})
        pending["complete"] = report["step"]["completed"]
        pending["progress"] = report["state"]
        state["work_units"] += report["step"]["units"]
        return True

    def _drain_packed(self, state: dict[str, Any], scope: bytes, bounds: Mapping[str, Any]) -> bool:
        """Publish an actual native strict run before another producer call.

        Native ownership of the packed-output table is the ordering authority;
        Python neither sorts its records nor assigns a caller-controlled strict
        flag. Unsorted, unpacked outputs still require native Normalize.
        """
        pending = self.connection.execute(
            "SELECT 1 FROM rhx_bulk_packed_output WHERE scope=? LIMIT 1", (scope,)).fetchone()
        if pending is None:
            return False
        drained = self.pump.drain(scope, max_bytes=bounds["max_bytes"], max_rows=bounds["max_rows"])
        if drained["required_bytes"]:
            self._required_bytes(drained["required_bytes"], bounds)
            raise RebuildContractError(
                f"packed native run requires {drained['required_bytes']} bytes in one execution unit",
                reason="resource_budget", operation="run_publish")
        state["written_bytes"] += drained["bytes"]
        state["work_units"] += drained["records"]
        return True

    @staticmethod
    def _budget(bounds: Mapping[str, Any]) -> dict[str, int]:
        # Prelude work (drain/normalization/SQL) consumes the same outer deadline.
        # Refresh immediately at native dispatch, not only before _advance.
        millis = bounds["max_millis"]
        if "deadline_monotonic" in bounds:
            remaining = int((bounds["deadline_monotonic"] - time.monotonic()) * 1000)
            if remaining <= 0 or bounds["should_stop"]():
                raise _BatchFull
            millis = min(millis, max(1, remaining // 2))
        return {"max_units": bounds["max_rows"], "max_millis": millis,
                # One bounded native output queue can remain pending across
                # COMMIT. Do not turn a reduced transport remainder into a new
                # single-native-record limit; later drain uses that remainder.
                "max_output_bytes": bounds["byte_limit"]}

    def _input(self, state: dict[str, Any], prefix: bytes, bounds: Mapping[str, Any]) -> None:
        active = state["active"]
        scope = bytes.fromhex(active["scope"])
        if state["phase"] == "fields" and prefix.startswith(b"prepared/"):
            source, field = active["field"]
            _require(prefix == b"prepared/" + source.to_bytes(8, "big") + field.to_bytes(4, "big"),
                     "native requested a different prepared field")
            result = self.pump.feed_prepared_field(active.get("prepared_feed"), source_id=source, field=field,
                scope=scope, max_bytes=bounds["max_bytes"], max_rows=bounds["max_rows"],
                should_stop=bounds["should_stop"])
            active["prepared_feed"] = result.cursor
            active["readback_input"] = "prepared"
            self._account(state, result, bounds)
            if result.progressed:
                active["needed"] = None
            return
        key = prefix.hex()
        if key not in active["inputs"]:
            feedback = feedback_stream(prefix)
            _require(feedback is not None, "native requested an unbound construction input")
            active["inputs"][key] = {"source_scope": scope.hex(), "stream": feedback.hex(),
                                      "merge": None, "feed": None}
        lane = active["inputs"][key]
        active["readback_input"] = key
        if lane["merge"] is None or not lane["merge"]["done"]:
            source = (lane["source"] if "source" in lane else self.pump.native_source(
                bytes.fromhex(lane["source_scope"]), bytes.fromhex(lane["stream"])))
            result = self.pump.merge_step(lane["merge"], source=source, binding=self.binding,
                pump_id=b"route/" + hashlib.sha256(scope + prefix).digest(),
                duplicate_policy=duplicate_policy(bytes.fromhex(lane["stream"])),
                max_bytes=bounds["max_bytes"], max_rows=bounds["max_rows"],
                max_millis=bounds["max_millis"], should_stop=bounds["should_stop"],
                deadline_monotonic=bounds.get("deadline_monotonic"),
                max_output_bytes=bounds["byte_limit"])
            lane["merge"] = result.cursor
            self._account(state, result, bounds)
            return
        result = self.pump.feed(lane["merge"]["result"], lane["feed"], scope=scope, prefix=prefix,
            max_bytes=bounds["max_bytes"], max_rows=bounds["max_rows"], should_stop=bounds["should_stop"])
        lane["feed"] = result.cursor
        self._account(state, result, bounds)
        if result.progressed or result.complete:
            active["needed"] = None

    def _drive(self, state: dict[str, Any], bounds: Mapping[str, Any], *, temporal: bool = False) -> bool:
        active = state["active"]
        scope = bytes.fromhex(active["scope"])
        if self._drain_packed(state, scope, bounds):
            return False
        if self._normalize(state, scope, bounds):
            return False
        if active["complete"]:
            return True
        if active["needed"] is not None:
            self._input(state, bytes(active["needed"]), bounds)
            return False
        action = "leaf_step" if temporal and not active["leaf_complete"] else "step"
        active["readback_input"] = None
        call = self.native.construct if active["kind"] == "construct" else self.native.reduce
        report = call({"action": action, "scope": list(scope), "binding": list(self.binding),
                       "budget": self._budget(bounds)})
        active["needed"] = report["input_needed"]
        if action == "leaf_step":
            active["progress"] = {"kind": "leaf_admission", "rows": report["rows"], "complete": report["complete"]}
            active["leaf_complete"] = report["complete"]
        else:
            active["progress"] = report["state"]
            active["complete"] = report["step"]["completed"]
        state["work_units"] += report["step"]["units"]
        return False  # Completion is adopted only after the final output drain.

    def _collect(self, state: dict[str, Any], scope: bytes, streams: tuple[bytes, ...],
                 destination: bytes, bounds: Mapping[str, Any]) -> bool:
        saved = state["collect"]
        if saved is None:
            saved = {"index": 0, "cursor": None}
            state["collect"] = saved
        if saved["index"] == len(streams):
            state["collect"] = None
            return True
        stream = streams[saved["index"]]
        result = self.pump.collect_step(saved["cursor"], source_scope=scope, source_stream=stream,
            destination_scope=destination, destination_stream=stream, max_rows=bounds["max_rows"],
            should_stop=bounds["should_stop"])
        saved["cursor"] = result.cursor
        self._account(state, result, bounds)
        if result.complete:
            saved.update(index=saved["index"] + 1, cursor=None)
        return False

    def _advance(self, state: dict[str, Any], bounds: Mapping[str, Any]) -> None:
        phase = state["phase"]
        if phase == "prepare":
            from .native_store_profile import declared_schema
            for sql in declared_schema()["main"]:
                self.connection.execute(sql)
            self.connection.execute(RUN_DDL)
            self.native.construct({"action": "prepare", "first_page": 1})
            self.native.reduce({"action": "prepare"})
            self.pump.install()
            self._manifest("initialize", project_id=self.job.request["source"]["project_id"], cut=self.target_cut)
            self._next(state)
            return
        if phase == "fields":
            self._fields(state, bounds)
            return
        if phase == "json":
            self._json(state, bounds)
            return
        if phase == "temporal_collect":
            inputs = ("lifetimes", "facts")
            saved = state["active"]
            if saved is None:
                saved = {"index": 0}
                state["active"] = saved
            if saved["index"] == len(inputs):
                self.pump.close_collection(self._scope("temporal_inputs"), b"temporal-candidates/")
                self._next(state)
            elif self._collect(state, self._scope(inputs[saved["index"]]),
                               (b"temporal-candidates/",), self._scope("temporal_inputs"), bounds):
                saved["index"] += 1
            return
        if phase == "ordinary_pages":
            self._ordinary(state, bounds)
            return
        if phase == "dictionary_context":
            # Register dictionary maps/reducers before asking native code for
            # the exact DictionaryContext needed to construct temporal pages.
            roles = ORDINARY_ROLES[5:] + ("owner_reduction", "target_reduction", "term_reduction")
            if state["register_index"] < len(roles):
                self._register(roles[state["register_index"]])
                state["register_index"] += 1
            else:
                result = self._manifest("dictionary_context")
                _require(result["components"] == 11, "native dictionary closure is incomplete")
                state["context"] = result["context"]
                state["register_index"] = 0
                self._next(state)
            return
        if phase == "register":
            roles = ORDINARY_ROLES[:5] + ("temporal", "source_closure", "endpoint_closure", "reference_closure")
            if state["register_index"] < len(roles):
                self._register(roles[state["register_index"]])
                state["register_index"] += 1
            else:
                self._next(state)
            return
        if phase in ("native_seal", "native_publish"):
            result = self._manifest("seal" if phase == "native_seal" else "publish")
            _require(result["components_registered"] == len(COMPLETED_ROLES)
                     and result["sealed"] is True and isinstance(result["descriptor"], dict),
                     "native manifest has not closed the complete construction graph")
            if phase == "native_publish":
                _require(result["published"] is True and result["construction_complete"] is True,
                         "native manifest was not durably published")
            state["descriptor"] = result["descriptor"]
            self._next(state)
            return
        if state["active"] is None:
            self._start_fixed(state)
            return
        if self._drive(state, bounds, temporal=phase == "temporal_pages"):
            if phase == "source_index":
                if not self._collect(state, self._scope(phase), (b"references/",), self._scope("references_inputs"), bounds):
                    return
                self.pump.close_collection(self._scope("references_inputs"), b"references/")
            self._next(state)

    def _fields(self, state: dict[str, Any], bounds: Mapping[str, Any]) -> None:
        if state["active"] is None:
            row = self.connection.execute(
                "SELECT source_id,field_no,byte_count,sha256 FROM rebuild_source.rebuild_source_field "
                "WHERE (source_id,field_no)>(?,?) ORDER BY source_id,field_no LIMIT 1",
                state["field_after"]).fetchone()
            if row is None:
                _require(state["fields_done"] == 4 * self.source_count,
                         "completed fields differ from authenticated source inventory")
                self.pump.close_collection(self._scope("facts_inputs"), b"facts/")
                self._next(state)
                return
            source, field, size, digest = row
            self._start(state, "reduce", "field", {"kind": "field", "field": {
                "source": source, "field": field, "raw_bytes": size, "raw_digest": list(_digest(digest)),
                "build": list(self.binding), "casefold": list(self.casefold)}}, ordinals=(source, field))
            state["active"]["field"] = [source, field]
            # Sorted-v2 gram runs are paired with the frozen text frames by the
            # preparation owner. They are globally merged before direct native
            # packing; the field no longer emits occurrence feedback to sort.
            state["active"]["inputs"][b"grams/".hex()] = {
                "source": self.pump.prepared_grams_source(source, field),
                "stream": b"grams/".hex(), "merge": None, "feed": None}
            prepared = self.frozen.connection.execute(
                "SELECT next_segment FROM rebuild_prepare_field WHERE source_id=? AND field=?",
                (source, field)).fetchone()
            _require(prepared is not None, "prepared field closure is absent")
            state["active"]["prepared_segments"] = prepared[0]
            return
        if not self._drive(state, bounds):
            return
        active = state["active"]
        # Each collection has its own durable cursor; a field is released only
        # after both facts and content-edge references reached their catalogs.
        collected = active.setdefault("collected", 0)
        destinations = ((b"facts/", "facts_inputs"), (b"references/", "references_inputs"))
        if collected < len(destinations):
            stream, destination = destinations[collected]
            if self._collect(state, bytes.fromhex(active["scope"]), (stream,), self._scope(destination), bounds):
                active["collected"] += 1
            return
        state["field_after"] = active["field"]
        state["fields_done"] += 1
        state["active"] = None

    def _json(self, state: dict[str, Any], bounds: Mapping[str, Any]) -> None:
        if state["active"] is None:
            row = self.connection.execute(
                "SELECT descriptor_source_id FROM rebuild_source.rebuild_source_group "
                "WHERE descriptor_source_id>? ORDER BY descriptor_source_id LIMIT 1", (state["json_after"],)).fetchone()
            if row is None:
                self._next(state)
                return
            source = row[0]
            self._start(state, "reduce", "json", {"kind": "json", "source_id": source}, ordinals=(source,))
            state["active"]["source"] = source
            return
        if self._drive(state, bounds) and self._collect(state, bytes.fromhex(state["active"]["scope"]),
                (b"references/",), self._scope("references_inputs"), bounds):
            state["json_after"] = state["active"]["source"]
            state["json_done"] += 1
            state["active"] = None

    def _ordinary(self, state: dict[str, Any], bounds: Mapping[str, Any]) -> None:
        if state["ordinary_index"] == len(ORDINARY_ROLES):
            self._next(state)
            return
        if state["active"] is None:
            role = ORDINARY_ROLES[state["ordinary_index"]]
            producer, stream = _ORDINARY_INPUT[role]
            self._start(state, "construct", "ordinary:" + role,
                {"kind": "ordinary", "input_prefix": list(b"input/"), "output_prefix": list(b"out")},
                inputs={b"input/": (self._scope(producer), stream)})
            return
        if self._drive(state, bounds):
            state["ordinary_index"] += 1
            state["active"] = None

    def _start_fixed(self, state: dict[str, Any]) -> None:
        phase = state["phase"]
        # Fixed pipeline, not a caller-configurable DAG. Prefixes are transport
        # namespaces; all their key/value meaning remains in the native owner.
        inputs: dict[bytes, tuple[bytes, bytes]] = {}
        initialization: dict[str, Any]
        kind = "reduce"
        if phase in ("source_index", "selectors", "endpoint"):
            initialization = {"kind": "source" if phase == "source_index" else phase}
        elif phase == "selection_lifetimes":
            initialization = {"kind": "selection", "input_prefix": list(b"input/"),
                "output_prefix": list(b"lifetimes/"), "work_prefix": list(b"selection-work/"), "horizon": self.horizon}
            inputs[b"input/"] = self._scope("selectors"), b"selections/"
        elif phase in ("lifetimes", "facts"):
            initialization = {"kind": "lifetime" if phase == "lifetimes" else "fact",
                              "input_prefix": list(b"input/"), "horizon": self.horizon}
            inputs[b"input/"] = ((self._scope("selection_lifetimes"), b"lifetimes/") if phase == "lifetimes"
                                   else (self._scope("facts_inputs"), b"facts/"))
        elif phase in ("temporal_union", "retained_union"):
            initialization = {"kind": "union", "input_prefix": list(b"input/"),
                              "output_prefix": list(b"union/"),
                              "horizon": self.horizon if phase == "temporal_union" else (1 << 63) - 1}
            inputs[b"input/"] = ((self._scope("temporal_inputs"), b"temporal-candidates/") if phase == "temporal_union"
                                   else (self._scope("facts"), b"retained-candidates/"))
        elif phase == "retained_events":
            initialization = {"kind": "retained_events", "input_prefix": list(b"input/")}
            inputs[b"input/"] = self._scope("retained_union"), b"union/"
        elif phase in ("candidate_discovery", "candidate_resolution"):
            initialization = {"kind": "candidate", "input_prefix": list(b"input/"), "horizon": self.horizon,
                              "context": state["context"] if phase == "candidate_resolution" else None}
            inputs[b"input/"] = ((self._scope("temporal_union"), b"union/") if phase == "candidate_discovery"
                                   else (self._scope("candidate_discovery"), b"candidates/"))
        elif phase.startswith("dictionary_"):
            name = phase.removeprefix("dictionary_")
            _require(name in ("owner", "target", "term"), "unknown native dictionary stage")
            initialization = {"kind": "dictionary", "dictionary_kind": name.title(),
                              "input_prefix": list(b"input/"), "output_prefix": list(b"out")}
            inputs[b"input/"] = self._scope("candidate_discovery"), ("dictionary/" + name + "/").encode()
        elif phase == "temporal_pages":
            kind = "construct"
            initialization = {"kind": "temporal", "context": state["context"],
                              "config": {"leaf_q": 64, "branch_q": 48}, "latest_cut": self.target_cut}
            inputs[b"leaves/"] = self._scope("candidate_resolution"), b"leaves/"
        elif phase == "references":
            initialization = {"kind": "references", "input_prefix": list(b"input/")}
            inputs[b"input/"] = self._scope("references_inputs"), b"references/"
        else:
            raise RebuildContractError("unknown construction graph stage")
        self._start(state, kind, phase, initialization, inputs=inputs)
