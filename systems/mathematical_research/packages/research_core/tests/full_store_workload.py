"""Test-only semantic workload shared by unlike complete Store implementations.

This module owns no database, process, network access, production flag or engine.
The six saves derive from frozen control 384b4aadc. Adapters must execute their
real Store authority/validation/commit path, not implement these operations by
updating an index directly. The original control remains unchanged.

The adapter owns process lifetime and physical representation. A committed
Outcome means durable publication AND availability through ordinary reads at
the returned cut; an accepted queue entry is not that outcome. Independent
source-derived expectations, not the candidate's index, own Oracle values.
"""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import math
import time
from typing import Mapping, Protocol, Sequence


CASES = ("context_create", "context_revision", "assignment_capture",
         "output_capture", "evidence", "evidence_context")
COMMITTED = "committed"
REJECTED = "rejected_before_commit"
UNKNOWN = "indeterminate"
READ_STATES = {"readable", "not_found", "unavailable", "historical_format_gap"}


def _json(value: object) -> bytes:
    # Only test-envelope identity, NOT a replacement for Store canonicalization.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class Operation:
    operation_id: str
    case: str
    logical_time: str
    payload: bytes
    dependencies: tuple[str, ...] = ()

    @classmethod
    def make(cls, operation_id, case, logical_time, payload, dependencies=()):
        if case not in CASES or not operation_id or not logical_time:
            raise ValueError("invalid workload operation")
        return cls(operation_id, case, logical_time, _json(payload), tuple(dependencies))

    @property
    def request_sha256(self) -> str:
        return hashlib.sha256(_json({"operation_id": self.operation_id, "case": self.case,
            "logical_time": self.logical_time, "payload": json.loads(self.payload),
            "dependencies": self.dependencies})).hexdigest()


@dataclass(frozen=True)
class Outcome:
    operation_id: str
    request_sha256: str
    state: str
    # Externally meaningful identities are preserved; physical roots are absent.
    references: tuple[tuple[str, str], ...] = ()
    cut: str | None = None
    reason: str | None = None

    def validate(self, operation: Operation) -> None:
        if (self.operation_id != operation.operation_id
                or self.request_sha256 != operation.request_sha256
                or self.state not in {COMMITTED, REJECTED, UNKNOWN}
                or (self.state == COMMITTED and not self.cut)
                or (self.state != COMMITTED and self.references)
                or len(dict(self.references)) != len(self.references)):
            raise AssertionError("outcome identity/state differs from exact request")


@dataclass(frozen=True)
class ReadRequest:
    request_id: str
    mission_id: str
    caller_scope: str
    mode: str
    selection: bytes
    # None means a fresh committed view; a string is an adapter-local fixed cut.
    cut: str | None = None

    @classmethod
    def make(cls, request_id, mission_id, caller_scope, mode, selection, cut=None):
        if not all((request_id, mission_id, caller_scope)) or mode not in {
                "exact", "capture", "search", "history", "orientation", "checkpoint_summary"}:
            raise ValueError("invalid semantic read")
        return cls(request_id, mission_id, caller_scope, mode, _json(selection), cut)


@dataclass(frozen=True)
class ReadItem:
    key: str
    state: str
    value: bytes | None = None
    artifact: bytes | None = None

    @classmethod
    def make(cls, key, state, value=None, artifact=None):
        if state not in READ_STATES or (state != "readable" and (value is not None or artifact is not None)):
            raise ValueError("invalid classified read outcome")
        return cls(key, state, None if value is None else _json(value), artifact)


@dataclass(frozen=True)
class Observation:
    request_id: str
    mission_id: str
    caller_scope: str
    cut: str
    items: tuple[ReadItem, ...]
    complete: bool


