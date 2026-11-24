"""Issue an absence accelerator by enumerating both authenticated, immutable posting maps."""

from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from .json_support import canonical_json_bytes, loads_strict_json_object
from .retained_rebuild_input import _plain
from .workspace_operation_lease import DirectoryKernelMutex
from .workspace_recovery import _fsync_directory

ROLES = ("current", "events")
ARTIFACT = "frozen-ordinary-owner-set.json"
MAX_BYTES = 64 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")
PAGE_FIELDS = {"role", "base_cut", "root_sha256", "total_rows", "offset", "next_offset",
               "complete", "owner_sha256", "projection_profile_digest", "roots"}


def _request(role, offset, limit, root_digest):
    return {"op": "audit_frozen_ordinary_owner_census", "role": role, "offset": offset,
            "limit": limit, "root_sha256": root_digest}


def _validate_page(page, role, offset, limit):
    if set(page) != PAGE_FIELDS or page["role"] != role or page["offset"] != offset:
        raise ValueError("frozen census response does not match its requested interval")
    if any(type(page[key]) is not int or page[key] < 0 for key in
           ("base_cut", "total_rows", "offset", "next_offset")):
        raise ValueError("invalid frozen census row counts")
    for field in ("root_sha256", "projection_profile_digest"):
        if not isinstance(page[field], str) or not HEX.fullmatch(page[field]):
            raise ValueError("invalid frozen census root or profile pin")
    roots = page["roots"]
    if type(roots) is not dict or set(roots) != set(ROLES):
        raise ValueError("frozen census requires both physical roots")
    root = roots[role]
    total, end = page["total_rows"], page["next_offset"]
    if (total != (0 if root is None else root["count"]) or offset > total
            or end != min(offset + limit, total) or page["complete"] is not (end == total)):
        raise ValueError("frozen census did not cover its exact ordinal extent")
    owners = page["owner_sha256"]
    if (not isinstance(owners, list) or any(not isinstance(s, str) or not HEX.fullmatch(s) for s in owners)
            or owners != sorted(set(owners)) or len(owners) > end - offset or bool(owners) != (end > offset)):
        raise ValueError("invalid frozen census owner digests")
    return {key: page[key] for key in ("base_cut", "projection_profile_digest", "roots")}


def _publish(directory, name, data):
    path = directory / name
    if os.path.lexists(path):
        _plain(path)
        if path.read_bytes() != data:
            raise ValueError("previously issued frozen census output differs")
        return
    with NamedTemporaryFile(dir=directory, prefix=".census-", delete=False) as f:
        temporary = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    _fsync_directory(directory)


def generate(read, directory, *, limit=65536, progress=None):
    """Return the receipt after both roots are exhausted. Resume only the same source.

    The caller supplies an authenticated native Store read. The private operator
    database keeps completed, hashed ranges across signals and process restarts.
    """
    directory = Path(directory)
    if type(limit) is not int or not 1 <= limit <= 65536:
        raise ValueError("frozen census page size must be in [1, 65536]")
    st = _plain(directory, directory=True)
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError("frozen census needs the issuing operator's private directory")
    dbpath = directory / "census.sqlite3"
    for path in (dbpath, directory / "census.sqlite3-journal"):
        if os.path.lexists(path):
            existing = _plain(path)
            if existing.st_uid != os.geteuid() or existing.st_mode & 0o022:
                raise ValueError("frozen census checkpoint is outside the issuer's custody")
    with (closing(DirectoryKernelMutex(directory)) as mutex, mutex.hold(),
          closing(sqlite3.connect(dbpath, timeout=0)) as db):
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS ranges(role TEXT, start INTEGER, "
                   "digest TEXT NOT NULL, body BLOB NOT NULL, PRIMARY KEY(role, start))")
        return _collect(db, read, directory, limit, progress)


