"""Fixed, retained *test source* for the closed staging rebuild rehearsal.

This creates a small real Store through ordinary APIs and a portable BackupSet;
it neither starts the rebuild nor attests readiness.  The caller must be the
source-bound staging lane.  Failures and completed fixture files are retained.
The fixed workload is deliberately not evidence of full-corpus scale feasibility.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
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
# Workload size, not an engine or research ceiling. No CLI scale selector exists.
BALLAST_CONTEXTS = 8
BALLAST_TEXT_BYTES = 256
FIXTURE_RESOURCES = {
    "workers": 2,
    "memory_bytes": 512 * 1024 * 1024,
    "disk_reserve_bytes": 256 * 1024 * 1024,
    "unit_target_ms": 1_000,
    "stop_timeout_seconds": 60,
}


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


def _claim_fixture_root(root: Path, *, job_id: str, release_sha: str, native_sha256: str) -> None:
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


def assert_literal_search(store: WorkspaceStore, cases: list[dict[str, Any]],
                          *, check: Callable[[], None] = lambda: None) -> None:
    with store.direct_recovery_read_scope():
        for case in cases:
            for variant in ("root", "delegated"):
                check()
                page = store.read_owner_content_search_page(mission_id=MISSION, projection_variant=variant,
                    kinds=("context",), fields=("content",), query=case["query"],
                    source_project_commit=case["cut"], revision_scope=case["revision_scope"])
                revisions = [item["reference"]["revision"] for item in page["items"]
                    if item["reference"]["identity"] == CONTEXT]
                if revisions != case["context_revisions"] or page.get("has_more", False):
                    raise AssertionError("fixed literal source history differs")


def assert_literal_capture(store: WorkspaceStore, *, terminal_cut: int, capture_cut: int, capture_id: str,
                           check: Callable[[], None] = lambda: None) -> None:
    with store.direct_recovery_read_scope():
        for cut in (terminal_cut, capture_cut):
            check()
            page = store.read_owner_content_capture_page(mission_id=MISSION, source_project_commit=cut,
                checkpoint_project_commit=None, matches=lambda item: item["id"] == f"capture:{capture_id}")
            items = page["items"]
            if page.get("has_more", False) or page.get("next_after") is not None:
                raise AssertionError("fixed Capture page unexpectedly requires continuation")
            if cut == terminal_cut:
                if items:
                    raise AssertionError("late Capture appeared before its committed origin")
                continue
            if len(items) != 1:
                raise AssertionError("late Capture is absent from its committed cut")
            expected = {"origin_epoch_id": EPOCH, "origin_epoch_state": "failed_before_checkpoint",
                "late_classification": "after_failed_terminal", "cut_relation": "no_checkpoint",
                "pending_state": "current_pending", "failed_interval_or_late_output": True,
                "trust_class": "custody_descriptor", "completeness": "descriptor"}
            if any(items[0][key] != value for key, value in expected.items()):
                raise AssertionError("late Capture lost its exact terminal/custody interpretation")


def verify_rebuilt_fixture(store: WorkspaceStore, oracle: Mapping[str, Any],
                            *, check: Callable[[], None] = lambda: None) -> None:
    """Test-only post-build oracle; never a production qualification issuer."""
    if (oracle.get("schema") != ORACLE_SCHEMA or oracle.get("context_id") != CONTEXT
            or oracle.get("mission_id") != MISSION):
        raise ValueError("fixed fixture oracle is not the expected source")
    check()
    assert_literal_search(store, list(oracle["search_cases"]), check=check)
    assert_literal_capture(store, terminal_cut=oracle["terminal_cut"],
        capture_cut=oracle["late_capture_cut"], capture_id=oracle["late_capture_id"], check=check)
    for revision, question in ((1, LONG_TEXT), (2, ""), (3, LONG_TEXT)):
        check()
        retained = store.read_context_revision(CONTEXT, revision)["payload"]
        if retained["question"] != question or retained["restricted_uses"] != "":
            raise AssertionError("retained Context bytes or empty string value changed")
    with store.direct_recovery_read_scope():
        check()
        page = store.read_owner_content_inventory_page(mission_id=MISSION, projection_variant="root",
            kinds=("context",), source_project_commit=oracle["head_intervals"][1][1],
            revision_scope="current_at_cut")
        rows = [item["reference"]["revision"] for item in page["items"]
            if item["reference"]["identity"] == CONTEXT]
        if rows != [2] or page.get("has_more", False):
            raise AssertionError("lexical withdrawal incorrectly removed the current owner")


def create_fixture(fixture_root: Path, *, job_id: str, release_sha: str, native_sha256: str,
                   filesystem_capability_file: Path, filesystem_capability_sha256: str,
                   phase: Callable[[str], None] = lambda _name: None) -> dict[str, Any]:
    """Create once; do not run native construction, qualification or cleanup."""
    from research_core.retained_rebuild_contract import REQUEST_SCHEMA, request_digest, validate_id, validate_request

    validate_id(job_id)
    software = _prepared_source(release_sha, native_sha256)
    root = Path(os.path.abspath(fixture_root))
    _admitted_filesystem(root, filesystem_capability_file, filesystem_capability_sha256, software)
    _claim_fixture_root(root, job_id=job_id, release_sha=release_sha, native_sha256=native_sha256)
    phase("source_initialization")
    store, lease, authority = _new_store(root, release_sha)
    cas = EvidenceCAS(store.paths)
    phase("literal_history")
    first = _context(store, lease, authority, CONTEXT,
        {"purpose": TOKEN, "question": LONG_TEXT, "restricted_uses": ""}, 1).project_commit
    withdrawn = _context(store, lease, authority, CONTEXT,
        {"purpose": "membership absent at this cut", "question": "", "restricted_uses": ""}, 2).project_commit
    reintroduced = _context(store, lease, authority, CONTEXT,
        {"purpose": TOKEN, "question": LONG_TEXT, "restricted_uses": ""}, 3).project_commit
    for ordinal in range(BALLAST_CONTEXTS):
        _context(store, lease, authority, f"context.fixture.ballast.{ordinal}",
            {"purpose": f"fixed unit {ordinal}", "notes": "z" * BALLAST_TEXT_BYTES}, 1)
    phase("backup_closure")
    closure_id = _backup_closure(store, lease, authority, cas)
    phase("late_capture")
    terminal_cut, capture_id, capture_cut = _late_capture(store, lease, authority, cas)
    cases = _search_cases(first, withdrawn, reintroduced)
    phase("source_oracle")
    assert_literal_search(store, cases)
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
            "format_id": "rhx-temporal-compact-v2", "projection_digest": projection_profile_digest(),
            "algorithm_id": "native-bulk-v1", "filesystem_capability_sha256": filesystem_capability_sha256},
        "resources": dict(FIXTURE_RESOURCES),
    })
    oracle = {
        "schema": ORACLE_SCHEMA, "job_id": job_id, "mission_id": MISSION, "context_id": CONTEXT,
        "search_cases": cases,
        "head_intervals": [[1, first, withdrawn], [2, withdrawn, reintroduced], [3, reintroduced, None]],
        "token_intervals": [[first, withdrawn], [reintroduced, None]],
        "terminal_cut": terminal_cut, "late_capture_id": capture_id, "late_capture_cut": capture_cut,
        "capture_absent_through_cut": terminal_cut,
        "source_cut": manifest.store.project_commit_id,
        "empty_string_value_retained": True,
        "scope": "fixed current Store lexical membership and late Capture; not migrated owner retirement or scale feasibility",
    }
    _durable_json(root / "oracle.json", oracle)
    phase("final_source_oracle")
    verify_rebuilt_fixture(store, oracle)
    phase("request_publication")
    _durable_json(root / "request.json", request)
    return {"schema": FIXTURE_SCHEMA, "job_id": job_id, "request_sha256": request_digest(request), "request": request}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-root", required=True, type=Path)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--release-sha", required=True)
    parser.add_argument("--native-sha256", required=True)
    parser.add_argument("--filesystem-capability-file", required=True, type=Path)
    parser.add_argument("--filesystem-capability-sha256", required=True)
    args = parser.parse_args(argv)
    from research_core.retained_rebuild_contract import safe_failure

    started = time.monotonic()
    current_phase = "admission"
    def phase(name: str) -> None:
        nonlocal current_phase
        current_phase = name
    try:
        result = create_fixture(args.fixture_root, job_id=args.job_id,
            release_sha=args.release_sha, native_sha256=args.native_sha256,
            filesystem_capability_file=args.filesystem_capability_file,
            filesystem_capability_sha256=args.filesystem_capability_sha256, phase=phase)
    except Exception as error:
        # No raw exception text, research payload or traceback in the receipt.
        # Admission failures cannot write into an unclaimed caller directory.
        if current_phase != "admission":
            _durable_json(args.fixture_root / "fixture-result.json", {
                "schema": "research_core.retained_rebuild_fixture_result.v1", "status": "failed",
                "job_id": args.job_id, "phase": current_phase,
                "elapsed_seconds": round(time.monotonic() - started, 6),
                "error_type": type(error).__name__, "failure": safe_failure(error),
                "request_sha256": None,
            })
        return 1
    _durable_json(args.fixture_root / "fixture-result.json", {
        "schema": "research_core.retained_rebuild_fixture_result.v1", "status": "complete",
        "job_id": args.job_id, "phase": "request_publication",
        "elapsed_seconds": round(time.monotonic() - started, 6), "error_type": None,
        "failure": None, "request_sha256": result["request_sha256"],
    })
    print(canonical_json_bytes(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
