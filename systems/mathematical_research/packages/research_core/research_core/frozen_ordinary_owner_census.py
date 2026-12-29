"""Certify absent owners in frozen posting maps and optional normal root inventories."""

from __future__ import annotations

from contextlib import ExitStack, closing
import hashlib
from itertools import tee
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
FRONTIER_FIELDS = (NORMAL_FIELDS - {"owner_sha256"}) | {"frontier"}
SCOPE = ("base_cut", "projection_profile_digest", "roots")
V1 = "rhx.frozen-ordinary-owner-set.v1"
V2 = "rhx.frozen-ordinary-owner-set.v2"
V3 = "rhx.frozen-ordinary-owner-set.v3"


def _request(role, offset, limit, root_digest, *, normal=False, complete_normal=False):
    op = "audit_normal_ordinary_owner_census" if normal else "audit_frozen_ordinary_owner_census"
    request = {"op": op, "role": role, "offset": offset,
               "limit": limit, "root_sha256": root_digest}
    if complete_normal:
        if not normal:
            raise ValueError("complete normal scope requested on a frozen role")
        request["complete_normal"] = True
    return request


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


def _validate_page(page, role, offset, limit, *, normal=False, frontier=False, complete_normal=False):
    fields = FRONTIER_FIELDS if frontier else NORMAL_FIELDS if normal else PAGE_FIELDS
    if complete_normal:
        # A v2 response from an old reader or a prior checkpoint cannot
        # certify that all the smaller roots were covered, even at one cut.
        if not normal or not isinstance(page, dict) or page.get("complete_normal") is not True:
            raise ValueError("census lacks complete normal coverage")
        fields = fields | {"complete_normal"}
    if not isinstance(page, dict) or set(page) != fields or page["role"] != role or page["offset"] != offset:
        raise ValueError("census response does not match its requested interval")
    if any(not _uint(page[key]) for key in ("base_cut", "total_rows", "offset", "next_offset")):
        raise ValueError("invalid census row counts")
    for field in ("root_sha256", "projection_profile_digest"):
        if not isinstance(page[field], str) or not HEX.fullmatch(page[field]):
            raise ValueError("invalid census root or profile pin")
    counts = _frozen_counts(page["roots"])
    total, end = page["total_rows"], page["next_offset"]
    if ((not normal and total != counts[role]) or not offset <= end <= total
            or (not frontier and end != min(offset + limit, total)) or page["complete"] is not (end == total)):
        raise ValueError("census did not cover its exact ordinal extent")
    if not frontier:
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


def generate(read, directory, *, limit=65536, progress=None, include_normal=False, release=None,
             incremental=False, complete_normal=False, _read_many=None):
    """Return the receipt after both roots are exhausted. Resume only the same source.

    The caller supplies an authenticated native Store read. The private operator
    database keeps completed, hashed ranges across signals and process restarts.
    Normal ranges require one unchanged committed snapshot. The selected release
    can supply its already certified frozen half when both physical roots match.
    complete_normal includes every physical normal root (v3). Incremental
    issuance rechecks every current subtree against the sealed v2 or v3
    proof before accepting any reuse.
    """
    directory = Path(directory)
    if type(limit) is not int or not 1 <= limit <= 65536:
        raise ValueError("frozen census page size must be in [1, 65536]")
    include_normal = include_normal or complete_normal
    if incremental and not include_normal:
        raise ValueError("incremental issuance requires --include-normal")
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
        if not incremental and db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='incremental_binding'").fetchone():
            raise ValueError("resume this census with --incremental")
        return _collect(db, read, directory, limit, progress, include_normal, release,
                        incremental=incremental, complete_normal=complete_normal, read_many=_read_many)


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


def _release_census(release):
    """Open the exact private asset from the installed descriptor, never the environment."""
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
    if saved.get("schema") in (V2, V3):
        fields.add("normal")
    if saved.get("schema") not in (V1, V2, V3) or set(saved) != fields:
        raise ValueError("invalid installed frozen census")
    return saved, pin


