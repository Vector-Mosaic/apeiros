"""Fixed, retained *test source* for the closed staging rebuild rehearsal.

This creates a small real Store through ordinary APIs and a portable BackupSet;
it neither starts the rebuild nor attests readiness.  The caller must be the
source-bound staging lane.  Failures and completed fixture files are retained.
The fixed workload is deliberately not evidence of full-corpus scale feasibility.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from typing import Any, Callable, Mapping
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for _path in (PACKAGE_ROOT, TEST_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from research_core.canonical_snapshot import load_canonical_snapshot
from research_core.candidate_revision import candidate_a1_requirement, candidate_schema_digest_v4
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.native_store import FORMAT_ID
from research_core.mission_executive import (
    OwnerRevisionRef, prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    prepare_direct_executive_epoch_failed_before_checkpoint_event,
    reissue_direct_executive_epoch_authority,
)
from research_core.owner_content_projection import projection_profile_digest
from research_core.workspace_paths import WorkspacePaths, _assert_no_reparse_chain
from research_core.workspace_recovery import (
    create_bound_backup, protect_portable_backup_materialization,
    verify_portable_backup_set,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from research_core.workspace_store import WorkspaceStore, canonical_raw_capture_id
from research_core.retained_rebuild_runtime import ALGORITHM_ID
from test_workspace_store_successor_writes import _direct_genesis_fixture

FIXTURE_SCHEMA = "research_core.retained_rebuild_fixture.v1"
ORACLE_SCHEMA = "research_core.retained_rebuild_fixture_oracle.v1"
PROJECT = "project.riemann_hypothesis"
MISSION = "mission.retained-rebuild-fixture"
EPOCH = "epoch.retained-rebuild-fixture"
CONTEXT = "context.retained-rebuild-fixture"
ACTOR = "retained-rebuild-fixture"
TOKEN = "aurorareturn"
LONG_TEXT = ("x" * 65_535 + "Straße" + "y" * 65_535 + "Σίσυφος")
# Legacy workload size, not an engine or research ceiling.
BALLAST_CONTEXTS = 8
BALLAST_TEXT_BYTES = 256
FIXTURE_RESOURCES = {
    "workers": 2,
    "memory_bytes": 512 * 1024 * 1024,
    "disk_reserve_bytes": 256 * 1024 * 1024,
    "unit_target_ms": 1_000,
    "stop_timeout_seconds": 60,
}

# WC reads this literal registry without importing fixture/application code.
# Bounds describe authored Context work, not all Store/canonical/index work or
# a duration claim. Only the reviewed breadth-small pilot is admitted; larger
# cases stay closed pending complete creator cost evidence.
FIXTURE_PROFILES = {
    "tiny-v1": {
        "schema": "research_core.retained_rebuild_fixture_profile.v1", "profile_id": "tiny-v1",
        "workload": "legacy_tiny", "creator_admission": "bounded_lifecycle",
        "owners": 1, "revisions_per_owner": 3, "question_bytes": None,
        "ballast_contexts": 8, "ballast_text_bytes": 256,
        "resources": {"workers": 2, "memory_bytes": 536870912, "disk_reserve_bytes": 268435456,
            "unit_target_ms": 1000, "stop_timeout_seconds": 60},
        "case_bounds": {"context_owners": 9, "context_revisions": 11, "wave_revision_writes": 3,
            "wave_question_bytes_upper_bound": 262200, "search_page_size": 2,
            "capture_page_size": 2, "capture_examination_limit": 2, "capture_records": 1},
    },
    "lifecycle-v1": {
        "schema": "research_core.retained_rebuild_fixture_profile.v1", "profile_id": "lifecycle-v1",
        "workload": "wave_history", "creator_admission": "bounded_lifecycle",
        "owners": 1, "revisions_per_owner": 4, "question_bytes": None,
        "ballast_contexts": 0, "ballast_text_bytes": 0,
        "resources": {"workers": 4, "memory_bytes": 6442450944, "disk_reserve_bytes": 268435456,
            "unit_target_ms": 1000, "stop_timeout_seconds": 60},
        "case_bounds": {"context_owners": 2, "context_revisions": 5, "wave_revision_writes": 4,
            "wave_question_bytes_upper_bound": 512, "search_page_size": 2,
            "capture_page_size": 2, "capture_examination_limit": 2, "capture_records": 3},
    },
    "breadth-small-v1": {
        "schema": "research_core.retained_rebuild_fixture_profile.v1", "profile_id": "breadth-small-v1",
        "workload": "wave_history", "creator_admission": "bounded_pilot",
        "owners": 8, "revisions_per_owner": 4, "question_bytes": 16384,
        "ballast_contexts": 0, "ballast_text_bytes": 0,
        "resources": {"workers": 4, "memory_bytes": 6442450944, "disk_reserve_bytes": 268435456,
            "unit_target_ms": 1000, "stop_timeout_seconds": 60},
        "case_bounds": {"context_owners": 9, "context_revisions": 33, "wave_revision_writes": 32,
            "wave_question_bytes_upper_bound": 524288, "search_page_size": 2,
            "capture_page_size": 2, "capture_examination_limit": 2, "capture_records": 3},
    },
    "breadth-medium-v1": {
        "schema": "research_core.retained_rebuild_fixture_profile.v1", "profile_id": "breadth-medium-v1",
        "workload": "wave_history", "creator_admission": "scale_cost_pending",
        "owners": 16, "revisions_per_owner": 4, "question_bytes": 16384,
        "ballast_contexts": 0, "ballast_text_bytes": 0,
        "resources": {"workers": 4, "memory_bytes": 6442450944, "disk_reserve_bytes": 268435456,
            "unit_target_ms": 1000, "stop_timeout_seconds": 60},
        "case_bounds": {"context_owners": 17, "context_revisions": 65, "wave_revision_writes": 64,
            "wave_question_bytes_upper_bound": 1048576, "search_page_size": 2,
            "capture_page_size": 2, "capture_examination_limit": 2, "capture_records": 3},
    },
    "skew-v1": {
        "schema": "research_core.retained_rebuild_fixture_profile.v1", "profile_id": "skew-v1",
        "workload": "wave_history", "creator_admission": "scale_cost_pending",
        "owners": 2, "revisions_per_owner": 4, "question_bytes": 262144,
        "ballast_contexts": 0, "ballast_text_bytes": 0,
        "resources": {"workers": 4, "memory_bytes": 6442450944, "disk_reserve_bytes": 268435456,
            "unit_target_ms": 1000, "stop_timeout_seconds": 60},
        "case_bounds": {"context_owners": 3, "context_revisions": 9, "wave_revision_writes": 8,
            "wave_question_bytes_upper_bound": 2097152, "search_page_size": 2,
            "capture_page_size": 2, "capture_examination_limit": 2, "capture_records": 3},
    },
}
SCOPE_CONTEXT = "context.fixture.scope-sentinel"
SCOPE_TOKEN = "delegatedonlysentinel"
SHORT_QUESTION = "Does Straße imply Σίσυφος? aurorareturn"


def fixture_profile(profile_id: str) -> dict[str, Any]:
    if type(profile_id) is not str or profile_id not in FIXTURE_PROFILES:
        raise ValueError("unknown closed fixture profile")
    return dict(loads_strict_json_object(canonical_json_bytes(FIXTURE_PROFILES[profile_id])))


def fixture_profile_digest(profile_id: str) -> str:
    return hashlib.sha256(canonical_json_bytes(fixture_profile(profile_id))).hexdigest()


def _profile_binding(profile_id: str, digest: str | None) -> dict[str, str]:
    fixture_profile(profile_id)
    if profile_id == "tiny-v1" and digest is None:
        return {}  # Explicit legacy compatibility: original marker/oracle shape.
    if type(digest) is not str or digest != fixture_profile_digest(profile_id):
        raise ValueError("fixture profile differs from its fixed registry digest")
    return {"fixture_profile_id": profile_id, "fixture_profile_sha256": digest}


def _check_software_record(record: Mapping[str, Any], release_sha: str, native_sha256: str) -> None:
    if (record.get("schema") != "wc.rh_staging_retained_rebuild_software.v1"
            or record.get("status") != "prepared"
            or record.get("release_sha") != release_sha
            or record.get("native_sha256") != native_sha256
            or record.get("full_corpus_admitted") is not False
            or re.fullmatch(r"[0-9a-f]{40}", release_sha) is None
            or re.fullmatch(r"[0-9a-f]{64}", native_sha256) is None):
        raise ValueError("fixture source does not match the prepared staging software")


def _prepared_source(release_sha: str, native_sha256: str) -> dict[str, Any]:
    """Use WC's root-owned archive admission, never an argv hash as authority."""
    if os.name != "posix" or REPO_ROOT.name != "tree" or REPO_ROOT.parent.name != release_sha:
        raise ValueError("fixture entry requires the prepared staging software tree")
    software = REPO_ROOT.parent / "software.json"
    for path in (REPO_ROOT.parent, REPO_ROOT, software):
        information = path.lstat()
        if (stat.S_ISLNK(information.st_mode) or information.st_uid != 0
                or information.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise ValueError("fixture source custody is not root-owned and read-only")
    if not software.is_file() or software.stat().st_size > 256 * 1024:
        raise ValueError("fixture software admission record is invalid")
    record = loads_strict_json_object(software.read_bytes())
    _check_software_record(record, release_sha, native_sha256)
    return record


def _check_capability_record(record: Mapping[str, Any], digest: str, software: Mapping[str, Any]) -> None:
    """Shape/hash check after root-owned custody, never issue qualification."""
    from research_core.retained_rebuild_cas_verify import validate_filesystem_capability
    if (re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or software.get("filesystem_capability_sha256") != digest
            or record.get("source_sha256") != software.get("cas_verify_sha256")):
        raise ValueError("fixture filesystem capability differs from prepared software")
    validate_filesystem_capability(record, digest)


def _admitted_filesystem(root: Path, path: Path, digest: str, software: Mapping[str, Any]) -> None:
    """Read only WC's fixed immutable job control copy before claiming output."""
    if not path.is_absolute() or path != root.parent / "filesystem-capability.json":
        raise ValueError("fixture filesystem capability path is not the fixed job control file")
    _assert_no_reparse_chain(path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1
            or before.st_mode & 0o222 or not 0 < before.st_size <= 64 * 1024):
        raise ValueError("fixture filesystem capability is not a protected root-owned file")
    identity = lambda item: (item.st_dev, item.st_ino, item.st_mode, item.st_nlink,
                             item.st_size, item.st_mtime_ns, item.st_ctime_ns)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if identity(os.fstat(descriptor)) != identity(before):
            raise ValueError("fixture filesystem capability changed during open")
        raw = os.read(descriptor, 64 * 1024 + 1)
        if identity(os.fstat(descriptor)) != identity(before) or identity(path.lstat()) != identity(before):
            raise ValueError("fixture filesystem capability changed during read")
    finally:
        os.close(descriptor)
    if len(raw) != before.st_size or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("fixture filesystem capability bytes differ")
    _check_capability_record(loads_strict_json_object(raw), digest, software)
    module = PACKAGE_ROOT / "research_core" / "retained_rebuild_cas_verify.py"
    if hashlib.sha256(module.read_bytes()).hexdigest() != software["cas_verify_sha256"]:
        raise ValueError("fixture filesystem capability belongs to another verifier source")


def _durable_json(path: Path, value: Any) -> None:
    # Exclusive creation: an interrupted or completed fixture is never replaced.
    with path.open("xb") as stream:
        stream.write(canonical_json_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o444)
    if os.name == "posix":
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class _CreatorProgress:
    """Small diagnostic snapshot, never a recovery cursor or success issuer."""

    def __init__(self, root: Path, *, job_id: str, release_sha: str,
                 profile: Mapping[str, Any], binding: Mapping[str, str]) -> None:
        from research_core.retained_rebuild_job import atomic_snapshot
        self.publish = atomic_snapshot
        self.path = root / "fixture-progress.json"
        revisions = profile["case_bounds"]["context_revisions"]
        if profile["workload"] == "wave_history":
            captures = profile["case_bounds"]["capture_records"]
            streams, pages, reads = 96 + captures + 1, 96 * (revisions + 16) + (captures + 1) * (captures + 4), revisions
        else:
            # The legacy creator reads search twice, then Capture/inventory and
            # three retained revisions. Page caps are limits, not work totals.
            streams, pages, reads = 67, 65 * 32 + 2 * 16, 3
        self.value = {"schema": "research_core.retained_rebuild_fixture_progress.v1",
            "job_id": job_id, "release_sha": release_sha, **binding,
            "status": "active", "phase": "admission", "elapsed_seconds": None,
            "observed_at": None, "last_advance_at": None,
            "phase_seconds": {}, "diagnostics_complete": True,
            "counters": {"context_saves": {"completed": 0, "total": revisions},
                "oracle_pages": {"completed": 0, "limit": pages},
                "oracle_streams": {"completed": 0, "total": streams},
                "oracle_retained_reads": {"completed": 0, "total": reads}}}
        self.started = self._clock()
        self.phase_started = self.started
        self.last_written = None
        self.claimed = False

    def _clock(self) -> float | None:
        try:
            now = time.monotonic()
            if not math.isfinite(now) or now < 0:
                raise ValueError("diagnostic clock")
            return now
        except Exception:
            self.value["diagnostics_complete"] = False
            return None

    def _utc(self) -> str | None:
        try:
            return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        except Exception:
            self.value["diagnostics_complete"] = False
            return None

    def _sample(self, now: float | None) -> None:
        elapsed = None if now is None or self.started is None or now < self.started else round(now - self.started, 6)
        phase_elapsed = None if now is None or self.phase_started is None or now < self.phase_started else round(now - self.phase_started, 6)
        if elapsed is None or phase_elapsed is None:
            self.value["diagnostics_complete"] = False
        self.value["elapsed_seconds"] = elapsed
        if self.claimed:
            self.value["phase_seconds"][self.value["phase"]] = phase_elapsed

    def _write(self, now: float | None, *, force: bool = False) -> None:
        if not self.claimed or (not force and (now is None or self.last_written is not None
                                                and now - self.last_written < 1.0)):
            return
        self._sample(now)
        self.value["observed_at"] = self._utc()
        try:
            self.publish(self.path, self.value)
            self.last_written = now
        except Exception:
            # Diagnostic delivery cannot replace a Store/backup failure or
            # remove its retained material. A later delivery reports the gap.
            self.value["diagnostics_complete"] = False

    def phase(self, name: str) -> None:
        now = self._clock()
        self._sample(now)
        if self.claimed and name != self.value["phase"]:
            self.value["last_advance_at"] = self._utc()  # The previous operation returned.
        self.value["phase"] = name
        self.phase_started = now
        # The first callback is only after exclusive fixture custody succeeds.
        self.claimed = True
        self._write(now, force=True)

    def advance(self, counter: str) -> None:
        row = self.value["counters"][counter]
        if row["completed"] >= row.get("total", row.get("limit")):
            raise AssertionError("fixture diagnostic counter exceeded authored work")
        row["completed"] += 1
        self.value["last_advance_at"] = self._utc()
        self._write(self._clock())

    def finish(self, status: str) -> None:
        if status == "complete":
            self.value["last_advance_at"] = self._utc()  # Terminal receipt is now retained.
        self.value["status"] = status
        self._write(self._clock(), force=True)


def _claim_fixture_root(root: Path, *, job_id: str, release_sha: str, native_sha256: str,
                        fixture_profile_id: str = "tiny-v1", fixture_profile_sha256: str | None = None) -> None:
    """Claim WC's empty sandbox mount without changing its parent or retrying."""
    if (root.name != "fixture" or root.parent.name != job_id
            or root.resolve(strict=True) != root or not root.is_dir()):
        raise ValueError("fixture root is not the fixed plain job child")
    information = root.lstat()
    if (os.name != "posix" or information.st_uid != os.geteuid()
            or information.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
        raise ValueError("fixture directory is not privately owned by its creator")
    if next(root.iterdir(), None) is not None:
        raise ValueError("fixture directory is already claimed; retain and inspect it")
    _durable_json(root / "fixture-creation.json", {
        "schema": "research_core.retained_rebuild_fixture_creation.v1",
        "job_id": job_id, "release_sha": release_sha, "native_sha256": native_sha256,
        "purpose": "fixed lifecycle rehearsal only", "automatic_cleanup": False,
        **_profile_binding(fixture_profile_id, fixture_profile_sha256),
    })


def _cut(store: WorkspaceStore) -> dict[str, Any]:
    row = store.read_metadata()
    return {
        "project_commit": int(row["current_project_commit"]),
        "current_root_digest": str(row["current_root_digest"]),
        "transition_head_digest": row["transition_head_digest"],
        "canonical_authority_digest": str(row["canonical_authority_digest"]),
    }


def _new_store(root: Path, release_sha: str):
    loaded = load_canonical_snapshot(REPO_ROOT, source_commit=release_sha)
    if not loaded.ok or loaded.value is None:
        raise ValueError("fixture canonical source could not be authenticated")
    snapshot = loaded.value
    store = WorkspaceStore.initialize_direct_mission_workspace(
        WorkspacePaths.from_root(root / "workspace"), project_id=PROJECT,
        canonical_snapshot=snapshot, actor=ACTOR,
    )
    before = _cut(store)
    authority = before["canonical_authority_digest"]
    lease = store.claim_writer(owner=ACTOR, creation_basis="fixed retained rebuild rehearsal",
        expected_project_commit=before["project_commit"], expected_root_digest=before["current_root_digest"],
        expected_canonical_authority_digest=authority)
    store.initialize_direct_mission_genesis(
        _direct_genesis_fixture(project_id=PROJECT, mission_id=MISSION), mission_id=MISSION,
        canonical_snapshot=snapshot, lease=lease, command_id="fixture.genesis", actor=ACTOR,
    )
    mission = store.get_head(TypedWorkspaceId(IdentityKind.MISSION, MISSION))
    if mission is None:
        raise AssertionError("fixture genesis did not create its Mission")
    authorized = prepare_direct_executive_epoch_authorized_event(
        executive_epoch_id=EPOCH,
        mission_root=OwnerRevisionRef("mission", MISSION, mission.reference.revision, mission.payload_digest),
        predecessor_checkpoint=None,
    )
    store.authorize_executive_epoch(mission_id=MISSION, executive_epoch_id=EPOCH, event=authorized,
        lease=lease, command_id="fixture.authorize", actor=ACTOR,
        expected_canonical_authority_digest=authority, expected_mission_host_store_cut=_cut(store))
    bound = prepare_direct_executive_epoch_bound_event(executive_epoch_id=EPOCH, mission_id=MISSION,
        goal_thread_id="goal-thread:retained-rebuild-fixture", workspace_root=str(store.paths.root))
    store.bind_executive_epoch(mission_id=MISSION, executive_epoch_id=EPOCH, event=bound,
        expected_event_ordinal=1, expected_event_digest=authorized.digest_sha256,
        lease=lease, command_id="fixture.bind", actor=ACTOR, expected_canonical_authority_digest=authority)
    return store, lease, authority


def _context(store: WorkspaceStore, lease, authority: str, identity: str, payload: dict[str, Any], ordinal: int):
    head = store.get_head(TypedWorkspaceId(IdentityKind.CONTEXT, identity))
    return store.commit_context_revision(executive_epoch_id=EPOCH, context_id=identity,
        payload={"mission_id": MISSION, **payload},
        expected_head_revision=None if head is None else head.reference.revision,
        expected_head_payload_digest=None if head is None else head.payload_digest,
        lease=lease, command_id=f"fixture.context.{identity}.{ordinal}", actor=ACTOR,
        expected_canonical_authority_digest=authority)


def _backup_closure(store: WorkspaceStore, lease, authority: str, cas: EvidenceCAS) -> str:
    """Create an ordinary persisted A1 fixture closure, with no proof promotion."""
    active = store.read_active_executive_epoch(MISSION)
    if active is None:
        raise AssertionError("fixture executive authority is absent")
    epoch_authority = reissue_direct_executive_epoch_authority(event_readbacks=active,
        project_id=PROJECT, root_identity=store.paths.root_identity, canonical_authority_digest=authority)
    identity = "candidate.retained-rebuild-fixture"
    payload = {
        "schema_version": 4, "kind": "candidate_revision", "contract_schema_sha256": candidate_schema_digest_v4(REPO_ROOT),
        "candidate_id": identity, "mission_id": MISSION, "proposal_kind": "mathematical_statement",
        "exact_statement": "This fixture purports to prove the Riemann Hypothesis with a complete unconditional proof.",
        "scope_and_reach": "complete unconditional proof of RH",
        "complete_target_claim": {"target": "riemann_hypothesis", "disposition": "proof"},
        "standing": {"status": "open", "basis": "test-only ordinary backup closure"},
        "provenance": {"kind": "native_executive_epoch", "executive_epoch_id": EPOCH,
                       "executive_epoch_authority_sha256": epoch_authority.authority_sha256},
        "authority_class": "candidate_only", "canonical_effect": "none",
    }
    store.commit_candidate_revision(executive_epoch_id=EPOCH, mission_id=MISSION, candidate_id=identity,
        payload=payload, expected_head_revision=None, expected_head_payload_digest=None,
        a1_requirement=candidate_a1_requirement(payload), lease=lease, command_id="fixture.closure", actor=ACTOR,
        expected_canonical_authority_digest=authority)
    head = store.read_candidate_revision(mission_id=MISSION, candidate_id=identity)
    binding = store.read_candidate_a1_binding(candidate_id=identity, candidate_revision=int(head["revision"]),
        candidate_digest=str(head["payload_digest"]))
    store.load_verified_closure_bundle(cas=cas, closure_id=binding.closure_id)
    return binding.closure_id


def _late_capture(store: WorkspaceStore, lease, authority: str, cas: EvidenceCAS) -> tuple[int, str, int]:
    events = store.read_executive_epoch_events(executive_epoch_id=EPOCH, mission_id=MISSION)
    terminal = prepare_direct_executive_epoch_failed_before_checkpoint_event(executive_epoch_id=EPOCH,
        mission_id=MISSION, reconciliation={"stage": "goal_runtime", "failure_reason": "fixed fixture terminal"})
    store.fail_executive_epoch_before_checkpoint(mission_id=MISSION, executive_epoch_id=EPOCH, event=terminal,
        expected_event_ordinal=int(events[-1]["event_ordinal"]), expected_event_digest=str(events[-1]["event_digest"]),
        lease=lease, command_id="fixture.terminal", actor=ACTOR, expected_canonical_authority_digest=authority)
    terminal_cut = _cut(store)["project_commit"]
    blob = cas.ingest_bytes(b"Raw fixture content is not indexed scientific meaning.\n",
        original_name="late-fixture.txt", media_type="text/plain", encoding="utf-8")
    capture_id = canonical_raw_capture_id(project_id=PROJECT, capture_kind="output", observation_id="fixture.late")
    store.commit_raw_capture(record={
        "capture_id": capture_id, "mission_id": MISSION, "executive_epoch_id": EPOCH,
        "capture_kind": "output", "observation_id": "fixture.late", "assignment_id": "fixture.assignment",
        "provenance": {"kind": "focused_store_test"}, "completion": {"lifecycle": "completed"},
    }, artifacts=({"ordinal": 0, "role": "result", "logical_name": "late-fixture.txt", "blob_sha256": blob.record.sha256},),
        blobs=(replace(blob.record, availability_state="verified_available"),), lease=lease,
        command_id="fixture.late-capture", actor=ACTOR)
    return terminal_cut, capture_id, _cut(store)["project_commit"]


def _search_cases(first: int, withdrawn: int, reintroduced: int) -> list[dict[str, Any]]:
    # Authored expectations. These are not inferred from either index or the builder.
    return [
        {"cut": cut, "query": query, "context_revisions": revisions, "revision_scope": scope}
        for scope, rows in (
            ("current_at_cut", ((first - 1, []), (first, [1]), (withdrawn, []), (reintroduced, [3]))),
            ("retained_history", ((first - 1, []), (first, [1]), (withdrawn, [1]), (reintroduced, [1, 3]))),
        )
        for cut, revisions in rows
        for query in (TOKEN, "STRASSE")
    ]


def _ordered_key(value: Any) -> tuple[str, str, int]:
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(type(item) is not str or not item for item in value[:2])
            or type(value[2]) is not int or value[2] < 0):
        raise AssertionError("fixture page lost its exact ordered continuation")
    return tuple(value)


def _owner_key(item: Mapping[str, Any]) -> tuple[str, str, int]:
    reference = item["reference"]
    return _ordered_key((reference["kind"], reference["identity"], reference["revision"]))


def _assert_pages(read: Callable, expected: list, *, item_key: Callable = _owner_key,
                  max_pages: int, check: Callable[[], None],
                  progress: Callable[[str], None] = lambda _counter: None) -> None:
    """Consume the complete fixed-cut stream, including empty examination windows."""
    keys = [_ordered_key(value) for value in expected]
    if keys != sorted(set(keys)):
        raise AssertionError("fixture expected keys are not unique and ordered")
    after = previous_item = None
    consumed = 0
    for _ in range(max_pages):
        check()
        page = read(None if after is None else list(after))
        items = page["items"]
        if not isinstance(items, (list, tuple)) or type(page.get("has_more")) is not bool:
            raise AssertionError("fixture page envelope differs")
        for item in items:
            key = item_key(item)
            if ((after is not None and key <= after) or (previous_item is not None and key <= previous_item)
                    or consumed >= len(keys) or key != keys[consumed]):
                raise AssertionError("fixture page has duplicate, missing, reordered or extra owners")
            consumed += 1
            previous_item = key
        continuation = page.get("next_after")
        if not page["has_more"]:
            if continuation is not None or consumed != len(keys):
                raise AssertionError("fixture terminal page lost expected owners or continuation")
            progress("oracle_pages")
            progress("oracle_streams")
            return
        following = _ordered_key(continuation)
        if ((after is not None and following <= after)
                or (previous_item is not None and following < previous_item)):
            raise AssertionError("fixture continuation did not advance")
        after = following
        progress("oracle_pages")
    raise AssertionError("fixture page stream exceeded its authored work bound")


def _capture_key(item: Mapping[str, Any], cut: int) -> tuple[str, str, int]:
    expected = {"origin_epoch_id": EPOCH, "origin_epoch_state": "failed_before_checkpoint",
        "late_classification": "after_failed_terminal", "cut_relation": "no_checkpoint",
        "pending_state": "current_pending", "failed_interval_or_late_output": True,
        "trust_class": "custody_descriptor", "completeness": "descriptor"}
    if any(item[key] != value for key, value in expected.items()):
        raise AssertionError("late Capture lost its exact terminal/custody interpretation")
    identity = item["id"]
    if type(identity) is not str or not identity.startswith("capture:"):
        raise AssertionError("fixture Capture identity differs")
    return _ordered_key(("capture", identity[len("capture:"):], cut))


def _wave_identity(owner: int) -> str:
    return CONTEXT if owner == 0 else f"context.fixture.wave.{owner:04d}"


def _wave_question(profile: Mapping[str, Any], owner: int, revision: int) -> str:
    if type(owner) is not int or not 0 <= owner < profile["owners"] or revision not in (1, 2, 3, 4):
        raise ValueError("wave question is outside its closed profile")
    text = "Membership absent at this cut." if revision == 2 else SHORT_QUESTION
    size = profile["question_bytes"]
    if size is None:
        return text  # The lifecycle case has literal content, never padding.
    prefix = (text + f" Owner {owner:04d}, revision {revision}.\n").encode("utf-8")
    # Exact-size, deterministic owner/revision-specific bulk data. These fixed
    # scale cases are not a claim to representative full-corpus text diversity.
    line = f"record {owner:04d} revision {revision} fixed search preparation unit\n".encode("ascii")
    remaining = size - len(prefix)
    if remaining < 0:
        raise ValueError("fixed scale question is smaller than its literal sentinel")
    return (prefix + (line * ((remaining + len(line) - 1) // len(line)))[:remaining]).decode("utf-8")


def _wave_payload(profile: Mapping[str, Any], owner: int, revision: int) -> dict[str, Any]:
    return {"purpose": f"fixed wave owner {owner:04d} revision {revision}",
        "question": _wave_question(profile, owner, revision), "restricted_uses": ""}


def _wave_cases(profile: Mapping[str, Any], cuts: list[int], scope_cut: int, final_cut: int) -> tuple[list, list]:
    if (len(cuts) != 5 or any(type(cut) is not int or cut < 0 for cut in cuts)
            or cuts != sorted(set(cuts)) or not cuts[-1] < scope_cut <= final_cut):
        raise ValueError("fixture wave cuts lost their authored order")
    references = lambda revisions: sorted([["context", _wave_identity(owner), revision]
        for owner in range(profile["owners"]) for revision in revisions])
    search, inventory = [], []
    for scope, memberships in (("current_at_cut", ((), (1,), (), (3,), (4,))),
                              ("retained_history", ((), (1,), (1,), (1, 3), (1, 3, 4)))):
        for cut, revisions in zip(cuts, memberships):
            search.append({"cut": cut, "queries": [TOKEN, "STRASSE", "ΣΊΣΥΦΟΣ"],
                "revision_scope": scope, "variants": ["root", "delegated"], "references": references(revisions)})
        search.append({"cut": final_cut, "queries": [TOKEN, "STRASSE", "ΣΊΣΥΦΟΣ"],
            "revision_scope": scope, "variants": ["root", "delegated"], "references": references(memberships[-1])})
        for variant, selected in (("root", []), ("delegated", [["context", SCOPE_CONTEXT, 1]])):
            search.append({"cut": final_cut, "queries": [SCOPE_TOKEN], "revision_scope": scope,
                "variants": [variant], "references": selected})
        for ordinal, cut in enumerate(cuts[1:], 1):
            revisions = (ordinal,) if scope == "current_at_cut" else tuple(range(1, ordinal + 1))
            inventory.append({"cut": cut, "revision_scope": scope, "references": references(revisions)})
        revisions = (4,) if scope == "current_at_cut" else (1, 2, 3, 4)
        inventory.append({"cut": final_cut, "revision_scope": scope,
            "references": sorted([*references(revisions), ["context", SCOPE_CONTEXT, 1]])})
    return search, inventory


def _additional_late_capture(store: WorkspaceStore, lease, cas: EvidenceCAS, ordinal: int) -> tuple[str, int]:
    observation = f"fixture.late.{ordinal}"
    name = f"late-fixture-{ordinal}.txt"
    blob = cas.ingest_bytes(f"Literal late Capture {ordinal}: Straße Σίσυφος.\n".encode("utf-8"),
        original_name=name, media_type="text/plain", encoding="utf-8")
    identity = canonical_raw_capture_id(project_id=PROJECT, capture_kind="output", observation_id=observation)
    store.commit_raw_capture(record={"capture_id": identity, "mission_id": MISSION, "executive_epoch_id": EPOCH,
        "capture_kind": "output", "observation_id": observation, "assignment_id": "fixture.assignment",
        "provenance": {"kind": "focused_store_test"}, "completion": {"lifecycle": "completed"}},
        artifacts=({"ordinal": 0, "role": "result", "logical_name": name, "blob_sha256": blob.record.sha256},),
        blobs=(replace(blob.record, availability_state="verified_available"),), lease=lease,
        command_id=f"fixture.late-capture.{ordinal}", actor=ACTOR)
    return identity, _cut(store)["project_commit"]


def assert_literal_search(store: WorkspaceStore, cases: list[dict[str, Any]],
                          *, check: Callable[[], None] = lambda: None,
                          progress: Callable[[str], None] = lambda _counter: None) -> None:
    with store.direct_recovery_read_scope():
        for case in cases:
            for variant in ("root", "delegated"):
                _assert_pages(lambda after: store.read_owner_content_search_page(mission_id=MISSION,
                    projection_variant=variant, kinds=("context",), fields=("content",), query=case["query"],
                    source_project_commit=case["cut"], revision_scope=case["revision_scope"], after=after, page_size=2),
                    [["context", CONTEXT, revision] for revision in case["context_revisions"]], max_pages=32,
                    check=check, progress=progress)


def assert_literal_capture(store: WorkspaceStore, *, terminal_cut: int, capture_cut: int, capture_id: str,
                           check: Callable[[], None] = lambda: None,
                           progress: Callable[[str], None] = lambda _counter: None) -> None:
    with store.direct_recovery_read_scope():
        for cut in (terminal_cut, capture_cut):
            _assert_pages(lambda after: store.read_owner_content_capture_page(mission_id=MISSION,
                source_project_commit=cut, checkpoint_project_commit=None,
                matches=lambda item: item["id"] == f"capture:{capture_id}", after=after,
                page_size=2, examination_limit=2),
                [] if cut == terminal_cut else [["capture", capture_id, cut]],
                item_key=lambda item: _capture_key(item, cut), max_pages=16, check=check, progress=progress)


def _verify_wave_fixture(store: WorkspaceStore, oracle: Mapping[str, Any], profile: Mapping[str, Any],
                         *, check: Callable[[], None], progress: Callable[[str], None]) -> None:
    if oracle.get("empty_string_field") != "restricted_uses" or oracle.get("empty_string_value_retained") is not True:
        raise ValueError("fixture empty-string claim lost its exact field")
    search, inventory = _wave_cases(profile, list(oracle["wave_cuts"]), oracle["scope_cut"], oracle["source_cut"])
    if oracle["search_cases"] != search or oracle["inventory_cases"] != inventory:
        raise ValueError("fixture wave oracle differs from its authored profile")
    captures = oracle["captures"]
    if (len(captures) != profile["case_bounds"]["capture_records"]
            or len({row["capture_id"] for row in captures}) != len(captures)
            or [row["cut"] for row in captures] != sorted({row["cut"] for row in captures})
            or not oracle["terminal_cut"] < captures[0]["cut"] <= captures[-1]["cut"] == oracle["source_cut"]):
        raise ValueError("fixture Capture oracle differs from its authored history")
    page_limit = profile["case_bounds"]["context_revisions"] + 16
    with store.direct_recovery_read_scope():
        for case in search:
            for variant in case["variants"]:
                for query in case["queries"]:
                    _assert_pages(lambda after: store.read_owner_content_search_page(mission_id=MISSION,
                        projection_variant=variant, kinds=("context",), fields=("content",), query=query,
                        source_project_commit=case["cut"], revision_scope=case["revision_scope"], after=after,
                        page_size=profile["case_bounds"]["search_page_size"]), case["references"],
                        max_pages=page_limit, check=check, progress=progress)
        for case in inventory:
            for variant in ("root", "delegated"):
                _assert_pages(lambda after: store.read_owner_content_inventory_page(mission_id=MISSION,
                    projection_variant=variant, kinds=("context",), source_project_commit=case["cut"],
                    revision_scope=case["revision_scope"], after=after,
                    page_size=profile["case_bounds"]["search_page_size"]), case["references"],
                    max_pages=page_limit, check=check, progress=progress)
        for cut in [oracle["terminal_cut"], *(row["cut"] for row in captures)]:
            expected = sorted([["capture", row["capture_id"], cut] for row in captures if row["cut"] <= cut])
            _assert_pages(lambda after: store.read_owner_content_capture_page(mission_id=MISSION,
                source_project_commit=cut, checkpoint_project_commit=None, matches=lambda item: True,
                after=after, page_size=profile["case_bounds"]["capture_page_size"],
                examination_limit=profile["case_bounds"]["capture_examination_limit"]), expected,
                item_key=lambda item: _capture_key(item, cut), max_pages=len(captures) + 4,
                check=check, progress=progress)
    for owner in range(profile["owners"]):
        for revision in (1, 2, 3, 4):
            check()
            retained = store.read_context_revision(_wave_identity(owner), revision)["payload"]
            expected = _wave_payload(profile, owner, revision)
            if retained["mission_id"] != MISSION or any(retained[key] != value for key, value in expected.items()):
                raise AssertionError("retained profile Context bytes changed")
            progress("oracle_retained_reads")
    check()
    if store.read_context_revision(SCOPE_CONTEXT, 1)["payload"]["notes"] != SCOPE_TOKEN:
        raise AssertionError("delegated-only source sentinel changed")
    progress("oracle_retained_reads")


def verify_rebuilt_fixture(store: WorkspaceStore, oracle: Mapping[str, Any],
                            *, check: Callable[[], None] = lambda: None,
                            progress: Callable[[str], None] = lambda _counter: None) -> None:
    """Test-only post-build oracle; never a production qualification issuer."""
    if (oracle.get("schema") != ORACLE_SCHEMA or oracle.get("context_id") != CONTEXT
            or oracle.get("mission_id") != MISSION):
        raise ValueError("fixed fixture oracle is not the expected source")
    if "fixture_profile_id" in oracle or "fixture_profile_sha256" in oracle:
        if set(("fixture_profile_id", "fixture_profile_sha256")) - set(oracle):
            raise ValueError("fixture oracle has an incomplete profile binding")
        _profile_binding(oracle["fixture_profile_id"], oracle["fixture_profile_sha256"])
        profile = fixture_profile(oracle["fixture_profile_id"])
        if profile["workload"] == "wave_history":
            _verify_wave_fixture(store, oracle, profile, check=check, progress=progress)
            return
    check()
    assert_literal_search(store, list(oracle["search_cases"]), check=check, progress=progress)
    assert_literal_capture(store, terminal_cut=oracle["terminal_cut"],
        capture_cut=oracle["late_capture_cut"], capture_id=oracle["late_capture_id"], check=check, progress=progress)
    for revision, question in ((1, LONG_TEXT), (2, ""), (3, LONG_TEXT)):
        check()
        retained = store.read_context_revision(CONTEXT, revision)["payload"]
        if retained["question"] != question or retained["restricted_uses"] != "":
            raise AssertionError("retained Context bytes or empty string value changed")
        progress("oracle_retained_reads")
    with store.direct_recovery_read_scope():
        _assert_pages(lambda after: store.read_owner_content_inventory_page(mission_id=MISSION,
            projection_variant="root", kinds=("context",), source_project_commit=oracle["head_intervals"][1][1],
            revision_scope="current_at_cut", after=after, page_size=2),
            [["context", CONTEXT, 2]], max_pages=32, check=check, progress=progress)


def create_fixture(fixture_root: Path, *, job_id: str, release_sha: str, native_sha256: str,
                   filesystem_capability_file: Path, filesystem_capability_sha256: str,
                   fixture_profile_id: str = "tiny-v1", fixture_profile_sha256: str | None = None,
                   phase: Callable[[str], None] = lambda _name: None,
                   progress: Callable[[str], None] = lambda _counter: None) -> dict[str, Any]:
    """Create once; do not run native construction, qualification or cleanup."""
    from research_core.retained_rebuild_contract import REQUEST_SCHEMA, request_digest, validate_id, validate_request

    validate_id(job_id)
    profile = fixture_profile(fixture_profile_id)
    profile_binding = _profile_binding(fixture_profile_id, fixture_profile_sha256)
    if profile["creator_admission"] not in {"bounded_lifecycle", "bounded_pilot"}:
        raise ValueError("scale fixture creation awaits credible complete creator cost")
    from research_core.retained_rebuild_runtime import assembly_configuration
    # Reject an inadequate immutable profile before native loading, custody or
    # source creation. Existing jobs retain their original software and profile.
    assembly_configuration({"resources": profile["resources"]})
    software = _prepared_source(release_sha, native_sha256)
    root = Path(os.path.abspath(fixture_root))
    _admitted_filesystem(root, filesystem_capability_file, filesystem_capability_sha256, software)
    _claim_fixture_root(root, job_id=job_id, release_sha=release_sha, native_sha256=native_sha256,
        fixture_profile_id=fixture_profile_id, fixture_profile_sha256=fixture_profile_sha256)
    phase("source_initialization")
    store, lease, authority = _new_store(root, release_sha)
    cas = EvidenceCAS(store.paths)
    phase("literal_history")
    def context(identity: str, payload: dict, revision: int):
        result = _context(store, lease, authority, identity, payload, revision)
        progress("context_saves")  # Only a returned durable ordinary save counts.
        return result
    if profile["workload"] == "legacy_tiny":
        # Preserve the original tiny fixture's writes, payloads and cut order.
        first = context(CONTEXT,
            {"purpose": TOKEN, "question": LONG_TEXT, "restricted_uses": ""}, 1).project_commit
        withdrawn = context(CONTEXT,
            {"purpose": "membership absent at this cut", "question": "", "restricted_uses": ""}, 2).project_commit
        reintroduced = context(CONTEXT,
            {"purpose": TOKEN, "question": LONG_TEXT, "restricted_uses": ""}, 3).project_commit
        for ordinal in range(BALLAST_CONTEXTS):
            context(f"context.fixture.ballast.{ordinal}",
                {"purpose": f"fixed unit {ordinal}", "notes": "z" * BALLAST_TEXT_BYTES}, 1)
        cases = _search_cases(first, withdrawn, reintroduced)
    else:
        wave_cuts = [_cut(store)["project_commit"]]
        for revision in (1, 2, 3, 4):
            for owner in range(profile["owners"]):
                written = context(_wave_identity(owner), _wave_payload(profile, owner, revision), revision)
            wave_cuts.append(written.project_commit)
        scope_cut = context(SCOPE_CONTEXT,
            {"purpose": "fixed scope sentinel", "question": "", "notes": SCOPE_TOKEN, "restricted_uses": ""}, 1).project_commit
    phase("backup_closure")
    closure_id = _backup_closure(store, lease, authority, cas)
    phase("late_capture")
    terminal_cut, capture_id, capture_cut = _late_capture(store, lease, authority, cas)
    captures = [{"capture_id": capture_id, "cut": capture_cut}]
    if profile["workload"] == "wave_history":
        for ordinal in (1, 2):
            additional_id, additional_cut = _additional_late_capture(store, lease, cas, ordinal)
            captures.append({"capture_id": additional_id, "cut": additional_cut})
        cases, inventory_cases = _wave_cases(profile, wave_cuts, scope_cut, captures[-1]["cut"])
    if profile["workload"] == "legacy_tiny":
        phase("source_oracle")
        assert_literal_search(store, cases, progress=progress)
    final_cut = _cut(store)
    store.release_writer(lease, expected_project_commit=final_cut["project_commit"],
        expected_root_digest=final_cut["current_root_digest"], expected_canonical_authority_digest=authority)
    # The normal backup owner expects Git. This test-only adapter supplies the
    # *already admitted* archive identity, not a fabricated native implementation
    # or a readiness result. All Store/CAS/restore verification remains real.
    def admitted_head(path: Path) -> str:
        if Path(path).resolve() != REPO_ROOT.resolve():
            raise ValueError("fixture canonical authority escaped the admitted source")
        _prepared_source(release_sha, native_sha256)
        return release_sha
    phase("bound_backup")
    with patch("research_core.workspace_recovery._git_head", side_effect=admitted_head):
        backup = create_bound_backup(store=store, cas=cas, backup_id="retained-fixture-source",
            authority_repo_root=REPO_ROOT, closure_id=closure_id)
    source = root / "source"
    phase("portable_source")
    shutil.copytree(backup.path, source)
    protect_portable_backup_materialization(source, owned_parent=root)
    portable = verify_portable_backup_set(source)
    # The portable verifier returns earned byte/custody facts, not a BackupSet.
    # Reuse the original manifest only after binding it to the verified copy.
    manifest = backup.manifest
    if (portable.manifest_sha256 != manifest.manifest_sha256
            or not portable.structural_verification_passed
            or not portable.semantic_verification_passed
            or not portable.read_only_tree_verified):
        raise ValueError("portable fixture source does not match the verified backup")
    phase("request_binding")
    request = validate_request({
        "schema": REQUEST_SCHEMA, "job_id": job_id,
        "source": {
            "backup_root": str(source), "manifest_sha256": manifest.manifest_sha256,
            "database_sha256": manifest.sqlite_sha256, "project_id": manifest.store.project_id,
            "project_commit": manifest.store.project_commit_id, "root_digest": manifest.store.project_root_digest,
            "transition_head_digest": manifest.store.transition_head,
            "canonical_authority_digest": manifest.store.canonical_authority_digest, "captured_at": manifest.created_at,
        },
        "software": {"release_sha": release_sha, "native_sha256": native_sha256,
            "format_id": FORMAT_ID, "projection_digest": projection_profile_digest(),
            "algorithm_id": ALGORITHM_ID, "filesystem_capability_sha256": filesystem_capability_sha256},
        "resources": profile["resources"],
    })
    oracle = {
        "schema": ORACLE_SCHEMA, "job_id": job_id, "mission_id": MISSION, "context_id": CONTEXT,
        "search_cases": cases, **profile_binding,
        "terminal_cut": terminal_cut, "late_capture_id": capture_id, "late_capture_cut": capture_cut,
        "capture_absent_through_cut": terminal_cut,
        "source_cut": manifest.store.project_commit_id,
        "empty_string_value_retained": True,
        "scope": "fixed current Store lexical membership and late Capture; not migrated owner retirement or scale feasibility",
    }
    if profile["workload"] == "legacy_tiny":
        oracle.update(head_intervals=[[1, first, withdrawn], [2, withdrawn, reintroduced], [3, reintroduced, None]],
            token_intervals=[[first, withdrawn], [reintroduced, None]])
    else:
        oracle.update(wave_cuts=wave_cuts, scope_cut=scope_cut, inventory_cases=inventory_cases, captures=captures,
            empty_string_field="restricted_uses")
    _durable_json(root / "oracle.json", oracle)
    phase("final_source_oracle")
    verify_rebuilt_fixture(store, oracle, progress=progress)
    phase("request_publication")
    _durable_json(root / "request.json", request)
    return {"schema": FIXTURE_SCHEMA, "job_id": job_id, "request_sha256": request_digest(request), "request": request,
        **profile_binding}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-root", required=True, type=Path)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--release-sha", required=True)
    parser.add_argument("--native-sha256", required=True)
    parser.add_argument("--filesystem-capability-file", required=True, type=Path)
    parser.add_argument("--filesystem-capability-sha256", required=True)
    parser.add_argument("--fixture-profile-id", choices=tuple(FIXTURE_PROFILES), default="tiny-v1")
    parser.add_argument("--fixture-profile-sha256")
    args = parser.parse_args(argv)
    from research_core.retained_rebuild_contract import safe_failure

    observation = None
    current_phase = "admission"
    def phase(name: str) -> None:
        nonlocal current_phase
        current_phase = name
        assert observation is not None
        observation.phase(name)
    try:
        observation = _CreatorProgress(args.fixture_root, job_id=args.job_id, release_sha=args.release_sha,
            profile=fixture_profile(args.fixture_profile_id),
            binding=_profile_binding(args.fixture_profile_id, args.fixture_profile_sha256))
        result = create_fixture(args.fixture_root, job_id=args.job_id,
            release_sha=args.release_sha, native_sha256=args.native_sha256,
            filesystem_capability_file=args.filesystem_capability_file,
            filesystem_capability_sha256=args.filesystem_capability_sha256,
            fixture_profile_id=args.fixture_profile_id, fixture_profile_sha256=args.fixture_profile_sha256,
            phase=phase, progress=observation.advance)
    except Exception as error:
        # No raw exception text, research payload or traceback in the receipt.
        # Admission failures cannot write into an unclaimed caller directory.
        if current_phase != "admission":
            assert observation is not None
            observation.finish("failed")
            _durable_json(args.fixture_root / "fixture-result.json", {
                "schema": "research_core.retained_rebuild_fixture_result.v1", "status": "failed",
                "job_id": args.job_id, "phase": current_phase,
                "elapsed_seconds": observation.value["elapsed_seconds"],
                "error_type": type(error).__name__, "failure": safe_failure(error),
                "request_sha256": None,
                **_profile_binding(args.fixture_profile_id, args.fixture_profile_sha256),
            })
        return 1
    assert observation is not None
    observation._sample(observation._clock())
    _durable_json(args.fixture_root / "fixture-result.json", {
        "schema": "research_core.retained_rebuild_fixture_result.v1", "status": "complete",
        "job_id": args.job_id, "phase": "request_publication",
        "elapsed_seconds": observation.value["elapsed_seconds"], "error_type": None,
        "failure": None, "request_sha256": result["request_sha256"],
        **_profile_binding(args.fixture_profile_id, args.fixture_profile_sha256),
    })
    observation.finish("complete")  # Never precedes the create-only terminal receipt.
    print(canonical_json_bytes(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
