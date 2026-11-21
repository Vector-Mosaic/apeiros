"""Resume a native serving graph through actual cuts of an existing schema-13 Store.

The mutable shadow has private cursor tables and cannot pass the Store schema
contract. Each checkpoint covers the exact native update and its original
scientific journal link in one SQLite commit. Only the five native product
tables cross the final physical boundary.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path

from . import native_store as native
from . import native_store_profile as profile
from . import owner_content_index as incumbent
from . import retained_migration_delta as delta
from . import workspace_schema as schema
from . import workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_object
from .owner_content_projection import projection_profile_digest
from .retained_rebuild_contract import RebuildContractError
from .schema13_index_snapshot import request_digest, validate_request
from .retained_rebuild_runtime import connect_working

_CERTIFICATION = "research_core.schema13_native_transition_certification.v1"
_ISSUER = object()
_CURSOR_DDL = "CREATE TABLE IF NOT EXISTS born13_index_cut(cut INTEGER PRIMARY KEY, link_json TEXT NOT NULL, chain_digest TEXT NOT NULL)"
_BASE_KEYS = {"request_sha256", "captured_source_tail", "zero_tail", "original_root_identity",
              "initial_source_descriptor", "seed_descriptor"}
_BINDING_KEYS = _BASE_KEYS | {"descriptor", "source_descriptor", "source_cut",
                              "source_root_digest", "source_journal_digest", "source_authority_digest",
                              "ordered_catchup_sha256", "catchup_count", "producer_inventory_sha256", "qualification_sha256"}


def _require(ok, message):
    if not ok:
        raise RebuildContractError(message)


def _sha(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _json(value):
    return canonical_json_bytes(value).decode("utf-8")


def _load(raw):
    value = loads_strict_json_object(raw)
    _require(_json(value) == raw, "private transition record lost canonical encoding")
    return value


def _certification(value):
    return _sha({"schema": _CERTIFICATION, "binding": value})


def validate_publication_binding(value):
    """Pure compact witness validation. Original B/P roots are authenticated by the Store."""
    _require(isinstance(value, dict) and set(value) == _BINDING_KEYS, "incomplete schema13 native qualification")
    for key in ("request_sha256", "original_root_identity", "source_root_digest",
                "source_journal_digest", "source_authority_digest", "ordered_catchup_sha256",
                "producer_inventory_sha256", "qualification_sha256"):
        _require(profile._is_digest(value[key]), "malformed schema13 native qualification digest")
    zero = profile._validate_source_tail(value["zero_tail"])
    captured = profile._validate_source_tail(value["captured_source_tail"])
    initial = native.validate_descriptor(value["seed_descriptor"])
    final = native.validate_descriptor(value["descriptor"], initial["projection_profile_digest"])
    count = value["catchup_count"]
    _require(zero["project_commit"] == 0 and zero["project_id"] == captured["project_id"]
             and all((t["schema_version"], t["root_digest_version"]) == (13, 6) for t in (zero, captured))
             and type(count) is int and type(value["source_cut"]) is int
             and count == value["source_cut"] >= captured["project_commit"] > 0
             and initial["generation"] == 1 and final["generation"] == count + 1,
             "journal origin, native generations or scientific horizons differ")
    semantic_profile = projection_profile_digest()
    _require(incumbent.validate_descriptor(value["initial_source_descriptor"], semantic_profile)
             == incumbent.empty_descriptor(semantic_profile), "original C0 index is not empty")
    incumbent.validate_descriptor(value["source_descriptor"], semantic_profile)
    if count == captured["project_commit"]:
        _require((value["source_root_digest"], value["source_journal_digest"], value["source_authority_digest"])
                 == (captured["root_digest"], captured["transition_head_digest"], captured["canonical_authority_digest"]),
                 "native replay disagrees with its fixed scientific endpoint")
    _require(value["qualification_sha256"] == _certification({k: v for k, v in value.items() if k != "qualification_sha256"}),
             "schema13 native certification digest differs")
    return dict(value)


def _manifest_at(connection, descriptor, project_id, cut):
    bridge = native.bridge_for(connection)
    descriptor = native.validate_descriptor(descriptor, bridge.profile_digest)
    row = connection.execute("SELECT length(manifest),substr(manifest,1,1048576) FROM rhx_index_meta WHERE singleton=1").fetchone()
    _require(row is not None and type(row[1]) is bytes and 0 < row[0] == len(row[1])
             and hashlib.sha256(row[1]).hexdigest() == descriptor["root_digest"]
             and native.NativeIndex(bridge, descriptor).temporal_info() ==
             {"enabled": True, "project_id": project_id, "latest_cut": cut},
             "prepared native manifest or temporal horizon differs")


def _source_metadata(connection):
    row = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    _require(row is not None and (row["schema_version"], row["root_digest_version"]) == (13, 6)
             and not profile.has_profile(connection), "expected the incumbent direct schema13 source")
    return row


def _cut(connection, project_id, cut):
    row = connection.execute("SELECT root_digest,transition_head_digest,canonical_authority_digest "
                             "FROM project_commit WHERE project_id=? AND commit_no=?", (project_id, cut)).fetchone()
    _require(row is not None, "missing original source cut")
    return tuple(row)


def _latest(connection, base):
    row = connection.execute("SELECT cut,link_json,chain_digest FROM born13_index_cut ORDER BY cut DESC LIMIT 1").fetchone()
    if row is None:
        tail = base["zero_tail"]
        return tail["project_commit"], tail["root_digest"], tail["transition_head_digest"], base["seed_descriptor"], _sha(base)
    link = _load(row[1])
    _require(link["cut"] == row[0] and _sha(link) == row[2], "private tail checkpoint digest differs")
    return row[0], link["root_digest"], link["journal_digest"], link["descriptor"], row[2]


def status(shadow_database, request):
    """Read the last committed checkpoint while another connection can keep constructing."""
    from .schema13_journal_origin import read_origin, _job_state, _PENDING
    database = Path(shadow_database)
    if not database.exists():
        return {"state": "not_started", "completed_cut": None}
    with closing(schema.open_snapshot_connection(database)) as reader:
        native.attach(reader)
        reader.execute("BEGIN")
        tables = {r[0] for r in reader.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not tables or ("rhx_rebuild_job" in tables and _job_state(reader, request) == _PENDING):
            return {"state": "initializing", "completed_cut": None}
        base = read_origin(reader, request)
        if "born13_index_cut" in tables:
            cut, root, _, desc, _ = _latest(reader, base)
        else:
            cut, root, desc = 0, base["zero_tail"]["root_digest"], base["seed_descriptor"]
        _manifest_at(reader, desc, request["source"]["project_id"], cut)
        return {"state": "checkpointed", "completed_cut": cut, "source_root_digest": root,
                "native_root_digest": desc["root_digest"], "enrolled_cut": request["source"]["project_commit"]}


def catch_up(shadow_database, *, request, source_database, limits, progress=None):
    """Start or resume a private native projection. Each commit advances exactly one original cut."""
    from .schema13_journal_origin import initialize_shadow
    request = validate_request(request)
    shadow_database = Path(shadow_database)
    frozen_original = Path(request["source"]["backup_root"]) / "workspace.sqlite3"
    with (closing(schema.open_immutable_snapshot_connection(frozen_original)) as baseline,
          closing(schema.open_immutable_snapshot_connection(Path(source_database))) as src,
          closing(connect_working(shadow_database, create=True)) as shadow):
        native.attach(shadow)
        baseline.execute("BEGIN")
        base = initialize_shadow(shadow, request=request, original=baseline)
        baseline.rollback()
        src.execute("BEGIN")
        cache = delta.SourceCache(src)
        cache.schema = schema.verify_schema_contract(src, schema_version=13, allow_sealed_delete=True)
        md = _source_metadata(src)
        proj, endpoint = md["project_id"], md["current_project_commit"]
        token = store._ACTIVE_SEALED_READ_SCHEMA.set((src, proj, cache.schema))
        try:
            shadow.execute("BEGIN IMMEDIATE")
            shadow.execute(_CURSOR_DDL)
            base_tail = base["captured_source_tail"]
            _require(md["root_identity"] == base["original_root_identity"] and proj == base_tail["project_id"]
                     and _cut(src, proj, base_tail["project_commit"]) ==
                     (base_tail["root_digest"], base_tail["transition_head_digest"], base_tail["canonical_authority_digest"]),
                     "catch-up source belongs to another original or lacks its enrolled boundary")
            cut, root, journal, desc, previous = _latest(shadow, base)
            _require(cut <= endpoint and _cut(src, proj, cut)[:2] == (root, journal),
                     "durable native cursor is not an ancestor of this source")
            _manifest_at(shadow, desc, proj, cut)
            shadow.commit()
            if progress is not None:
                progress({"phase": "catchup", "completed_cut": cut, "target_cut": endpoint})
            for current in range(cut + 1, endpoint + 1):
                def observe(event):
                    if progress is not None:
                        progress({"phase": "catchup", "completed_cut": current - 1, "target_cut": endpoint, **event})
                plan, content = delta.prepare_schema13_cut(src, project_id=proj, cut=current, limits=limits,
                                                         cache=cache, progress=observe)
                _require((root, journal) == (plan["previous_root_digest"], plan["previous_journal_digest"]),
                         "catch-up predecessor differs")
                try:
                    shadow.execute("BEGIN IMMEDIATE")
                    # A second runner must not apply a stale plan to the new physical head.
                    _require(_latest(shadow, base) == (current-1, root, journal, desc, previous),
                             "another catch-up runner advanced the native cursor")
                    result = delta.apply_cut(shadow, previous_descriptor=desc, delta=content, project_id=proj,
                                             previous_cut=current - 1, target_cut=current, progress=observe)
                    _manifest_at(shadow, result, proj, current)
                    link = {"cut": current, "predecessor_sha256": previous, "root_digest": plan["root_digest"],
                            "journal_digest": plan["journal_digest"], "delta_sha256": plan["delta_sha256"],
                            "descriptor": result}
                    digest = _sha(link)
                    shadow.execute("INSERT INTO born13_index_cut VALUES(?,?,?)", (current, _json(link), digest))
                    shadow.commit()
                except BaseException:
                    if shadow.in_transaction:
                        shadow.rollback()
                    native.bridge_for(shadow).call("rhx_abort")
                    raise
                root, journal, desc, previous = plan["root_digest"], plan["journal_digest"], result, digest
                if progress is not None:
                    progress({"phase": "catchup", "completed_cut": current, "target_cut": endpoint})
            return {"source_cut": endpoint, "source_root_digest": root, "descriptor": desc, "ordered_catchup_sha256": previous}
        finally:
            store._ACTIVE_SEALED_READ_SCHEMA.reset(token)


class VerifiedIndex:
    """Verified only for the held native read transaction consumed by placement."""
    def __init__(self, connection, binding, issuer):
        _require(issuer is _ISSUER, "verified native shadow must be issued by its source owner")
        self._connection, self._binding = connection, _json(binding)

    def publication_binding(self):
        _require(self._connection.in_transaction and self._connection.execute("PRAGMA query_only").fetchone()[0] == 1,
                 "verified native shadow lost its read-only snapshot")
        return validate_publication_binding(_load(self._binding))


def verified_index(shadow_connection, *, request, source):
    """Authenticate each committed private link against the held original before adoption."""
    from . import native_schema13_introduction as introduction
    from .schema13_index_placement import producer_inventory
    _require(isinstance(source, introduction.SourceAnchor) and shadow_connection.in_transaction
             and shadow_connection.execute("PRAGMA query_only").fetchone()[0] == 1,
             "publication requires the anchored source and a held read-only native shadow")
    request = validate_request(request)
    from .schema13_journal_origin import read_origin
    base = read_origin(shadow_connection, request)
    cursor = _sha(base)
    seed_descriptor = base["seed_descriptor"]
    md, original = source.metadata, source.connection
    project = md["project_id"]
    captured = base["captured_source_tail"]
    zero = base["zero_tail"]
    target = md["current_project_commit"]
    _require(base["original_root_identity"] == source.paths.root_identity
             and all(t["project_id"] == project and _cut(original, project, t["project_commit"]) ==
                     (t["root_digest"], t["transition_head_digest"], t["canonical_authority_digest"])
                     for t in (zero, captured)), "shadow has a different C0 or captured source boundary")
    cut, descriptor = 0, seed_descriptor
    for row in shadow_connection.execute("SELECT cut,link_json,chain_digest FROM born13_index_cut ORDER BY cut"):
        link = _load(row[1])
        _require(row[0] == cut+1 and set(link) == {"cut", "predecessor_sha256", "root_digest", "journal_digest",
                "delta_sha256", "descriptor"} and link["cut"] == row[0] and cursor == link["predecessor_sha256"]
                and _sha(link) == row[2] and profile._is_digest(link["delta_sha256"])
                and _cut(original, project, row[0])[:2] == (link["root_digest"], link["journal_digest"]),
                "native catch-up checkpoint lost its original cut, order, or result")
        successor = native.validate_descriptor(link["descriptor"], seed_descriptor["projection_profile_digest"])
        _require(successor["generation"] == descriptor["generation"]+1, "native tail generation skipped a cut")
        cut, descriptor, cursor = row[0], successor, row[2]
    _require(cut == target, "shadow does not cover the exact stopped Store")
    _manifest_at(shadow_connection, descriptor, project, target)
    binding = {**base, "descriptor": descriptor, "source_descriptor": source.descriptor, "source_cut": cut,
               "source_root_digest": md["current_root_digest"], "source_journal_digest": md["transition_head_digest"],
               "source_authority_digest": md["canonical_authority_digest"], "ordered_catchup_sha256": cursor,
               "catchup_count": cut, "producer_inventory_sha256":
               producer_inventory(shadow_connection, request_digest(request))["inventory_sha256"]}
    binding["qualification_sha256"] = _certification(binding)
    return VerifiedIndex(shadow_connection, validate_publication_binding(binding), _ISSUER)