def _scope_difference(saved, scope, snapshot):
    for key in SCOPE:
        if canonical_json_bytes(saved[key]) != canonical_json_bytes(scope[key]):
            return key
    if saved["schema"] in (V2, V3):
        _validate_normal(saved["normal"], scope["base_cut"])
        if saved["normal"]["snapshot_cut"] > snapshot:
            return "snapshot_cut"
    counts = _frozen_counts(scope["roots"])
    if canonical_json_bytes(saved["row_counts"]) != canonical_json_bytes(counts):
        raise ValueError("installed frozen census row counts differ")
    _digests(saved["owner_sha256"], sum(counts.values()))
    return None


def _pinned_frozen(release, scope, snapshot):
    """Reuse only frozen owners matching the authenticated Store, never the normal supplement."""
    asset = _release_census(release)
    if asset is not None and _scope_difference(asset[0], scope, snapshot) is None:
        return asset[0]["owner_sha256"]
    return None


def check_installed(read, release):
    """Check a proposed release against one held native index snapshot.

    Matching roots are necessary for reuse. Only the writer checks individual
    subtree coverage on later cuts. This check neither issues nor adopts a set.
    """
    asset = _release_census(release)
    if asset is None:
        return {"status": "absent"}
    saved, pin = asset
    basis = None
    complete_normal = saved["schema"] == V3
    selected = {}
    for role in ROLES:
        page = read(_request(role, 0, 1, None, normal=True, complete_normal=complete_normal))
        scope = _validate_page(page, role, 0, 1, normal=True, complete_normal=complete_normal)
        selected[role] = (page["root_sha256"], page["total_rows"])
        current = canonical_json_bytes([scope, page["snapshot_cut"]])
        if basis is not None and current != basis:
            raise ValueError("inventory check requires one Store snapshot")
        basis = current
    cut = page["snapshot_cut"]
    mismatch = _scope_difference(saved, scope, cut)
    result = {"artifact_sha256": pin, "store_cut": cut, "base_cut": scope["base_cut"]}
    if mismatch is not None:
        return dict(result, status="inapplicable", mismatch=mismatch)
    normal = saved.get("normal")
    if complete_normal:
        result["complete_normal_at_issue"] = True
        if normal["snapshot_cut"] == cut:
            for role in ROLES:
                if selected[role] != (normal[role]["root_sha256"], normal[role]["total_rows"]):
                    return dict(result, status="inapplicable", mismatch=f"normal.{role}")
    rows = {role: normal[role]["total_rows"] if normal else 0 for role in ROLES}
    useful = any(saved["row_counts"].values()) or any(rows.values())
    return dict(result, status="matching_scope" if useful else "empty",
                frozen_rows=saved["row_counts"], normal_rows_at_issue=rows,
                issued_at_cut=normal["snapshot_cut"] if normal else None)


def _role(db, read, role, limit, progress, scope, owners, *, normal=False, snapshot=None, complete_normal=False):
    key = f"normal.{role}" if normal else role
    offset = 0
    basis = None
    anchors = {}
    scope_bytes = None if scope is None else canonical_json_bytes(scope)
    while True:
        saved = db.execute("SELECT digest,body FROM ranges WHERE role=? AND start=?", (key, offset)).fetchone()
        if saved is None:
            pin = None if basis is None else basis[0]
            page = read(_request(role, offset, limit, pin, normal=normal, complete_normal=complete_normal))
        else:
            digest, raw = saved
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("census checkpoint digest differs")
            page = loads_strict_json_object(raw)
        selected = _validate_page(page, role, offset, limit, normal=normal, complete_normal=complete_normal)
        if saved is not None and offset == 0:
            # Even a fully checkpointed role must match the selected source.
            probe = read(_request(role, 0, 1, None, normal=normal, complete_normal=complete_normal))
            _validate_page(probe, role, 0, 1, normal=normal, complete_normal=complete_normal)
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