def _collect(db, read, directory, limit, progress):
    scope = None
    counts = {}
    union = set()
    for role in ROLES:
        offset = 0
        pin = None
        while True:
            saved = db.execute("SELECT digest,body FROM ranges WHERE role=? AND start=?", (role, offset)).fetchone()
            if saved is None:
                page = read(_request(role, offset, limit, pin))
            else:
                digest, raw = saved
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("frozen census checkpoint digest differs")
                page = loads_strict_json_object(raw)
                # Bind even a fully checkpointed operation to the current native
                # issuer's actual source. No second full walk is required.
                if offset == 0:
                    probe = read(_request(role, 0, 1, None))
                    _validate_page(probe, role, 0, 1)
                    if any(probe[k] != page[k] for k in
                           ("roots", "base_cut", "projection_profile_digest", "root_sha256", "total_rows")):
                        raise ValueError("frozen census checkpoint belongs to different roots")
            selected = _validate_page(page, role, offset, limit)
            if scope is None:
                scope = selected
            if selected != scope or (pin is not None and pin != page["root_sha256"]):
                raise ValueError("frozen roots or projection changed during census")
            pin = page["root_sha256"]
            if saved is None:
                raw = canonical_json_bytes(page)
                db.execute("INSERT INTO ranges VALUES(?,?,?,?)",
                           (role, offset, hashlib.sha256(raw).hexdigest(), raw))
                db.commit()
            union.update(page["owner_sha256"])
            if len(union) * 67 > MAX_BYTES:
                raise ValueError("frozen owner set would exceed the native artifact limit")
            offset = page["next_offset"]
            if progress is not None:
                progress({"role": role, "through": offset, "total": page["total_rows"],
                          "reused": saved is not None, "complete": page["complete"]})
            if page["complete"]:
                counts[role] = offset
                break
    header = {**scope, "row_counts": counts}
    artifact = canonical_json_bytes({"schema": "rhx.frozen-ordinary-owner-set.v1", **header,
                                     "owner_sha256": sorted(union)})
    if len(artifact) > MAX_BYTES:
        raise ValueError("frozen owner set exceeds the native artifact limit")
    receipt = {"schema": "rhx.frozen-ordinary-owner-set-receipt.v1", **header, "owner_count": len(union),
               "artifact_sha256": hashlib.sha256(artifact).hexdigest()}
    _publish(directory, ARTIFACT, artifact)
    _publish(directory, "complete.json", canonical_json_bytes(receipt))
    return receipt


def main(argv=None):
    import argparse
    import json
    import signal
    import sys
    import time

    from . import native_store_profile
    from .mission_interface import MissionInterface
    from .release_native_runtime import release_native_environment
    from .workspace_store import _owner_content_binding_at_cut

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="Selected native release directory")
    parser.add_argument("--workspace", required=True, type=Path, help="Original or qualified staging Store")
    parser.add_argument("--project", required=True)
    parser.add_argument("--mission", required=True)
    parser.add_argument("--operation", required=True, type=Path,
                        help="Private existing directory outside the Store; use the same path to resume")
    parser.add_argument("--limit", type=int, default=65536, help="Authenticated rows per recoverable page")
    args = parser.parse_args(argv)
    directory = args.operation.resolve(strict=True)
    workspace = args.workspace.resolve(strict=True)
    if directory == workspace or workspace in directory.parents or directory in workspace.parents:
        parser.error("operation and Store directories must be separate")
    stopped = False
    def stop(_signal, _frame):
        nonlocal stopped
        stopped = True
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    last = 0.0
    def progress(row):
        nonlocal last
        now = time.monotonic()
        if now - last >= 1 or row["complete"] or stopped:
            print(json.dumps(row), file=sys.stderr, flush=True)
            last = now
        if stopped:
            raise KeyboardInterrupt
    with release_native_environment(args.release):
        mission = MissionInterface.open(workspace, args.project, args.mission, canonical_repo_root=args.release)
        store = mission._store
        def read(request):
            # Each bounded snapshot yields to the live writer independently.
            with store.direct_recovery_read_scope(), store.snapshot_connection() as connection:
                cut = store.read_metadata()["current_project_commit"]
                binding = _owner_content_binding_at_cut(connection, project_id=args.project,
                                                        source_project_commit=cut)
                index = native_store_profile.index(connection, binding["owner_content_index"], source_cut=cut)
                return index.bridge.call("rhx_read", index.descriptor, request)
        try:
            receipt = generate(read, directory, limit=args.limit, progress=progress)
        except KeyboardInterrupt:
            return 130
    print(json.dumps(receipt), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