def assert_observation(request: ReadRequest, actual: Observation,
                       expected: Sequence[ReadItem], *, complete: bool = True) -> None:
    """Ordered semantic parity. Expected values come from authenticated sources.

    Exact reads compare complete logical records, including provenance and
    qualifications. Search/history projections retain order, exact identities,
    revision/source references and classified gaps. Do not sort away differences
    or silently omit unsupported items. Adapter-specific cursor/root bytes are
    not part of expected values, but fixed-cut continuity is enforced locally.
    """
    if (actual.request_id != request.request_id or actual.mission_id != request.mission_id
            or actual.caller_scope != request.caller_scope or not actual.cut
            or (request.cut is not None and request.cut != actual.cut)
            or actual.complete != complete or actual.items != tuple(expected)):
        raise AssertionError("semantic read/cut/coverage differs from source oracle")


def literal_search_oracle(ordered_sources: Sequence[tuple[str, str]], query: str) -> tuple[str, ...]:
    """Literal Unicode casefolded-substring truth, independent of any index.

    Inputs are already source-authorized and ordered for the selected fixed cut.
    This does not decide authority, synthesize unknown historical records or
    convert an unreadable source into a negative match.
    """
    if not query:
        raise ValueError("literal query must be nonempty")
    folded = query.casefold()
    return tuple(identity for identity, body in ordered_sources if folded in body.casefold())


def assert_scientific_extension(seed: Seed, actual_document: Mapping,
                                treatment_id: str, expected_treatment: Mapping, *,
                                previous_expected_document: bytes | None = None) -> bytes:
    """Full preserved document, not counts or a candidate-derived expectation.

    expected_treatment is derived from the authored patch and exact acknowledged
    Evidence reference by the scientific owner/oracle, not from candidate search.
    A later cycle supplies this function's preceding expected bytes, never a
    candidate read substituted for the oracle. No physical Store/index identity
    participates in this comparison.
    """
    expected = json.loads(seed.scientific_document if previous_expected_document is None
                          else previous_expected_document)
    if treatment_id in expected["treatments"]:
        raise AssertionError("fixture treatment already exists in source")
    expected["treatments"][treatment_id] = dict(expected_treatment)
    if _json(actual_document) != _json(expected):
        raise AssertionError("scientific Context extension changed preserved meaning")
    return _json(expected)


class StoreAdapter(Protocol):
    """Test integration boundary; not an assertion that a native Store exists.

    start/stop/recovery, original-corpus protection, import and fixture permissions
    stay with the owning staging fixture. submit/read must return promptly with
    a Future, not synchronously hide queueing. Futures are observed, never
    cancelled by the workload. Thread/process/async implementation is unrestricted.
    reconcile cannot infer absence from a search miss; UNKNOWN remains legitimate
    until the exact operation's durable outcome is known.
    """
    def submit(self, operation: Operation) -> Future[Outcome]: ...
    def read(self, request: ReadRequest) -> Future[Observation]: ...
    def reconcile(self, operation: Operation) -> Future[Outcome]: ...


@dataclass(frozen=True)
class Seed:
    mission_id: str
    strategy_handle: str
    scientific_context_id: str
    scientific_revision: int
    scientific_payload_sha256: str
    # Authenticated original document, extracted independently of candidate index.
    scientific_document: bytes