def _bind_incremental(db, name, value):
    """Bind checkpoints even when a role requires zero new physical reads."""
    raw = canonical_json_bytes(value)
    prior = db.execute("SELECT body FROM incremental_binding WHERE name=?", (name,)).fetchone()
    if prior is not None:
        if prior[0] != raw:
            raise ValueError("incremental census seed, plan or snapshot differs on resume")
        return
    db.execute("INSERT INTO incremental_binding VALUES(?,?)", (name, raw))
    db.commit()


def _project(read, role, progress, *, complete_normal=False):
    """Authenticate all eligible normal summaries and their disjoint frontier.

    The native request limit counts complete frontier subtrees here. Only the
    regular census reader below returns newly established owner identities.
    """
    offset = 0
    pin = None
    anchors = {}
    frontier = {}
    while True:
        request = dict(_request(role, offset, 1024, pin, normal=True, complete_normal=complete_normal),
                       frontier=True)
        page = read(request)
        selected = _validate_page(page, role, offset, request["limit"], normal=True, frontier=True,
                                  complete_normal=complete_normal)
        header = dict(selected, root_sha256=page["root_sha256"], total_rows=page["total_rows"],
                      snapshot_cut=page["snapshot_cut"])
        if pin is None:
            basis = header
            pin = page["root_sha256"]
        elif canonical_json_bytes(header) != canonical_json_bytes(basis):
            raise ValueError("normal census frontier basis changed")
        here = dict(page["anchors"])
        for page_id, digest in here.items():
            if anchors.setdefault(page_id, digest) != digest:
                raise ValueError("conflicting projected normal census anchor")
        spans = page["frontier"]
        if (type(spans) is not list or len(spans) > request["limit"]
                or (not page["complete"] and len(spans) != request["limit"])):
            raise ValueError("invalid normal census frontier extent")
        for span in spans:
            if (type(span) is not list or len(span) != 3 or any(not _uint(n) for n in span)
                    or span[0] not in here or span[0] in frontier
                    or span[1] != offset or not offset < span[2] <= page["next_offset"]):
                raise ValueError("invalid normal census frontier coverage")
            frontier[span[0]] = (offset, span[2])
            offset = span[2]
        if offset != page["next_offset"]:
            raise ValueError("incomplete normal census frontier coverage")
        if len(anchors) * 70 > MAX_BYTES:
            raise ValueError("normal census anchors exceed the native artifact limit")
        if progress is not None:
            progress(dict(role=role, portion="frontier", through=offset, total=page["total_rows"],
                          snapshot_cut=page["snapshot_cut"], complete=page["complete"]))
        if page["complete"]:
            return basis, anchors, frontier


def _changed_pages(db, read, read_many, role, requests):
    """Check the saved prefix against the freshly derived sparse read plan."""
    key = f"normal.{role}"
    for start, digest, raw in db.execute(
            "SELECT start,digest,body FROM ranges WHERE role=? ORDER BY start", (key,)):
        request = next(requests, None)
        if request is None or start != request["offset"] or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("incremental census checkpoint differs from its interval or digest")
        yield request, loads_strict_json_object(raw), True
    expected, work = tee(requests)
    pages = read_many(work) if read_many is not None else map(read, work)
    for request, page in zip(expected, pages, strict=True):
        yield request, page, False


def _seed(release, complete_normal):
    selected = _release_census(release)
    if selected is None or selected[0]["schema"] not in (V2, V3):
        raise ValueError("incremental issuance requires a sealed release with a pinned v2 or v3 census")
    if selected[0]["schema"] == V3 and not complete_normal:
        raise ValueError("refresh the v3 census with --complete-normal")
    return selected


