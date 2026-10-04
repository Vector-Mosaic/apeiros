"""Actual Mission/Store adapter for the representation-neutral save workload.

This is fixture plumbing, not a replacement scientific writer. Every submission
uses the normal MissionInterface handler and its complete Store transaction.
The current Python adapter has one writer thread and independent read threads;
that topology is measured, not imposed on future native adapters. It does not
pretend to include Host subprocess startup or provider execution.

Owner stage CPU uses the existing process-wide inclusive timer: concurrent read
CPU can overlap it. writer_thread_cpu_seconds is separately thread-scoped; no
exclusive attribution follows from adding the nested owner stages.

The exact command observer only retains a pre-COMMIT request binding. Success
still requires the owner acknowledgment; uncertainty is reconciled through the
existing authenticated command-result reader without replaying a write. This
in-process fixture ledger is not a crash-durable production request journal.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from unittest.mock import patch

from research_core import mission_interface as mission_module
from research_core import workspace_store as store_module
from research_core.context_revision import (
    issue_context_revision, read_context_revision,
    prepare_scientific_context_update_for_scope,
)
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import (
    CaptureScope, RawCaptureArtifactInput, canonical_raw_capture_id,
    prepare_evidence_meaning, read_evidence_meaning, read_raw_capture,
    read_raw_capture_artifact,
)
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.operation_timing import capture_operation_timing
from research_core.research_model import deep_thaw
from full_store_workload import (
    COMMITTED, UNKNOWN, Operation, Outcome, Observation, ReadItem, ReadRequest, Seed,
)


_active = ContextVar("full_store_fixture_operation", default=None)
_author_time = ContextVar("full_store_fixture_author_time", default=None)
_real_datetime = datetime
_real_host_now = mission_module._host_utc_now

# Closed numeric projection; no exception messages, paths, arguments or values.
# The selected fixture source owns decoding these diagnostic labels.
FAILURE_PHASES = {"owner_call": 1, "outcome_projection": 2, "acknowledgment_delivery": 3}
FAILURE_CLASSES = {"AssertionError": 1, "ValueError": 2, "TypeError": 3,
    "KeyError": 4, "RuntimeError": 5, "WorkspaceIntegrityError": 6,
    "WorkspaceSchemaError": 7, "StaleCommandError": 8, "CommandConflictError": 9,
    "OperationalError": 10, "IntegrityError": 11, "NotImplementedError": 12,
    "AttributeError": 13, "NameError": 14}
FAILURE_OWNERS = {name: ordinal for ordinal, name in enumerate((
    "full_store_adapter.py", "mission_interface.py", "workspace_store.py", "workspace_schema.py",
    "owner_content_access.py", "owner_content_capture.py", "rust_store_profile.py",
    "rust_index_engine_adapter.py", "context_revision.py", "mission_evidence.py",
    "owner_content_index.py", "owner_content_pages.py", "owner_content_storage.py",
    "rust_source_relation_audit.py", "rust_store_temporal_source.py",
    "full_corpus_store_fixture.py", "test_full_corpus_native_store.py"), 1)}


def _failure_detail(error, phase):
    owner = line = 0
    trace = error.__traceback__
    while trace is not None:
        selected = FAILURE_OWNERS.get(Path(trace.tb_frame.f_code.co_filename).name)
        if selected is not None:
            owner, line = selected, trace.tb_lineno
        trace = trace.tb_next
    code = getattr(error, "sqlite_errorcode", 0)
    return {"phase": FAILURE_PHASES[phase], "error_class": FAILURE_CLASSES.get(type(error).__name__, 255),
            "source_owner": owner, "source_line": line,
            "sqlite_errorcode": code if type(code) is int and code >= 0 else 0}


class _LogicalDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        instant = _author_time.get()
        if instant is None:
            return _real_datetime.now(tz)
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)


def _host_now():
    return _author_time.get() or _real_host_now()


def semantic_request(operation):
    payload = json.loads(operation.payload)
    return {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
            "operation": payload["operation"], "input": payload["value"]}


def _cut(project, commit):
    return f"{project}@{int(commit)}"


def _commit(project, cut):
    prefix = project + "@"
    if not isinstance(cut, str) or not cut.startswith(prefix):
        raise ValueError("read cut belongs to a different project")
    value = cut[len(prefix):]
    if not value.isdecimal() or value != str(int(value)):
        raise ValueError("read cut is not a canonical commit")
    return int(value)


@dataclass(frozen=True)
class CommandBinding:
    command_id: str
    actor: str
    request_digest: str
    project_commit: int


class MissionStoreAdapter:
    """One actual bound MissionInterface, with no alternate mutation implementation.

    Enter any ExperimentalStoreProfile outside this adapter and keep it active
    through shutdown. The same adapter works with an ordinary Store. Reads use
    separate ordinary Store connections; no saved label is a completion proof.
    """

    def __init__(self, interface, *, executive_epoch_id, root_thread_id,
                 acknowledgment_hook=None, native_work_scope=None, measurement_observer=None):
        self.interface = interface
        self.store = interface._store
        self.epoch = executive_epoch_id
        self.root_thread_id = root_thread_id
        self.acknowledgment_hook = acknowledgment_hook
        self.native_work_scope = native_work_scope
        self.measurement_observer = measurement_observer
        self._lock = threading.Lock()
        self._requests = {}
        self._futures = {}
        self._bindings = {}
        self._outcomes = {}
        self._measurements = {}
        # Private fixture-only causes, never serialized into results or logs.
        self._errors = {}
        self._stack = ExitStack()
        self._writer = None
        self._readers = None

    def __enter__(self):
        original = store_module.WorkspaceStore._insert_command_result
        adapter = self
        def observe(owner, connection, **kwargs):
            active = _active.get()
            if (active is not None and active[0] is adapter
                    and owner.paths.database.resolve() == adapter.store.paths.database.resolve()):
                binding = CommandBinding(kwargs["command_id"], kwargs["actor"],
                    kwargs["request_digest"], int(kwargs["project_commit_no"]))
                with adapter._lock:
                    previous = adapter._bindings.setdefault(active[1], binding)
                    if previous != binding:
                        raise AssertionError("one fixture request attempted multiple different commands")
            return original(owner, connection, **kwargs)
        self._stack.enter_context(patch.object(store_module.WorkspaceStore, "_insert_command_result", observe))
        original_failure_code = mission_module._semantic_owner_failure_code
        def observe_failure(operation, error):
            active = _active.get()
            if active is not None and active[0] is adapter:
                adapter._remember_error(active[1], error)
            return original_failure_code(operation, error)
        # Semantic handlers legitimately translate some exceptions into owner
        # results. Preserve the cause without changing that production behavior.
        self._stack.enter_context(patch.object(mission_module, "_semantic_owner_failure_code", observe_failure))
        self._stack.enter_context(patch.object(store_module, "datetime", _LogicalDateTime))
        self._stack.enter_context(patch.object(mission_module, "_host_utc_now", _host_now))
        # Preserve the interface clock outside exact workload operations.
        prior_clock = self.interface._clock
        self._stack.enter_context(patch.object(self.interface, "_clock",
            lambda: _author_time.get() or prior_clock()))
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fixture-store-writer")
        self._readers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fixture-store-reader")
        return self

    def __exit__(self, *exc):
        # Never silently cancel accepted work at an observation deadline.
        if self._writer is not None:
            self._writer.shutdown(wait=True, cancel_futures=False)
        if self._readers is not None:
            self._readers.shutdown(wait=True, cancel_futures=False)
        try:
            return self._stack.__exit__(*exc)
        finally:
            self._errors.clear()

    def _remember_error(self, identity, error):
        with self._lock:
            self._errors.setdefault(identity, error)

    def raise_recorded_failure(self):
        """Drain accepted writes, then expose only a sanitized runner cause chain.

        This does not reconcile UNKNOWN, retry a request, or turn an uncertain
        acknowledgment into rejection. The cumulative runner emits source frames
        from this chain, not exception strings or payloads.
        """
        with self._lock:
            futures = tuple(self._futures.items())
        for identity, future in futures:
            try:
                future.result()
            except Exception as error:
                self._remember_error(identity, error)
        with self._lock:
            error = next(iter(self._errors.values()), None)
        if error is not None:
            if isinstance(error, sqlite3.Error):
                # The existing runner retains only exception type and source
                # frames. A bounded opaque fingerprint lets the coordinator
                # match native fixed diagnostic literals without returning the
                # SQLite message, arguments, or research material. It neither
                # classifies an unknown message nor changes the save outcome.
                name = "NativeSqlite_" + hashlib.sha256(str(error).encode("utf-8")).hexdigest()
                failure_type = type(name, (AssertionError,), {})
                raise failure_type("native callback failed; private message fingerprint only") from error
            raise AssertionError("actual Store fixture operation failed; inspect sanitized cause frames") from error

    def submit(self, operation: Operation):
        if self._writer is None:
            raise RuntimeError("adapter is not entered")
        arrival = time.perf_counter()
        with self._lock:
            if operation.operation_id in self._requests:
                if self._requests[operation.operation_id] != operation:
                    raise ValueError("operation identity already binds a different request")
                return self._futures[operation.operation_id]
            self._requests[operation.operation_id] = operation
            future = self._writer.submit(self._execute, operation, arrival)
            self._futures[operation.operation_id] = future
            return future

    def _execute(self, operation, arrival):
        started, cpu = time.perf_counter(), time.thread_time()
        active_token = _active.set((self, operation.operation_id))
        clock_token = _author_time.set(datetime.fromisoformat(operation.logical_time))
        owner_returned = False
        returned = None
        result = None
        phase = "owner_call"
        failure = {"phase": 0, "error_class": 0, "source_owner": 0, "source_line": 0, "sqlite_errorcode": 0}
        native_work = None
        try:
            with (capture_operation_timing() as timing,
                  self.native_work_scope() if self.native_work_scope else nullcontext() as native_work):
                payload = json.loads(operation.payload)
                if payload["operation"] == "capture_native_material":
                    value = payload["value"]
                    result = self.interface.capture_native_material_observation({
                        "observationId": value["observation_id"], "materialKind": value["material_kind"],
                        "content": value["content"], "rootThreadId": self.root_thread_id,
                        "parentThreadId": self.root_thread_id, "childThreadId": value["child_identity"],
                    }, executive_epoch_id=self.epoch)
                    owner_returned = result.get("custody_status") == "store_cas_verified"
                else:
                    result = self.interface.execute_semantic_operation(semantic_request(operation),
                        executive_epoch_id=self.epoch)
                    owner_returned = result.get("status") == "completed"
            returned = time.perf_counter()
            if not owner_returned:
                # A semantic rejection may follow custody or another partial
                # effect in other workloads. This adapter does not generalize
                # absence or a status word into proof of no durable operation.
                outcome = Outcome(operation.operation_id, operation.request_sha256, UNKNOWN,
                                  reason="owner_did_not_acknowledge_complete_save")
                failure.update(phase=FAILURE_PHASES[phase], error_class=254)
            else:
                phase = "outcome_projection"
                binding = self._bindings.get(operation.operation_id)
                if binding is None:
                    raise AssertionError("successful new fixture save has no exact command binding")
                outcome = self._committed(operation, binding.project_commit, result=result)
                if self.acknowledgment_hook is not None:
                    phase = "acknowledgment_delivery"
                    self.acknowledgment_hook(operation, outcome)
        except Exception as error:
            self._remember_error(operation.operation_id, error)
            failure = _failure_detail(error, phase)
            if returned is None:
                returned = time.perf_counter()
            outcome = Outcome(operation.operation_id, operation.request_sha256, UNKNOWN,
                              reason="owner_or_delivery_outcome_requires_reconciliation")
        finally:
            _author_time.reset(clock_token)
            _active.reset(active_token)
        finished = time.perf_counter()
        with self._lock:
            self._outcomes[operation.operation_id] = outcome
            self._measurements[operation.operation_id] = {
                "arrival_monotonic_seconds": arrival, "started_monotonic_seconds": started,
                "owner_returned_monotonic_seconds": returned, "finished_monotonic_seconds": finished,
                "writer_queue_seconds": started - arrival,
                "owner_call_wall_seconds": returned - started,
                "writer_thread_cpu_seconds": time.thread_time() - cpu,
                "outcome_projection_wall_seconds": finished - returned,
                "owner_acknowledged": int(owner_returned),
                "outcome_committed": int(outcome.state == COMMITTED),
                "owner_stage_timings": timing.snapshot(),
                "native_writer_work": native_work.snapshot() if native_work is not None else {},
                "failure": failure,
            }
            measurement = self._measurements[operation.operation_id]
        if self.measurement_observer is not None:
            try:
                # Checkpoint I/O follows the owner timer, but is part of offered
                # burst wall time. Failure does not replace the operation result.
                self.measurement_observer(operation.case, measurement)
            except Exception as error:
                self._remember_error(operation.operation_id, error)
        return outcome

    def _committed(self, operation, commit, *, result=None):
        """Read exact original revisions after reconciliation, never today's heads."""
        value = json.loads(operation.payload)["value"]
        refs = {}
        if operation.case.endswith("_capture"):
            capture_id = canonical_raw_capture_id(project_id=self.store.project_id,
                capture_kind=value["material_kind"], observation_id=value["observation_id"])
            refs["material_id"] = "capture:" + capture_id
        elif operation.case.startswith("context_"):
            refs.update(record_id=value["context_id"], revision="1" if operation.case == "context_create" else "2")
        else:
            refs.update(record_id=value["evidence_id"], revision="1")
            if operation.case == "evidence_context":
                publication = (result or {}).get("result", {}).get("publication")
                if publication is None:
                    # Reconciliation already authenticated this exact command's
                    # actor and full Store request digest. Its original Epoch
                    # need not still be active; do not reauthorize an old write.
                    binding = self._bindings[operation.operation_id]
                    publication = self.store.read_scientific_publication_result(mission_id=self.interface._mission_id,
                        command_id=binding.command_id)
                if publication is None or publication["project_commit"] != commit:
                    raise AssertionError("compound acknowledgment lacks its exact durable receipt")
                refs["evidence_payload_sha256"] = publication["evidence_reference"]["payload_sha256"]
                requested = value["scientific_continuation"]["updates"][0]["context_id"].removeprefix("context:")
                references = publication["context_references"]
                selected = next(item for item in references if item["identity"] == requested)
                refs.update(scientific_context_id=requested,
                    scientific_context_revision=str(selected["revision"]),
                    scientific_context_payload_sha256=selected["payload_sha256"])
        return Outcome(operation.operation_id, operation.request_sha256, COMMITTED,
                       tuple(sorted(refs.items())), _cut(self.store.project_id, commit))

    def reconcile(self, operation):
        if self._readers is None:
            raise RuntimeError("adapter is not entered")
        with self._lock:
            if self._requests.get(operation.operation_id) != operation:
                raise ValueError("reconciliation lacks the exact submitted operation")
        return self._readers.submit(self._reconcile, operation)

    def _reconcile(self, operation):
        binding = self._bindings.get(operation.operation_id)
        if binding is None:
            return Outcome(operation.operation_id, operation.request_sha256, UNKNOWN,
                           reason="no_retained_exact_command_binding")
        with self.store.direct_recovery_read_scope(), self.store.snapshot_connection() as connection:
            replay = self.store._replay_if_present(connection, command_id=binding.command_id,
                actor=binding.actor, request_digest=binding.request_digest)
            if replay is None:
                return Outcome(operation.operation_id, operation.request_sha256, UNKNOWN,
                               reason="exact_command_not_observed_committed")
            if replay.project_commit != binding.project_commit:
                raise AssertionError("durable exact command differs from its captured cut")
            outcome = self._committed(operation, replay.project_commit)
        with self._lock:
            self._outcomes[operation.operation_id] = outcome
        return outcome

    def measurements(self):
        with self._lock:
            return json.loads(json.dumps(self._measurements))

    def read(self, request: ReadRequest):
        if self._readers is None:
            raise RuntimeError("adapter is not entered")
        return self._readers.submit(self._read, request)

    def _read(self, request):
        if request.mission_id != self.interface._mission_id or request.caller_scope != "root":
            raise ValueError("fixture adapter has only its actual bound Mission root authority")
        selection = json.loads(request.selection)
        with self.store.direct_recovery_read_scope():
            metadata = self.store.read_metadata()
            commit = (metadata["current_project_commit"] if request.cut is None
                      else _commit(self.store.project_id, request.cut))
            cut = _cut(self.store.project_id, commit)
            if commit > metadata["current_project_commit"]:
                raise ValueError("read cut lies beyond the held Store view")
            try:
                if request.mode in {"search", "history"}:
                    common = dict(mission_id=request.mission_id, projection_variant="root",
                        kinds=tuple(selection["kinds"]), source_project_commit=commit,
                        revision_scope=selection.get("revision_scope", "current_at_cut"),
                        after=selection.get("after"), page_size=selection.get("page_size", 25))
                    if request.mode == "search":
                        page = self.store.read_owner_content_search_page(**common,
                            fields=tuple(selection["fields"]), query=selection["query"])
                    else:
                        page = self.store.read_owner_content_inventory_page(**common)
                    items = tuple(ReadItem.make(str(index), "readable", deep_thaw(item))
                                  for index, item in enumerate(page["items"]))
                    return Observation(request.request_id, request.mission_id, request.caller_scope,
                                       cut, items, not page["has_more"])
                if request.mode in {"exact", "capture"}:
                    from research_core.owner_content_access import read_authenticated_source
                    reference = selection["reference"]
                    with self.store._connection(read_only=True) as connection:
                        source = read_authenticated_source(connection, project_id=self.store.project_id,
                                                           reference=reference)
                    if source.mission_id != request.mission_id or source.origin_commit > commit:
                        raise ValueError("exact source lies outside the selected Mission/cut")
                    artifact = None
                    if request.mode == "capture":
                        artifact = read_raw_capture_artifact(self.store, cas=EvidenceCAS(self.store.paths),
                            mission_id=request.mission_id, capture_id=reference["identity"],
                            artifact_ordinal=selection.get("artifact_ordinal", 0)).content_bytes
                    item = ReadItem.make(selection.get("key", reference["identity"]), "readable",
                                         deep_thaw(source.document), artifact)
                    return Observation(request.request_id, request.mission_id, request.caller_scope, cut, (item,), True)
                raise NotImplementedError("read family not yet integrated into this adapter")
            except NotImplementedError:
                # No scan/filter fallback and no false success. This includes
                # native old-cut current membership until its endpoint lands.
                item = ReadItem.make("unsupported:" + request.mode, "unavailable")
                return Observation(request.request_id, request.mission_id, request.caller_scope, cut, (item,), False)


