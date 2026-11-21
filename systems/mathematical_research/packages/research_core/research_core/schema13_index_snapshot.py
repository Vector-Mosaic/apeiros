"""Materialize the original serving cut for a same-file native index transition.

The database is the input to a projection job. The physical source and its
custodian remain in place. Pinning a WAL read transaction lets ordinary writes
continue while SQLite streams a consistent database, including committed WAL
pages. An unpublished attempt can restart at a later real cut. Once published,
the immutable snapshot and its original cut are reused.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from . import native_store, native_store_profile, workspace_schema as schema, workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .owner_content_projection import projection_profile_digest
from .retained_rebuild_contract import RebuildContractError
from .retained_rebuild_input import _identity, _plain
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import WorkspacePaths, _assert_no_reparse_chain

SCHEMA = "research_core.schema13_index_source_snapshot.v1"
REQUEST_SCHEMA = "research_core.schema13_journal_index_request.v1"
ALGORITHM_ID = "rhx-schema13-journal-replay-v1"
MAX_REQUEST_BYTES = 32 * 1024
_SOURCE_KEYS = {"backup_root", "manifest_sha256", "database_sha256", "project_id", "project_commit",
                "root_digest", "transition_head_digest", "canonical_authority_digest", "captured_at"}
_SOFTWARE_KEYS = {"release_sha", "native_sha256", "format_id", "projection_digest", "algorithm_id"}
_FIELDS = {
    "schema", "snapshot_dir", "workspace_root", "project_id", "mission_id", "root_identity",
    "workspace_identity", "original_database_identity", "project_commit", "root_digest",
    "transition_head_digest", "canonical_authority_digest", "incumbent_descriptor",
    "captured_at", "database_sha256", "database_size", "source_file_identity",
}


def _require(condition, message):
    if not condition:
        raise RebuildContractError("schema13 index snapshot: " + message)


def _absolute(path):
    path = Path(path)
    _require(path.is_absolute() and path == Path(os.path.normpath(path)), "expected a canonical absolute path")
    _assert_no_reparse_chain(path)
    return path


def _sync_dir(path):
    store.WorkspaceStore._fsync_checkpoint_source_directory(path)


def _move_into_unused_slot(source, target):
    try:
        store.WorkspaceStore._rename_checkpoint_source_noreplace(source, target)
    except store.CheckpointSourceError as exc:
        if exc.code == "checkpoint_source_claim_conflict":
            raise FileExistsError(target) from exc
        raise


def _enrollment(root, project_id, mission_id):
    paths = WorkspacePaths.from_root(_absolute(root))
    paths.revalidate_physical(require_root=True, require_database=True)
    directory, database = _plain(paths.root, directory=True), _plain(paths.database)
    _require(isinstance(project_id, str) and project_id and isinstance(mission_id, str) and mission_id,
             "project and Mission identities are required")
    return paths, dict(workspace_root=str(paths.root), project_id=project_id, mission_id=mission_id,
                       root_identity=paths.root_identity, workspace_identity=[directory.st_dev, directory.st_ino],
                       original_database_identity=[database.st_dev, database.st_ino])


def _cut(connection, enroll, *, sealed=False, cut=None, allow_published=False):
    """Verify held-snapshot scientific schema, selected Mission and one exact commitment."""
    _require(connection.in_transaction, "source read transaction is missing")
    physical = schema.verify_schema_contract(connection, schema_version=13, allow_sealed_delete=sealed)
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    _require(metadata is not None and metadata["project_id"] == enroll["project_id"]
             and metadata["root_identity"] == enroll["root_identity"]
             and (metadata["schema_version"], metadata["root_digest_version"]) == (13, 6)
             and metadata["operating_mode"] == "mission_runtime", "source Store enrollment differs")
    native = native_store_profile.has_profile(connection)
    _require((not native or (allow_published and cut is not None))
             and not connection.execute("SELECT 1 FROM workspace_root_contract_transition LIMIT 1").fetchone()
             and schema.owner_content_current_root_storage(metadata["application_version"]),
             "expected the original scientific Store created at schema13")
    project = enroll["project_id"]
    number = metadata["current_project_commit"] if cut is None else cut
    _require(type(number) is int and 0 < number <= metadata["current_project_commit"], "cut is outside the original Store")
    token = store._ACTIVE_SEALED_READ_SCHEMA.set((connection, project, physical)) if sealed else None
    try:
        object_id = store.TypedWorkspaceId(store.IdentityKind.MISSION, enroll["mission_id"])
        row = store._typed_head_from_connection(connection, object_id)
        _require(row is not None and store._validate_typed_revision_row(object_id, row).get("mission_id") == object_id.value,
                 "expected Mission owner is absent")
        bindings = store._root6_transition_bindings_at_cut(connection, project_id=project, project_commit_no=number)
        commit = store._exact_commit_row(connection, number)
        _require(commit is not None and bindings.owner_content_index is not None, "source cut has no original descriptor")
        if number == metadata["current_project_commit"]:
            _require(commit["root_digest"] == metadata["current_root_digest"]
                     and commit["transition_head_digest"] == metadata["transition_head_digest"]
                     and commit["canonical_authority_digest"] == metadata["canonical_authority_digest"],
                     "current Store metadata differs from its own authenticated cut")
        return dict(project_commit=number, root_digest=commit["root_digest"],
                    transition_head_digest=commit["transition_head_digest"],
                    canonical_authority_digest=commit["canonical_authority_digest"],
                    incumbent_descriptor=dict(bindings.owner_content_index))
    finally:
        if token is not None:
            store._ACTIVE_SEALED_READ_SCHEMA.reset(token)


def _progress(observe, phase, done, total):
    if observe is not None:
        observe(dict(phase=phase, completed_bytes=done, total_bytes=total))


def _hash(path, progress):
    identity = _identity(_plain(path, protected=True))
    digest = hashlib.sha256()
    with path.open("rb") as file:
        _require(_identity(os.fstat(file.fileno())) == identity, "database changed during open")
        while chunk := file.read(4 * 1024 * 1024):
            digest.update(chunk)
            _progress(progress, "hash", file.tell(), identity[2])
        _require(_identity(os.fstat(file.fileno())) == _identity(_plain(path, protected=True)) == identity,
                 "database changed while hashing")
    return digest.hexdigest(), identity


def _manifest(directory, *, published_as=None):
    _plain(directory, directory=True, protected=True)
    _require({p.name for p in directory.iterdir()} == {"manifest.json", "workspace.sqlite3"},
             "fixed directory must contain only the receipt and its protected database")
    path = directory / "manifest.json"
    identity = _identity(_plain(path, protected=True))
    _require(0 < identity[2] <= 65536, "manifest has unexpected size")
    raw = path.read_bytes()
    value = loads_strict_json_bytes(raw)
    _require(_identity(_plain(path, protected=True)) == identity and isinstance(value, dict)
             and set(value) == _FIELDS and value["schema"] == SCHEMA
             and value["snapshot_dir"] == str(published_as or directory) and canonical_json_bytes(value) == raw,
             "fixed manifest changed or has the wrong contract")
    return value


def _validate_original(value, workspace_root, project_id, mission_id):
    paths, enrollment = _enrollment(workspace_root, project_id, mission_id)
    _require(all(value[k] == v for k, v in enrollment.items()), "original physical Store binding differs")
    with closing(schema.open_snapshot_connection(paths.database)) as original:
        original.execute("BEGIN")
        cut = _cut(original, enrollment, cut=value["project_commit"], allow_published=True)
        _require(all(value[k] == v for k, v in cut.items()), "original Store no longer authenticates the captured cut")
    _require(_enrollment(workspace_root, project_id, mission_id)[1] == enrollment, "original physical identity changed")


def validate_enrollment(snapshot_dir, *, workspace_root, project_id, mission_id, manifest_sha256):
    """Recheck the exact issued request and original physical Store without reading the whole input file."""
    value = _manifest(_absolute(snapshot_dir))
    _require(hashlib.sha256(canonical_json_bytes(value)).hexdigest() == manifest_sha256,
             "manifest differs from the enrolled request")
    _require(_identity(_plain(Path(snapshot_dir) / "workspace.sqlite3", protected=True)) == value["source_file_identity"],
             "protected snapshot file identity differs")
    _validate_original(value, workspace_root, project_id, mission_id)
    return value


def validate_snapshot(snapshot_dir, *, workspace_root, project_id, mission_id, progress=None):
    """Reconcile complete fixed source bytes and their original physical enrollment."""
    directory = _absolute(snapshot_dir)
    value = _manifest(directory)
    _validate_original(value, workspace_root, project_id, mission_id)
    _validate_fixed_bytes(directory, value, progress)
    return value


def _validate_fixed_bytes(directory, value, progress):
    digest, identity = _hash(directory / "workspace.sqlite3", progress)
    _require(digest == value["database_sha256"] and identity == value["source_file_identity"]
             and value["database_size"] == identity[2], "materialized database bytes or file identity differ")
    with closing(schema.open_immutable_snapshot_connection(directory / "workspace.sqlite3")) as captured:
        captured.execute("BEGIN")
        captured_cut = _cut(captured, value, sealed=True)
    _require(all(value[k] == v for k, v in captured_cut.items()), "fixed cut differs from manifest")


def _begin_capture(directory, enrollment, progress):
    """Recover only this operation's marked unpublished SQLite construction."""
    work = directory.with_name(f".{directory.name}.schema13-in-progress")
    intent = {"schema": SCHEMA + ".preparing", "destination": str(directory), **enrollment}
    if work.exists():
        _plain(work, directory=True)
        names = {p.name for p in work.iterdir()}
        if names == {"manifest.json", "workspace.sqlite3"}:
            # Hard termination during the fsync/rename boundary. Treat a
            # complete immutable intermediate exactly like a published one.
            _plain(work / "manifest.json", protected=True)
            _plain(work / "workspace.sqlite3", protected=True)
            if _plain(work, directory=True).st_mode & 0o222:
                # Marker removal and directory protection are consecutive
                # operations. Only this enrolled completed image is adopted.
                _require((work / "manifest.json").stat().st_size <= 65536, "pending manifest too large")
                saved_bytes = (work / "manifest.json").read_bytes()
                pending = loads_strict_json_bytes(saved_bytes)
                _require(isinstance(pending, dict) and pending.get("schema") == SCHEMA
                         and pending.get("snapshot_dir") == str(directory)
                         and all(pending.get(k) == v for k, v in enrollment.items()),
                         "pending completed image has different enrollment")
                work.chmod(0o500)
            saved = _manifest(work, published_as=directory)
            _require(all(saved[k] == v for k, v in enrollment.items()), "prior completed capture has different enrollment")
            _validate_original(saved, enrollment["workspace_root"], enrollment["project_id"], enrollment["mission_id"])
            _validate_fixed_bytes(work, saved, progress)
            _move_into_unused_slot(work, directory)
            _sync_dir(directory.parent)
            return None
        marker = work / "capture.json"
        _require(names.issubset({"capture.json", "workspace.sqlite3", "workspace.sqlite3-wal",
                                 "workspace.sqlite3-shm", "workspace.sqlite3-journal", "manifest.json"})
                 and "capture.json" in names, "unrecognized unpublished input")
        _plain(marker, protected=True)
        _require(marker.stat().st_size == len(canonical_json_bytes(intent))
                 and marker.read_bytes() == canonical_json_bytes(intent), "unpublished enrollment differs")
        # No result was published and no external reader could have enrolled
        # this private path. The previous lease is gone; repeat only the copy.
        for path in work.iterdir():
            _plain(path)
        work.chmod(0o700)
        shutil.rmtree(work)
    seed = Path(tempfile.mkdtemp(prefix=f".{directory.name}-capture-", dir=directory.parent))
    try:
        marker = seed / "capture.json"
        with marker.open("xb") as stream:
            stream.write(canonical_json_bytes(intent))
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        _sync_dir(seed)
        _move_into_unused_slot(seed, work)
        _sync_dir(directory.parent)
    finally:
        if seed.exists():
            shutil.rmtree(seed)
    return work


