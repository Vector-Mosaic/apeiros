"""Bind a private native index to the existing, genuinely empty Python cut zero.

Only this shadow changes. An interrupted request enrollment or observer setup
has no research state and can be restarted. Native origin pages, their producer
receipts and the completed origin are committed together.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from . import native_schema13_introduction as introduction
from . import native_store as native
from . import native_store_profile as profile
from . import owner_content_index as incumbent
from . import schema13_index_placement as placement
from . import schema13_index_snapshot as snapshot
from . import workspace_schema as schema
from .json_support import canonical_json_bytes, loads_strict_json_object
from .owner_content_projection import projection_profile_digest
from .retained_rebuild_contract import RebuildContractError


SCHEMA = "research_core.schema13_journal_origin.v1"
_PENDING = {"schema": SCHEMA, "phase": "pending"}
_KEYS = {"request_sha256", "captured_source_tail", "zero_tail", "original_root_identity",
         "initial_source_descriptor", "seed_descriptor"}


def _require(condition, message):
    if not condition:
        raise RebuildContractError("journal replay origin: " + message)


def _json(value):
    return canonical_json_bytes(value).decode("utf-8")


def _job_state(connection, request):
    # Both records are small singletons. Reject malformed size before fetching text.
    record = connection.execute("SELECT request_sha256,length(CAST(request_json AS BLOB)),"
                                "length(CAST(state_json AS BLOB)) FROM rhx_rebuild_job WHERE singleton=1").fetchone()
    _require(record and record[0] == snapshot.request_digest(request)
             and record[1] == len(canonical_json_bytes(request)) and 0 < record[2] <= 32768,
             "persisted replay request or origin is missing or malformed")
    raw_request, raw_state = connection.execute(
        "SELECT request_json,state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()
    state = loads_strict_json_object(raw_state)
    _require(raw_request == _json(request) and raw_state == _json(state), "persisted replay request or origin differs")
    return state


def read_origin(connection, request):
    """Read the completed canonical origin from the private shadow or adopted Store."""
    request = snapshot.validate_request(request)
    state = _job_state(connection, request)
    origin = state.get("origin")
    _require(set(state) == {"schema", "origin", "origin_sha256"} and state["schema"] == SCHEMA
             and isinstance(origin, dict) and set(origin) == _KEYS
             and state["origin_sha256"] == sha256(canonical_json_bytes(origin)).hexdigest()
             and origin["request_sha256"] == snapshot.request_digest(request)
             and profile._is_digest(origin["original_root_identity"]), "completed native origin differs")
    zero = profile._validate_source_tail(origin["zero_tail"])
    captured = profile._validate_source_tail(origin["captured_source_tail"])
    source = request["source"]
    for tail in (zero, captured):
        _require((tail["schema_version"], tail["root_digest_version"]) == (13, 6)
                 and tail["project_id"] == source["project_id"], "incorrect scientific lineage")
    _require(zero["project_commit"] == 0 and zero["transition_head_digest"] is None
             and all(captured[k] == source[k] for k in
                     ("project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")),
             "origin does not bind both original cuts")
    _require(origin["initial_source_descriptor"] == incumbent.empty_descriptor(projection_profile_digest()),
             "original cut zero was not empty")
    bridge = native.bridge_for(connection)
    descriptor = native.validate_descriptor(origin["seed_descriptor"],
                                           bridge.profile_digest_for_format(request["software"]["format_id"]))
    _require(descriptor["generation"] == 1, "native cut zero must be its actual initial generation")
    return origin


def _source_facts(original, request):
    _require(original.in_transaction and schema._is_read_only_workspace_snapshot(original)
             and getattr(original, "_workspace_immutable_snapshot", False), "source must be the held immutable capture")
    source = request["source"]
    directory = Path(source["backup_root"])
    attached = {row[1]: row[2] for row in original.execute("PRAGMA database_list")}
    _require(set(attached) <= {"main", "temp"} and Path(attached["main"]) == directory / "workspace.sqlite3",
             "source connection is not the enrolled snapshot")
    manifest = snapshot._manifest(directory)
    enrollment = snapshot.validate_enrollment(directory, workspace_root=manifest["workspace_root"],
        project_id=source["project_id"], mission_id=manifest["mission_id"], manifest_sha256=source["manifest_sha256"])
    _require(all(enrollment[key] == source[key] for key in
                 ("project_id", "project_commit", "root_digest", "transition_head_digest",
                  "canonical_authority_digest", "database_sha256", "captured_at")), "request names another source")
    checked = schema.verify_schema_contract(original, schema_version=13, allow_sealed_delete=True)
    project = source["project_id"]
    captured, capture_descriptor = introduction._source_facts(original, project, source["project_commit"], checked)
    zero, zero_descriptor = introduction._source_facts(original, project, 0, checked)
    _require(capture_descriptor == enrollment["incumbent_descriptor"] and all(captured[name] == source[name] for name in
        ("project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest"))
        and zero_descriptor == incumbent.empty_descriptor(projection_profile_digest()),
        "original cut-zero or captured scientific commitment differs")
    return {"request_sha256": snapshot.request_digest(request), "captured_source_tail": captured,
            "zero_tail": zero, "original_root_identity": enrollment["root_identity"],
            "initial_source_descriptor": zero_descriptor}


def _request_catalog(connection, request):
    declared = profile.declared_schema()["store"]
    _require(len(declared) == 1, "private request catalog declaration changed")
    connection.execute("BEGIN IMMEDIATE")
    try:
        prior = connection.execute("SELECT sql FROM main.sqlite_schema WHERE name='rhx_rebuild_job'").fetchone()
        if prior is None:
            _require(connection.execute("SELECT 1 FROM main.sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone()
                     is None, "refusing to initialize a populated or scientific database")
            connection.execute(declared[0])
            connection.execute("INSERT INTO rhx_rebuild_job VALUES(1,?,?,?)",
                               (snapshot.request_digest(request), _json(request), _json(_PENDING)))
        else:
            _require(prior[0] == declared[0] and connection.execute(
                "SELECT 1 FROM main.sqlite_schema WHERE name IN ('workspace_metadata','rhx_store_profile') LIMIT 1"
            ).fetchone() is None, "destination must be a private native shadow")
        state = _job_state(connection, request)
        connection.commit()
        return state
    finally:
        if connection.in_transaction:
            connection.rollback()


def _initialize_empty(connection, project, bridge, request_sha256):
    request = _json({"action": "initialize_empty_project", "project_id": project})
    row = connection.execute("SELECT rhx_import(?)", (request,)).fetchone()
    descriptor = native.validate_descriptor(loads_strict_json_object(row[0]), bridge.profile_digest)
    _require(descriptor["generation"] == 1, "installed native initializer returned an unexpected generation")
    # The Rust initializer creates four empty main tables and stages three pages
    # in TEMP. Every persisted row, including the initial manifest, is issued
    # under the observer when the native stage is finalized below.
    placement.observe_empty_native_tables(connection, request_sha256=request_sha256)
    placement.require_empty_native_producer(connection, request_sha256)
    bridge.call("rhx_finalize", None, descriptor)
    _require(native.NativeIndex(bridge, descriptor).temporal_info() ==
             {"enabled": True, "project_id": project, "latest_cut": 0},
             "initial native horizon is not the enrolled original cut zero")
    return descriptor


def initialize_shadow(connection, *, request, original):
    """Initialize or reopen the private writer; return genuine original/native C0 facts."""
    request = snapshot.validate_request(request)
    _require(not connection.in_transaction and not schema._is_read_only_workspace_snapshot(connection),
             "initializer requires its own idle private writable connection")
    bridge = native.bridge_for(connection)
    _require(bridge.library_sha256 == request["software"]["native_sha256"]
             and bridge.format_id == native.FORMAT_ID and bridge.reader_admission is None
             and bridge.writer_admission is None, "private writer differs from the selected native producer")
    facts = _source_facts(original, request)
    _request_catalog(connection, request)
    digest = facts["request_sha256"]
    observed = getattr(connection, "_schema13_journal_observed_request", None)
    _require(observed in (None, digest), "private producer connection belongs to another request")
    issued = False
    connection.execute("BEGIN IMMEDIATE")
    try:
        # Recheck after acquiring exclusion. Another attempt may have finished
        # origin issuance after the resumable enrollment transaction.
        if _job_state(connection, request) == _PENDING:
            descriptor = _initialize_empty(connection, request["source"]["project_id"], bridge, digest)
            issued = True
            origin = {**facts, "seed_descriptor": descriptor}
            receipt = {"schema": SCHEMA, "origin": origin, "origin_sha256": sha256(canonical_json_bytes(origin)).hexdigest()}
            connection.execute("UPDATE rhx_rebuild_job SET state_json=? WHERE singleton=1", (_json(receipt),))
        origin = read_origin(connection, request)
        _require(all(origin[key] == value for key, value in facts.items()),
                 "private origin differs from the enrolled original Store")
        connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        bridge.call("rhx_abort")
        raise
    if observed is None:
        if not issued:
            placement.observe_native_writes(connection, request_sha256=digest, initialize=False)
        connection._schema13_journal_observed_request = digest
    return origin