class SixSaveOracle:
    """Expected semantic values derive from seed + requests, never candidate index.

    Pure scientific issuers are shared semantic contracts, not alternative saves.
    The original scientific preimage is authenticated before introducing a new
    physical index. All later expected preimages derive from preceding requests.
    """
    def __init__(self, interface, *, epoch, root_thread_id, seed: Seed, scientific):
        self.interface, self.store = interface, interface._store
        self.authority = interface._direct_epoch_authority(epoch)
        self.root_thread_id, self.seed = root_thread_id, seed
        self.scientific = scientific
        self._science = {scientific.payload_digest: scientific}
        self.strategy, _ = interface._resolve_owner_selector({"id": seed.strategy_handle.rsplit("@", 1)[0],
            "revision": int(seed.strategy_handle.rsplit("@", 1)[1])})
        if canonical_json_bytes(scientific.record.document) != seed.scientific_document:
            raise AssertionError("seed scientific document differs from authenticated preimage")

    def verify(self, operation, outcome):
        outcome.validate(operation)
        if outcome.state != COMMITTED:
            raise AssertionError("cannot qualify an unknown or rejected save")
        value = json.loads(operation.payload)["value"]
        references = dict(outcome.references)
        if operation.case.startswith("context_"):
            expected = issue_context_revision(authority=self.authority,
                context_id=value["context_id"].removeprefix("context:"), purpose=value["subject"],
                question=value["question"], indispensable_ground=[{"reference": self.strategy,
                    "why": value["material"][0]["why"]}],
                owner_source_references=[{"reference": self.strategy,
                    "retrieval": value["material"][0]["id"], "provenance": "current owner resolution"}],
                known_omissions=value["known_omissions"], restricted_uses=value["restricted_uses"],
                independence_treatment={"treatment": "ordinary integrated executive judgment; no special independence treatment claimed"},
                restrictions=value["restrictions"], invalidation_conditions=[])
            revision = 1 if operation.case == "context_create" else 2
            actual = read_context_revision(self.store, context_id=expected.document["context_id"], revision=revision)
            if actual.record != expected or actual.revision != revision:
                raise AssertionError("complete topical Context differs from authored meaning")
            if references.get("record_id") != value["context_id"] or references.get("revision") != str(revision):
                raise AssertionError("Context acknowledgment names a different revision")
            return {"kind": "context", "identity": expected.document["context_id"], "revision": revision,
                    "document": deep_thaw(expected.document)}
        if operation.case.endswith("_capture"):
            identity = canonical_raw_capture_id(project_id=self.store.project_id,
                capture_kind=value["material_kind"], observation_id=value["observation_id"])
            descriptor = RawCaptureArtifactInput(role="native_" + value["material_kind"],
                logical_name=value["observation_id"] + "." + value["material_kind"] + ".txt",
                content_bytes=value["content"].encode(), media_type="text/plain", encoding="utf-8").descriptor(0)
            expected = {"capture_id": identity, "project_id": self.store.project_id,
                "mission_id": self.seed.mission_id, "executive_epoch_id": self.authority.executive_epoch_id,
                "capture_kind": value["material_kind"], "observation_id": value["observation_id"],
                "assignment_id": value["child_identity"], "provenance": {
                    "bridge": "native_host_observation", "observation_id": value["observation_id"],
                    "material_kind": value["material_kind"], "root_thread_id": self.root_thread_id,
                    "parent_thread_id": self.root_thread_id, "child_thread_id": value["child_identity"]},
                "completion": None, "artifacts": [descriptor.to_payload()]}
            actual = read_raw_capture(self.store, capture_id=identity)
            if actual.digest_sha256 != hashlib.sha256(canonical_json_bytes(expected)).hexdigest():
                raise AssertionError("full Capture qualification differs from the authored observation")
            if references.get("material_id") != "capture:" + identity:
                raise AssertionError("Capture acknowledgment names different material")
            artifact = read_raw_capture_artifact(self.store, cas=EvidenceCAS(self.store.paths),
                mission_id=self.seed.mission_id, capture_id=identity, artifact_ordinal=0)
            if artifact.content_bytes != value["content"].encode():
                raise AssertionError("Capture raw byte custody differs")
            return {"kind": "capture", "identity": identity, "revision": 0, "document": expected}
        identity = value["evidence_id"].removeprefix("evidence:")
        scopes = [CaptureScope(capture_id=item["captured_material_id"].removeprefix("capture:"),
            artifact_ordinal=item["artifact_ordinal"], exact_scope={"description": item["exact_scope"],
            "coverage": item["coverage"].replace("_", " ")}) for item in value["capture_scopes"]]
        expected = prepare_evidence_meaning(authority=self.authority, evidence_id=identity,
            statement=value["interpretation"], exact_scope=value["scope"], strength=value["strength"],
            semantic_role="source", authority_basis="current executive interpretation of exact preserved capture scopes",
            sources=scopes, non_inferences=("Do not infer beyond the stated interpretation, strength, and limitations.",),
            limitations=value["limitations"], decision_consequence=value["significance"])
        actual = read_evidence_meaning(self.store, evidence_id=identity, revision=1)
        if (actual.evidence != expected.evidence or actual.sources != expected.sources
                or actual.interpreted_inputs != expected.interpreted_inputs):
            raise AssertionError("full Evidence/qualification/source relation differs")
        if references.get("record_id") != value["evidence_id"] or references.get("revision") != "1":
            raise AssertionError("Evidence acknowledgment names a different revision")
        result = {"kind": "evidence", "identity": identity, "revision": 1,
                  "document": deep_thaw(expected.evidence.to_payload())}
        if operation.case == "evidence_context":
            update = value["scientific_continuation"]["updates"][0]
            previous = self._science[update["expected_head"]["payload_sha256"]]
            prepared = prepare_scientific_context_update_for_scope(project_id=self.store.project_id,
                mission_id=self.seed.mission_id, update=update, previous=previous,
                this_evidence_reference={"kind": "evidence", "identity": identity,
                    "revision": 1, "payload_sha256": expected.payload_digest})
            scientific = read_context_revision(self.store, context_id=update["expected_head"]["identity"],
                                               revision=previous.revision + 1)
            if scientific.record != prepared.record:
                raise AssertionError("compound publication changed unmentioned scientific meaning")
            if (references.get("evidence_payload_sha256") != expected.payload_digest
                    or references.get("scientific_context_id") != update["expected_head"]["identity"]
                    or references.get("scientific_context_revision") != str(previous.revision + 1)
                    or references.get("scientific_context_payload_sha256") != prepared.record.digest_sha256):
                raise AssertionError("compound acknowledgment differs from the independent publication meaning")
            # Carry source metadata but replace meaning from the independent
            # prepared value; never use candidate content as the next oracle.
            from dataclasses import replace
            self._science[prepared.record.digest_sha256] = replace(scientific, record=prepared.record)
            result["scientific_document"] = deep_thaw(prepared.record.document)
        return result


