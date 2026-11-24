"""Explicit persisted native physical profile and append-only introduction.

Old science, journal bytes and root formulas are not rewritten. Only the obsolete
derived index table is omitted in the side-by-side target. A new nonsemantic cut
binds the exact new physical schema and native descriptor. Nothing here commits,
activates a production database, builds an index or qualifies a corpus.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import lru_cache, wraps
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .json_support import canonical_json_bytes, loads_strict_json_object
from . import workspace_schema as schema
from .native_store import (
    FORMAT_ID, LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID, bridge_for,
    is_native_descriptor, validate_descriptor, validate_reader_for_producer,
)
from .owner_content_projection import projection_profile_digest

TAG = "research-core-native-store-v1"
COMMAND = "native_store_profile_introduction"
RESULT = "native_store_profile_introduced"
ADOPTION_COMMAND = "native_compact_page_profile_adoption"
ADOPTION_RESULT = "native_compact_page_profile_adopted"
POSTING_ADOPTION_COMMAND = "native_posting_segment_profile_adoption"
POSTING_ADOPTION_RESULT = "native_posting_segment_profile_adopted"
_PROFILE_TRANSITIONS = {
    ADOPTION_COMMAND: (LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID, ADOPTION_RESULT),
    POSTING_ADOPTION_COMMAND: (PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID, POSTING_ADOPTION_RESULT),
}
_ADOPTION_FIELDS = frozenset({
    "contract_version", "operation", "project_id", "root_identity", "source_tail",
    "previous_index_descriptor", "original_witness_sha256", "source_format_id",
    "target_format_id", "source_profile_digest", "target_profile_digest", "command_id",
    "actor", "writer_epoch", "created_at", "qualification_sha256",
})
OMITTED_TABLES = frozenset({"owner_content_index_node"})
WITNESS_DDL = (
    "CREATE TABLE rhx_store_profile(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
    "witness_json TEXT NOT NULL, witness_sha256 TEXT NOT NULL)"
)
_WITNESS_FIELDS = frozenset({
    "contract_version", "profile", "format_id", "native_sha256", "project_id",
    "source_project_commit", "source_root_digest", "source_transition_head_digest",
    "source_schema_contract", "target_schema_contract", "initial_index_descriptor",
    "command_id", "actor", "writer_epoch", "created_at", "canonical_authority_digest",
    "request_sha256", "extraction_closure_sha256", "source_tail",
})
_MIGRATED_WITNESS_FIELDS = _WITNESS_FIELDS | {"migration"}
_MIGRATION_FIELDS = frozenset({
    "schema", "original_witness", "seed_binding", "seed_result",
    "catchup_binding", "catchup_result", "publication_qualification_sha256",
})
MIGRATION_SCHEMA = "research_core.native_migration_publication.v1"
_SOURCE_TAIL_FIELDS = frozenset({
    "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest",
    "schema_version", "root_digest_version", "current_dependency_root_digest", "current_dependency_entry_count",
    "capture_coverage_root_digest", "capture_coverage_entry_count",
})


@dataclass(slots=True)
class _DirectReadProofs:
    connection: sqlite3.Connection
    bridge: object
    runtime_binding: tuple
    total_changes: int
    physical: dict = field(default_factory=dict)
    introduction: Mapping | None = None
    adoption_checked: bool = False
    adoptions: tuple = ()
    schema_transition: Mapping | None = None


_DIRECT_READ_PROOFS: ContextVar[_DirectReadProofs | None] = ContextVar(
    "native_store_direct_read_proofs", default=None,
)
_SCIENTIFIC_CONNECTION = ContextVar("native_scientific_write_connection", default=None)
_WRITER_VERIFICATION_PROOFS = ContextVar("native_writer_verification_proofs", default=None)
_READ_PRAGMAS = frozenset({
    "application_id", "busy_timeout", "cache_size", "collation_list", "compile_options",
    "database_list", "data_version", "encoding", "foreign_keys", "freelist_count",
    "function_list", "journal_mode", "locking_mode", "module_list", "page_count",
    "page_size", "pragma_list", "query_only", "read_uncommitted", "schema_version",
    "synchronous", "temp_store", "trusted_schema", "user_version",
})
_ARGUMENT_READ_PRAGMAS = frozenset({
    "foreign_key_check", "foreign_key_list", "index_info", "index_list", "index_xinfo",
    "integrity_check", "quick_check", "table_info", "table_list", "table_xinfo",
})


def _immutable_read_authorizer(action, first, second, _database, _trigger):
    """Keep the owning read transaction and its connection facts immutable.

    This is installed only on the fresh private direct-read connection, after
    BEGIN and its first read. In particular, an outside WAL writer is unaffected.
    Read PRAGMAs with arguments are not mistaken for assignments.
    """
    if action == sqlite3.SQLITE_PRAGMA:
        name = str(first).casefold()
        return (sqlite3.SQLITE_OK if name in _ARGUMENT_READ_PRAGMAS
                or (second is None and name in _READ_PRAGMAS) else sqlite3.SQLITE_DENY)
    return (sqlite3.SQLITE_OK if action in (
        sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_RECURSIVE,
    ) else sqlite3.SQLITE_DENY)


@contextmanager
def _direct_read_snapshot_proofs(connection):
    """Reuse prerequisites only inside the Store owner's exact held snapshot.

    No audit, writer, migration or arbitrary explicit-history cache opts in.
    WorkspaceStore supplies a newly opened private connection: its connection
    factory installs no authorizer, and this scope relinquishes its authorizer
    before the owner's rollback/close. No data_version check observes unrelated
    commits from other connections as a change to this already pinned snapshot.
    """
    if not has_profile(connection):
        yield
        return
    bridge = bridge_for(connection)
    if bridge.writer_admission is not None:
        # A writer admission has filesystem-target checks outside SQLite's read
        # snapshot. This optimization never replaces their repeated validation.
        yield
        return
    active = _DIRECT_READ_PROOFS.get()
    if (not schema._is_read_only_workspace_snapshot(connection)
            or not connection.in_transaction or (active is not None and active.connection is connection)):
        _fail("native proof reuse requires one owned read-only snapshot")
    proofs = _DirectReadProofs(connection, bridge,
        (bridge.library_sha256, bridge.profile_digest, bridge.predecessor_profile_digest, bridge.legacy_profile_digest, bridge.format_id, deepcopy(bridge.reader_admission),
         getattr(bridge, "installed_compatibility", None)),
        connection.total_changes)
    connection.set_authorizer(_immutable_read_authorizer)
    token = _DIRECT_READ_PROOFS.set(proofs)
    try:
        yield
    finally:
        _DIRECT_READ_PROOFS.reset(token)
        connection.set_authorizer(None)


def _direct_read_proofs(connection):
    return _checked_read_proofs(connection, _DIRECT_READ_PROOFS.get())


def _checked_read_proofs(connection, proofs):
    if proofs is None or proofs.connection is not connection:
        return None
    bridge = getattr(connection, "_native_store_bridge", None)
    if (not connection.in_transaction or connection.total_changes != proofs.total_changes
            or bridge is not proofs.bridge or bridge.connection is not connection
            or bridge.writer_admission is not None
            or (bridge.library_sha256, bridge.profile_digest, bridge.predecessor_profile_digest, bridge.legacy_profile_digest, bridge.format_id, bridge.reader_admission,
                getattr(bridge, "installed_compatibility", None)) != proofs.runtime_binding):
        _fail("native proof reuse lost its owned read snapshot")
    return proofs


def _profile_proofs(connection):
    return (_direct_read_proofs(connection)
            or _checked_read_proofs(connection, _WRITER_VERIFICATION_PROOFS.get()))


def _writer_verification_authorizer(action, first, second, database, trigger):
    if action == sqlite3.SQLITE_FUNCTION:
        name = str(second).casefold()
        # Native finalization, abort, configure and admission can affect the
        # connection's staged state even when invoked through a SELECT.
        if name == "load_extension" or (name.startswith("rhx_") and name not in {"rhx_read", "rhx_stats"}):
            return sqlite3.SQLITE_DENY
    return _immutable_read_authorizer(action, first, second, database, trigger)


@contextmanager
def scientific_writer_checks(connection):
    """Identify the owner of a scientific transaction. This retains no proofs."""
    token = _SCIENTIFIC_CONNECTION.set(connection)
    try:
        yield
    finally:
        _SCIENTIFIC_CONNECTION.reset(token)


@contextmanager
def _writer_profile_verification(connection):
    """Validate shared prerequisites inside one SQL-enforced read interval.

    An actual write, schema edit, commit, or rollback is forbidden while this
    scope holds proof. The owner must start a fresh check after it changes any
    state. Handle only private installed Store connections. A caller with its
    own authorizer or separate filesystem admissions keeps its original checks.
    """
    if (_profile_proofs(connection) is not None
            or not isinstance(connection, schema._WorkspaceConnection)
            or not connection.in_transaction
            or getattr(connection, "_workspace_authorizer_active", False)):
        yield
        return
    bridge = getattr(connection, "_native_store_bridge", None)
    if (bridge is None or bridge.connection is not connection
            or bridge.installed_compatibility is None
            or bridge.writer_admission is not None or bridge.reader_admission is not None):
        yield
        return
    proofs = _DirectReadProofs(connection, bridge,
        (bridge.library_sha256, bridge.profile_digest, bridge.predecessor_profile_digest,
         bridge.legacy_profile_digest, bridge.format_id, None, bridge.installed_compatibility),
        connection.total_changes)
    connection.set_authorizer(_writer_verification_authorizer)
    connection._workspace_proof_authorizer_held = True
    try:
        token = _WRITER_VERIFICATION_PROOFS.set(proofs)
        try:
            yield
        finally:
            _WRITER_VERIFICATION_PROOFS.reset(token)
    finally:
        connection._workspace_proof_authorizer_held = False
        connection.set_authorizer(None)


def _scientific_profile_check(check):
    @wraps(check)
    def run(connection, *args, **kwargs):
        if _SCIENTIFIC_CONNECTION.get() is not connection:
            return check(connection, *args, **kwargs)
        with _writer_profile_verification(connection):
            return check(connection, *args, **kwargs)
    return run


def _fail(message):
    from .workspace_store import WorkspaceIntegrityError
    raise WorkspaceIntegrityError("native Store profile: " + message)


def has_profile(connection):
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rhx_store_profile'").fetchone() is not None


def requires_runtime(connection):
    """Route only this exact production witness type, not an old experiment.

    This is library selection, never proof of the witness or database. Unknown,
    malformed and experimental profiles still fail ordinary schema validation.
    """
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='rhx_store_profile'").fetchone()
    if row is None or " ".join(str(row[0]).split()) != WITNESS_DDL:
        return False
    rows = tuple(connection.execute(
        "SELECT singleton, CASE WHEN json_valid(witness_json) THEN "
        "json_extract(witness_json,'$.profile') END FROM rhx_store_profile LIMIT 2"))
    return len(rows) == 1 and rows[0][0] == 1 and rows[0][1] == TAG


def _objects(connection, *, temporary=False):
    master = "sqlite_temp_master" if temporary else "sqlite_master"
    return [dict(type=str(row[0]), name=str(row[1]), table=str(row[2]),
                 sql=" ".join(str(row[3]).split()))
            for row in connection.execute(f"SELECT type,name,tbl_name,sql FROM {master} "
                "WHERE name NOT GLOB 'sqlite_*' AND sql IS NOT NULL ORDER BY type,name")]


@lru_cache(maxsize=1)
def declared_schema():
    value = json.loads(Path(__file__).with_name("native_store_schema.json").read_text(encoding="utf-8"))
    return {key: tuple(value.get(key, ())) for key in ("main", "temp", "store")}


@lru_cache(maxsize=2)
def _scientific_objects(schema_version=12):
    if type(schema_version) is not int or schema_version not in {12, 13}:
        _fail("unsupported declared scientific schema")
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for migration in (item for item in schema.load_migrations() if item.version <= schema_version):
            for statement in schema._iter_statements(migration.sql):
                connection.execute(statement)
        for table in OMITTED_TABLES:
            connection.execute(f"DROP TABLE {table}")
        return tuple(tuple(item.items()) for item in _objects(connection))


def scientific_schema_objects(schema_version=12):
    """Exact scientific DDL for side-by-side copying, never source row proof.

    Create tables before secondary objects. SQLite creates its own internal
    indexes from each table declaration; those are not separately emitted.
    Return fresh dictionaries so a caller cannot mutate the cached declaration.
    """
    return tuple(dict(item) for item in _scientific_objects(schema_version))


@lru_cache(maxsize=2)
def expected_schema_objects(schema_version=12):
    """Derive one exact schema from registered immutable migration bytes."""
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for item in sorted(scientific_schema_objects(schema_version), key=lambda item: (item["type"] != "table", item["type"], item["name"])):
            connection.execute(item["sql"])
        for statement in (*declared_schema()["main"], *declared_schema()["store"], WITNESS_DDL, *declared_schema()["temp"]):
            connection.execute(statement)
        return _objects(connection), _objects(connection, temporary=True)


@lru_cache(maxsize=2, typed=True)
def _declared_contract_digests(schema_version):
    main, _temporary = expected_schema_objects(schema_version)
    migrations = tuple(item for item in schema.load_migrations() if item.version <= schema_version)
    return schema.migration_set_digest(migrations), hashlib.sha256(canonical_json_bytes(main)).hexdigest()


def declared_physical_contract(schema_version):
    """Return the immutable native DDL contract, not evidence about a database.

    Historical source roots retain this exact contract after an additive schema
    transition.  Their authentication still belongs to the original root and
    the registered transition; constructing expected DDL does not certify rows.
    """
    migration_digest, object_digest = _declared_contract_digests(schema_version)
    return {"schema_version": schema_version,
            "migration_set_digest": migration_digest, "schema_object_digest": object_digest}


def physical_contract(connection, *, allow_sealed_delete=False):
    proofs = _profile_proofs(connection)
    if proofs is not None and allow_sealed_delete in proofs.physical:
        return proofs.physical[allow_sealed_delete]
    verified = _verify_physical_contract(connection, allow_sealed_delete=allow_sealed_delete)
    if proofs is not None:
        proofs.physical[allow_sealed_delete] = verified
    return verified


def _verify_physical_contract(connection, *, allow_sealed_delete=False):
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version not in {12, 13}:
        _fail("native physical profile requires scientific schema12 or schema13")
    main, temporary = expected_schema_objects(version)
    if _objects(connection) != main or _objects(connection, temporary=True) not in ([], temporary):
        _fail("physical schema differs from its complete declaration")
    if any(str(row[1]) not in {"main", "temp"} for row in connection.execute("PRAGMA database_list")):
        _fail("attached databases are not permitted")
    profile = schema.connection_profile(connection)
    if allow_sealed_delete:
        if (not profile.foreign_keys or profile.journal_mode != "delete"
                or (profile.synchronous != 2 and not schema._is_read_only_workspace_snapshot(connection))
                or not schema._has_sealed_compatible_busy_retry_profile(profile) or profile.trusted_schema):
            _fail("sealed connection profile differs")
    else:
        profile = schema.verify_connection_profile(connection)
    migrations = tuple(item for item in schema.load_migrations() if item.version <= version)
    if (schema._applied_migrations(connection) != {item.version: (item.name, item.digest_sha256) for item in migrations}
            or int(connection.execute("PRAGMA user_version").fetchone()[0]) != version):
        _fail("registered scientific migrations or version differ")
    return schema.SchemaContractVerification(schema_version=version,
        migration_digest=schema.migration_set_digest(migrations),
        schema_object_digest=schema.schema_object_digest(connection), connection_profile=profile)


def sealed_file_identity(paths):
    """Check fixed-file custody before opening a native immutable reader.

    This is not a full database/CAS audit or a completion-manifest assertion.
    The native physical contract and current root authenticate database reads;
    this check prevents treating a mutable file or SQLite sidecars as immutable.
    """
    from .workspace_recovery import RecoveryError, _verify_windows_paths_write_denied
    paths.revalidate_physical(require_root=True, require_database=True)
    entry = paths.database.lstat()
    if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1 or entry.st_mode & 0o222:
        _fail("sealed database is not an independent protected read-only file")
    if any(os.path.lexists(str(paths.database) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        _fail("sealed database has SQLite sidecars")
    try:
        _verify_windows_paths_write_denied((paths.database,), deny_delete=False)
    except RecoveryError as exc:
        _fail("sealed database protection differs: " + str(exc))
    return (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns,
            entry.st_ctime_ns, entry.st_mode, entry.st_nlink)


def contract_value(verified):
    return {"schema_version": verified.schema_version, "migration_set_digest": verified.migration_digest,
            "schema_object_digest": verified.schema_object_digest}


def _is_digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _validate_source_tail(value):
    """Validate shape only; issuance belongs to the authenticated freeze owner."""
    if (not isinstance(value, Mapping) or set(value) != _SOURCE_TAIL_FIELDS
            or type(value["project_id"]) is not str or not value["project_id"]
            or any(type(value[key]) is not int or value[key] < 0 for key in (
                "project_commit", "current_dependency_entry_count", "capture_coverage_entry_count"))
            or type(value["schema_version"]) is not int or value["schema_version"] not in {12, 13}
            or type(value["root_digest_version"]) is not int or value["root_digest_version"] != 6
            or any(not _is_digest(value[key]) for key in (
                "root_digest", "canonical_authority_digest", "current_dependency_root_digest", "capture_coverage_root_digest"))
            or ((value["transition_head_digest"] is None) != (value["project_commit"] == 0))
            or (value["transition_head_digest"] is not None and not _is_digest(value["transition_head_digest"]))):
        _fail("authenticated source-tail shape differs")
    return dict(value)


def _job_request(connection, request_sha256, source_tail, bridge, *, producer_native_sha256=None,
                 format_id=LEGACY_FORMAT_ID):
    from .retained_rebuild_contract import MAX_REQUEST_BYTES, request_digest, validate_request
    row = connection.execute("SELECT request_sha256,length(CAST(request_json AS BLOB)) FROM rhx_rebuild_job WHERE singleton=1").fetchone()
    if row is None or row[0] != request_sha256 or not 0 < row[1] <= MAX_REQUEST_BYTES:
        _fail("publication job differs from the frozen extraction request")
    raw = connection.execute("SELECT request_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0]
    request = validate_request(loads_strict_json_object(raw))
    if (canonical_json_bytes(request).decode("utf-8") != raw or request_digest(request) != request_sha256
            or any(request["source"][key] != source_tail[key] for key in (
                "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest"))
            or request["software"]["native_sha256"] != (
                bridge.library_sha256 if producer_native_sha256 is None else producer_native_sha256)
            # The retained request binds semantic projection independently of
            # the native physical profile carried by its index descriptor.
            or request["software"]["projection_digest"] != projection_profile_digest()
            or request["software"]["format_id"] != format_id):
        _fail("publication request differs from its source, producer or projection")
    return request


def _verify_source_root_link(connection, value):
    """Validate the scalar predecessor commitment, not old journal payloads.

    The extraction owner authenticated the old journal and source/Capture facts
    before issuing source_tail. The new introduction commits that handoff. This
    proof checks its exact original root6 linkage, not a fresh historical audit.
    """
    from . import workspace_store as store
    tail = _validate_source_tail(value["source_tail"])
    if any(tail[key] != value[other] for key, other in (
            ("project_id", "project_id"), ("project_commit", "source_project_commit"),
            ("root_digest", "source_root_digest"), ("transition_head_digest", "source_transition_head_digest"),
            ("canonical_authority_digest", "canonical_authority_digest"))):
        _fail("source-tail differs from introduction provenance")
    cut = tail["project_commit"]
    columns = "commit_no,project_id,root_digest,canonical_authority_digest,transition_head_digest,command_id"
    current = connection.execute(f"SELECT {columns} FROM project_commit WHERE commit_no=?", (cut,)).fetchone()
    if (current is None or type(current["commit_no"]) is not int or current["commit_no"] != cut
            or any(current[key] != tail[other] for key, other in (
                ("project_id", "project_id"), ("root_digest", "root_digest"),
                ("canonical_authority_digest", "canonical_authority_digest"),
                ("transition_head_digest", "transition_head_digest")))):
        _fail("source-tail differs from its original scalar project commit")
    previous = None
    if cut:
        previous = connection.execute(f"SELECT {columns} FROM project_commit WHERE commit_no=?", (cut - 1,)).fetchone()
        if (previous is None or type(previous["commit_no"]) is not int or previous["commit_no"] != cut - 1
                or previous["project_id"] != tail["project_id"]
                or not _is_digest(previous["root_digest"]) or not _is_digest(previous["canonical_authority_digest"])
                or ((previous["transition_head_digest"] is None) != (cut == 1))
                or (cut > 1 and not _is_digest(previous["transition_head_digest"]))):
            _fail("source-tail predecessor scalar commitment differs")
    elif (current["command_id"] is not None
            or connection.execute("SELECT 1 FROM transition_journal WHERE project_commit_no=0 LIMIT 1").fetchone() is not None
            or connection.execute("SELECT 1 FROM command_result WHERE project_commit_no=0 LIMIT 1").fetchone() is not None
            or tail["current_dependency_root_digest"] != store._CURRENT_DEPENDENCY_EMPTY_ROOT
            or tail["current_dependency_entry_count"] != 0
            or tail["capture_coverage_root_digest"] != store._capture_coverage_empty_root(tail["project_id"])
            or tail["capture_coverage_entry_count"] != 0):
        _fail("source-tail genesis differs from its canonical empty bindings")
    root = store._root6_commitment(project_id=tail["project_id"], schema_contract=value["source_schema_contract"],
        project_commit_no=cut, canonical_authority_digest=tail["canonical_authority_digest"],
        predecessor_project_commit_no=None if previous is None else cut - 1,
        predecessor_root_digest=None if previous is None else previous["root_digest"],
        predecessor_transition_head_digest=None if previous is None else previous["transition_head_digest"],
        transition_head_digest=tail["transition_head_digest"])
    if root != tail["root_digest"]:
        _fail("source-tail differs from its original root6 formula")
    return tail


def witness(connection):
    """Authenticate introduction independently of the ordinary cut selector."""
    # The public result remains caller-owned. Internal read consumers borrow
    # the private proved value rather than copying/recanonicalizing the entire
    # migration history once per selected Capture.
    value = _authenticated_witness(connection)
    return deepcopy(value) if _profile_proofs(connection) is not None else value


def _authenticated_witness(connection):
    proofs = _profile_proofs(connection)
    if proofs is not None and proofs.introduction is not None:
        return proofs.introduction
    value = _verify_witness(connection)
    if proofs is not None:
        proofs.introduction = value
    return value


def _verify_witness(connection):
    from . import workspace_store as store
    bridge = bridge_for(connection)
    rows = tuple(connection.execute("SELECT * FROM rhx_store_profile LIMIT 2"))
    if len(rows) != 1 or rows[0]["singleton"] != 1:
        _fail("introduction witness is absent or repeated")
    row = rows[0]
    value = loads_strict_json_object(row["witness_json"])
    payload = store.canonical_payload(value)
    if type(value.get("contract_version")) is int and value["contract_version"] == 3:
        from .native_schema13_introduction import verify_witness
        return verify_witness(connection, value, row, payload, bridge)
    if type(value.get("contract_version")) is int and value["contract_version"] == 4:
        from .native_store_genesis import verify_witness
        return verify_witness(connection, value, row, payload, bridge)
    if type(value.get("contract_version")) is int and value["contract_version"] == 2:
        return _migrated_witness(connection, value, row, payload, bridge)
    if (set(value) != _WITNESS_FIELDS or payload.text != row["witness_json"]
            or payload.sha256 != row["witness_sha256"]
            or type(value["contract_version"]) is not int or value["contract_version"] != 1
            or value["profile"] != TAG or value["format_id"] not in {LEGACY_FORMAT_ID, FORMAT_ID}
            or not _is_digest(value["native_sha256"])
            or not _is_digest(value["request_sha256"]) or not _is_digest(value["extraction_closure_sha256"])
            or type(value["source_project_commit"]) is not int or value["source_project_commit"] < 0
            or value["source_schema_contract"] != schema.registered_schema_contract(12)):
        _fail("witness fields, native artifact or original schema contract differ")
    descriptor = validate_descriptor(value["initial_index_descriptor"],
                                     bridge.profile_digest_for_format(value["format_id"]))
    if descriptor["generation"] != 1:
        _fail("initial descriptor is not the native construction generation")
    source_tail = _verify_source_root_link(connection, value)
    _job_request(connection, value["request_sha256"], source_tail, bridge,
                 producer_native_sha256=value["native_sha256"], format_id=value["format_id"])
    try:
        validate_reader_for_producer(bridge, value["native_sha256"])
    except ValueError as exc:
        _fail(str(exc))
    return _witness_boundary(connection, value, payload, source_tail)


def _witness_boundary(connection, value, payload, source_tail):
    """Authenticate the common append-only, eventless profile introduction."""
    from . import workspace_store as store
    descriptor = value["initial_index_descriptor"]
    old, boundary = value["source_project_commit"], value["source_project_commit"] + 1
    previous = connection.execute("SELECT * FROM project_commit WHERE commit_no=?", (old,)).fetchone()
    current = connection.execute("SELECT * FROM project_commit WHERE commit_no=?", (boundary,)).fetchone()
    journal = store._validated_commit_envelope(connection, project_id=value["project_id"],
        commit_no=boundary, _validate_root6_generation=False)
    authorization = {"profile": TAG, "witness_sha256": payload.sha256}
    request = store.canonical_payload({"command_kind": COMMAND, **authorization})
    if previous is None or current is None or journal is None or (
        previous["root_digest"] != value["source_root_digest"]
        or previous["transition_head_digest"] != value["source_transition_head_digest"]
        or previous["canonical_authority_digest"] != value["canonical_authority_digest"]
        or current["canonical_authority_digest"] != value["canonical_authority_digest"]
        or any(journal.row[key] != value[key] for key in ("project_id", "command_id", "actor", "writer_epoch", "created_at"))
        or journal.row["command_kind"] != COMMAND or journal.row["request_digest"] != request.sha256
        or journal.row["authorization_json"] != store.canonical_payload(authorization).text
        or journal.row["canonical_effect"] != "none" or journal.changed_heads or journal.changed_head_rows
        or journal.auxiliary_writes or journal.evidence_head_advances
        or journal.result_payload_digest != store.canonical_payload(RESULT).sha256
        or dict(journal.owner_content_index or {}) != descriptor):
        _fail("introduction differs from its append-only journal, result or predecessor")
    expected_root = store._root6_commitment(project_id=value["project_id"],
        schema_contract=value["target_schema_contract"], project_commit_no=boundary,
        canonical_authority_digest=value["canonical_authority_digest"], predecessor_project_commit_no=old,
        predecessor_root_digest=value["source_root_digest"],
        predecessor_transition_head_digest=value["source_transition_head_digest"],
        transition_head_digest=journal.row["digest_sha256"])
    if current["root_digest"] != expected_root:
        _fail("introduction root does not bind its exact physical contract")
    writer = connection.execute("SELECT * FROM writer_epoch WHERE epoch=?", (value["writer_epoch"],)).fetchone()
    expected_writer = _publication_writer_values(value)
    if (writer is None or any(writer[key] != expected for key, expected in expected_writer.items())
            or writer["row_digest"] != store._writer_digest(expected_writer)):
        _fail("introduction lacks its exact closed publication writer epoch")
    physical = physical_contract(connection,
        allow_sealed_delete=schema.connection_profile(connection).journal_mode == "delete")
    _verify_introduction_schema_lineage(connection, value, physical)
    if any(journal.row[key] != source_tail[key] for key in (
        "current_dependency_root_digest", "current_dependency_entry_count",
        "capture_coverage_root_digest", "capture_coverage_entry_count")):
        _fail("nonsemantic introduction changed dependency or Capture facts")
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if metadata is None or metadata["project_id"] != value["project_id"] or metadata["current_project_commit"] < boundary:
        _fail("introduction is outside the current Store lineage")
    return value


def _migration_provenance(connection, value, bridge):
    """Validate retained provenance without treating it as a new construction.

    The original introduction was on the discarded seed branch, not production's
    history. Its exact body and genuine completion remain evidence here; only B's
    source commitment must occur in the imported scientific history.
    """
    from . import retained_migration_seed as seed
    from .retained_migration_catchup import validate_completed_receipt
    from .retained_rebuild_contract import validate_completion
    from . import workspace_store as store

    migration = value["migration"]
    if (not isinstance(migration, Mapping) or set(migration) != _MIGRATION_FIELDS
            or migration["schema"] != MIGRATION_SCHEMA
            or not _is_digest(migration["publication_qualification_sha256"])):
        _fail("migrated provenance fields differ")
    original = migration["original_witness"]
    if (not isinstance(original, Mapping) or set(original) != _WITNESS_FIELDS
            or type(original["contract_version"]) is not int or original["contract_version"] != 1
            or original["profile"] != TAG or original["format_id"] != LEGACY_FORMAT_ID
            or original["source_schema_contract"] != schema.registered_schema_contract(12)
            or any(not _is_digest(original[key]) for key in (
                "native_sha256", "request_sha256", "extraction_closure_sha256"))
            or original["project_id"] != value["project_id"]
            or original["request_sha256"] != value["request_sha256"]
            or original["extraction_closure_sha256"] != value["extraction_closure_sha256"]):
        _fail("original construction witness differs")
    origin = validate_descriptor(original["initial_index_descriptor"], bridge.legacy_profile_digest)
    if origin["generation"] != 1:
        _fail("retained construction witness is not generation one")
    original_tail = _verify_source_root_link(connection, original)
    request = _job_request(connection, original["request_sha256"], original_tail, bridge,
                           producer_native_sha256=original["native_sha256"])
    seed_binding, seed_result = migration["seed_binding"], migration["seed_result"]
    binding_fields = {"schema", "request_sha256", "completion_sha256", "derivative_receipt_sha256",
        "derivative_binding_sha256", "target", "source", "mission_id", "executor_native_sha256",
        "executor_qualification_sha256", "original_witness_sha256", "original_boundary_sha256"}
    result_fields = {"schema", "status", "binding_sha256", "metadata_sha256", "witness_sha256",
        "boundary_sha256", "producer_native_sha256", "executor_native_sha256",
        "executor_qualification_sha256", "seed_source_cut", "ordinary_store_eligible",
        "catch_up_complete", "canonical_effect", "attempt_id", "descriptor", "normalization"}
    digest = lambda item: store.canonical_payload(item).sha256
    if (not isinstance(seed_binding, Mapping) or set(seed_binding) != binding_fields
            or not isinstance(seed_result, Mapping) or set(seed_result) != result_fields
            or seed_binding["schema"] != seed.SCHEMA or seed_result["schema"] != seed.SCHEMA
            or seed_binding["request_sha256"] != original["request_sha256"]
            or seed_binding["source"] != request["source"]
            or seed_binding["original_witness_sha256"] != digest(original)
            or seed_result["status"] != "complete" or seed_result["binding_sha256"] != digest(seed_binding)
            or seed_result["witness_sha256"] != digest(original)
            or seed_result["boundary_sha256"] != seed_binding["original_boundary_sha256"]
            or seed_result["producer_native_sha256"] != original["native_sha256"]
            or seed_result["seed_source_cut"] != original["source_project_commit"]
            or seed_result["ordinary_store_eligible"] is not False
            or seed_result["catch_up_complete"] is not False or seed_result["canonical_effect"] != "none"
            or any(seed_result[key] != seed_binding[key] for key in (
                "executor_native_sha256", "executor_qualification_sha256"))):
        _fail("normalized seed provenance differs")
    normalized = validate_descriptor(seed_result["descriptor"], bridge.legacy_profile_digest)
    normalization = seed_result["normalization"]
    normalization_fields = {"contract", "origin_descriptor", "descriptor", "project_id", "source_cut",
        "introduction_cut", "structural_digest", "page_writes", "blob_writes", "reference_writes",
        "next_page", "requires_outer_commit"}
    if (normalized["generation"] != 2 or not isinstance(normalization, Mapping)
            or set(normalization) != normalization_fields or normalization["contract"] != seed.NATIVE_CONTRACT
            or normalization["origin_descriptor"] != origin or normalization["descriptor"] != normalized
            or normalization["project_id"] != value["project_id"]
            or normalization["source_cut"] != original["source_project_commit"]
            or normalization["introduction_cut"] != original["source_project_commit"] + 1
            or normalization["requires_outer_commit"] is not True
            or not _is_digest(normalization["structural_digest"])
            or any(type(normalization[key]) is not int or normalization[key] != 0
                   for key in ("page_writes", "blob_writes", "reference_writes"))):
        _fail("normalized seed result differs from its eventless transformation")
    state_row = connection.execute("SELECT length(CAST(state_json AS BLOB)), "
        "substr(CAST(state_json AS BLOB),1,1048577) FROM rhx_rebuild_job WHERE singleton=1").fetchone()
    if state_row is None or not 0 < state_row[0] <= 1048576:
        _fail("retained construction state is absent or exceeds its metadata bound")
    state = loads_strict_json_object(state_row[1])
    completion = validate_completion(state.get("completion"))
    if (state.get("built") is not True or digest(completion) != seed_binding["completion_sha256"]
            or completion["request_sha256"] != original["request_sha256"]
            or completion["native_sha256"] != original["native_sha256"]
            or completion["source_commit"] != original["source_project_commit"]
            or completion["index_descriptor_sha256"] != digest(origin)):
        _fail("original construction completion was changed or replaced")
    catchup = migration["catchup_result"]
    validate_completed_receipt(migration["catchup_binding"], catchup, seed_result=seed_result)
    if (catchup["source"] != value["source_tail"]
            or catchup["source_schema_contract"] != value["source_schema_contract"]
            or catchup["native_cut"] != value["source_project_commit"]
            or catchup["executor_native_sha256"] != value["native_sha256"]
            or catchup["seed_result_sha256"] != digest(seed_result)):
        _fail("migration publication differs from its completed catch-up")
    before = validate_descriptor(catchup["descriptor"], bridge.legacy_profile_digest)
    after = validate_descriptor(value["initial_index_descriptor"], bridge.legacy_profile_digest)
    if (value["source_project_commit"] < original["source_project_commit"]
            or before["generation"] < normalized["generation"]
            or after["generation"] != before["generation"] + 1):
        _fail("migration generations differ from the seed, catch-up and introduction")
    return migration


def _migrated_witness(connection, value, row, payload, bridge):
    if (set(value) != _MIGRATED_WITNESS_FIELDS or payload.text != row["witness_json"]
            or payload.sha256 != row["witness_sha256"] or value["profile"] != TAG
            or value["format_id"] != LEGACY_FORMAT_ID or not _is_digest(value["native_sha256"])
            or type(value["source_project_commit"]) is not int or value["source_project_commit"] < 0
            or value["source_schema_contract"] != schema.registered_schema_contract(12)):
        _fail("migrated witness fields, producer or source schema differ")
    _migration_provenance(connection, value, bridge)
    source_tail = _verify_source_root_link(connection, value)
    try:
        validate_reader_for_producer(bridge, value["native_sha256"])
    except ValueError as exc:
        _fail(str(exc))
    return _witness_boundary(connection, value, payload, source_tail)


def _schema13_transition(connection, physical):
    """Authenticate the later bounded schema transition without rewriting origin.

    The Store helper uses the supplied, already checked physical contract to
    authenticate its exact transition envelope without recursively dispatching
    through profile verification.  Absence is not accepted for a schema13 Store
    carrying the original schema12 native introduction.
    """
    proofs = _profile_proofs(connection)
    if proofs is not None and proofs.schema_transition is not None:
        if proofs.schema_transition["target_schema_contract"] != contract_value(physical):
            _fail("cached schema transition belongs to another physical contract")
        return proofs.schema_transition
    from .workspace_store import _validated_schema_v13_root_transition
    transition = _validated_schema_v13_root_transition(connection, _verified_schema=physical)
    if (not isinstance(transition, Mapping)
            or transition.get("source_schema_contract") != declared_physical_contract(12)
            or transition.get("target_schema_contract") != contract_value(physical)
            or type(transition.get("source_project_commit")) is not int
            or transition["source_project_commit"] < 1):
        _fail("schema13 lacks its exact authenticated native schema transition")
    if proofs is not None:
        proofs.schema_transition = transition
    return transition


def _verify_introduction_schema_lineage(connection, introduction, physical):
    original = introduction["target_schema_contract"]
    if introduction["contract_version"] in (3, 4):
        if physical.schema_version != 13 or original != contract_value(physical):
            _fail("schema13 native origin differs from its registered physical contract")
        return
    if physical.schema_version == 12:
        if contract_value(physical) != original:
            _fail("current physical schema differs from the introduction")
        return
    transition = _schema13_transition(connection, physical)
    if (original != transition["source_schema_contract"]
            or transition["source_project_commit"] <= introduction["source_project_commit"]):
        _fail("schema13 transition changed or preceded the original native introduction")


@_scientific_profile_check
def verify_schema_contract(connection, *, allow_sealed_delete=False, schema_version=None):
    if schema_version is not None and (type(schema_version) is not int or schema_version not in {12, 13}):
        _fail("native physical profile requires scientific schema12 or schema13")
    verified = physical_contract(connection, allow_sealed_delete=allow_sealed_delete)
    if schema_version is not None and verified.schema_version != schema_version:
        _fail("requested schema differs from current physical schema")
    _verify_introduction_schema_lineage(connection, _authenticated_witness(connection), verified)
    _authenticated_adoption(connection)
    return verified


def schema_at_cut(connection, project_commit_no, physical_schema):
    return _schema_from_introduction(connection, project_commit_no, physical_schema,
                                     _authenticated_witness(connection))


def _schema_from_introduction(connection, project_commit_no, physical_schema, value):
    if project_commit_no <= value["source_project_commit"]:
        original = value["source_schema_contract"]
        return replace(physical_schema, schema_version=original["schema_version"],
                       migration_digest=original["migration_set_digest"],
                       schema_object_digest=original["schema_object_digest"])
    if physical_schema.schema_version == 13 and value["contract_version"] in (1, 2):
        transition = _schema13_transition(connection, physical_schema)
        if project_commit_no <= transition["source_project_commit"]:
            original = transition["source_schema_contract"]
            return replace(physical_schema, schema_version=original["schema_version"],
                           migration_digest=original["migration_set_digest"],
                           schema_object_digest=original["schema_object_digest"])
    return physical_schema


@_scientific_profile_check
def validate_cut_descriptor(connection, project_commit_no, descriptor):
    if not has_profile(connection):
        if is_native_descriptor(descriptor):
            _fail("native descriptor has no persisted physical profile")
        return
    value = _authenticated_witness(connection)
    native = is_native_descriptor(descriptor)
    if native != (project_commit_no > value["source_project_commit"]):
        _fail("descriptor format differs from the authenticated introduction cut")
    if native:
        bridge = bridge_for(connection)
        expected = bridge.profile_digest_for_format(value["format_id"])
        for adoption in _authenticated_adoptions(connection):
            if project_commit_no > adoption["source_tail"]["project_commit"]:
                expected = adoption["target_profile_digest"]
        validate_descriptor(descriptor, expected)


def _authenticated_native_cut(connection, *, project_id, cut, expected_tail=None,
                              full_envelope=False, _adoption_read=None):
    """Authenticate a post-introduction root6 cut without a profile recursion.

    Ordinary proof uses the existing bounded root6 transition owner, including
    exact writer and dependency/Capture bindings, without an unrelated command's
    potentially large auxiliary inventory/result. The full envelope is reserved
    for the bounded eventless adoption boundary and the actual stopped effect.
    Disabling profile-dispatch recursion alone is never authentication.
    """
    from . import workspace_store as store
    if type(cut) is not int or not 0 < cut < 2**63:
        _fail("profile transition requires a bounded native source cut")
    current = connection.execute("SELECT * FROM project_commit WHERE commit_no=?", (cut,)).fetchone()
    if current is None or current["project_id"] != project_id:
        _fail("profile transition lacks its exact native source cut")
    physical = physical_contract(connection,
        allow_sealed_delete=schema.connection_profile(connection).journal_mode == "delete")
    selected_schema = (schema_at_cut(connection, cut, physical) if _adoption_read is None
                       else _adoption_read.schema_at_cut(connection, cut, physical))
    bindings = store._root6_transition_bindings_at_cut(connection,
        project_id=project_id, project_commit_no=cut, schema_contract=contract_value(selected_schema),
        _profile_anchor_schema=selected_schema)
    tail = _validate_source_tail(dict(project_id=project_id, project_commit=cut,
        root_digest=current["root_digest"], transition_head_digest=current["transition_head_digest"],
        canonical_authority_digest=current["canonical_authority_digest"], schema_version=selected_schema.schema_version,
        root_digest_version=6, current_dependency_root_digest=bindings.current_dependency_root_digest,
        current_dependency_entry_count=bindings.current_dependency_entry_count,
        capture_coverage_root_digest=bindings.capture_coverage.root_digest,
        capture_coverage_entry_count=bindings.capture_coverage.entry_count))
    if expected_tail is not None and tail != expected_tail:
        _fail("profile transition source root or dependency/Capture commitments differ")
    descriptor = validate_descriptor(bindings.owner_content_index)
    journal = None
    if full_envelope:
        journal = store._validated_commit_envelope(connection, project_id=project_id,
            commit_no=cut, _validate_root6_generation=False)
        if journal is None or dict(journal.owner_content_index or {}) != descriptor:
            _fail("profile transition differs from its complete command envelope")
    return current, journal, tail, descriptor


def _validate_adoption_body(value, bridge):
    from . import workspace_store as store
    if (not isinstance(value, Mapping) or set(value) != _ADOPTION_FIELDS
            or type(value["contract_version"]) is not int or value["contract_version"] != 1
            or type(value["operation"]) is not str or value["operation"] not in _PROFILE_TRANSITIONS
            or type(value["writer_epoch"]) is not int or not 1 <= value["writer_epoch"] < 2**63
            or any(type(value[key]) is not str or not value[key] or len(value[key]) > 4096
                   for key in ("project_id", "root_identity", "command_id", "actor", "created_at"))
            or any(not _is_digest(value[key]) for key in ("original_witness_sha256", "qualification_sha256"))
            or len(store.canonical_payload(value).text.encode("utf-8")) > 16384):
        _fail("native adoption body differs from its closed profile binding")
    source, target, _result = _PROFILE_TRANSITIONS[value["operation"]]
    if (value["source_format_id"] != source or value["target_format_id"] != target
            or value["source_profile_digest"] != bridge.profile_digest_for_format(source)
            or value["target_profile_digest"] != bridge.profile_digest_for_format(target)):
        _fail("native adoption formats or profile digests differ")
    tail = _validate_source_tail(value["source_tail"])
    source_schema = 13 if value["operation"] == POSTING_ADOPTION_COMMAND else 12
    if tail["project_id"] != value["project_id"] or tail["schema_version"] != source_schema:
        _fail("native adoption project or schema differs from its source")
    validate_descriptor(value["previous_index_descriptor"], value["source_profile_digest"])
    return value


def _verify_adoption_boundary(connection, value, introduction, *, preceding=None, _adoption_read=None):
    from . import workspace_store as store
    bridge = bridge_for(connection)
    if _adoption_read is not None and _adoption_read.value is not introduction:
        _fail("adoption source differs from its proved introduction")
    _validate_adoption_body(value, bridge)
    preceding_format = preceding["target_format_id"] if preceding else introduction["format_id"]
    preceding_cut = preceding["source_tail"]["project_commit"] + 1 if preceding else introduction["source_project_commit"] + 1
    if (value["source_format_id"] != preceding_format
            or store.canonical_payload(introduction).sha256 != value["original_witness_sha256"]
            or value["source_tail"]["project_commit"] < preceding_cut):
        _fail("native adoption changed its original construction witness or predecessor")
    old = value["source_tail"]["project_commit"]
    _source, _source_journal, source_tail, previous = _authenticated_native_cut(connection,
        project_id=value["project_id"], cut=old, expected_tail=value["source_tail"], _adoption_read=_adoption_read)
    if previous != value["previous_index_descriptor"]:
        _fail("native adoption predecessor descriptor differs")
    current, journal, tail, descriptor = _authenticated_native_cut(connection,
        project_id=value["project_id"], cut=old + 1, full_envelope=True, _adoption_read=_adoption_read)
    validate_descriptor(descriptor, value["target_profile_digest"])
    authorization = {"profile": TAG, "profile_adoption_sha256": store.canonical_payload(value).sha256}
    command = value["operation"]
    request = store.canonical_payload({"command_kind": command, **authorization})
    if (descriptor["generation"] != previous["generation"] + 1
            or any(journal.row[key] != value[key] for key in ("project_id", "command_id", "actor", "writer_epoch", "created_at"))
            or journal.row["command_kind"] != command or journal.row["request_digest"] != request.sha256
            or journal.row["authorization_json"] != store.canonical_payload(authorization).text
            or journal.row["canonical_effect"] != "none" or journal.changed_heads or journal.changed_head_rows
            or journal.auxiliary_writes or journal.evidence_head_advances
            or journal.result_payload_digest != store.canonical_payload(_PROFILE_TRANSITIONS[command][2]).sha256
            or any(tail[key] != source_tail[key] for key in (
                "canonical_authority_digest", "current_dependency_root_digest", "current_dependency_entry_count",
                "capture_coverage_root_digest", "capture_coverage_entry_count"))):
        _fail("native adoption differs from its eventless journal/result boundary")
    writer = connection.execute("SELECT * FROM writer_epoch WHERE epoch=?", (value["writer_epoch"],)).fetchone()
    expected = _publication_writer_values(value)
    if (writer is None or any(writer[key] != item for key, item in expected.items())
            or writer["row_digest"] != store._writer_digest(expected)):
        _fail("native adoption lacks its exact closed writer epoch")
    return descriptor


@dataclass(frozen=True, slots=True)
class _AdoptionRead:
    """Introduction proved once inside a single synchronous adoption read."""
    connection: sqlite3.Connection
    bridge: object
    changes: int | None
    value: Mapping

    @classmethod
    def authenticate(cls, connection):
        bridge = bridge_for(connection)
        value = _authenticated_witness(connection)
        changes = (connection.total_changes if connection.in_transaction
                   and bridge.writer_admission is None else None)
        return cls(connection, bridge, changes, value)

    def schema_at_cut(self, connection, cut, physical):
        # The serving-cut and adoption-boundary readers issue no writes or
        # transaction control. A later call gets a new introduction proof.
        bridge = bridge_for(connection)
        if (connection is not self.connection or bridge is not self.bridge
                or not connection.in_transaction or self.changes != connection.total_changes
                or bridge.writer_admission is not None):
            return schema_at_cut(connection, cut, physical)
        try:
            genesis_format = self.value["format_id"] if self.value["contract_version"] == 4 else None
            validate_reader_for_producer(bridge, self.value["native_sha256"], genesis_format_id=genesis_format)
        except ValueError as exc:
            _fail(str(exc))
        return _schema_from_introduction(connection, cut, physical, self.value)


@_scientific_profile_check
def _authenticated_adoptions(connection):
    """Authenticate each format transition in order from the current committed graph.

    Historical operation target identity is retained, not compared to a restored
    Store's new physical root. WorkspacePaths separately owns current custody.
    """
    proofs = _profile_proofs(connection)
    if proofs is not None and proofs.adoption_checked:
        return proofs.adoptions
    checked = _AdoptionRead.authenticate(connection)
    introduction, bridge = checked.value, checked.bridge
    if bridge.format_id == LEGACY_FORMAT_ID:
        return ()
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if metadata is None or metadata["project_id"] != introduction["project_id"]:
        _fail("compact-page profile lacks its current Store lineage")
    if introduction["contract_version"] == 4 and metadata["current_project_commit"] == 0:
        # The genesis verifier authenticates the original metadata/root and
        # native descriptor together. There is no journal transaction at zero.
        descriptor = introduction["initial_index_descriptor"]
    else:
        current, _journal, _tail, descriptor = _authenticated_native_cut(connection,
            project_id=introduction["project_id"], cut=metadata["current_project_commit"],
            _adoption_read=checked)
        if any(current[key] != metadata[other] for key, other in (
                ("root_digest", "current_root_digest"), ("transition_head_digest", "transition_head_digest"),
                ("canonical_authority_digest", "canonical_authority_digest"))):
            _fail("compact-page profile current root differs from Store metadata")
    bridge.admitted_profile_digest(descriptor)
    operations = [("profile_adoption", ADOPTION_COMMAND)]
    if bridge.format_id == POSTING_SEGMENT_FORMAT_ID:
        operations.append(("posting_segment_profile_adoption", POSTING_ADOPTION_COMMAND))
    chain = []
    for read_operation, command in operations:
        value = bridge.call("rhx_read", descriptor, {"op": read_operation})
        if value is None:
            continue
        if not isinstance(value, Mapping) or value.get("operation") != command:
            _fail("authenticated native transition has another operation")
        _verify_adoption_boundary(connection, value, introduction,
                                  preceding=chain[-1] if chain else None, _adoption_read=checked)
        if metadata["current_project_commit"] <= value["source_tail"]["project_commit"]:
            _fail("native adoption is outside the serving lineage")
        chain.append(value)
    expected_format = chain[-1]["target_format_id"] if chain else introduction["format_id"]
    if descriptor["projection_profile_digest"] != bridge.profile_digest_for_format(expected_format):
        _fail("serving native profile differs from its authenticated adoption history")
    result = tuple(chain)
    if proofs is not None:
        proofs.adoptions, proofs.adoption_checked = result, True
    return result


def _authenticated_adoption(connection):
    chain = _authenticated_adoptions(connection)
    return chain[-1] if chain else None


def adopt_native_profile(connection, *, operation, source_metadata, command_id, actor, created_at):
    """Append one lossless profile transition within the caller's stopped txn.

    No construction witness, old journal or scientific head is rewritten. Only
    the authenticated current manifest/profile and one eventless cut advance.
    The owning WorkspaceStore method supplies exclusion, exact-cut comparison,
    rollback and outer COMMIT; native finalization never commits by itself.
    """
    from . import workspace_store as store
    bridge = bridge_for(connection)
    source_format, target_format, _result = _PROFILE_TRANSITIONS[operation]
    if bridge.format_id != target_format:
        _fail("native adoption requires its exact qualified successor writer")
    qualification = bridge.profile_adoption_qualification(source_format_id=source_format, target_format_id=target_format)
    old = dict(source_metadata)
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if (not connection.in_transaction or metadata is None or dict(metadata) != old
            or (old["schema_version"], old["root_digest_version"], old["operating_mode"]) != (
                13 if operation == POSTING_ADOPTION_COMMAND else 12, 6, "mission_runtime")
            or old["current_writer_epoch"] is not None or old["lifecycle"] not in {"offline", "quiesced"}
            or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle IN ('active','draining') LIMIT 1").fetchone() is not None):
        _fail("native adoption requires its exact inactive source transaction")
    introduction = _authenticated_witness(connection)
    preceding = _authenticated_adoption(connection)
    serving_format = preceding["target_format_id"] if preceding else introduction["format_id"]
    if preceding is not None and preceding["operation"] == operation:
        _fail("native profile was already adopted; reconcile the original operation")
    if serving_format != source_format:
        _fail("native adoption requires its exact preceding format; reconcile any existing transition")
    _source, _journal, source_tail, previous = _authenticated_native_cut(connection,
        project_id=old["project_id"], cut=old["current_project_commit"], full_envelope=True)
    if previous["projection_profile_digest"] != bridge.profile_digest_for_format(source_format):
        _fail("native adoption predecessor descriptor differs")
    tail = store._validated_writer_epoch_tail(connection, project_id=old["project_id"])
    epoch = (int(tail["epoch"]) if tail is not None else 0) + 1
    value = dict(contract_version=1, operation=operation, project_id=old["project_id"],
        root_identity=old["root_identity"], source_tail=source_tail, previous_index_descriptor=previous,
        original_witness_sha256=store.canonical_payload(introduction).sha256,
        source_format_id=source_format, target_format_id=target_format,
        source_profile_digest=previous["projection_profile_digest"], target_profile_digest=bridge.profile_digest,
        command_id=command_id, actor=actor, writer_epoch=epoch, created_at=created_at,
        qualification_sha256=qualification)
    _validate_adoption_body(value, bridge)
    descriptor = validate_descriptor(bridge.call("rhx_profile_adopt", value), bridge.profile_digest)
    if descriptor["generation"] != previous["generation"] + 1:
        _fail("native adoption generation differs")
    writer = _publication_writer_values(value)
    connection.execute("INSERT INTO writer_epoch(" + ",".join((*store._WRITER_DIGEST_COLUMNS, "row_digest")) + ") "
        "VALUES(" + ",".join("?" for _ in range(len(store._WRITER_DIGEST_COLUMNS) + 1)) + ")",
        (*(writer[key] for key in store._WRITER_DIGEST_COLUMNS), store._writer_digest(writer)))
    publication = {**value, "initial_index_descriptor": descriptor,
        "target_schema_contract": contract_value(physical_contract(connection))}
    _append_introduction(connection, old, publication, store.canonical_payload(value).sha256,
                         source_tail, adoption=True)
    bridge.call("rhx_finalize", previous, descriptor)
    if _authenticated_adoption(connection) != value:
        _fail("native adoption readback differs")
    return {"adoption": value, "descriptor": descriptor,
            "project_commit": old["current_project_commit"] + 1}


def index(connection, descriptor, *, source_cut=None):
    if not has_profile(connection):
        _fail("native index has no persisted physical profile")
    _authenticated_witness(connection)
    _authenticated_adoption(connection)
    from .native_store import NativeIndex
    return NativeIndex(bridge_for(connection), descriptor, source_cut=source_cut)


def _publication_root_identity(connection, source_metadata, target_paths):
    """Validate only copied physical custody; never issue writer authority.

    WorkspacePaths owns the same physical identity used by restore and ordinary
    open. The effectful staging import/permit activation owners additionally
    alter writer state, and are deliberately not invoked by artifact publication.
    """
    if target_paths is None:
        return source_metadata["root_identity"]
    from .workspace_paths import WorkspacePaths
    if not isinstance(target_paths, WorkspacePaths):
        _fail("publication target requires WorkspacePaths")
    target_paths.revalidate_physical(require_root=True, require_database=True)
    databases = tuple(connection.execute("PRAGMA database_list"))
    main = tuple(row for row in databases if row[1] == "main")
    if (len(main) != 1 or not main[0][2]
            or Path(main[0][2]).resolve(strict=True) != target_paths.database
            or target_paths.database.stat().st_nlink != 1
            or any(row[1] not in {"main", "temp"} for row in databases)):
        _fail("publication target differs from the independent connected database")
    if (target_paths.root_identity != source_metadata["root_identity"]
            and (source_metadata["current_writer_epoch"] is not None
                 or source_metadata["lifecycle"] not in {"offline", "quiesced"}
                 or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone() is not None)):
        _fail("side-by-side publication requires a quiesced or offline source with no current writer")
    return target_paths.root_identity


def publish_profile(connection, *, source_metadata, source_schema, frozen_extraction,
                    descriptor, command_id, actor, writer_epoch, created_at,
                    target_paths=None):
    """Seal completed derived output in the caller's exact transaction.

    The rebuild owner supplies source-authenticated binding and has already
    established complete native construction. An explicit target_paths binds an
    inactive independent copy to its new physical location in this transaction;
    original logical source metadata and old writer history remain unchanged.
    One dedicated closed publication epoch is appended, using the same canonical
    writer-row contract as offline migration. No lease, takeover, activation or
    source mutation is performed.
    """
    from . import workspace_store as store
    from .retained_rebuild_extraction import FrozenExtraction
    if not connection.in_transaction or has_profile(connection):
        _fail("publication requires one caller transaction and no existing profile")
    old = dict(source_metadata)
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if metadata is None or dict(metadata) != old or (old["schema_version"], old["root_digest_version"]) != (12, 6):
        _fail("publication source metadata differs")
    if (old["current_writer_epoch"] is not None or old["lifecycle"] not in {"offline", "quiesced"}
            or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone() is not None):
        _fail("publication requires a quiesced or offline source with no current writer")
    tail = store._validated_writer_epoch_tail(connection, project_id=old["project_id"])
    if type(writer_epoch) is not int or writer_epoch != (int(tail["epoch"]) if tail is not None else 0) + 1:
        _fail("publication writer epoch is not the exact next destination epoch")
    for name, value in (("command_id", command_id), ("actor", actor), ("created_at", created_at)):
        store._require_text(value, name)
    root_identity = _publication_root_identity(connection, old, target_paths)
    if not schema.owner_content_current_root_storage(old["application_version"]):
        _fail("publication requires current-root serving semantics")
    if contract_value(source_schema) != schema.registered_schema_contract(12):
        _fail("publication source schema differs")
    if type(frozen_extraction) is not FrozenExtraction:
        _fail("publication requires the live verified frozen extraction owner")
    handoff = frozen_extraction.publication_source_tail()
    if (set(handoff) != {"request_sha256", "closure_sha256", "source_tail"}
            or not _is_digest(handoff["request_sha256"]) or not _is_digest(handoff["closure_sha256"])):
        _fail("frozen extraction handoff differs")
    source_tail = _validate_source_tail(handoff["source_tail"])
    for key, column in (("project_id", "project_id"), ("project_commit", "current_project_commit"),
            ("root_digest", "current_root_digest"), ("transition_head_digest", "transition_head_digest"),
            ("canonical_authority_digest", "canonical_authority_digest"),
            ("schema_version", "schema_version"), ("root_digest_version", "root_digest_version")):
        if source_tail[key] != old[column]:
            _fail("frozen extraction names another original source cut")
    bridge = bridge_for(connection)
    _job_request(connection, handoff["request_sha256"], source_tail, bridge, format_id=bridge.format_id)
    descriptor = validate_descriptor(descriptor, bridge.profile_digest)
    if descriptor["generation"] != 1:
        _fail("publication requires the completed initial generation")
    connection.execute(WITNESS_DDL)
    target = physical_contract(connection)
    value = dict(contract_version=1, profile=TAG, format_id=bridge.format_id,
        native_sha256=bridge.library_sha256, project_id=old["project_id"],
        source_project_commit=old["current_project_commit"], source_root_digest=old["current_root_digest"],
        source_transition_head_digest=old["transition_head_digest"], source_schema_contract=contract_value(source_schema),
        target_schema_contract=contract_value(target), initial_index_descriptor=descriptor, command_id=command_id,
        actor=actor, writer_epoch=writer_epoch, created_at=created_at, canonical_authority_digest=old["canonical_authority_digest"],
        request_sha256=handoff["request_sha256"], extraction_closure_sha256=handoff["closure_sha256"], source_tail=source_tail)
    _verify_source_root_link(connection, value)
    payload = store.canonical_payload(value)
    connection.execute("INSERT INTO rhx_store_profile VALUES(1,?,?)", (payload.text, payload.sha256))
    writer = _publication_writer_values(value)
    connection.execute(
        "INSERT INTO writer_epoch(" + ",".join((*store._WRITER_DIGEST_COLUMNS, "row_digest")) + ") "
        "VALUES(" + ",".join("?" for _ in range(len(store._WRITER_DIGEST_COLUMNS) + 1)) + ")",
        (*(writer[key] for key in store._WRITER_DIGEST_COLUMNS), store._writer_digest(writer)))
    connection.execute("UPDATE workspace_metadata SET root_identity=? WHERE singleton=1", (root_identity,))
    _append_introduction(connection, old, value, payload.sha256, source_tail)
    verify_schema_contract(connection)
    return value


def _migration_control(connection, table, ddl):
    """Read only the two closed, bounded private migration singletons."""
    if table not in {"rhx_migration_seed", "rhx_migration_catchup"}:
        _fail("unknown private migration control")
    declared = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()
    if declared is None or " ".join(declared[0].split()) != " ".join(ddl.split()):
        _fail("private migration control schema differs")
    rows = tuple(connection.execute(f"SELECT singleton,length(CAST(binding_json AS BLOB)),"
        f"length(CAST(result_json AS BLOB)) FROM {table} LIMIT 2"))
    if (len(rows) != 1 or rows[0][0] != 1
            or any(type(length) is not int or not 0 < length <= 1048576 for length in rows[0][1:])):
        _fail("private migration control is absent, incomplete or too large")
    row = connection.execute(f"SELECT binding_json,binding_sha256,result_json,result_sha256 "
                             f"FROM {table} WHERE singleton=1").fetchone()
    from . import workspace_store as store
    binding, result = (loads_strict_json_object(row[key]) for key in ("binding_json", "result_json"))
    for body, text_key, digest_key in ((binding, "binding_json", "binding_sha256"),
                                       (result, "result_json", "result_sha256")):
        canonical = store.canonical_payload(body)
        if canonical.text != row[text_key] or canonical.sha256 != row[digest_key]:
            _fail("private migration control bytes differ")
    return binding, result


def publish_migrated_profile(connection, *, source_metadata, source_schema,
                             catchup_binding, catchup_result, command_id, actor,
                             writer_epoch, created_at, target_paths):
    """Publish C+1 from one completed private catch-up in the caller transaction.

    This is an offline artifact operation, not live writer authority. The caller
    uses a fresh exact-target admission naming the actual executor as producer.
    On any failure it must roll back the whole transaction and abort/close the
    native bridge. On success it commits once; receipt readback reconciles a lost
    acknowledgment. Old construction evidence and serial history are not edited.
    """
    from . import native_store as native
    from . import retained_migration_seed as seed
    from . import retained_migration_catchup as catchup
    from .owner_content_access import OwnerContentDelta
    from . import workspace_store as store

    if not connection.in_transaction or not has_profile(connection) or target_paths is None:
        _fail("migration publication requires its caller transaction, seed profile and exact target")
    bridge = bridge_for(connection)
    if bridge.writer_admission is None:
        _fail("migration publication requires a fresh exact-target writer admission")
    try:
        validate_reader_for_producer(bridge, bridge.library_sha256)
    except ValueError as exc:
        _fail(str(exc))
    current_row = connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile WHERE singleton=1").fetchone()
    if current_row is None:
        _fail("migration has no retained original witness")
    original = loads_strict_json_object(current_row["witness_json"])
    if original.get("contract_version") == 2:
        value = witness(connection)
        if (value["migration"]["catchup_binding"] != catchup_binding
                or value["migration"]["catchup_result"] != catchup_result
                or any(value[key] != expected for key, expected in (
                    ("command_id", command_id), ("actor", actor),
                    ("writer_epoch", writer_epoch), ("created_at", created_at)))):
            _fail("existing migration publication belongs to another operation")
        return value
    seed_binding, seed_result = _migration_control(connection, seed.TABLE, seed.DDL)
    saved_binding, saved_result = _migration_control(connection, catchup.TABLE, catchup.control_ddl(connection))
    if saved_binding != catchup_binding or saved_result != catchup_result:
        _fail("migration publication differs from its durable catch-up result")
    catchup.validate_completed_receipt(saved_binding, saved_result, seed_result=seed_result)
    old = dict(source_metadata)
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if (metadata is None or dict(metadata) != old
            or store.canonical_payload(old).sha256 != saved_result["metadata_sha256"]
            or (old["schema_version"], old["root_digest_version"]) != (12, 6)
            or old["current_writer_epoch"] is not None or old["lifecycle"] not in {"offline", "quiesced"}
            or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone() is not None
            or not schema.owner_content_current_root_storage(old["application_version"])):
        _fail("migration publication lacks its inactive completed scientific endpoint")
    source_tail = _validate_source_tail(saved_result["source"])
    if (contract_value(source_schema) != schema.registered_schema_contract(12)
            or saved_result["source_schema_contract"] != contract_value(source_schema)
            or saved_result["executor_native_sha256"] != bridge.library_sha256
            or saved_result["native_cut"] != old["current_project_commit"]
            or any(source_tail[key] != old[column] for key, column in (
                ("project_id", "project_id"), ("project_commit", "current_project_commit"),
                ("root_digest", "current_root_digest"), ("transition_head_digest", "transition_head_digest"),
                ("canonical_authority_digest", "canonical_authority_digest")))):
        _fail("migration publication source, runtime or tail differs")
    root_identity = _publication_root_identity(connection, old, target_paths)
    target = saved_result["target"]
    if (target["workspace_root"] != str(target_paths.root) or target["root_identity"] != root_identity
            or target["database_identity"] != [target_paths.database.stat().st_dev, target_paths.database.stat().st_ino]):
        _fail("migration publication target differs")
    tail = store._validated_writer_epoch_tail(connection, project_id=old["project_id"])
    if type(writer_epoch) is not int or writer_epoch != (int(tail["epoch"]) if tail is not None else 0) + 1:
        _fail("migration publication writer is not the exact next destination epoch")
    for name, text in (("command_id", command_id), ("actor", actor), ("created_at", created_at)):
        store._require_text(text, name)
    canonical_original = store.canonical_payload(original)
    if (canonical_original.text != current_row["witness_json"]
            or canonical_original.sha256 != current_row["witness_sha256"]
            or canonical_original.sha256 != seed_result["witness_sha256"]):
        _fail("retained original witness changed before migration publication")
    previous = validate_descriptor(saved_result["descriptor"], bridge.legacy_profile_digest)
    manifest, _next_page = seed._manifest(connection)
    if hashlib.sha256(manifest).hexdigest() != previous["root_digest"]:
        _fail("completed catch-up descriptor differs from its durable native manifest")
    current_manifest = loads_strict_json_object(manifest)
    if (current_manifest["temporal"]["tree"]["latest_cut"] != old["current_project_commit"]
            or current_manifest["generation"] != previous["generation"]):
        _fail("completed catch-up native horizon differs")
    # Private controls are the ordinary-open fence. Preserve their exact bodies
    # in the witness before retiring only these two known tables in this txn.
    migration = dict(schema=MIGRATION_SCHEMA, original_witness=original,
        seed_binding=seed_binding, seed_result=seed_result, catchup_binding=saved_binding,
        catchup_result=saved_result,
        publication_qualification_sha256=bridge.writer_admission["qualification_sha256"])
    for table in (seed.TABLE, catchup.TABLE):
        connection.execute(f"DROP TABLE {table}")
    target_schema = physical_contract(connection)
    descriptor = validate_descriptor(native._apply_delta_stream(bridge.save_content, previous,
        OwnerContentDelta(), store_cut={"project_id": old["project_id"],
            "previous": old["current_project_commit"], "target": old["current_project_commit"] + 1}),
        bridge.legacy_profile_digest)
    value = dict(contract_version=2, profile=TAG, format_id=LEGACY_FORMAT_ID,
        native_sha256=bridge.library_sha256, project_id=old["project_id"],
        source_project_commit=old["current_project_commit"], source_root_digest=old["current_root_digest"],
        source_transition_head_digest=old["transition_head_digest"], source_schema_contract=contract_value(source_schema),
        target_schema_contract=contract_value(target_schema), initial_index_descriptor=descriptor,
        command_id=command_id, actor=actor, writer_epoch=writer_epoch, created_at=created_at,
        canonical_authority_digest=old["canonical_authority_digest"], request_sha256=original["request_sha256"],
        extraction_closure_sha256=original["extraction_closure_sha256"], source_tail=source_tail, migration=migration)
    _migration_provenance(connection, value, bridge)
    _verify_source_root_link(connection, value)
    payload = store.canonical_payload(value)
    connection.execute("UPDATE rhx_store_profile SET witness_json=?,witness_sha256=? WHERE singleton=1",
                       (payload.text, payload.sha256))
    writer = _publication_writer_values(value)
    connection.execute("INSERT INTO writer_epoch(" + ",".join((*store._WRITER_DIGEST_COLUMNS, "row_digest")) + ") "
        "VALUES(" + ",".join("?" for _ in range(len(store._WRITER_DIGEST_COLUMNS) + 1)) + ")",
        (*(writer[key] for key in store._WRITER_DIGEST_COLUMNS), store._writer_digest(writer)))
    connection.execute("UPDATE workspace_metadata SET root_identity=? WHERE singleton=1", (root_identity,))
    _append_introduction(connection, old, value, payload.sha256, source_tail)
    bridge.call("rhx_finalize", previous, descriptor)
    verify_schema_contract(connection)
    return value


def _publication_writer_values(value):
    return dict(epoch=value["writer_epoch"], project_id=value["project_id"], owner=value["actor"],
        lifecycle="quiesced", creation_basis=value["command_id"],
        predecessor_epoch=value["writer_epoch"] - 1 or None, takeover_evidence_json=None,
        created_at=value["created_at"], closed_at=value["created_at"])


def _append_introduction(connection, old, value, witness_digest, binding, *, adoption=False):
    from . import workspace_store as store
    commit = old["current_project_commit"] + 1
    command = value["operation"] if adoption else COMMAND
    result_value = _PROFILE_TRANSITIONS[command][2] if adoption else RESULT
    authorization_value = {"profile": TAG, ("profile_adoption_sha256" if adoption else "witness_sha256"): witness_digest}
    authorization = store.canonical_payload(authorization_value)
    request = store.canonical_payload({"command_kind": command, **authorization_value})
    empty = store.canonical_payload([])
    journal = dict(sequence_no=commit, project_id=value["project_id"], project_commit_no=commit,
        command_id=value["command_id"], command_kind=command, request_digest=request.sha256,
        actor=value["actor"], writer_epoch=value["writer_epoch"], changed_heads=[],
        auxiliary_writes_digest=empty.sha256, evidence_head_advances_digest=empty.sha256,
        authorization_digest=authorization.sha256, canonical_effect="none",
        predecessor_digest=old["transition_head_digest"], created_at=value["created_at"],
        result_payload_digest=store.canonical_payload(result_value).sha256, changed_head_rows_digest=empty.sha256,
        current_dependency_root_digest=binding["current_dependency_root_digest"],
        current_dependency_entry_count=binding["current_dependency_entry_count"],
        capture_coverage_root_digest=binding["capture_coverage_root_digest"],
        capture_coverage_entry_count=binding["capture_coverage_entry_count"], owner_content_index=value["initial_index_descriptor"])
    digest = store._digest(canonical_json_bytes(journal))
    root = store._root6_commitment(project_id=value["project_id"], schema_contract=value["target_schema_contract"],
        project_commit_no=commit, canonical_authority_digest=old["canonical_authority_digest"],
        predecessor_project_commit_no=old["current_project_commit"], predecessor_root_digest=old["current_root_digest"],
        predecessor_transition_head_digest=old["transition_head_digest"], transition_head_digest=digest)
    connection.execute("INSERT INTO project_commit(commit_no,project_id,root_digest,canonical_authority_digest,transition_head_digest,command_id,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (commit, value["project_id"], root, old["canonical_authority_digest"], digest, value["command_id"], value["actor"], value["created_at"]))
    row = {key: journal[key] for key in (
        "sequence_no", "project_id", "project_commit_no", "command_id", "command_kind", "request_digest",
        "actor", "writer_epoch", "canonical_effect", "predecessor_digest", "created_at", "result_payload_digest",
        "current_dependency_root_digest", "current_dependency_entry_count", "capture_coverage_root_digest", "capture_coverage_entry_count")}
    row.update(changed_heads_json="[]", changed_head_rows_json="[]", auxiliary_writes_json="[]",
        auxiliary_writes_digest=empty.sha256, evidence_head_advances_json="[]", evidence_head_advances_digest=empty.sha256,
        authorization_json=authorization.text, owner_content_index_json=store.canonical_payload(value["initial_index_descriptor"]).text,
        digest_sha256=digest)
    connection.execute(f"INSERT INTO transition_journal({','.join(row)}) VALUES({','.join('?' for _ in row)})", tuple(row.values()))
    result = store.canonical_payload(dict(result=result_value, project_commit=commit, root_digest=root,
        transition_digest=digest, changed_heads=[], auxiliary_writes_digest=empty.sha256,
        evidence_head_advances_digest=empty.sha256, auxiliary_write_count=0, canonical_effect="none"))
    connection.execute("INSERT INTO command_result(command_id,actor,request_digest,writer_epoch,result_digest,result_json,project_commit_no,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (value["command_id"], value["actor"], request.sha256, value["writer_epoch"], result.sha256, result.text, commit, value["created_at"]))
    connection.execute("UPDATE current_dependency_projection SET current_project_commit=? WHERE singleton=1 AND current_project_commit=?", (commit, old["current_project_commit"]))
    if connection.execute("SELECT changes()").fetchone()[0] != 1:
        _fail("dependency projection preimage changed")
    connection.execute("UPDATE workspace_metadata SET current_project_commit=?,current_root_digest=?,transition_head_digest=?,updated_at=? WHERE singleton=1", (commit, root, digest, value["created_at"]))