@dataclass(frozen=True)
class SixSaveWorkload:
    seed: Seed
    namespace: str
    base_time: str
    scientific_predecessor: str | None = None

    def identity(self, case):
        return self.namespace + ":" + case

    def dependencies(self, case):
        return {
            "context_revision": (self.identity("context_create"),),
            "evidence": (self.identity("output_capture"),),
            # Order the publications so each cycle has an unambiguous end cut.
            "evidence_context": (self.identity("evidence"),) + (
                (self.scientific_predecessor,) if self.scientific_predecessor else ()),
        }.get(case, ())

    def request(self, case: str, known: Mapping[str, Outcome]) -> Operation:
        if case not in CASES:
            raise ValueError("unknown six-save case")
        dependencies = self.dependencies(case)
        for identity in dependencies:
            if identity not in known or known[identity].state != COMMITTED:
                raise ValueError("dependency has no durable success")
        clock = (datetime.fromisoformat(self.base_time) + timedelta(seconds=CASES.index(case) + 1)).isoformat()
        if case.startswith("context_"):
            payload = {"operation": "record_context", "value": {
                "context_id": "context:" + self.namespace + ".context",
                "subject": "Disposable full-corpus save comparison" + (" revised" if case == "context_revision" else ""),
                "question": "Does the same corpus preserve full save behavior with a compiled index path?",
                "material": [{"id": self.seed.strategy_handle.rsplit("@", 1)[0],
                              "why": "Unchanged exact inherited Strategy."}],
                "known_omissions": ["No provider and no research conclusion."],
                "restricted_uses": ["Disposable fixture only."],
                "restrictions": ["Preserve source corpus unchanged."], "dependencies": []}}
            if case == "context_revision":
                # This operation depends on the successful creation of this exact owner.
                payload["value"]["base_revision"] = 1
        elif case.endswith("_capture"):
            kind = "assignment" if case == "assignment_capture" else "output"
            text = (("Source scope and qualifications remain exact. A conditional statement is not an established theorem. "
                     "Unicode checks retain δ, Ω, é and 🙂. ") * (16 if kind == "assignment" else 64))
            payload = {"operation": "capture_native_material", "value": {
                "observation_id": self.identity(case), "material_kind": kind, "content": text,
                "child_identity": self.namespace + ".child"}}
        else:
            output = known.get(self.identity("output_capture"))
            if output is None or output.state != COMMITTED:
                raise ValueError("Evidence requires exact committed output Capture")
            captured = dict(output.references).get("material_id")
            if not captured:
                raise ValueError("Capture acknowledgment has no exact material identity")
            value = {"evidence_id": "evidence:" + self.namespace + "." + case,
                "capture_scopes": [{"captured_material_id": captured, "artifact_ordinal": 0,
                    "exact_scope": "Complete disposable fixture source; no mathematical conclusion.",
                    "coverage": "complete_artifact"}],
                "interpretation": "Operational comparison preserves exact source and qualifications.",
                "scope": "Disposable native-save comparison only.", "strength": "source",
                "limitations": ["Not research Evidence or a proof."],
                "significance": "Exercise ordinary publication without a provider."}
            if case == "evidence_context":
                revision = self.seed.scientific_revision
                digest = self.seed.scientific_payload_sha256
                if self.scientific_predecessor:
                    # A declared causal chain, not rebasing a submitted request.
                    # Once constructed this request's exact head is immutable.
                    predecessor = dict(known[self.scientific_predecessor].references)
                    if predecessor.get("scientific_context_id") != self.seed.scientific_context_id:
                        raise ValueError("predecessor names a different scientific Context")
                    revision = int(predecessor["scientific_context_revision"])
                    digest = predecessor["scientific_context_payload_sha256"]
                    if revision <= self.seed.scientific_revision or len(digest) != 64:
                        raise ValueError("predecessor has no exact advanced scientific head")
                value["expected_head"] = None
                value["scientific_continuation"] = {"updates": [{
                    "context_id": "context:" + self.seed.scientific_context_id,
                    "expected_head": {"kind": "context", "identity": self.seed.scientific_context_id,
                        "revision": revision, "payload_sha256": digest},
                    "create": None, "patch": {"insert": {self.namespace + ".treatment": {
                        "question": "Does the disposable publication preserve the existing scientific Context?",
                        "account": "This added fixture treatment is not a research result.",
                        "qualifications": ["Original treatments remain unchanged."],
                        "sources": [{"reference": {"source": "this_evidence"}, "selection": None,
                            "roles": ["recognition"], "why": "Exact fixture Evidence only.", "dependency": None}]}},
                        "replace": {}, "remove": [], "exposure_add": [], "exposure_remove": [],
                        "metadata_replace": {}}}], "exposure_required": [{
                            "context_id": self.seed.scientific_context_id,
                            "treatment_id": self.namespace + ".treatment"}]}
            payload = {"operation": "interpret_material", "value": value}
        return Operation.make(self.identity(case), case, clock, payload, dependencies)