def storage_accounting(store):
    """Explicitly classify storage; physical free space is not live payload.

    Legacy pages remain genuinely required by this experimental historical
    reader, not yet removable control debris. No native accumulation forecast
    follows from one disposable introduction or from database file size.
    """
    with store.direct_recovery_read_scope(), store.snapshot_connection() as connection:
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        legacy = int(connection.execute("SELECT COALESCE(SUM(length(node_digest)+length(node_kind)+length(node_json)),0) FROM owner_content_index_node").fetchone()[0])
        native_pages = native_blobs = native_refs = native_meta = witness = 0
        if "rhx_index_pages" in names:
            native_pages = int(connection.execute("SELECT COALESCE(SUM(length(body)),0) FROM rhx_index_pages").fetchone()[0])
            native_blobs = int(connection.execute("SELECT COALESCE(SUM(length(digest)+length(body)),0) FROM rhx_index_blobs").fetchone()[0])
            native_refs = int(connection.execute("SELECT COALESCE(SUM(length(digest)+length(CAST(refs AS TEXT))),0) FROM rhx_index_blob_refs").fetchone()[0])
            native_meta = int(connection.execute("SELECT COALESCE(SUM(length(manifest)),0) FROM rhx_index_meta").fetchone()[0])
            witness = int(connection.execute("SELECT COALESCE(SUM(length(witness_json)+length(witness_sha256)),0) FROM rhx_store_profile").fetchone()[0])
        page_bytes = int(connection.execute("PRAGMA page_size").fetchone()[0])
        free = int(connection.execute("PRAGMA freelist_count").fetchone()[0]) * page_bytes
    database = Path(store.paths.database)
    wal = Path(str(database) + "-wal")
    return {"database_file_bytes": database.stat().st_size, "wal_file_bytes": wal.stat().st_size if wal.exists() else 0,
            "sqlite_free_page_bytes": free, "legacy_index_payload_bytes_still_required": legacy,
            "native_live_page_payload_bytes": native_pages, "native_live_blob_payload_bytes": native_blobs,
            "native_live_reference_payload_bytes": native_refs,
            "native_live_manifest_payload_bytes": native_meta, "experimental_witness_payload_bytes": witness}
