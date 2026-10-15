"""Restartable six-save comparison of already prepared staging derivatives.

This fixture never copies, imports, converts, rebinds or deletes a database. The
staging owner supplies separate writable arms and a sealed descriptor after
their legitimate writer/Epoch preparation. The original source and rebuilt base
must also be mounted read-only by the native job; path checks are not a sandbox.

SIGTERM/SIGINT stop before the next ordinary atomic save. A save is NOT internally
resumable: its practical duration must be admitted before dispatch. The journal
preserves completed operations and exact pre-COMMIT command bindings. Unknown
commands are reconciled, never replayed; a lost timer stays missing. A separate
fresh process runs cold-read. No corpus audit, Host queue or provider is exercised.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
import stat
import sys
import threading
import time
from unittest.mock import patch
import uuid

TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parent)]

from research_core.context_revision import read_context_revision
from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
from research_core.mission_interface import MissionInterface
from research_core import workspace_store as store_module
from full_store_adapter import CommandBinding, MissionStoreAdapter, SixSaveOracle, _active
from full_store_workload import CASES, COMMITTED, Operation, Outcome, ReadRequest, Seed, SixSaveWorkload

SCHEMA = "rhx.retained_store_comparison.v1"
ARMS = ("serial", "native_store")
LIMITS = {
    "independent_full_corpus_integrity": False,
    "host_goal_queue_exercised": False,
    "provider_or_host_process_startup_exercised": False,
    "sustained_or_burst_capacity_established": False,
    "ordinary_save_internally_resumable": False,
    "cold_read_means_new_process_not_empty_os_page_cache": True,
    "storage_is_endpoint_files_not_exhaustive_or_peak": True,
    "process_cpu_includes_fixture_and_observation": True,
    "save_owner_timer_includes_durable_precommit_fixture_journal": True,
    "native_writer_phase_timings_are_inclusive_not_additive": True,
    "native_writer_diagnostics_do_not_determine_durable_outcome": True,
    "fresh_process_queries_follow_exact_reconciliation_and_oracle_reads": True,
    "production_speedup_established": False,
}


def digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _sha(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def ordinary_path(value, *, directory=False, writable=None):
    path = Path(value)
    if not path.is_absolute() or path != path.resolve(strict=True):
        raise ValueError("path is not canonical absolute storage")
    for selected in (path, *path.parents):
        info = selected.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("path traverses a link or reparse point")
    info = path.stat()
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("path has wrong kind")
    if not directory and info.st_nlink != 1:
        raise ValueError("file is not single-link")
    if writable is not None and bool(info.st_mode & 0o222) != writable:
        raise ValueError("file write protection differs")
    return path


def identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def read_json(path, *, maximum=16 * 1024 * 1024):
    selected = ordinary_path(path)
    if selected.stat().st_size > maximum:
        raise ValueError("bounded JSON input exceeded")
    return loads_strict_json_bytes(selected.read_bytes())


def durable_json(path, value):
    """One small checkpoint, atomically replaced with file and parent fsync."""
    encoded = canonical_json_bytes(value)
    if len(encoded) > 16 * 1024 * 1024:
        raise ValueError("comparison checkpoint exceeded its bound")
    parent = ordinary_path(Path(path).parent, directory=True)
    if Path(path).exists() or Path(path).is_symlink():
        ordinary_path(path)
    temporary = parent / (Path(path).name + ".next." + uuid.uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    directory = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def process_identity():
    # Linux staging process identity, not PID alone after a reboot/reuse.
    fields = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
    return {"boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "pid": os.getpid(), "start_ticks": int(fields[19])}


def file_observation(database):
    result = {}
    for label, suffix in (("database", ""), ("wal", "-wal"), ("shm", "-shm"), ("journal", "-journal")):
        path = Path(str(database) + suffix)
        if not path.exists():
            result[label] = {"present": False, "file_bytes": 0, "allocated_bytes": 0}
            continue
        info = ordinary_path(path).stat()
        result[label] = {"present": True, "file_bytes": info.st_size,
                         "allocated_bytes": info.st_blocks * 512}
    return result


def protected_observation(spec):
    result = []
    for item in spec["protected_databases"]:
        path = ordinary_path(item["path"], writable=False)
        info = path.stat()
        observed = {"identity": identity(path), "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
                    "mode": stat.S_IMODE(info.st_mode)}
        if observed != {key: item[key] for key in observed}:
            raise ValueError("protected original identity or protection changed")
        result.append(observed)
    return result


def validate_descriptor(spec, *, _continuation_depth=0, _descendant_run_ids=()):
    fields = {"schema", "run_id", "state_root", "authority_root", "project_id", "mission_id",
              "root_thread_id", "namespace", "base_time", "source_binding", "seed",
              "protected_databases", "arms"}
    if (not isinstance(spec, dict) or set(spec) not in (fields, fields | {"continuation"}) or spec["schema"] != SCHEMA
            or not re.fullmatch(r"[0-9a-f]{32}", spec["run_id"]) or set(spec["arms"]) != set(ARMS)):
        raise ValueError("comparison descriptor shape differs")
    if _continuation_depth > 16:
        raise ValueError("comparison continuation chain exceeds its bounded admission")
    if spec["run_id"] in _descendant_run_ids:
        raise ValueError("comparison continuation reused an ancestor workload")
    prior = None
    if "continuation" in spec:
        prior, completed = _completed_previous(spec["continuation"], depth=_continuation_depth + 1,
            descendant_run_ids=(*_descendant_run_ids, spec["run_id"]))
        inherited = ("authority_root", "project_id", "mission_id", "root_thread_id",
                     "source_binding", "protected_databases")
        if (any(spec[key] != prior[key] for key in inherited)
                or spec["run_id"] == prior["run_id"]
                or spec["namespace"] != "rh.retained." + spec["run_id"]
                or spec["namespace"] == prior["namespace"]
                or datetime.fromisoformat(spec["base_time"]) <= max(
                    datetime.fromisoformat(item["request"]["logical_time"])
                    for item in completed["arms"]["serial"]["operations"].values())):
            raise ValueError("continuation changed inherited scope or reused its workload")
        new_state, old_state = Path(spec["state_root"]), Path(prior["state_root"])
        if new_state == old_state or new_state in old_state.parents or old_state in new_state.parents:
            raise ValueError("continuation state overlaps the retained previous run")
        for arm in ARMS:
            previous = prior["arms"][arm]
            if spec["arms"][arm] != {**previous, "starting_commit": previous["starting_commit"] + len(CASES)}:
                raise ValueError("continuation endpoint differs from the completed exact saves")
            last = completed["arms"][arm]["operations"][prior["namespace"] + ":evidence_context"]
            references = dict(load_outcome(last["outcome"]).references)
            if (spec["seed"]["mission_id"] != prior["seed"]["mission_id"]
                    or spec["seed"]["strategy_handle"] != prior["seed"]["strategy_handle"]
                    or spec["seed"]["scientific_context_id"] != prior["seed"]["scientific_context_id"]
                    or references.get("scientific_context_id") != spec["seed"]["scientific_context_id"]
                    or references.get("scientific_context_revision") != str(spec["seed"]["scientific_revision"])
                    or references.get("scientific_context_payload_sha256") != spec["seed"]["scientific_payload_sha256"]):
                raise ValueError("continuation Seed is not the previous exact scientific outcome")
    datetime.fromisoformat(spec["base_time"])
    if datetime.fromisoformat(spec["base_time"]).tzinfo is None:
        raise ValueError("comparison clock must have an explicit offset")
    if any(not isinstance(spec[name], str) or not spec[name] for name in
           ("project_id", "mission_id", "root_thread_id", "namespace")):
        raise ValueError("comparison scope is missing")
    source = spec["source_binding"]
    if (set(source) != {"request_sha256", "completion_sha256", "source_database_sha256",
                       "source_manifest_sha256", "source_project_commit"}
            or any(not _sha(source[key]) for key in source if key.endswith("sha256"))
            or type(source["source_project_commit"]) is not int or source["source_project_commit"] < 1):
        raise ValueError("same-source binding differs")
    seed = spec["seed"]
    if (set(seed) != {"mission_id", "strategy_handle", "scientific_context_id", "scientific_revision",
                     "scientific_payload_sha256", "scientific_document"}
            or seed["mission_id"] != spec["mission_id"]
            or not _sha(seed["scientific_payload_sha256"])
            or digest(seed["scientific_document"]) != seed["scientific_payload_sha256"]):
        raise ValueError("scientific source seed differs")
    roots = [ordinary_path(spec["state_root"], directory=True)]
    ordinary_path(spec["authority_root"], directory=True)
    databases = []
    inherited = []
    for arm in ARMS:
        item = spec["arms"][arm]
        if (set(item) != {"workspace_root", "root_identity", "database_identity", "epoch_id",
                          "starting_commit", "preparation_receipt", "preparation_sha256"}
                or type(item["starting_commit"]) is not int or item["starting_commit"] < 1
                or not _sha(item["preparation_sha256"])):
            raise ValueError("prepared arm descriptor differs")
        root = ordinary_path(item["workspace_root"], directory=True)
        database = ordinary_path(root / "workspace.sqlite3", writable=True)
        if identity(database) != item["database_identity"]:
            raise ValueError("prepared database incarnation differs")
        receipt_path = ordinary_path(item["preparation_receipt"], writable=False)
        receipt_bytes = receipt_path.read_bytes()
        if len(receipt_bytes) > 1024 * 1024 or hashlib.sha256(receipt_bytes).hexdigest() != item["preparation_sha256"]:
            raise ValueError("prepared arm receipt digest differs")
        receipt = loads_strict_json_bytes(receipt_bytes)
        # The preparation owner retains full copy/rebind/authority evidence.
        # This selected summary binds its ready endpoint without replaying it.
        if prior is None and (receipt.get("schema") != "rhx.retained_comparison_controls.v1"
                or receipt.get("status") != "complete" or receipt.get("prepared") is not True
                or receipt.get("run_id") != spec["run_id"] or receipt.get("seed") != seed
                or receipt.get("project_id") != spec["project_id"]
                or receipt.get("mission_id") != spec["mission_id"]
                or receipt.get("source_binding") != source
                or receipt.get("arm") != arm
                or receipt.get("controls") != {key: spec[key] for key in ("base_time", "root_thread_id")}
                or receipt.get("target") != {key: item[key] for key in
                    ("workspace_root", "root_identity", "database_identity", "epoch_id", "starting_commit")}):
            raise ValueError("prepared arm evidence does not bind this endpoint")
        terminal = receipt.get("inherited_terminal")
        if (not isinstance(terminal, dict) or set(terminal) != {"executive_epoch_id", "event_kind", "row_digest"}
                or terminal["event_kind"] not in {"checkpointed", "failed_before_checkpoint"}
                or not _sha(terminal["row_digest"])):
            raise ValueError("prepared arm lacks its inherited terminal Epoch binding")
        inherited.append(terminal)
        roots.append(root)
        databases.append(database)
    if inherited[0] != inherited[1]:
        raise ValueError("arms did not inherit the same pre-existing terminal Epoch")
    if spec["arms"]["serial"]["epoch_id"] != spec["arms"]["native_store"]["epoch_id"]:
        raise ValueError("arms must share the same deterministic Epoch identity")
    if len(spec["protected_databases"]) < 2:
        raise ValueError("both protected source and rebuilt original are required")
    for protected in spec["protected_databases"]:
        roots.append(ordinary_path(protected["path"]).parent)
    for offset, left in enumerate(roots):
        for right in roots[offset + 1:]:
            if left == right or left in right.parents or right in left.parents:
                raise ValueError("comparison mutable/protected roots overlap")
    if len({tuple(identity(path)) for path in databases}) != 2:
        raise ValueError("comparison arms alias one database")
    protected_observation(spec)
    return spec


def _completed_previous(binding, *, depth=0, descendant_run_ids=()):
    """Read retained completion evidence, never summarize/rewrite the old run."""
    if (not isinstance(binding, dict) or set(binding) != {"previous_descriptor", "previous_descriptor_sha256",
            "previous_result", "previous_result_sha256"}
            or not all(_sha(binding[key]) for key in binding if key.endswith("sha256"))):
        raise ValueError("continuation evidence binding differs")
    descriptor = ordinary_path(binding["previous_descriptor"], writable=False)
    result = ordinary_path(binding["previous_result"])
    for path, key in ((descriptor, "previous_descriptor_sha256"), (result, "previous_result_sha256")):
        if path.stat().st_size > 16 * 1024 * 1024 or hashlib.sha256(path.read_bytes()).hexdigest() != binding[key]:
            raise ValueError("retained previous comparison changed")
    prior = validate_descriptor(read_json(descriptor), _continuation_depth=depth,
                                _descendant_run_ids=descendant_run_ids)
    completed = read_json(result)
    if (result != Path(prior["state_root"]) / "result.json" or completed.get("schema") != SCHEMA
            or completed.get("run_id") != prior["run_id"] or completed.get("descriptor_sha256") != digest(prior)
            or completed.get("status") != "complete" or completed.get("six_save_behavior_passed") is not True
            or completed.get("timing_complete") is not True or set(completed.get("arms", {})) != set(ARMS)):
        raise ValueError("previous comparison lacks complete matching results")
    for arm in ARMS:
        value = read_json(Path(prior["state_root"]) / (arm + ".json"))
        if (value != completed["arms"][arm] or value.get("status") != "complete"
                or value.get("descriptor_sha256") != digest(prior) or value.get("arm") != arm
                or value.get("completed_saves") != len(CASES) or len(value.get("operations", {})) != len(CASES)
                or set(value.get("semantic_sha256", {})) != set(CASES)
                or not value.get("cold_process") or value.get("cold_process") == value.get("save_process")):
            raise ValueError("previous arm is not its retained completed cold comparison")
        for index, case in enumerate(CASES, 1):
            item = value["operations"].get(prior["namespace"] + ":" + case, {})
            if (item.get("stage") != "committed" or item.get("semantic_oracle_passed") is not True
                    or item.get("semantic_sha256") != value["semantic_sha256"][case]
                    or not _sha(item.get("semantic_sha256"))
                    or (item.get("measurement") or {}).get("outcome_committed") != 1
                    or item.get("command", {}).get("project_commit") != prior["arms"][arm]["starting_commit"] + index):
                raise ValueError("previous save evidence differs")
            request = item["request"]
            operation = Operation.make(request["operation_id"], request["case"], request["logical_time"],
                                       request["payload"], request["dependencies"])
            outcome = load_outcome(item["outcome"])
            outcome.validate(operation)
            if (operation_json(operation) != request or operation.operation_id != prior["namespace"] + ":" + case
                    or operation.case != case or outcome.state != COMMITTED
                    or outcome.cut != prior["project_id"] + "@" + str(prior["arms"][arm]["starting_commit"] + index)):
                raise ValueError("previous exact request/outcome differs")
        for name in ("queries", "fresh_process_queries_after_reconciliation"):
            query = value.get(name, {})
            if (set(query) != {"current", "retained", "held_current", "held_retained_excludes_later"}
                    or any(row.get("passed") is not True for row in query.values())):
                raise ValueError("previous query quartet is incomplete")
    if completed["arms"]["serial"]["semantic_sha256"] != completed["arms"]["native_store"]["semantic_sha256"]:
        raise ValueError("previous arms differ in semantic meaning")
    return prior, completed


def prepare_continuation(request):
    """Admit another six saves on the exact completed pair, with no control writes.

    The prior compound acknowledgment selects the new scientific Seed. It is
    independently rederived and authenticated on both arms before publication;
    the operator never silently rebases a request on an observed newer head.
    Existing copy/control receipts and previous journals remain untouched.
    """
    if not isinstance(request, dict) or "state_root" not in request:
        raise ValueError("continuation request differs")
    state = ordinary_path(request["state_root"], directory=True)
    with arm_lock(state, "continuation"):
        return _prepare_continuation_locked(request)


def _prepare_continuation_locked(request):
    fields = {"schema", "run_id", "state_root", "base_time", "previous_descriptor",
              "previous_descriptor_sha256", "previous_result", "previous_result_sha256"}
    if (set(request) != fields or request["schema"] != "rhx.retained_comparison_continuation_request.v1"
            or not re.fullmatch(r"[0-9a-f]{32}", request["run_id"])):
        raise ValueError("continuation request differs")
    instant = datetime.fromisoformat(request["base_time"])
    if instant.tzinfo is None:
        raise ValueError("continuation clock requires an explicit offset")
    state = ordinary_path(request["state_root"], directory=True)
    result_path, descriptor_path = state / "continuation.json", state / "comparison-descriptor.json"
    if result_path.exists():
        previous = read_json(result_path)
        if (previous.get("request_sha256") != digest(request) or previous.get("status") != "complete"
                or hashlib.sha256(ordinary_path(descriptor_path, writable=False).read_bytes()).hexdigest()
                   != previous.get("descriptor_sha256")):
            raise ValueError("retained continuation admission differs; reconcile without replacement")
        return previous
    if descriptor_path.exists() or any((state / (arm + ".json")).exists() for arm in ARMS):
        raise ValueError("continuation state already has work; reconcile without replacement")
    binding = {key: request[key] for key in fields if key.startswith("previous_")}
    prior, completed = _completed_previous(binding)
    spec = json.loads(canonical_json_bytes(prior))
    spec.update(run_id=request["run_id"], state_root=str(state), base_time=request["base_time"],
                namespace="rh.retained." + request["run_id"], continuation=binding)
    seeds, endpoints = {}, {}
    with ExitStack() as locks:
        for arm in sorted(ARMS):
            locks.enter_context(arm_lock(prior["state_root"], arm, existing_read_only=True))
        # Reobserve after the previous run's durable operation leases are held.
        prior, completed = _completed_previous(binding)
        seed, _workload = seed_workload(prior)
        for arm in ARMS:
            interface = open_arm(prior, arm)
            metadata = dict(interface._store.read_metadata())
            expected_commit = prior["arms"][arm]["starting_commit"] + len(CASES)
            if metadata["current_project_commit"] != expected_commit:
                raise ValueError("previous derivative advanced beyond its admitted exact endpoint")
            epoch = interface.current_epoch()
            if (epoch["state"] != "open" or epoch["entry"]["state"] != "bound"
                    or epoch["entry"]["executive_epoch_id"] != prior["arms"][arm]["epoch_id"]
                    or epoch["entry"]["goal_thread_id"] != prior["root_thread_id"]):
                raise ValueError("continuation lost its existing bound Epoch/root authority")
            item = completed["arms"][arm]["operations"][prior["namespace"] + ":evidence_context"]
            saved = item["request"]
            operation = Operation.make(saved["operation_id"], saved["case"], saved["logical_time"], saved["payload"], saved["dependencies"])
            expected = _oracle(prior, arm, interface, seed).verify(operation, load_outcome(item["outcome"]))
            if digest(expected) != item["semantic_sha256"]:
                raise AssertionError("prior compound publication changed its independently derived meaning")
            scientific = read_context_revision(interface._store, context_id=seed.scientific_context_id)
            references = dict(load_outcome(item["outcome"]).references)
            if (references.get("scientific_context_revision") != str(scientific.revision)
                    or references.get("scientific_context_payload_sha256") != scientific.payload_digest
                    or canonical_json_bytes(expected["scientific_document"]) != canonical_json_bytes(scientific.record.document)):
                raise ValueError("current scientific head is not the prior exact compound outcome")
            seeds[arm] = {**prior["seed"], "scientific_revision": scientific.revision,
                          "scientific_payload_sha256": scientific.payload_digest,
                          "scientific_document": expected["scientific_document"]}
            endpoints[arm] = {key: metadata[key] for key in
                              ("current_project_commit", "current_root_digest", "transition_head_digest")}
            if dict(interface._store.read_metadata()) != metadata:
                raise ValueError("continuation endpoint changed during admission")
            spec["arms"][arm] = {**prior["arms"][arm], "starting_commit": expected_commit}
        if seeds["serial"] != seeds["native_store"]:
            raise AssertionError("same-history derivatives disagree on the new scientific Seed")
        spec["seed"] = seeds["serial"]
        validate_descriptor(spec)
        durable_json(descriptor_path, spec)
        descriptor_path.chmod(0o400)
        result = {"schema": "rhx.retained_comparison_continuation.v1", "status": "complete", "prepared": True,
                  "run_id": request["run_id"], "request_sha256": digest(request),
                  "descriptor_path": str(descriptor_path), "descriptor_sha256": digest(spec),
                  "endpoints": endpoints, "database_writes": 0, "control_writes": 0}
        durable_json(result_path, result)
        return result


@contextmanager
def arm_lock(state_root, arm, *, existing_read_only=False):
    import fcntl
    path = Path(state_root) / (arm + ".lock")
    flags = os.O_RDONLY if existing_read_only else os.O_RDWR | os.O_CREAT
    descriptor = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode) or os.fstat(descriptor).st_nlink != 1:
            raise ValueError("comparison lease has unsafe physical identity")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)  # Persistent lease pathname is never deleted.


def operation_json(operation):
    return {"operation_id": operation.operation_id, "case": operation.case,
            "logical_time": operation.logical_time, "payload": json.loads(operation.payload),
            "dependencies": list(operation.dependencies), "request_sha256": operation.request_sha256}


def load_outcome(value):
    return Outcome(**{**value, "references": tuple(tuple(row) for row in value["references"])})


class Journal:
    def __init__(self, state_root, arm, spec):
        self.path = Path(state_root) / (arm + ".json")
        self.lock = threading.RLock()
        binding = digest(spec)
        if self.path.exists():
            self.value = read_json(self.path)
            if (self.value.get("schema") != SCHEMA or self.value.get("descriptor_sha256") != binding
                    or self.value.get("arm") != arm):
                raise ValueError("saved comparison belongs to different inputs")
        else:
            self.value = {"schema": SCHEMA, "descriptor_sha256": binding, "run_id": spec["run_id"],
                          "arm": arm, "status": "ready", "operations": {}, "total_saves": len(CASES),
                          "completed_saves": 0, "limitations": LIMITS}
            self.flush()

    def flush(self):
        with self.lock:
            self.value["observed_unix_ns"] = time.time_ns()
            durable_json(self.path, self.value)

    def prepare(self, operation):
        with self.lock:
            value = self.value["operations"].setdefault(operation.operation_id,
                {"request": operation_json(operation), "stage": "prepared"})
            if value["request"] != operation_json(operation):
                raise ValueError("saved operation binds a different exact request")
            self.flush()
            return value

    def dispatched(self, operation):
        with self.lock:
            item = self.value["operations"][operation.operation_id]
            if item["stage"] != "prepared":
                raise ValueError("only a proven unsubmitted request may dispatch")
            item["stage"] = "dispatched"
            item["dispatch_process"] = process_identity()
            self.value.update(status="running", active_case=operation.case)
            self.flush()

    def command(self, operation_id, binding):
        with self.lock:
            item = self.value["operations"][operation_id]
            if item["stage"] != "dispatched":
                raise ValueError("command does not have a durable dispatch intent")
            encoded = asdict(binding)
            if "command" in item and item["command"] != encoded:
                raise ValueError("request attempted a different command binding")
            item["command"] = encoded
            self.flush()  # Failure here aborts before the owner's SQL insertion.

    def outcome(self, operation, outcome, measurement=None, *, recovered=False):
        outcome.validate(operation)
        with self.lock:
            item = self.value["operations"][operation.operation_id]
            if outcome.state == COMMITTED and "command" not in item:
                raise ValueError("durable result has no retained exact command")
            item.update(outcome=asdict(outcome), stage="committed" if outcome.state == COMMITTED else "unknown",
                        recovered=recovered, measurement=measurement)
            self.value["completed_saves"] = sum(row["stage"] == "committed" for row in self.value["operations"].values())
            self.flush()


class DurableAdapter(MissionStoreAdapter):
    def __init__(self, *args, journal, **kwargs):
        super().__init__(*args, **kwargs)
        self.journal = journal
        self.binding_checkpoint_seconds = {}

    def __enter__(self):
        super().__enter__()
        original = store_module.WorkspaceStore._insert_command_result
        def retain(owner, connection, **kwargs):
            active = _active.get()
            if (active is not None and active[0] is self
                    and owner.paths.database.resolve() == self.store.paths.database.resolve()):
                started = time.perf_counter()
                self.journal.command(active[1], CommandBinding(kwargs["command_id"], kwargs["actor"],
                    kwargs["request_digest"], int(kwargs["project_commit_no"])))
                self.binding_checkpoint_seconds[active[1]] = time.perf_counter() - started
            return original(owner, connection, **kwargs)
        self._stack.enter_context(patch.object(store_module.WorkspaceStore, "_insert_command_result", retain))
        return self

    def restore(self, operation, command):
        """Restore only reconciliation inputs, never a queued/replayed write."""
        with self._lock:
            if operation.operation_id in self._requests:
                if (self._requests[operation.operation_id] != operation
                        or self._bindings.get(operation.operation_id) != CommandBinding(**command)):
                    raise ValueError("restored request differs from the existing exact binding")
                return
            self._requests[operation.operation_id] = operation
            self._bindings[operation.operation_id] = CommandBinding(**command)


def reconcile_saved(adapter, journal, operation, item):
    if "command" not in item:
        journal.value.update(status="needs_reconciliation", active_case=operation.case,
                             blocker="dispatched_request_has_no_retained_command")
        journal.flush()
        return None
    adapter.restore(operation, item["command"])
    recovered = adapter.reconcile(operation).result()
    if recovered.state != COMMITTED:
        journal.outcome(operation, recovered, item.get("measurement"), recovered=True)
        journal.value.update(status="needs_reconciliation", blocker="exact_command_not_observed_committed")
        journal.flush()
        return None
    if item.get("outcome") and load_outcome(item["outcome"]).state == COMMITTED:
        if recovered != load_outcome(item["outcome"]):
            raise AssertionError("retained committed outcome changed")
    journal.outcome(operation, recovered, item.get("measurement"), recovered=True)
    return recovered


def safe_failure(error):
    """Types, bounded source frames and existing opaque native fingerprints only."""
    chain, visited = [], set()
    while error is not None and id(error) not in visited and len(chain) < 8:
        visited.add(id(error))
        frames, trace = [], error.__traceback__
        while trace is not None:
            frames.append({"file": Path(trace.tb_frame.f_code.co_filename).name, "line": trace.tb_lineno})
            trace = trace.tb_next
        chain.append({"type": type(error).__name__, "frames": frames[-12:]})
        error = error.__cause__ or error.__context__
    return {"cause_chain": chain, "observed_unix_ns": time.time_ns()}


def retain_adapter_failure(adapter, journal, item):
    try:
        adapter.raise_recorded_failure()
    except Exception as error:
        item["failure_evidence"] = safe_failure(error)
        journal.flush()


def inherited_terminal(interface):
    """An existing terminal row is shared science; never manufacture one per arm."""
    if interface.current_epoch()["state"] != "closed":
        raise ValueError("fixture setup requires a pre-existing closed Epoch before any writes")
    chain = interface._store.read_latest_executive_epoch_events(interface._mission_id)
    if not chain or chain[-1]["event_kind"] not in {"checkpointed", "failed_before_checkpoint"}:
        raise ValueError("inherited terminal Epoch is absent")
    return {key: chain[-1][key] for key in ("executive_epoch_id", "event_kind", "row_digest")}


def seed_workload(spec):
    value = spec["seed"]
    seed = Seed(**{**value, "scientific_document": canonical_json_bytes(value["scientific_document"])})
    return seed, SixSaveWorkload(seed, spec["namespace"], spec["base_time"])


def open_arm(spec, arm):
    item = spec["arms"][arm]
    interface = MissionInterface.open(item["workspace_root"], spec["project_id"], spec["mission_id"],
                                      canonical_repo_root=spec["authority_root"])
    if (interface._store.paths.root_identity != item["root_identity"]
            or identity(interface._store.paths.database) != item["database_identity"]):
        raise ValueError("opened arm differs from prepared physical binding")
    from research_core.native_store_profile import has_profile
    with interface._store.snapshot_connection() as connection:
        if has_profile(connection) != (arm == "native_store"):
            raise ValueError("opened arm has the wrong physical index profile")
    return interface


def prepare_controls(request):
    """Separate disposable fixture setup through real writer/Epoch owners.

    The root-owned request selects an already copied and physically rebound arm,
    its exact copy receipt, its initial cut, and an authenticated source Seed.
    Interrupted setup is retained for explicit reconciliation; never infer that
    a missing response permits another Epoch transition. No import/delete occurs.
    """
    from research_core.mission_frontier import read_mission_strategy_head
    from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
    from full_corpus_store_fixture import logical_clock
    fields = {"schema", "run_id", "arm", "state_root", "authority_root", "goal_root",
              "project_id", "mission_id", "root_thread_id", "base_time", "source_binding",
              "protected_databases", "target", "copy_receipt", "copy_receipt_sha256", "expected_seed",
              "inherited_terminal"}
    if (set(request) != fields or request["schema"] != "rhx.retained_comparison_controls.v1"
            or request["arm"] not in ARMS or not re.fullmatch(r"[0-9a-f]{32}", request["run_id"])
            or not _sha(request["copy_receipt_sha256"])):
        raise ValueError("comparison controls request differs")
    instant = datetime.fromisoformat(request["base_time"])
    if instant.tzinfo is None:
        raise ValueError("comparison clock requires an explicit offset")
    state = ordinary_path(request["state_root"], directory=True)
    goal = ordinary_path(request["goal_root"], directory=True)
    ordinary_path(request["authority_root"], directory=True)
    target = request["target"]
    if set(target) != {"workspace_root", "root_identity", "database_identity", "starting_commit", "root_sha256", "journal_sha256"}:
        raise ValueError("prepared copy endpoint differs")
    workspace = ordinary_path(target["workspace_root"], directory=True)
    database = ordinary_path(workspace / "workspace.sqlite3", writable=True)
    if identity(database) != target["database_identity"]:
        raise ValueError("prepared copy database incarnation changed")
    protected_observation(request)
    roots = [state, goal, workspace, *(Path(item["path"]).parent for item in request["protected_databases"])]
    for offset, left in enumerate(roots):
        if any(left == right or left in right.parents or right in left.parents for right in roots[offset + 1:]):
            raise ValueError("fixture setup roots overlap protected or mutable storage")
    copy_receipt = ordinary_path(request["copy_receipt"], writable=False)
    if copy_receipt.stat().st_size > 1024 * 1024 or hashlib.sha256(copy_receipt.read_bytes()).hexdigest() != request["copy_receipt_sha256"]:
        raise ValueError("prepared copy receipt changed")
    path = state / (request["arm"] + ".controls.json")
    with arm_lock(state, request["arm"]):
        if path.exists():
            previous = read_json(path)
            if previous.get("request_sha256") != digest(request):
                raise ValueError("fixture setup request changed")
            if previous.get("status") == "complete":
                return previous
            raise ValueError("interrupted fixture setup requires exact owner reconciliation; no replay")
        interface = MissionInterface.open(workspace, request["project_id"], request["mission_id"],
                                          canonical_repo_root=request["authority_root"])
        store = interface._store
        metadata = store.read_metadata()
        if (store.paths.root_identity != target["root_identity"]
                or metadata["current_project_commit"] != target["starting_commit"]
                or metadata["current_root_digest"] != target["root_sha256"]
                or metadata["transition_head_digest"] != target["journal_sha256"]):
            raise ValueError("prepared copy no longer has its exact admitted start")
        from research_core.native_store_profile import has_profile
        with store.snapshot_connection() as connection:
            if has_profile(connection) != (request["arm"] == "native_store"):
                raise ValueError("prepared copy has wrong index representation")
        terminal = inherited_terminal(interface)
        if terminal != request["inherited_terminal"]:
            raise ValueError("prepared copy does not share the admitted pre-existing terminal Epoch")
        selected = request["expected_seed"]
        if set(selected) != {"strategy_handle", "strategy_payload_sha256", "scientific_context_id",
                             "scientific_revision", "scientific_payload_sha256"}:
            raise ValueError("authenticated source seed differs")
        strategy = read_mission_strategy_head(store, mission_id=request["mission_id"])
        scientific = read_context_revision(store, context_id=selected["scientific_context_id"],
                                           revision=selected["scientific_revision"])
        if (f"strategy:{strategy.record.document['strategy_id']}@{strategy.revision}" != selected["strategy_handle"]
                or strategy.record.payload_sha256 != selected["strategy_payload_sha256"]
                or scientific.payload_digest != selected["scientific_payload_sha256"]):
            raise AssertionError("prepared copy differs from source-authenticated seed")
        seed = {key: selected[key] for key in ("strategy_handle", "scientific_context_id", "scientific_revision", "scientific_payload_sha256")}
        seed.update(mission_id=request["mission_id"], scientific_document=json.loads(canonical_json_bytes(scientific.record.document)))
        receipt = {"schema": "rhx.retained_comparison_controls.v1", "request_sha256": digest(request),
                   "run_id": request["run_id"], "arm": request["arm"], "status": "preparing",
                   "prepared": False, "source_binding": request["source_binding"], "seed": seed,
                   "project_id": request["project_id"], "mission_id": request["mission_id"],
                   "controls": {key: request[key] for key in ("base_time", "root_thread_id")},
                   "inherited_terminal": terminal,
                   "copy_receipt_sha256": request["copy_receipt_sha256"], "stage": "claim_writer"}
        durable_json(path, receipt)
        with ExitStack() as clocks:
            logical_clock(clocks, request["base_time"])
            interface._clock = lambda: instant
            attestation = attest_current_principal()
            if metadata["current_writer_epoch"] is None:
                store.claim_writer(owner=stable_principal_owner_binding(attestation),
                    creation_basis="test-only retained same-source Store comparison",
                    expected_project_commit=metadata["current_project_commit"],
                    expected_root_digest=metadata["current_root_digest"],
                    expected_canonical_authority_digest=metadata["canonical_authority_digest"],
                    expected_current_epoch=None)
            else:
                store.reissue_writer_lease(attestation)
            receipt["stage"] = "authorize_disposable_epoch"
            durable_json(path, receipt)
            epoch = interface.authorize_executive_epoch_from_owner({
                "expected_cut": interface.host_snapshot()["authorization_cut"]})["executive_epoch_id"]
            receipt.update(stage="bind_disposable_epoch", epoch_id=epoch)
            durable_json(path, receipt)
            interface.bind_executive_epoch_from_owner({"executiveEpochId": epoch,
                "rootThreadId": request["root_thread_id"], "workspaceRoot": str(goal)})
        protected_observation(request)
        metadata = store.read_metadata()
        receipt.update(status="complete", prepared=True, stage="complete", target={
            "workspace_root": str(workspace), "root_identity": store.paths.root_identity,
            "database_identity": identity(database), "epoch_id": epoch,
            "starting_commit": metadata["current_project_commit"]})
        durable_json(path, receipt)
        # The staging coordinator seals this receipt before selecting it into
        # the final root-owned comparison descriptor; do not grant new authority.
        return receipt


def _oracle(spec, arm, interface, seed):
    scientific = read_context_revision(interface._store, context_id=seed.scientific_context_id,
                                       revision=seed.scientific_revision)
    if scientific.payload_digest != seed.scientific_payload_sha256:
        raise AssertionError("source-derived scientific preimage differs")
    return SixSaveOracle(interface, epoch=spec["arms"][arm]["epoch_id"],
                         root_thread_id=spec["root_thread_id"], seed=seed, scientific=scientific)


def timed_queries(adapter, workload, known, expected):
    identity = workload.namespace + ".context"
    base = {"kinds": ["context"], "fields": ["id"], "query": identity, "page_size": 25}
    first = known[workload.identity("context_create")].cut
    requests = [
        ("current", {**base, "revision_scope": "current_at_cut"}, None, (2,)),
        ("retained", {**base, "revision_scope": "retained_history"}, None, (1, 2)),
        ("held_current", base, first, (1,)),
        ("held_retained_excludes_later", {**base, "revision_scope": "retained_history"}, first, (1,)),
    ]
    result = {}
    for label, selection, cut, revisions in requests:
        request = ReadRequest.make(label, workload.seed.mission_id, "root", "search", selection, cut)
        started, cpu = time.perf_counter(), time.process_time()
        actual = adapter.read(request).result()
        measured = {"wall_seconds": time.perf_counter() - started, "process_cpu_seconds": time.process_time() - cpu}
        references = [json.loads(item.value)["reference"] for item in actual.items]
        wanted = [{"kind": "context", "identity": identity, "revision": revision,
                   "payload_sha256": digest(expected["context_create" if revision == 1 else "context_revision"]["document"])}
                  for revision in revisions]
        if not actual.complete or references != wanted or (cut is not None and actual.cut != cut):
            raise AssertionError("public current/retained/held-cut query differs from source oracle")
        result[label] = {**measured, "passed": True, "rows": len(references)}
    return result


def run_arm(spec, arm, *, action, max_new_saves=6, stop=None):
    """Serial bounded operations, not an offered-load or sustained benchmark."""
    if arm not in ARMS or action not in {"saves", "cold-read"} or not 0 <= max_new_saves <= len(CASES):
        raise ValueError("unsupported comparison action")
    stop = stop or threading.Event()
    validate_descriptor(spec)
    with arm_lock(spec["state_root"], arm):
        journal = Journal(spec["state_root"], arm, spec)
        current_process = process_identity()
        if action == "cold-read":
            if (journal.value["status"] not in {"saves_complete", "complete"}
                    or journal.value["completed_saves"] != 6
                    or journal.value.get("save_process") == current_process):
                raise ValueError("cold read requires six saved outcomes and a fresh process")
        session_started, session_cpu = time.perf_counter(), time.process_time()
        started, cpu = session_started, session_cpu
        interface = open_arm(spec, arm)
        open_measurement = {"wall_seconds": time.perf_counter() - started,
                            "process_cpu_seconds": time.process_time() - cpu}
        seed, workload = seed_workload(spec)
        oracle = _oracle(spec, arm, interface, seed)
        database = interface._store.paths.database
        journal.value.setdefault("files_before", file_observation(database))
        known, expected, submitted = {}, {}, 0
        from research_core.native_store import capture_native_work
        with DurableAdapter(interface, executive_epoch_id=spec["arms"][arm]["epoch_id"],
                root_thread_id=spec["root_thread_id"], journal=journal,
                native_work_scope=capture_native_work if arm == "native_store" else None) as adapter:
            for case in CASES:
                operation = workload.request(case, known)
                item = journal.prepare(operation)
                if item["stage"] != "prepared":
                    outcome = reconcile_saved(adapter, journal, operation, item)
                    if outcome is None:
                        return journal.value
                else:
                    if action == "cold-read":
                        raise AssertionError("cold read cannot dispatch a missing save")
                    if stop.is_set() or submitted >= max_new_saves:
                        journal.value.update(status="stopped", active_case=None)
                        journal.flush()
                        return journal.value
                    metadata = interface._store.read_metadata()
                    if metadata["current_project_commit"] != spec["arms"][arm]["starting_commit"] + len(known):
                        raise ValueError("prepared derivative changed outside the exact workload")
                    journal.dispatched(operation)
                    item["files_before"] = file_observation(database)
                    journal.flush()
                    outcome = adapter.submit(operation).result()
                    measurement = adapter.measurements().get(operation.operation_id)
                    if measurement is not None:
                        measurement["included_precommit_fixture_journal_wall_seconds"] = adapter.binding_checkpoint_seconds.get(operation.operation_id)
                        if arm == "native_store":
                            observed = measurement["native_writer_work"]
                            measurement["native_writer_diagnostics_complete"] = (
                                observed.get("stats_snapshots") == 1
                                and observed.get("observation_errors") == 0
                                and observed.get("at_connection_close") == 1
                                and observed.get("connection_in_transaction") == 0
                                and observed.get("staged") == 0
                                and observed.get("apply_calls", 0) > 0
                                and observed.get("successful_finalizations", 0) > 0)
                    journal.outcome(operation, outcome, measurement)
                    item["files_after"] = file_observation(database)
                    journal.flush()
                    submitted += 1
                    if outcome.state != COMMITTED:
                        retain_adapter_failure(adapter, journal, item)
                        outcome = reconcile_saved(adapter, journal, operation, item)
                        if outcome is None:
                            return journal.value
                known[operation.operation_id] = outcome
                expected[case] = oracle.verify(operation, outcome)
                semantic = digest(expected[case])
                previous = item.setdefault("semantic_sha256", semantic)
                if previous != semantic:
                    raise AssertionError("completed operation changed independent semantic meaning")
                item["semantic_oracle_passed"] = True
                journal.flush()
            if interface._store.read_metadata()["current_project_commit"] != spec["arms"][arm]["starting_commit"] + 6:
                raise AssertionError("six complete saves did not yield exactly six commits")
            query = timed_queries(adapter, workload, known, expected)
        protected_observation(spec)
        journal.value["files_after"] = file_observation(database)
        journal.value["semantic_sha256"] = {case: digest(expected[case]) for case in CASES}
        journal.value.setdefault("sessions", []).append({"action": action, "process": current_process,
            "wall_seconds": time.perf_counter() - session_started,
            "process_cpu_seconds": time.process_time() - session_cpu,
            "process_lifetime_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024})
        if action == "saves":
            journal.value.update(status="saves_complete", save_process=current_process,
                                 open_measurement=open_measurement, queries=query)
        else:
            journal.value.update(status="complete", cold_process=current_process,
                                 cold_open_measurement=open_measurement,
                                 fresh_process_queries_after_reconciliation=query)
        journal.value["active_case"] = None
        journal.flush()
        return journal.value


def summarize(spec):
    validate_descriptor(spec)
    with ExitStack() as locks:
        for arm in ARMS:
            locks.enter_context(arm_lock(spec["state_root"], arm))
        arms = {name: read_json(Path(spec["state_root"]) / (name + ".json")) for name in ARMS}
    if any(value.get("descriptor_sha256") != digest(spec) or value.get("status") != "complete"
           or value.get("completed_saves") != len(CASES) or len(value.get("operations", {})) != len(CASES)
           or set(value.get("semantic_sha256", {})) != set(CASES)
           or any(item.get("stage") != "committed" or item.get("semantic_oracle_passed") is not True
                  for item in value.get("operations", {}).values())
           for value in arms.values()):
        raise ValueError("both arms require exact completed cold-read results")
    if arms["serial"]["semantic_sha256"] != arms["native_store"]["semantic_sha256"]:
        raise AssertionError("same-source arms disagree on complete scientific meaning")
    timing_complete = all(item.get("measurement") is not None
                          and item["measurement"].get("outcome_committed") == 1 for value in arms.values()
                          for item in value["operations"].values())
    result = {"schema": SCHEMA, "run_id": spec["run_id"], "descriptor_sha256": digest(spec),
              "status": "complete" if timing_complete else "incomplete_measurements",
              "six_save_behavior_passed": True, "timing_complete": timing_complete,
              "source_binding": spec["source_binding"], "arms": arms, "limitations": LIMITS}
    durable_json(Path(spec["state_root"]) / "result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--descriptor", required=True)
    parser.add_argument("--action", required=True, choices=("prepare-controls", "prepare-continuation", "saves", "cold-read", "summarize"))
    parser.add_argument("--arm", choices=ARMS)
    parser.add_argument("--max-new-saves", type=int, default=6)
    args = parser.parse_args()
    descriptor_path = ordinary_path(args.descriptor, writable=False)
    if descriptor_path.stat().st_uid != 0:
        raise ValueError("staging admission descriptor must be root-owned")
    spec = read_json(descriptor_path)
    if args.action == "prepare-controls":
        value = prepare_controls(spec)
        print(json.dumps({"run_id": spec["run_id"], "arm": spec["arm"], "status": value["status"]}))
        return 0
    if args.action == "prepare-continuation":
        try:
            value = prepare_continuation(spec)
        except Exception as error:
            durable_json(Path(spec["state_root"]) / "continuation.failure.json", safe_failure(error))
            return 1
        print(json.dumps({"run_id": spec["run_id"], "status": value["status"],
                          "descriptor_path": value["descriptor_path"]}))
        return 0
    validate_descriptor(spec)
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda _signum, _frame: stop.set())
    try:
        value = (summarize(spec) if args.action == "summarize" else
                 run_arm(spec, args.arm, action=args.action, max_new_saves=args.max_new_saves, stop=stop))
    except Exception as error:
        # Preserve private request/command journal; diagnostics expose no corpus.
        durable_json(Path(spec["state_root"]) / (str(args.arm or "summary") + ".failure.json"),
                     safe_failure(error))
        return 1
    print(json.dumps({"run_id": spec["run_id"], "arm": args.arm, "status": value["status"],
                      "completed_saves": value.get("completed_saves"), "result_root": spec["state_root"]}))
    return 0 if value["status"] in {"stopped", "saves_complete", "complete"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