@dataclass(frozen=True)
class OfferedSave:
    workload: SixSaveWorkload
    case: str
    release_seconds: float

    @property
    def operation_id(self):
        return self.workload.identity(self.case)


def synthetic_schedule(workloads: Sequence[SixSaveWorkload], *, cycle_seconds: float,
                       case_offsets: Sequence[float]) -> tuple[OfferedSave, ...]:
    """An explicit synthetic offered-load point, never measured Mission demand.

    A supplied workload per cycle carries an independently selected Context head.
    For sustained revisions of one scientific Context, scientific_predecessor
    names the preceding compound publication. Its exact acknowledged head resolves
    before submission, not through a current-head lookup or retry-time rebase.
    Parallel independent cycles can instead name distinct prepared fixture owners.
    Release times are independent of response times; dependencies are additional
    eligibility constraints, reported separately rather than erased from latency.
    """
    if (len(case_offsets) != len(CASES) or not math.isfinite(cycle_seconds) or cycle_seconds < 0
            or any(not math.isfinite(v) or v < 0 for v in case_offsets)
            or len({w.namespace for w in workloads}) != len(workloads)):
        raise ValueError("invalid synthetic offered-load schedule")
    return tuple(sorted((OfferedSave(workload, case, cycle * cycle_seconds + offset)
        for cycle, workload in enumerate(workloads) for case, offset in zip(CASES, case_offsets)),
        key=lambda item: (item.release_seconds, item.operation_id)))


@dataclass(frozen=True)
class SaveMeasurement:
    operation: Operation
    offered_seconds: float
    submitted_seconds: float
    observed_seconds: float
    outcome: Outcome

    @property
    def offered_to_observed_seconds(self):
        return self.observed_seconds - self.offered_seconds

    @property
    def eligibility_and_dispatch_delay_seconds(self):
        return self.submitted_seconds - self.offered_seconds


def drive_saves(adapter: StoreAdapter, schedule: Sequence[OfferedSave], *,
                observation_seconds: float, clock=time.monotonic, sleep=time.sleep):
    """Offer due independent saves without waiting for preceding replies.

    Returns completed measurements and unresolved IDs at the explicit study cut.
    It never retries, cancels, stops a service or treats transport failure as a
    failed write. The owner must reconcile unresolved requests before retry or
    cleanup. Lifecycle/startup and read-stream timing are measured by that owner;
    adapters may issue independent read Futures while this driver is running.
    Clock/sleep injection is solely for provider-free scheduling guards.
    """
    if not math.isfinite(observation_seconds) or observation_seconds <= 0:
        raise ValueError("study interval must be explicit and positive")
    remaining = list(schedule)
    if len({item.operation_id for item in remaining}) != len(remaining):
        raise ValueError("duplicate scheduled operation identity")
    pending, known, completed = {}, {}, []
    started = clock()
    while remaining or pending:
        now = clock() - started
        if now >= observation_seconds:
            break
        for identity, (operation, offered, submitted, future) in tuple(pending.items()):
            now = clock() - started
            if now >= observation_seconds:
                break
            if not future.done():
                continue
            try:
                outcome = future.result()
            except Exception:
                # Exception details may contain payloads; diagnostics retain only
                # exact operation identity and the unresolved semantic outcome.
                outcome = Outcome(identity, operation.request_sha256, UNKNOWN,
                                  reason="transport_or_adapter_failure")
            outcome.validate(operation)
            known[identity] = outcome
            completed.append(SaveMeasurement(operation, offered, submitted, now, outcome))
            del pending[identity]
        for item in tuple(remaining):
            now = clock() - started
            if now >= observation_seconds:
                break
            if item.release_seconds > now or any(
                    dep not in known or known[dep].state != COMMITTED
                    for dep in item.workload.dependencies(item.case)):
                continue
            operation = item.workload.request(item.case, known)
            submitted = clock() - started
            if submitted >= observation_seconds:
                break
            try:
                future = adapter.submit(operation)
            except Exception:
                future = Future()
                future.set_result(Outcome(operation.operation_id, operation.request_sha256, UNKNOWN,
                                          reason="submission_outcome_unknown"))
            pending[item.operation_id] = (operation, item.release_seconds, submitted, future)
            remaining.remove(item)
        if remaining and not pending and not any(
                all(dep in known and known[dep].state == COMMITTED
                    for dep in item.workload.dependencies(item.case))
                for item in remaining):
            # No accepted work can settle another dependency. Future independent
            # arrivals still keep the loop alive, but indeterminate dependencies
            # cannot become committed merely by waiting. Preserve UNKNOWN and
            # unsubmitted identities distinctly; do not retry or infer rejection.
            break
        if remaining or pending:
            sleep(min(0.001, max(0.0, observation_seconds - (clock() - started))))
    # Pending exact requests are retained for reconciliation. An unsubmitted
    # dependent has no write to reconcile, and is reported distinctly.
    return {"measurements": tuple(completed),
            "pending_requests": tuple(value[0] for value in pending.values()),
            "not_submitted": tuple(item.operation_id for item in remaining),
            "unknown_outcomes": tuple(m.operation for m in completed if m.outcome.state == UNKNOWN),
            "load_origin": "synthetic"}