def _changes(read, role, basis, anchors, frontier, seed, complete_normal):
    prior = seed["normal"][role]
    if seed["normal"]["snapshot_cut"] == basis["snapshot_cut"]:
        # V3 changes the forest selection and hence the continuation domain.
        # Compare a v2 seed with the v2 view of the very same snapshot, never
        # with the v3 pin and never treat smaller unvisited roots as covered.
        original = basis
        if complete_normal and seed["schema"] == V2:
            original = read(dict(_request(role, 0, 1, None, normal=True), frontier=True))
            _validate_page(original, role, 0, 1, normal=True, frontier=True)
            if (any(canonical_json_bytes(original[k]) != canonical_json_bytes(basis[k])
                    for k in (*SCOPE, "snapshot_cut")) or original["total_rows"] > basis["total_rows"]):
                raise ValueError("incremental census legacy view differs from the selected snapshot")
        if any(original[k] != prior[k] for k in ("root_sha256", "total_rows")):
            raise ValueError("incremental census seed differs at the same snapshot")
    known = dict(prior["anchors"])
    changed = []
    missing = set()
    reused = 0
    for page_id, (start, end) in frontier.items():
        if known.get(page_id) == anchors[page_id]:
            reused += end - start
        else:
            missing.add(page_id)
            if changed and changed[-1][1] == start:
                changed[-1] = (changed[-1][0], end)
            else:
                changed.append((start, end))
    return changed, missing, reused


