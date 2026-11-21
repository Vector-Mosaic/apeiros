"""Small authenticated, pre-native Mission fixtures; no historical executable is needed.

The archive holds quiesced, schema12/root6 test databases from the genuine
ordinary-index producer. It contains no CAS objects. Restore preserves all
scientific and writer history. Only the disposable directory's physical
identity is enrolled before the current native introduction driver opens it.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
from types import SimpleNamespace
from unittest.mock import patch

from research_core.workspace_paths import WorkspacePaths

ORIGINAL_RELEASE = "0000000000000000000000000000000000000000"
_ARCHIVE = Path(__file__).with_name("fixtures") / "ordinary-schema12-mission-history.tar.xz"
_ARCHIVE_SHA256 = "b5cc2029c76dadc000ff7a8732116f43d5e2a5f260b0f25828a9dc0f8dc442b8"
_PROJECT = {"project.rh": "rh-test", "project.riemann_hypothesis": "rh",
            "project.birch_swinnerton_dyer": "bsd"}
_ENDING = {None: "open", ("schema13-fixture.close-original-epoch", "schema13-test-host"): "closed",
           ("organization-fixture.close-original-epoch", "organization-test-host"): "organization"}


@lru_cache(maxsize=1)
def _frozen_images():
    body = _ARCHIVE.read_bytes()
    if hashlib.sha256(body).hexdigest() != _ARCHIVE_SHA256:
        raise ValueError("historical schema12 fixture archive changed")
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:xz") as archive:
        manifest = json.load(archive.extractfile("manifest.json"))
        images = {}
        for name, digest, size, _compressed_size, head in manifest:
            image = archive.extractfile(name + ".sqlite3").read()
            if len(image) != size or hashlib.sha256(image).hexdigest() != digest:
                raise ValueError("historical schema12 database differs from its manifest")
            images[name] = image, tuple(head)
    return images


def _restore(root, project, state):
    from research_core.workspace_store import WorkspaceStore

    image, head = _frozen_images()[_PROJECT[project] + "-" + state]
    if head[0:2] != (project, 12) or head[-2:] != ("quiesced", None):
        raise ValueError("historical test source has unexpected project, schema or custody")
    selected = WorkspacePaths.from_root(root)
    selected.root.mkdir(mode=0o700, exist_ok=False)
    paths = WorkspacePaths.from_root(selected.root)
    for directory in (paths.cas_sha256, paths.staging, paths.recovery, paths.backups):
        directory.mkdir(mode=0o700, parents=True)
    with paths.database.open("xb") as destination:
        destination.write(image)
    with closing(sqlite3.connect(paths.database)) as connection, connection:
        actual = connection.execute("SELECT project_id,schema_version,current_project_commit,current_root_digest,"
                                    "lifecycle,current_writer_epoch FROM workspace_metadata").fetchone()
        if actual != head:
            raise ValueError("historical fixture head differs from its authenticated manifest")
        if connection.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise ValueError("historical test workspace could not enable ordinary WAL operation")
        connection.execute("UPDATE workspace_metadata SET root_identity=? WHERE singleton=1", (paths.root_identity,))
    return WorkspaceStore.open(paths, expected_project_id=project)


def _canonical_origin(testcase, repo_root, project, store):
    from research_core.canonical_snapshot import load_canonical_snapshot
    from research_core.workspace_store import _verified_live_canonical_authority, canonical_payload

    result = load_canonical_snapshot(repo_root, project_id=project, source_commit=ORIGINAL_RELEASE)
    testcase.assertTrue(result.ok, result.failure)
    expected = _verified_live_canonical_authority(result.value, project_id=project)
    testcase.assertEqual(store.read_metadata()["canonical_authority_digest"], canonical_payload(expected).sha256)
    return result.value


def _introduce_native(testcase, fixture):
    from research_core import native_store_profile, workspace_schema, workspace_store
    from test_native_store import NativeStoreColdOpenTests

    helper = NativeStoreColdOpenTests("runTest")
    testcase.addCleanup(helper.doCleanups)
    # The existing introduction driver normally selects the current schema.
    # Its authenticated source in this fixture predates schema13.
    verify = workspace_schema.verify_schema_contract
    def retained_schema(connection, **kwargs):
        kwargs.setdefault("schema_version", 12)
        return verify(connection, **kwargs)

    with patch.object(workspace_schema, "verify_schema_contract", side_effect=retained_schema):
        witness = helper.introduce(fixture)
    fixture.store = workspace_store.WorkspaceStore.open(fixture.store.paths)
    with closing(workspace_schema._connect_workspace(fixture.store.paths.database)) as connection:
        testcase.assertEqual(native_store_profile.witness(connection), witness)
    return helper, witness


def retained_transition_source(testcase, parent, *, project, canonical_commit, close_epoch):
    from test_workspace_store_successor_writes import REPO_ROOT, SuccessorWorkspaceWriterTests

    project = project or "project.rh"
    if parent.resolve(strict=True) != parent or any(parent.iterdir()):
        raise ValueError("historical test fixture requires a new, empty, absolute commissioning parent")
    fixture = SuccessorWorkspaceWriterTests("runTest")
    fixture.temporary = SimpleNamespace(name=str(parent))
    # The builder's test request accepts an explicit commissioning release.
    # The restored Mission always keeps its original canonical authority.
    fixture.commissioning_source_commit = canonical_commit or ORIGINAL_RELEASE
    fixture.store = _restore(parent / "workspace", project, _ENDING[close_epoch])
    fixture.canonical_snapshot = _canonical_origin(testcase, REPO_ROOT, project, fixture.store)
    fixture.mission_id = "mission.1"
    fixture.executive_epoch_id = "epoch.successor-writer.1"
    fixture.authority_digest = fixture.store.read_metadata()["canonical_authority_digest"]
    helper, witness = _introduce_native(testcase, fixture)
    return helper, fixture, witness


def retained_mission_interface(testcase, root, *, project_id, mission_id, canonical_root):
    from research_core.mission_interface import MissionInterface
    from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding

    if mission_id != "mission.1":
        raise ValueError("historical fixture has a different Mission identity")
    fixture = SimpleNamespace(
        temporary=SimpleNamespace(name=str(root.parent)),
        commissioning_source_commit=ORIGINAL_RELEASE, store=_restore(root, project_id, "interface"),
    )
    canonical = _canonical_origin(testcase, canonical_root, project_id, fixture.store)
    _introduce_native(testcase, fixture)
    metadata = fixture.store.read_metadata()
    fixture.store.claim_writer(
        owner=stable_principal_owner_binding(attest_current_principal()),
        creation_basis="continue historical native schema12 test Mission",
        expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
        expected_canonical_authority_digest=metadata["canonical_authority_digest"],
    )
    testcase.canonical = canonical
    return MissionInterface.open(root, project_id, mission_id, canonical_snapshot=canonical)
