"""Certify absent owners in both frozen posting maps and optionally in unchanged normal subtrees."""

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
NORMAL_FIELDS = PAGE_FIELDS | {"snapshot_cut", "anchors"}
SCOPE = ("base_cut", "projection_profile_digest", "roots")
V1 = "rhx.frozen-ordinary-owner-set.v1"
V2 = "rhx.frozen-ordinary-owner-set.v2"


def _request(role, offset, limit, root_digest, *, normal=False):
    op = "audit_normal_ordinary_owner_census" if normal else "audit_frozen_ordinary_owner_census"
    return {"op": op, "role": role, "offset": offset,
            "limit": limit, "root_sha256": root_digest}


def _uint(n):
    return type(n) is int and 0 <= n < 1 << 64


def _digests(owners, rows):
    if (not isinstance(owners, list) or len(owners) > rows or bool(owners) != bool(rows)
            or any(not isinstance(d, str) or not HEX.fullmatch(d) for d in owners)
            or any(a >= b for a, b in zip(owners, owners[1:]))):
        raise ValueError("invalid census owner digests")


def _anchors(pairs, rows):
    if type(pairs) is not list or bool(pairs) != bool(rows):
        raise ValueError("missing or unexpected normal census anchors")
    previous = 0
    for pair in pairs:
        if (type(pair) is not list or len(pair) != 2 or type(pair[0]) is not int or not previous < pair[0] < 1 << 63
                or not isinstance(pair[1], str) or not HEX.fullmatch(pair[1])):
            raise ValueError("invalid or unordered normal census anchor")
        previous = pair[0]


def _frozen_counts(roots):
    if type(roots) is not dict or set(roots) != set(ROLES):
        raise ValueError("census requires both frozen roots")
    counts = {}
    for role, root in roots.items():
        if root is not None and (type(root) is not dict or not _uint(root.get("count"))):
            raise ValueError("invalid frozen root count")
        counts[role] = 0 if root is None else root["count"]
    if not _uint(sum(counts.values())):
        raise ValueError("frozen census row counts overflow")
    return counts


def _validate_page(page, role, offset, limit, *, normal=False):
    fields = NORMAL_FIELDS if normal else PAGE_FIELDS
    if not isinstance(page, dict) or set(page) != fields or page["role"] != role or page["offset"] != offset:
        raise ValueError("census response does not match its requested interval")
    if any(not _uint(page[key]) for key in ("base_cut", "total_rows", "offset", "next_offset")):
        raise ValueError("invalid census row counts")
    for field in ("root_sha256", "projection_profile_digest"):
        if not isinstance(page[field], str) or not HEX.fullmatch(page[field]):
            raise ValueError("invalid census root or profile pin")
    counts = _frozen_counts(page["roots"])
    total, end = page["total_rows"], page["next_offset"]
    if ((not normal and total != counts[role]) or offset > total
            or end != min(offset + limit, total) or page["complete"] is not (end == total)):
        raise ValueError("census did not cover its exact ordinal extent")
    _digests(page["owner_sha256"], end - offset)
    if normal:
        if (not _uint(page["snapshot_cut"]) or page["snapshot_cut"] < page["base_cut"]
                or (page["snapshot_cut"] == page["base_cut"] and total)):
            raise ValueError("invalid normal census snapshot")
        _anchors(page["anchors"], end - offset)
    return {key: page[key] for key in SCOPE}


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


