"""Closed frozen-corpus custody/import helper; no engine or workload policy.

The staging controller alone supplies this descriptor and copied protected
source. All writes are to its precisely owned disposable working import.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime
import hashlib
import math
from pathlib import Path
import os
import re
import shutil
import stat
import threading
import time
from unittest.mock import patch

from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes

ROOT_THREAD = "goal-thread:native-store-comparison"


class StorageSamples:
    """Explicit-file size samples, not allocated blocks or a high-water proof.

    Category maxima can occur at different times: total_observed_bytes is the
    maximum sum within one sample. SQLite's anonymous TEMP/sorter spill, filesystem
    metadata and CAS are outside these samples. CAS growth is checked separately
    at the exact workload paths, outside save timers.
    """
    def __init__(self, database, scratch):
        self.database, self.scratch = Path(database), Path(scratch)
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self.error = None
        self.last_sample = None
        self.paths = {
            "database_bytes": (self.database,),
            "wal_bytes": (Path(str(self.database) + "-wal"),),
            "shm_bytes": (Path(str(self.database) + "-shm"),),
            "journal_bytes": (Path(str(self.database) + "-journal"),),
            "audit_scratch_bytes": tuple(path for name in (
                "native-conversion-audit.sqlite", "native-conversion-history.sqlite",
                "native-final-audit.sqlite", "native-final-history.sqlite")
                for path in self.sqlite_files(self.scratch / name)),
            "introduction_scratch_bytes": (),
        }
        self.values = {**dict.fromkeys(self.paths, 0), "total_observed_bytes": 0,
                       "samples": 0, "sample_interval_seconds": 0.1,
                       "maximum_sample_gap_seconds": 0.0}

    @staticmethod
    def sqlite_files(database):
        return tuple(Path(str(database) + suffix) for suffix in ("", "-wal", "-shm", "-journal"))

    @staticmethod
    def size(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return 0
        return info.st_size if stat.S_ISREG(info.st_mode) else 0

    def sample(self):
        with self.lock:
            now = time.perf_counter()
            if self.last_sample is not None:
                self.values["maximum_sample_gap_seconds"] = max(
                    self.values["maximum_sample_gap_seconds"], now - self.last_sample)
            self.last_sample = now
            observed = {name: sum(self.size(path) for path in paths) for name, paths in self.paths.items()}
            for name, value in observed.items():
                self.values[name] = max(self.values[name], value)
            self.values["total_observed_bytes"] = max(self.values["total_observed_bytes"], sum(observed.values()))
            self.values["samples"] += 1

    @contextmanager
    def introduction_scratch(self, database):
        """The spool owner registers its exact path until before its deletion."""
        with self.lock:
            if self.paths["introduction_scratch_bytes"]:
                raise ValueError("introduction scratch already registered")
            self.paths["introduction_scratch_bytes"] = self.sqlite_files(database)
            self.sample()
        try:
            yield
        finally:
            with self.lock:
                self.sample()
                self.paths["introduction_scratch_bytes"] = ()

    def __enter__(self):
        self.sample()
        def collect():
            try:
                while not self.stopped.wait(self.values["sample_interval_seconds"]):
                    self.sample()
            except Exception as error:
                self.error = error
        self.thread = threading.Thread(target=collect, name="fixed-store-resource-samples")
        self.thread.start()
        return self

    def __exit__(self, *_error):
        self.stopped.set()
        self.thread.join()
        self.sample()
        if _error[0] is None and self.error is not None:
            raise RuntimeError("storage sampling failed") from self.error

    def snapshot(self):
        with self.lock:
            if self.error is not None:
                raise RuntimeError("storage sampling failed") from self.error
            self.sample()
            return dict(self.values)


def workload_cas_accounting(store, workload):
    """Endpoint file sizes for the workload's raw Capture blobs, never a CAS scan.

    The other four operations write SQL-owned Context/Evidence records referring
    to these Captures. This excludes inherited CAS bytes and transient ingest
    staging; it is retained workload growth, not a filesystem allocation peak.
    """
    from research_core.evidence_store import EvidenceCAS
    from full_store_workload import CASES
    cas = EvidenceCAS(store.paths)
    paths = {cas.path_for_digest(hashlib.sha256(
        loads_strict_json_bytes(workload.request(case, {}).payload)["value"]["content"].encode("utf-8")
    ).hexdigest()) for case in CASES if case.endswith("_capture")}
    count = size = 0
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("workload CAS path is not a regular file")
        count += 1
        size += info.st_size
    return {"candidate_blob_files": len(paths), "present_blob_files": count, "blob_file_bytes": size}


def read_json(path):
    return loads_strict_json_bytes(Path(path).read_bytes())


def write_json(path, value):
    Path(path).write_bytes(canonical_json_bytes(value))


class Progress:
    """Bounded numeric checkpoints; never a qualified comparison receipt."""
    def __init__(self, scratch):
        self.path = Path(scratch) / "progress.json"
        self.lock = threading.RLock()
        self.started, self.last = time.perf_counter(), 0
        self.value = {"arm_ordinal": 0, "phase_ordinal": 0, "elapsed_seconds": 0.0,
                      "retained_sources": 0, "current_sources": 0, "audit_sources": 0, "audit_rows": 0,
                      "partial_results": {"comparison_qualified": 0, "arms": {}}}

    def checkpoint(self, arm, *, qualification_complete=0, **metrics):
        if arm not in {"serial", "native_store"} or type(qualification_complete) is not int or qualification_complete not in (0, 1):
            raise ValueError("foreign comparison checkpoint")
        def numeric(value, depth=0):
            if depth > 10:
                return False
            if type(value) in (int, float):
                return math.isfinite(value) and value >= 0
            return (type(value) is dict and len(value) <= 128
                and all(type(key) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,99}", key)
                    and numeric(item, depth + 1) for key, item in value.items()))
        if not numeric(metrics):
            raise ValueError("comparison checkpoint is not bounded numeric evidence")
        with self.lock:
            row = self.value["partial_results"]["arms"].setdefault(arm,
                {"qualification_complete": 0, "metrics": {}})
            for key, value in metrics.items():
                if key in {"operations", "audit"}:
                    row["metrics"].setdefault(key, {}).update(value)
                else:
                    row["metrics"][key] = value
            row["qualification_complete"] = qualification_complete
            self.update(force=True)

    def phase(self, arm, phase):
        with self.lock:
            if arm != self.value["arm_ordinal"]:
                for name in ("retained_sources", "current_sources", "audit_sources", "audit_rows"):
                    self.value[name] = 0
            self.value.update(arm_ordinal=arm, phase_ordinal=phase)
            self.update(force=True)

    def update(self, *, force=False, **counts):
        if not set(counts) <= {"retained_sources", "current_sources", "audit_sources", "audit_rows"}:
            raise ValueError("foreign progress counter")
        with self.lock:
            self.value.update(counts)
            now = time.perf_counter()
            if not force and now - self.last < 1:
                return
            self.value["elapsed_seconds"] = now - self.started
            encoded = canonical_json_bytes(self.value)
            if len(encoded) > 128 * 1024:
                raise ValueError("comparison progress exceeds its fixed numeric bound")
            temporary = self.path.with_suffix(".next")
            temporary.write_bytes(encoded)
            os.replace(temporary, self.path)
            self.last = now


def descriptor(value):
    fields = {"schema_version", "candidate_release_sha", "seed", "source_backup_root",
              "authority_root", "scratch_root", "mission_id"}
    if (not isinstance(value, dict) or set(value) != fields
            or value["schema_version"] != "wc.rh_native_store_fixture.v1"
            or value["mission_id"] != "mission.example.rh.fixture6"):
        raise ValueError("native_store_descriptor_invalid")
    scratch = Path(value["scratch_root"])
    source, authority = Path(value["source_backup_root"]), Path(value["authority_root"])
    if (not scratch.is_absolute() or scratch != scratch.resolve(strict=True)
            or source != source.resolve(strict=True) or authority != authority.resolve(strict=True)
            or scratch not in source.parents or scratch not in authority.parents
            or source.name != value["seed"]["backup_id"]
            or authority.name != value["seed"]["authority_release_sha"]):
        raise ValueError("native_store_descriptor_invalid")
    return value


def logical_clock(stack, text):
    from research_core import mission_interface, workspace_store
    instant = datetime.fromisoformat(text)
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    stack.enter_context(patch.object(mission_interface, "_host_utc_now", return_value=instant))
    stack.enter_context(patch.object(workspace_store, "datetime", FrozenDateTime))


def prepare(value, clock):
    from research_core.workspace_recovery import import_portable_backup_to_staging
    from research_core.workspace_paths import WorkspacePaths, attest_current_principal, stable_principal_owner_binding
    from research_core.workspace_store import WorkspaceStore
    from research_core.mission_interface import MissionInterface
    from research_core.context_revision import read_context_revision
    from research_core.mission_frontier import read_mission_strategy_head
    from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
    from research_core.research_model import deep_thaw
    scratch, seed = Path(value["scratch_root"]), value["seed"]
    workspace = scratch / "research-staging" / "workspaces" / value["mission_id"]
    workspace.parent.mkdir(parents=True, exist_ok=True)
    if workspace.exists():
        if workspace.is_symlink() or workspace.resolve().parent != (scratch / "research-staging" / "workspaces").resolve():
            raise ValueError("native_store_disposable_path_changed")
        shutil.rmtree(workspace)
    report = import_portable_backup_to_staging(backup_directory=value["source_backup_root"], target_root=workspace,
        installed_release_root=value["authority_root"], installed_release_sha=seed["authority_release_sha"],
        mission_id=value["mission_id"], expected_backup_id=seed["backup_id"],
        expected_manifest_sha256=seed["manifest_sha256"])
    assert report.source_database_sha256 == seed["database_sha256"] and report.source_material_unchanged
    assert report.project_commit == seed["project_commit"] and report.project_root_digest == seed["root_digest"]
    store = WorkspaceStore.open(WorkspacePaths.from_root(workspace), expected_project_id=seed["project_id"])
    metadata = store.read_metadata()
    owner = stable_principal_owner_binding(attest_current_principal())
    store.claim_writer(owner=owner, creation_basis="test-only native Store comparison",
        expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
        expected_canonical_authority_digest=metadata["canonical_authority_digest"], expected_current_epoch=None)
    interface = MissionInterface.open(workspace, seed["project_id"], value["mission_id"],
        canonical_repo_root=value["authority_root"])
    goal = scratch / "research-staging" / "goals" / "native-store"
    goal.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        logical_clock(stack, clock)
        interface._clock = lambda: datetime.fromisoformat(clock)
        previous = interface.current_epoch()
        if previous["state"] in {"open", "authorized"}:
            interface.record_direct_failed_executive_epoch_from_owner({
                "executiveEpochId": previous["entry"]["executive_epoch_id"],
                "reconciliation": {"stage": "goal_runtime", "failure_reason": "goal_terminal_without_checkpoint"}})
        epoch = interface.authorize_executive_epoch_from_owner({"expected_cut": interface.host_snapshot()["authorization_cut"]})["executive_epoch_id"]
        interface.bind_executive_epoch_from_owner({"executiveEpochId": epoch, "rootThreadId": ROOT_THREAD,
                                                   "workspaceRoot": str(goal)})
    mission = store.get_head(TypedWorkspaceId(IdentityKind.MISSION, value["mission_id"]))
    strategy = read_mission_strategy_head(store, mission_id=value["mission_id"])
    assert seed["strategy_handle"] == f"strategy:{strategy.record.document['strategy_id']}@{strategy.revision}"
    assert seed["strategy_payload_sha256"] == strategy.record.payload_sha256
    science_id = mission.payload.get("scientific_context_id")
    assert isinstance(science_id, str), "native_store_scientific_context_missing"
    scientific = read_context_revision(store, context_id=science_id)
    document = deep_thaw(scientific.record.document)
    assert document["schema_version"] == 3
    return workspace, interface, str(epoch), scientific, document