def assert_reconciled(operation: Operation, previous: Outcome, recovered: Outcome) -> None:
    previous.validate(operation)
    recovered.validate(operation)
    if previous.state != UNKNOWN and previous != recovered:
        raise AssertionError("terminal outcome changed during exact reconciliation")
    # UNKNOWN -> UNKNOWN is honest, but proves neither failure nor durability.


@dataclass(frozen=True)
class ResourceSnapshot:
    elapsed_seconds: float
    total_owned_cpu_seconds: float
    resident_bytes: int
    storage_bytes: int
    temporary_bytes: int
    # An engine labels its actual pending work; no compulsory page-retirement metric.
    maintenance: tuple[tuple[str, float], ...]

    def __post_init__(self):
        values = (self.elapsed_seconds, self.total_owned_cpu_seconds, self.resident_bytes,
                  self.storage_bytes, self.temporary_bytes, *(v for _, v in self.maintenance))
        if (any(not math.isfinite(v) or v < 0 for v in values)
                or len(dict(self.maintenance)) != len(self.maintenance)):
            raise ValueError("invalid whole-owned-resource snapshot")


def growth_accounting(before: ResourceSnapshot, after: ResourceSnapshot,
                      after_maintenance: ResourceSnapshot) -> dict:
    """Retain storage and maintenance costs, including negative reclaimed growth.

    Snapshots aggregate ALL candidate-owned processes/storage; process-local RSS
    or Python process_time alone is insufficient for a persistent native service.
    Maintenance may reduce debt but has elapsed/CPU cost; this helper neither
    claims steady state from one interval nor extrapolates a seven-day forecast.
    """
    if not (before.elapsed_seconds <= after.elapsed_seconds <= after_maintenance.elapsed_seconds
            and before.total_owned_cpu_seconds <= after.total_owned_cpu_seconds
            <= after_maintenance.total_owned_cpu_seconds):
        raise ValueError("resource counters are not from one monotonic run")
    return {"write_storage_delta_bytes": after.storage_bytes - before.storage_bytes,
            "settled_storage_delta_bytes": after_maintenance.storage_bytes - before.storage_bytes,
            "write_cpu_seconds": after.total_owned_cpu_seconds - before.total_owned_cpu_seconds,
            "maintenance_cpu_seconds": after_maintenance.total_owned_cpu_seconds - after.total_owned_cpu_seconds,
            "maintenance_wall_seconds": after_maintenance.elapsed_seconds - after.elapsed_seconds,
            "debt_before": before.maintenance, "debt_after_writes": after.maintenance,
            "debt_after_maintenance": after_maintenance.maintenance,
            "temporary_bytes_after_writes": after.temporary_bytes}
