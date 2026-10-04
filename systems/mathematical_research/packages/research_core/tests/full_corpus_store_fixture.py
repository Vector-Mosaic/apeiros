"""Closed frozen-corpus custody/import helper; no engine or workload policy.

The staging controller alone supplies this descriptor and copied protected
source. All writes are to its precisely owned disposable working import.
"""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
import os
import shutil
import threading
import time
from unittest.mock import patch

from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes

ROOT_THREAD = "goal-thread:native-store-comparison"


class StorageSamples:
    """Fixed-path sampled peaks, not a complete allocation or high-water proof."""
    def __init__(self, database, scratch):
        self.database, self.scratch = Path(database), Path(scratch)
        self.stopped = threading.Event()
        self.values = {"database_bytes": 0, "wal_bytes": 0, "audit_scratch_bytes": 0,
                       "samples": 0, "sample_interval_seconds": 0.1}

    def sample(self):
        def size(path):
            try:
                return path.stat().st_size if path.is_file() and not path.is_symlink() else 0
            except FileNotFoundError:
                return 0
        self.values["database_bytes"] = max(self.values["database_bytes"], size(self.database))
        self.values["wal_bytes"] = max(self.values["wal_bytes"], size(Path(str(self.database) + "-wal")))
        audit = sum(size(path) for path in self.scratch.glob("native-*-audit.sqlite*"))
        self.values["audit_scratch_bytes"] = max(self.values["audit_scratch_bytes"], audit)
        self.values["samples"] += 1

    def __enter__(self):
        self.sample()
        def collect():
            while not self.stopped.wait(self.values["sample_interval_seconds"]):
                self.sample()
        self.thread = threading.Thread(target=collect, name="fixed-store-resource-samples")
        self.thread.start()
        return self

    def __exit__(self, *_error):
        self.stopped.set()
        self.thread.join()
        self.sample()

    def snapshot(self):
        return dict(self.values)


def read_json(path):
    return loads_strict_json_bytes(Path(path).read_bytes())


def write_json(path, value):
    Path(path).write_bytes(canonical_json_bytes(value))


class Progress:
    """Latest fixed numeric observation; no corpus text or operation arguments."""
    def __init__(self, scratch):
        self.path = Path(scratch) / "progress.json"
        self.started, self.last = time.perf_counter(), 0
        self.value = {"arm_ordinal": 0, "phase_ordinal": 0, "elapsed_seconds": 0.0,
                      "retained_sources": 0, "current_sources": 0, "audit_sources": 0, "audit_rows": 0}

    def phase(self, arm, phase):
        if arm != self.value["arm_ordinal"]:
            for name in ("retained_sources", "current_sources", "audit_sources", "audit_rows"):
                self.value[name] = 0
        self.value.update(arm_ordinal=arm, phase_ordinal=phase)
        self.update(force=True)

    def update(self, *, force=False, **counts):
        if not set(counts) <= {"retained_sources", "current_sources", "audit_sources", "audit_rows"}:
            raise ValueError("foreign progress counter")
        self.value.update(counts)
        now = time.perf_counter()
        if not force and now - self.last < 1:
            return
        self.value["elapsed_seconds"] = now - self.started
        temporary = self.path.with_suffix(".next")
        write_json(temporary, self.value)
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