def plan_incremental(read, release, *, limit=65536, progress=None, complete_normal=False):
    """Count changed physical ranges without issuing or accepting any proof.

    The reader holds a single authenticated snapshot. An issuance against
    another snapshot must project its own plan again.
    """
    if type(limit) is not int or not 1 <= limit <= 65536:
        raise ValueError("frozen census page size must be in [1, 65536]")
    seed, pin = _seed(release, complete_normal)
    report = {"seed_sha256": pin, "seed_snapshot_cut": seed["normal"]["snapshot_cut"],
              "seed_schema": seed["schema"], "target_schema": V3 if complete_normal else V2,
              "limit": limit}
    for role in ROLES:
        basis, anchors, frontier = _project(read, role, progress, complete_normal=complete_normal)
        if "snapshot_cut" not in report:
            report["snapshot_cut"] = basis["snapshot_cut"]
            mismatch = _scope_difference(seed, basis, basis["snapshot_cut"])
            if mismatch is not None:
                raise ValueError(f"incremental census seed differs in {mismatch}")
        elif (report["snapshot_cut"] != basis["snapshot_cut"]
              or any(canonical_json_bytes(seed[k]) != canonical_json_bytes(basis[k]) for k in SCOPE)):
            raise ValueError("incremental census requires one Store snapshot")
        changed, missing, reused = _changes(read, role, basis, anchors, frontier, seed, complete_normal)
        report[role] = {"root_sha256": basis["root_sha256"], "total_rows": basis["total_rows"],
                        "covered_by_seed": reused, "rows_to_read": basis["total_rows"] - reused,
                        "frontier_count": len(frontier), "changed_subtrees": len(missing),
                        "ranges_to_read": sum((end - start + limit - 1) // limit for start, end in changed)}
    return report


def _incremental(db, read, read_many, limit, progress, release, complete_normal):
    seed, pin = _seed(release, complete_normal)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='incremental_binding'").fetchone():
        if db.execute("SELECT 1 FROM ranges LIMIT 1").fetchone():
            raise ValueError("cannot reuse full census ranges for incremental issuance")
        db.execute("CREATE TABLE incremental_binding(name TEXT PRIMARY KEY, body BLOB NOT NULL)")
    _bind_incremental(db, "seed", [pin, limit, V3] if complete_normal else [pin, limit])
    normal = {}
    evidence = {"schema": "rhx.incremental-normal-census.v1", "seed_sha256": pin}
    for role in ROLES:
        basis, anchors, frontier = _project(read, role, progress, complete_normal=complete_normal)
        _bind_incremental(db, role, [basis, hashlib.sha256(canonical_json_bytes(
            [sorted(anchors.items()), list(frontier.items())])).hexdigest()])
        current = {key: basis[key] for key in SCOPE}
        cut = basis["snapshot_cut"]
        if not normal:
            mismatch = _scope_difference(seed, current, cut)
            if mismatch is not None:
                raise ValueError(f"incremental census seed differs in {mismatch}")
            scope = current
            normal["snapshot_cut"] = cut
            evidence["seed_snapshot_cut"] = seed["normal"]["snapshot_cut"]
        elif cut != normal["snapshot_cut"] or canonical_json_bytes(scope) != canonical_json_bytes(current):
            raise ValueError("incremental census requires one Store snapshot")
        changed, missing, reused = _changes(read, role, basis, anchors, frontier, seed, complete_normal)
        # V2 and V3 commit one union per role. Include the entire old union
        # if even one subtree matched. Never inherit stale anchors.
        owners = set(seed["normal"][role]["owner_sha256"]) if reused else set()
        total = basis["total_rows"]
        scanned = 0
        requests = (_request(role, at, min(limit, end - at), basis["root_sha256"],
                             normal=True, complete_normal=complete_normal)
                    for start, end in changed for at in range(start, end, limit))
        for request, page, saved in _changed_pages(db, read, read_many, role, requests):
            start = request["offset"]
            _validate_page(page, role, start, request["limit"], normal=True, complete_normal=complete_normal)
            if canonical_json_bytes({key: page[key] for key in basis}) != canonical_json_bytes(basis):
                raise ValueError("incremental census rows differ from the projected basis")
            for page_id, digest in page["anchors"]:
                if anchors.get(page_id) != digest:
                    raise ValueError("incremental census rows differ from projected anchors")
                missing.discard(page_id)
            owners.update(page["owner_sha256"])
            if len(owners) * 67 + len(anchors) * 70 > MAX_BYTES:
                raise ValueError("incremental census exceeds the native artifact limit")
            if not saved:
                raw = canonical_json_bytes(page)
                db.execute("INSERT INTO ranges VALUES(?,?,?,?)",
                           (f"normal.{role}", start, hashlib.sha256(raw).hexdigest(), raw))
                db.commit()
            scanned += page["next_offset"] - start
            if progress is not None:
                progress(dict(role=role, portion="normal", snapshot_cut=cut, through=page["next_offset"],
                              total=total, scanned_rows=scanned, covered_by_seed=reused,
                              complete=False, reused=saved))
        if missing or scanned + reused != total:
            raise ValueError("incremental census omitted a changed subtree or ordinal")
        normal[role] = {"root_sha256": basis["root_sha256"], "total_rows": total,
                        "anchors": [[i, anchors[i]] for i in sorted(anchors)], "owner_sha256": sorted(owners)}
        evidence[role] = {"covered_by_seed": reused, "scanned_rows": scanned,
                          "root_sha256": basis["root_sha256"]}
        if progress is not None:
            progress(dict(role=role, portion="normal", snapshot_cut=cut, through=total, total=total,
                          scanned_rows=scanned, covered_by_seed=reused, complete=True))
    _validate_normal(normal, scope["base_cut"])
    return scope, normal, seed["owner_sha256"], evidence


def _collect(db, read, directory, limit, progress, include_normal, release, *,
             incremental=False, complete_normal=False, read_many=None):
    scope = None
    normal = {}
    inherited = None
    if incremental:
        scope, normal, inherited, evidence = _incremental(db, read, read_many, limit, progress, release,
                                                        complete_normal)
    elif include_normal:
        for role in ROLES:
            owners = set()
            scope, page, anchors = _role(db, read, role, limit, progress, scope, owners,
                                         normal=True, snapshot=normal.get("snapshot_cut"),
                                         complete_normal=complete_normal)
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
    schema = V3 if complete_normal else V2 if include_normal else V1
    value = {"schema": schema, **header, "owner_sha256": frozen}
    if include_normal:
        value["normal"] = normal
    artifact = canonical_json_bytes(value)
    if len(artifact) > MAX_BYTES:
        raise ValueError("frozen owner set exceeds the native artifact limit")
    version = schema.rsplit(".", 1)[1]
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
    if incremental:
        _publish(directory, "incremental.json", canonical_json_bytes(dict(
            evidence, snapshot_cut=normal["snapshot_cut"], artifact_sha256=receipt["artifact_sha256"])))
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--operation", type=Path,
                      help="Private existing directory outside the Store; use the same path to resume")
    mode.add_argument("--check-installed", action="store_true",
                      help="Check the selected release inventory against one read-only Store snapshot. "
                           "Return exit 1 for an empty or incompatible inventory. No issuance or writes.")
    mode.add_argument("--plan-incremental", action="store_true",
                      help="Project the sealed seed onto a read-only snapshot and count the changed "
                           "rows and ranges per role. No operation directory, issuance or installation.")
    parser.add_argument("--limit", type=int, default=65536, help="Authenticated rows per recoverable page")
    parser.add_argument("--include-normal", action="store_true",
                        help="Issue a v2 asset from one stable committed snapshot. Check normal trees "
                             "in both roles and reuse a matching sealed release's frozen inventory when "
                             "available. SIGINT or SIGTERM stops after a range. Repeat with the same "
                             "snapshot, operation directory, option and limit to resume.")
    parser.add_argument("--complete-normal", action="store_true",
                        help="Issue v3 using every physical normal root, including small runs. "
                             "Implies --include-normal. Requires a v3-aware native reader.")
    parser.add_argument("--parallel", action="store_true",
                        help="With --include-normal, use private readers pinned to the same WAL or sealed "
                             "snapshot. Writers can advance but WAL reclamation may wait. A signal stops "
                             "dispatch and saves the in-flight prefix. Resume requires the same snapshot.")
    parser.add_argument("--incremental", action="store_true",
                        help="With --include-normal, refresh the selected release's sealed v2 inventory. "
                             "With --complete-normal, refresh a v2 or v3 inventory to v3. "
                             "Reproject current physical anchors, scan changed subtrees only and retain "
                             "the prior identity union for any role with survivors. Write incremental.json "
                             "alongside the receipt. Resume requires the same seed and snapshot.")
    args = parser.parse_args(argv)
    args.include_normal = args.include_normal or args.complete_normal
    if args.parallel and not args.include_normal:
        parser.error("--parallel requires --include-normal")
    if args.incremental and not args.include_normal:
        parser.error("--incremental requires --include-normal")
    workspace = args.workspace.resolve(strict=True)
    if args.check_installed:
        if args.include_normal or args.parallel or args.limit != 65536:
            parser.error("issuance options do not apply to --check-installed")
        from .parallel_ordinary_owner_census import _open_reader
        with release_native_environment(args.release):
            mission = MissionInterface.open(workspace, args.project, args.mission, canonical_repo_root=args.release)
            with _open_reader(mission._store, args.project) as (_, read):
                report = check_installed(read, args.release)
        print(json.dumps(report), flush=True)
        return int(report["status"] in ("empty", "inapplicable"))
    if args.plan_incremental:
        if not args.include_normal or args.parallel or args.incremental:
            parser.error("--plan-incremental requires --include-normal or --complete-normal "
                         "without --parallel or --incremental")
    else:
        directory = args.operation.resolve(strict=True)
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
            if args.plan_incremental:
                from .parallel_ordinary_owner_census import _open_reader
                with _open_reader(store, args.project) as (_, held_read):
                    receipt = plan_incremental(held_read, args.release, limit=args.limit, progress=progress,
                                               complete_normal=args.complete_normal)
            elif args.parallel:
                from .parallel_ordinary_owner_census import generate_parallel
                receipt = generate_parallel(store, args.project, directory, release=args.release,
                                            limit=args.limit, progress=progress, stopped=lambda: stopped,
                                            incremental=args.incremental, complete_normal=args.complete_normal)
            elif args.incremental or args.complete_normal:
                from .parallel_ordinary_owner_census import _open_reader
                with ExitStack() as readers:
                    _, held_read = readers.enter_context(_open_reader(store, args.project))
                    def held_progress(row):
                        if row["portion"] == "frozen" and row["role"] == "events" and row["complete"]:
                            readers.close()
                        progress(row)
                    receipt = generate(held_read, directory, limit=args.limit, progress=held_progress,
                                       include_normal=True, release=args.release, incremental=args.incremental,
                                       complete_normal=args.complete_normal)
            else:
                receipt = generate(read, directory, limit=args.limit, progress=progress,
                                   include_normal=args.include_normal, release=args.release)
        except KeyboardInterrupt:
            return 130
    print(json.dumps(receipt), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