def generate(read, directory, *, limit=65536, progress=None, include_normal=False, release=None):
    """Return the receipt after both roots are exhausted. Resume only the same source.

    The caller supplies an authenticated native Store read. The private operator
    database keeps completed, hashed ranges across signals and process restarts.
    Normal ranges require one unchanged committed snapshot. The selected release
    can supply its already certified frozen half when both physical roots match.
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
        return _collect(db, read, directory, limit, progress, include_normal, release)


def _validate_normal(normal, base):
    if (type(normal) is not dict or set(normal) != {"snapshot_cut", *ROLES}
            or not _uint(normal["snapshot_cut"]) or normal["snapshot_cut"] < base):
        raise ValueError("invalid normal census snapshot")
    seen = set()
    for role in ROLES:
        group = normal[role]
        if (type(group) is not dict or set(group) != {"root_sha256", "total_rows", "owner_sha256", "anchors"}
                or type(group["root_sha256"]) is not str or not HEX.fullmatch(group["root_sha256"])
                or not _uint(group["total_rows"]) or (normal["snapshot_cut"] == base and group["total_rows"])):
            raise ValueError("invalid normal census group")
        _digests(group["owner_sha256"], group["total_rows"])
        _anchors(group["anchors"], group["total_rows"])
        # A single row range can intersect many nested anchors. This
        # bound applies only after assembling the complete physical group.
        if len(group["anchors"]) > group["total_rows"]:
            raise ValueError("normal census has more anchors than physical rows")
        for page_id, _ in group["anchors"]:
            if page_id in seen:
                raise ValueError("normal census anchor shared across roles")
            seen.add(page_id)


def _pinned_frozen(release, scope, snapshot):
    """Only a sealed release can supply a completed frozen census.

    The scope comes from authenticated normal reads on the selected Store.
    Never inherit the release's mutable coverage or an ambient environment pin.
    """
    from . import native_store, release_native_runtime

    if release is None:
        return None
    root = Path(release)
    selected = release_native_runtime._read_release(root)
    if selected is None or selected[2] == (None, None):
        return None
    name, pin = selected[2]
    path = root / release_native_runtime.FROZEN_OWNER_SET_NAME
    if str(path) != name:
        raise ValueError("installed frozen census path differs from its release")
    native_store._admission_custody(path, kind="frozen census")
    entry = _plain(path, protected=True)
    if not 0 < entry.st_size <= MAX_BYTES:
        raise ValueError("installed frozen census exceeds the native artifact limit")
    with path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) != entry.st_size or hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("installed frozen census differs from its pin")
    saved = loads_strict_json_object(raw)
    fields = {"schema", "owner_sha256", "row_counts", *SCOPE}
    if saved.get("schema") == V2:
        fields.add("normal")
    if saved.get("schema") not in (V1, V2) or set(saved) != fields:
        raise ValueError("invalid installed frozen census")
    if canonical_json_bytes({k: saved[k] for k in SCOPE}) != canonical_json_bytes(scope):
        return None
    if saved["schema"] == V2:
        _validate_normal(saved["normal"], scope["base_cut"])
        if saved["normal"]["snapshot_cut"] > snapshot:
            return None
    counts = _frozen_counts(scope["roots"])
    if canonical_json_bytes(saved["row_counts"]) != canonical_json_bytes(counts):
        raise ValueError("installed frozen census row counts differ")
    _digests(saved["owner_sha256"], sum(counts.values()))
    return saved["owner_sha256"]


def _role(db, read, role, limit, progress, scope, owners, *, normal=False, snapshot=None):
    key = f"normal.{role}" if normal else role
    offset = 0
    basis = None
    anchors = {}
    scope_bytes = None if scope is None else canonical_json_bytes(scope)
    while True:
        saved = db.execute("SELECT digest,body FROM ranges WHERE role=? AND start=?", (key, offset)).fetchone()
        if saved is None:
            pin = None if basis is None else basis[0]
            page = read(_request(role, offset, limit, pin, normal=normal))
        else:
            digest, raw = saved
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("census checkpoint digest differs")
            page = loads_strict_json_object(raw)
        selected = _validate_page(page, role, offset, limit, normal=normal)
        if saved is not None and offset == 0:
            # Even a fully checkpointed role must match the selected source.
            probe = read(_request(role, 0, 1, None, normal=normal))
            _validate_page(probe, role, 0, 1, normal=normal)
            keys = (*SCOPE, "root_sha256", "total_rows")
            if normal:
                keys += ("snapshot_cut",)
            if canonical_json_bytes([probe[k] for k in keys]) != canonical_json_bytes([page[k] for k in keys]):
                raise ValueError("census checkpoint belongs to different roots or snapshot")
        if scope is None:
            scope = selected
            scope_bytes = canonical_json_bytes(selected)
        current = (page["root_sha256"], page["total_rows"], page.get("snapshot_cut"))
        if (canonical_json_bytes(selected) != scope_bytes
                or (basis is not None and current != basis)
                or (snapshot is not None and snapshot != current[2])):
            raise ValueError("roots, extent, snapshot or projection changed during census")
        basis = current
        for page_id, sha in page.get("anchors", ()):
            if anchors.setdefault(page_id, sha) != sha:
                raise ValueError("conflicting normal census anchor")
        owners.update(page["owner_sha256"])
        if len(owners) * 67 + len(anchors) * 70 > MAX_BYTES:
            raise ValueError("frozen owner set would exceed the native artifact limit")
        if saved is None:
            raw = canonical_json_bytes(page)
            db.execute("INSERT INTO ranges VALUES(?,?,?,?)",
                       (key, offset, hashlib.sha256(raw).hexdigest(), raw))
            db.commit()
        offset = page["next_offset"]
        if progress is not None:
            row = {"role": role, "through": offset, "total": page["total_rows"],
                   "reused": saved is not None, "complete": page["complete"]}
            if normal:
                row.update(portion="normal", snapshot_cut=page["snapshot_cut"])
            progress(row)
        if page["complete"]:
            return scope, page, anchors


def _collect(db, read, directory, limit, progress, include_normal, release):
    scope = None
    normal = {}
    inherited = None
    if include_normal:
        for role in ROLES:
            owners = set()
            scope, page, anchors = _role(db, read, role, limit, progress, scope, owners,
                                         normal=True, snapshot=normal.get("snapshot_cut"))
            normal["snapshot_cut"] = page["snapshot_cut"]
            normal[role] = {"root_sha256": page["root_sha256"], "total_rows": page["total_rows"],
                            "anchors": [[i, anchors[i]] for i in sorted(anchors)],
                            "owner_sha256": sorted(owners)}
        _validate_normal(normal, scope["base_cut"])
        inherited = _pinned_frozen(release, scope, normal["snapshot_cut"])
    elif db.execute("SELECT 1 FROM ranges WHERE role LIKE 'normal.%' LIMIT 1").fetchone():
        raise ValueError("resume this census with --include-normal")

    def frozen_progress(row):
        progress(dict(row, portion="frozen") if include_normal else row)

    if inherited is None:
        union = set()
        for role in ROLES:
            scope, _, _ = _role(db, read, role, limit, frozen_progress if progress else None, scope, union)
        frozen = sorted(union)
    else:
        frozen = inherited
        if progress is not None:
            for role, count in _frozen_counts(scope["roots"]).items():
                frozen_progress({"role": role, "through": count, "total": count,
                                 "reused": True, "complete": True})

    header = {**scope, "row_counts": _frozen_counts(scope["roots"])}
    value = {"schema": V2 if include_normal else V1, **header, "owner_sha256": frozen}
    if include_normal:
        value["normal"] = normal
    artifact = canonical_json_bytes(value)
    if len(artifact) > MAX_BYTES:
        raise ValueError("frozen owner set exceeds the native artifact limit")
    version = "v2" if include_normal else "v1"
    receipt = {"schema": f"rhx.frozen-ordinary-owner-set-receipt.{version}", **header,
               "owner_count": len(frozen), "artifact_sha256": hashlib.sha256(artifact).hexdigest()}
    if include_normal:
        receipt["normal"] = {"snapshot_cut": normal["snapshot_cut"]}
        for role in ROLES:
            item = normal[role]
            receipt["normal"][role] = {"root_sha256": item["root_sha256"],
                                       "total_rows": item["total_rows"],
                                       "anchor_count": len(item["anchors"]),
                                       "owner_count": len(item["owner_sha256"])}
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
    parser.add_argument("--include-normal", action="store_true",
                        help="Issue a v2 asset from one stable committed snapshot. Check normal trees "
                             "in both roles and reuse a matching sealed release's frozen inventory when "
                             "available. SIGINT or SIGTERM stops after a range. Repeat with the same "
                             "snapshot, operation directory, option and limit to resume.")
    parser.add_argument("--parallel", action="store_true",
                        help="With --include-normal, use private readers pinned to the same WAL or sealed "
                             "snapshot. Writers can advance but WAL reclamation may wait. A signal stops "
                             "dispatch and saves the in-flight prefix. Resume requires the same snapshot.")
    args = parser.parse_args(argv)
    if args.parallel and not args.include_normal:
        parser.error("--parallel requires --include-normal")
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
            if args.parallel:
                from .parallel_ordinary_owner_census import generate_parallel
                receipt = generate_parallel(store, args.project, directory, release=args.release,
                                            limit=args.limit, progress=progress, stopped=lambda: stopped)
            else:
                receipt = generate(read, directory, limit=args.limit, progress=progress,
                                   include_normal=args.include_normal, release=args.release)
        except KeyboardInterrupt:
            return 130
    print(json.dumps(receipt), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
