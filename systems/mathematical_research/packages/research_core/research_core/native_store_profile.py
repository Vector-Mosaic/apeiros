"""Explicit persisted native physical profile and append-only introduction.

Old science, journal bytes and root formulas are not rewritten. Only the obsolete
derived index table is omitted in the side-by-side target. A new nonsemantic cut
binds the exact new physical schema and native descriptor. Nothing here commits,
activates a production database, builds an index or qualifies a corpus.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .json_support import canonical_json_bytes, loads_strict_json_object
from . import workspace_schema as schema
from .native_store import (FORMAT_ID, bridge_for, is_native_descriptor, validate_descriptor,
                          validate_reader_for_producer)
from .owner_content_projection import projection_profile_digest

TAG = "research-core-native-store-v1"
COMMAND = "native_store_profile_introduction"
RESULT = "native_store_profile_introduced"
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
_SOURCE_TAIL_FIELDS = frozenset({
    "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest",
    "schema_version", "root_digest_version", "current_dependency_root_digest", "current_dependency_entry_count",
    "capture_coverage_root_digest", "capture_coverage_entry_count",
})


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


@lru_cache(maxsize=1)
def _scientific_objects():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for migration in (item for item in schema.load_migrations() if item.version <= 12):
            for statement in schema._iter_statements(migration.sql):
                connection.execute(statement)
        for table in OMITTED_TABLES:
            connection.execute(f"DROP TABLE {table}")
        return tuple(tuple(item.items()) for item in _objects(connection))


def scientific_schema_objects():
    """Exact scientific DDL for side-by-side copying, never source row proof.

    Create tables before secondary objects. SQLite creates its own internal
    indexes from each table declaration; those are not separately emitted.
    Return fresh dictionaries so a caller cannot mutate the cached declaration.
    """
    return tuple(dict(item) for item in _scientific_objects())


@lru_cache(maxsize=1)
def expected_schema_objects():
    """Derive one exact schema from registered immutable migration bytes."""
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for item in sorted(scientific_schema_objects(), key=lambda item: (item["type"] != "table", item["type"], item["name"])):
            connection.execute(item["sql"])
        for statement in (*declared_schema()["main"], *declared_schema()["store"], WITNESS_DDL, *declared_schema()["temp"]):
            connection.execute(statement)
        return _objects(connection), _objects(connection, temporary=True)


def physical_contract(connection, *, allow_sealed_delete=False):
    main, temporary = expected_schema_objects()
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
    migrations = tuple(item for item in schema.load_migrations() if item.version <= 12)
    if (schema._applied_migrations(connection) != {item.version: (item.name, item.digest_sha256) for item in migrations}
            or int(connection.execute("PRAGMA user_version").fetchone()[0]) != 12):
        _fail("registered scientific migrations or version differ")
    return schema.SchemaContractVerification(schema_version=12,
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
            or type(value["schema_version"]) is not int or value["schema_version"] != 12
            or type(value["root_digest_version"]) is not int or value["root_digest_version"] != 6
            or any(not _is_digest(value[key]) for key in (
                "root_digest", "canonical_authority_digest", "current_dependency_root_digest", "capture_coverage_root_digest"))
            or ((value["transition_head_digest"] is None) != (value["project_commit"] == 0))
            or (value["transition_head_digest"] is not None and not _is_digest(value["transition_head_digest"]))):
        _fail("authenticated source-tail shape differs")
    return dict(value)


def _job_request(connection, request_sha256, source_tail, bridge, *, producer_native_sha256=None):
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
            or request["software"]["format_id"] != FORMAT_ID):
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
    from . import workspace_store as store
    bridge = bridge_for(connection)
    rows = tuple(connection.execute("SELECT * FROM rhx_store_profile LIMIT 2"))
    if len(rows) != 1 or rows[0]["singleton"] != 1:
        _fail("introduction witness is absent or repeated")
    row = rows[0]
    value = loads_strict_json_object(row["witness_json"])
    payload = store.canonical_payload(value)
    if (set(value) != _WITNESS_FIELDS or payload.text != row["witness_json"]
            or payload.sha256 != row["witness_sha256"]
            or type(value["contract_version"]) is not int or value["contract_version"] != 1
            or value["profile"] != TAG or value["format_id"] != FORMAT_ID
            or not _is_digest(value["native_sha256"])
            or not _is_digest(value["request_sha256"]) or not _is_digest(value["extraction_closure_sha256"])
            or type(value["source_project_commit"]) is not int or value["source_project_commit"] < 0
            or value["source_schema_contract"] != schema.registered_schema_contract(12)):
        _fail("witness fields, native artifact or original schema contract differ")
    descriptor = validate_descriptor(value["initial_index_descriptor"], bridge.profile_digest)
    if descriptor["generation"] != 1:
        _fail("initial descriptor is not the native construction generation")
    source_tail = _verify_source_root_link(connection, value)
    _job_request(connection, value["request_sha256"], source_tail, bridge,
                 producer_native_sha256=value["native_sha256"])
    try:
        validate_reader_for_producer(bridge, value["native_sha256"])
    except ValueError as exc:
        _fail(str(exc))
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
    if contract_value(physical) != value["target_schema_contract"]:
        _fail("current physical schema differs from the introduction")
    if any(journal.row[key] != source_tail[key] for key in (
        "current_dependency_root_digest", "current_dependency_entry_count",
        "capture_coverage_root_digest", "capture_coverage_entry_count")):
        _fail("nonsemantic introduction changed dependency or Capture facts")
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
    if metadata is None or metadata["project_id"] != value["project_id"] or metadata["current_project_commit"] < boundary:
        _fail("introduction is outside the current Store lineage")
    return value


def verify_schema_contract(connection, *, allow_sealed_delete=False, schema_version=12):
    if schema_version != 12:
        _fail("native physical profile requires scientific schema12")
    verified = physical_contract(connection, allow_sealed_delete=allow_sealed_delete)
    if witness(connection)["target_schema_contract"] != contract_value(verified):
        _fail("current physical schema differs from the introduction")
    return verified


def schema_at_cut(connection, project_commit_no, physical_schema):
    value = witness(connection)
    if project_commit_no <= value["source_project_commit"]:
        original = value["source_schema_contract"]
        return replace(physical_schema, migration_digest=original["migration_set_digest"],
                       schema_object_digest=original["schema_object_digest"])
    return physical_schema


def validate_cut_descriptor(connection, project_commit_no, descriptor):
    if not has_profile(connection):
        if is_native_descriptor(descriptor):
            _fail("native descriptor has no persisted physical profile")
        return
    value = witness(connection)
    native = is_native_descriptor(descriptor)
    if native != (project_commit_no > value["source_project_commit"]):
        _fail("descriptor format differs from the authenticated introduction cut")
    if native:
        validate_descriptor(descriptor, bridge_for(connection).profile_digest)


def index(connection, descriptor, *, source_cut=None):
    if not has_profile(connection):
        _fail("native index has no persisted physical profile")
    witness(connection)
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
    _job_request(connection, handoff["request_sha256"], source_tail, bridge)
    descriptor = validate_descriptor(descriptor, bridge.profile_digest)
    if descriptor["generation"] != 1:
        _fail("publication requires the completed initial generation")
    connection.execute(WITNESS_DDL)
    target = physical_contract(connection)
    value = dict(contract_version=1, profile=TAG, format_id=FORMAT_ID,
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


def _publication_writer_values(value):
    return dict(epoch=value["writer_epoch"], project_id=value["project_id"], owner=value["actor"],
        lifecycle="quiesced", creation_basis=value["command_id"],
        predecessor_epoch=value["writer_epoch"] - 1 or None, takeover_evidence_json=None,
        created_at=value["created_at"], closed_at=value["created_at"])


def _append_introduction(connection, old, value, witness_digest, binding):
    from . import workspace_store as store
    commit = old["current_project_commit"] + 1
    authorization = store.canonical_payload({"profile": TAG, "witness_sha256": witness_digest})
    request = store.canonical_payload({"command_kind": COMMAND, "profile": TAG, "witness_sha256": witness_digest})
    empty = store.canonical_payload([])
    journal = dict(sequence_no=commit, project_id=value["project_id"], project_commit_no=commit,
        command_id=value["command_id"], command_kind=COMMAND, request_digest=request.sha256,
        actor=value["actor"], writer_epoch=value["writer_epoch"], changed_heads=[],
        auxiliary_writes_digest=empty.sha256, evidence_head_advances_digest=empty.sha256,
        authorization_digest=authorization.sha256, canonical_effect="none",
        predecessor_digest=old["transition_head_digest"], created_at=value["created_at"],
        result_payload_digest=store.canonical_payload(RESULT).sha256, changed_head_rows_digest=empty.sha256,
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
    result = store.canonical_payload(dict(result=RESULT, project_commit=commit, root_digest=root,
        transition_digest=digest, changed_heads=[], auxiliary_writes_digest=empty.sha256,
        evidence_head_advances_digest=empty.sha256, auxiliary_write_count=0, canonical_effect="none"))
    connection.execute("INSERT INTO command_result(command_id,actor,request_digest,writer_epoch,result_digest,result_json,project_commit_no,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (value["command_id"], value["actor"], request.sha256, value["writer_epoch"], result.sha256, result.text, commit, value["created_at"]))
    connection.execute("UPDATE current_dependency_projection SET current_project_commit=? WHERE singleton=1 AND current_project_commit=?", (commit, old["current_project_commit"]))
    if connection.execute("SELECT changes()").fetchone()[0] != 1:
        _fail("dependency projection preimage changed")
    connection.execute("UPDATE workspace_metadata SET current_project_commit=?,current_root_digest=?,transition_head_digest=?,updated_at=? WHERE singleton=1", (commit, root, digest, value["created_at"]))