def prepare_snapshot(workspace_root, project_id, mission_id, snapshot_dir, *, progress=None):
    """Atomically publish one sidecar-free snapshot in an unused private directory."""
    directory = _absolute(snapshot_dir)
    parent = directory.parent
    _plain(parent, directory=True)
    paths, enrollment = _enrollment(workspace_root, project_id, mission_id)
    _require(paths.root != directory and paths.root not in directory.parents and directory not in paths.root.parents,
             "projection job and original workspace must be disjoint")
    with acquire_kernel_lease(parent / f".{directory.name}.schema13-snapshot.lock",
                              format_name=SCHEMA, scope={"snapshot_dir": str(directory)}):
        if directory.exists():
            return validate_snapshot(directory, workspace_root=workspace_root, project_id=project_id,
                                     mission_id=mission_id, progress=progress)
        work = _begin_capture(directory, enrollment, progress)
        if work is None:
            return _manifest(directory)
        target = work / "workspace.sqlite3"
        published = False
        try:
            with closing(schema.open_snapshot_connection(paths.database)) as source:
                source.execute("BEGIN")
                cut = _cut(source, enrollment)
                when = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                page = source.execute("PRAGMA page_size").fetchone()[0]
                total = source.execute("PRAGMA page_count").fetchone()[0]
                _progress(progress, "copy", 0, page * total)

                def copied(status, left, count):
                    _require(status in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE), "online backup lost its pinned read")
                    _require(count == total and 0 <= left <= count, "pinned source page count changed")
                    _progress(progress, "copy", page * (count - left), page * count)

                with closing(sqlite3.connect(target, isolation_level=None)) as output:
                    output.execute("PRAGMA synchronous=FULL")
                    source.backup(output, pages=max(1, 4 * 1024 * 1024 // page), progress=copied)
                    _require(output.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete",
                             "materialization did not leave sidecar-free journal mode")
            _require(_enrollment(workspace_root, project_id, mission_id)[1] == enrollment, "original physical identity changed")
            _require({p.name for p in work.iterdir()} == {target.name, "capture.json"}, "unexpected materialization sidecars")
            target.chmod(0o400)
            with closing(schema.open_immutable_snapshot_connection(target)) as frozen:
                frozen.execute("BEGIN")
                _require(_cut(frozen, enrollment, sealed=True) == cut, "captured bytes do not reopen at the exact cut")
            digest, identity = _hash(target, progress)
            receipt = dict(schema=SCHEMA, snapshot_dir=str(directory), **enrollment, **cut, captured_at=when,
                           database_sha256=digest, database_size=identity[2], source_file_identity=identity)
            # No other process may open this unpublished directory under its
            # owner lease. Avoid a transient publication hardlink on crash.
            with (work / "manifest.json").open("xb") as stream:
                stream.write(canonical_json_bytes(receipt))
                stream.flush()
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
            (work / "capture.json").unlink()
            work.chmod(0o500)
            _sync_dir(work)
            _move_into_unused_slot(work, directory)
            published = True
            _sync_dir(parent)
            return receipt
        finally:
            if not published:
                work.chmod(0o700)
                shutil.rmtree(work)


def _write_once(path, raw):
    """Exclusive publication; a racing producer may own only the same exact bytes."""
    _require(path.is_absolute(), "output must be absolute")
    _plain(path.parent, directory=True)
    fd, name = tempfile.mkstemp(prefix=".schema13-publish-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
            os.fchmod(output.fileno(), 0o400)
            output.flush()
            os.fsync(output.fileno())
        try:
            _move_into_unused_slot(temporary, path)
        except FileExistsError:
            ident = _identity(_plain(path, protected=True))
            _require(ident[2] == len(raw) and path.read_bytes() == raw
                     and _identity(_plain(path, protected=True)) == ident, "different output already occupies target path")
    finally:
        temporary.unlink(missing_ok=True)
        _sync_dir(path.parent)


def _hex(value, width):
    return isinstance(value, str) and len(value) == width and re.fullmatch("[0-9a-f]+", value) is not None


def validate_request(value):
    """Validate the immutable replay contract without consulting job paths or a running engine."""
    _require(isinstance(value, Mapping) and set(value) == {"schema", "job_id", "source", "software"}
             and value["schema"] == REQUEST_SCHEMA and _hex(value["job_id"], 32), "invalid journal replay request")
    source, software = value["source"], value["software"]
    _require(isinstance(source, Mapping) and set(source) == _SOURCE_KEYS
             and isinstance(software, Mapping) and set(software) == _SOFTWARE_KEYS, "journal replay request fields differ")
    root = source["backup_root"]
    _require(isinstance(root, str) and 0 < len(root) <= 4096 and "\x00" not in root and Path(root).is_absolute()
             and str(Path(os.path.normpath(root))) == root, "invalid fixed source directory")
    _require(isinstance(source["project_id"], str) and 0 < len(source["project_id"]) <= 256
             and source["project_id"].strip() == source["project_id"] and "\x00" not in source["project_id"]
             and type(source["project_commit"]) is int and 0 < source["project_commit"] < 2**63,
             "invalid fixed-cut project or commit")
    _require(all(_hex(source[field], 64) for field in
                 ("manifest_sha256", "database_sha256", "root_digest", "transition_head_digest", "canonical_authority_digest")),
             "invalid source commitment")
    captured = source["captured_at"]
    _require(isinstance(captured, str) and len(captured) <= 64, "invalid capture timestamp")
    try:
        when = datetime.fromisoformat(captured)
    except ValueError as error:
        raise RebuildContractError("invalid journal replay capture timestamp") from error
    _require(when.tzinfo is not None and when.utcoffset() == timezone.utc.utcoffset(when),
             "capture timestamp requires an explicit UTC offset")
    _require(_hex(software["release_sha"], 40) and _hex(software["native_sha256"], 64)
             and software["format_id"] == native_store.FORMAT_ID and software["projection_digest"] == projection_profile_digest()
             and software["algorithm_id"] == ALGORITHM_ID, "unsupported journal replay software or projection")
    # All scalar leaves above are immutable; own the two nested containers as well.
    request = dict(schema=value["schema"], job_id=value["job_id"], source=dict(source), software=dict(software))
    _require(len(canonical_json_bytes(request)) <= MAX_REQUEST_BYTES, "encoded journal replay request is too large")
    return request


def request_digest(request):
    return hashlib.sha256(canonical_json_bytes(validate_request(request))).hexdigest()


def read_request(path):
    """Read one protected, canonical replay request without following a replacement."""
    path = _absolute(path)
    identity = _identity(_plain(path, protected=True))
    _require(0 < identity[2] <= MAX_REQUEST_BYTES, "journal replay request has unexpected size")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        _require(_identity(os.fstat(fd)) == identity, "journal replay request changed during open")
        raw = stream.read(MAX_REQUEST_BYTES + 1)
        _require(len(raw) == identity[2]
                 and _identity(os.fstat(fd)) == _identity(_plain(path, protected=True)) == identity,
                 "journal replay request changed during read")
    value = validate_request(loads_strict_json_bytes(raw))
    _require(canonical_json_bytes(value) == raw, "journal replay request is not canonical")
    return value


def prepare_request(snapshot_dir, request_path, *, release_sha, native_sha256, job_id):
    """Bind direct replay from the original zero cut through this exact enrolled snapshot."""
    directory, path = _absolute(snapshot_dir), _absolute(request_path)
    _require(directory != path and directory not in path.parents, "request must be outside the fixed source")
    manifest = _manifest(directory)
    manifest = validate_snapshot(directory, **{key: manifest[key] for key in ("workspace_root", "project_id", "mission_id")})
    source = {k: manifest[k] for k in ("captured_at", "project_id", "project_commit", "canonical_authority_digest",
                                        "root_digest", "transition_head_digest", "database_sha256")}
    software = dict(release_sha=release_sha, native_sha256=native_sha256, format_id=native_store.FORMAT_ID,
                    projection_digest=projection_profile_digest(), algorithm_id=ALGORITHM_ID)
    request = validate_request(dict(schema=REQUEST_SCHEMA, job_id=job_id, software=software,
                                    source=dict(backup_root=str(directory),
                                                manifest_sha256=hashlib.sha256(canonical_json_bytes(manifest)).hexdigest(),
                                                **source)))
    _write_once(path, canonical_json_bytes(request))
    _require(read_request(path) == request, "persisted request differs")
    return request
