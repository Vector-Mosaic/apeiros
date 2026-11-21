"""Immutable source for the small retained-derivative and transfer fixtures.

Release 00000000 authored two quiesced schema12 cuts of the same synthetic
mission.recovery. Cut 5 has the original Context, cut 7 its next two revisions.
Both have the same Candidate and its one CAS object. The archive contains
only those SQLite and CAS bytes, rather than a BackupSet or a native witness.
"""
from contextlib import closing
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile

from research_core.evidence_store import EvidenceCAS, cas_relative_path
from research_core.workspace_paths import WorkspacePaths
from research_core.workspace_store import WorkspaceStore


CONTEXT_ID = "context.retained-derivative-original"
_PROJECT = "project.riemann_hypothesis"
_CAS_SHA = "0faa50e171c4e8f014a489fe4ec05b0cd8a0d58d3349dc4cd73ebea0974dad74"
_CAS_MEMBER = "cas/" + _CAS_SHA[:2] + "/" + _CAS_SHA[2:]
_ARCHIVE = Path(__file__).parent / "fixtures" / "ordinary-schema12-recovery-source.tar.xz"


@lru_cache(maxsize=1)
def _frozen_source():
    raw = _ARCHIVE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != "58397fac40e632a8eb7d2f17fa69034b0854b6eb18597257361f04d6d14ff904":
        raise ValueError("retained recovery source fixture changed")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:xz") as archive:
        manifest = json.load(archive.extractfile("manifest.json"))
        members = {name: archive.extractfile(name).read()
                   for name in ("base.sqlite3", "tail.sqlite3", _CAS_MEMBER)}
    for name, body in members.items():
        if hashlib.sha256(body).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"retained recovery source member changed: {name}")
    if manifest["sha256"][_CAS_MEMBER] != _CAS_SHA:
        raise ValueError("retained recovery source lost its content-addressed object")
    return members, manifest["heads"]


def open_recovery_source(root, state):
    """Open one private source image, preserving its retained journal and cut."""
    members, heads = _frozen_source()
    body = members[state + ".sqlite3"]
    root.mkdir(mode=0o700, exist_ok=False)
    paths = WorkspacePaths.from_root(root)
    for directory in (paths.cas_sha256, paths.staging, paths.recovery, paths.backups):
        directory.mkdir(mode=0o700, parents=True)
    blob = root / cas_relative_path(_CAS_SHA)
    blob.parent.mkdir(mode=0o700)
    blob.write_bytes(members[_CAS_MEMBER])
    paths.database.write_bytes(body)
    with closing(sqlite3.connect(paths.database)) as connection, connection:
        head = connection.execute("SELECT project_id,schema_version,current_project_commit,current_root_digest,"
                                  "lifecycle,current_writer_epoch FROM workspace_metadata").fetchone()
        if head != (*heads[state], "quiesced", None) or head[:2] != (_PROJECT, 12):
            raise ValueError("retained recovery fixture head differs from its archived source cut")
        # Physical directory identity belongs to this test's fresh temporary root.
        connection.execute("UPDATE workspace_metadata SET root_identity=? WHERE singleton=1", (paths.root_identity,))
    return WorkspaceStore.open(paths, expected_project_id=_PROJECT)


def recovery_source_fixture():
    """Populate the existing lifecycle test helper from its genuine source and CAS."""
    from historical_schema12_fixture import _canonical_origin
    from test_workspace_recovery import REPO_ROOT, WorkspaceRecoveryTests
    from research_core.workspace_recovery import _remove_tree

    fixture = WorkspaceRecoveryTests("runTest")
    fixture.temporary = tempfile.TemporaryDirectory(prefix="retained-recovery-source-")
    fixture.addCleanup(fixture.temporary.cleanup)
    try:
        fixture.root = Path(fixture.temporary.name)
        fixture.store = open_recovery_source(fixture.root / "workspace", "base")
        fixture.project_id = _PROJECT
        fixture.mission_id = "mission.recovery"
        fixture.epoch_id = "epoch.recovery.fixture"
        fixture.paths = fixture.store.paths
        fixture.addCleanup(_remove_tree, fixture.paths.root, owned_parent=fixture.root, ignore_errors=True)
        fixture.cas = EvidenceCAS(fixture.paths)
        fixture.snapshot = _canonical_origin(fixture, REPO_ROOT, _PROJECT, fixture.store)
        fixture.canonical_bytes = fixture.snapshot.authorized_path.read_bytes()
        fixture.authority_digest = fixture.store.read_metadata()["canonical_authority_digest"]
        candidate_id = "candidate.recovery-closure"
        candidate = fixture.store.read_candidate_revision(mission_id=fixture.mission_id, candidate_id=candidate_id)
        binding = fixture.store.read_candidate_a1_binding(candidate_id=candidate_id,
            candidate_revision=candidate["revision"], candidate_digest=candidate["payload_digest"])
        fixture.closure = fixture.store.load_verified_closure_bundle(cas=fixture.cas, closure_id=binding.closure_id).manifest
        return fixture
    except BaseException:
        fixture.doCleanups()
        raise
