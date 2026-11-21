"""Restore a private test copy of six scientific cuts made by the former producer.

The immutable input contains a BSD genesis, four participant materialization
operations and an actual participant-authored Context. It contains no CAS
objects. Each fresh test directory gets its own physical binding. The original
writer row and every authenticated scientific row are retained byte-for-byte.
"""
from contextlib import closing
import gzip
import hashlib
from pathlib import Path
import sqlite3

from research_core import workspace_store as store
from research_core.workspace_paths import WorkspacePaths, attest_current_principal, stable_principal_owner_binding

PROJECT = "project.birch_swinnerton_dyer"
MISSION = "mission.bsd.source"
ORIGINAL_RELEASE = "0000000000000000000000000000000000000000"
_IMAGE = Path(__file__).with_name("fixtures") / "ordinary-schema13-bsd-six-cuts.sqlite3.gz"
_SHA256 = "b07e03caf52dbf3f49cd12160bb4df0935735b1ec9b8a125529a905b65b11eba"
_HEAD = "329b47811e186864936988a874adbe847bc693d900f1b93b3dd13f0535613d29"


def create_incumbent_source(path: Path, *, owner: str | None = None, quiesce: bool = True) -> store.WorkspaceStore:
    """Create a synthetic test derivative only in an absent, private location."""
    raw = gzip.decompress(_IMAGE.read_bytes())
    if hashlib.sha256(raw).hexdigest() != _SHA256:
        raise ValueError("incorrect historical BSD test fixture")
    selected = WorkspacePaths.from_root(path)
    selected.root.mkdir(mode=0o700, exist_ok=False)
    paths = WorkspacePaths.from_root(selected.root)
    for directory in (paths.cas_sha256, paths.staging, paths.recovery, paths.backups):
        directory.mkdir(mode=0o700, parents=True)
    with paths.database.open("xb") as target:
        target.write(raw)
    owner = owner or stable_principal_owner_binding(attest_current_principal())
    with closing(sqlite3.connect(paths.database)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        head = connection.execute("SELECT project_id,current_project_commit,current_root_digest,lifecycle "
                                  "FROM workspace_metadata").fetchone()
        if tuple(head) != (PROJECT, 6, _HEAD, "quiesced"):
            raise ValueError("incorrect scientific source for historical fixture")
        prior = store._validated_writer_epoch_tail(connection, project_id=PROJECT)
        assert prior["epoch"] == 1 and prior["lifecycle"] == "quiesced"
        connection.execute("UPDATE workspace_metadata SET root_identity=? WHERE singleton=1", (paths.root_identity,))
        if owner != prior["owner"] or not quiesce:
            # Only the custody of this disposable test derivative varies. Epoch
            # 1 remains the actual recorded producer of every scientific cut.
            state = "quiesced" if quiesce else "active"
            local = dict(epoch=2, project_id=PROJECT, owner=owner, lifecycle=state, predecessor_epoch=1,
                         creation_basis="disposable test fixture enrollment", takeover_evidence_json=None,
                         created_at=prior["closed_at"], closed_at=prior["closed_at"] if quiesce else None)
            local["row_digest"] = store._writer_digest(local)
            connection.execute("INSERT INTO writer_epoch(epoch,project_id,owner,lifecycle,predecessor_epoch,"
                               "creation_basis,takeover_evidence_json,created_at,closed_at,row_digest) VALUES "
                               "(:epoch,:project_id,:owner,:lifecycle,:predecessor_epoch,:creation_basis,"
                               ":takeover_evidence_json,:created_at,:closed_at,:row_digest)", local)
            connection.execute("UPDATE workspace_metadata SET lifecycle=?,current_writer_epoch=? WHERE singleton=1",
                               (state, None if quiesce else 2))
    return store.WorkspaceStore.open(paths)
