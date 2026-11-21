"""Place a verified native index on its original Mission Store in a single transaction.

Private construction and catch-up can be resumed independently. Once scientific
writes have quiesced, the original file gains its native tables, loses the old
index and appends its introduction together. SQLite's commit is the sole
publication boundary. A retry reconciles the authenticated introduction.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import hashlib

from .json_support import canonical_json_bytes
from . import native_store, native_store_profile as profile
from . import workspace_schema as schema, workspace_store as store
from .schema13_index_snapshot import request_digest, validate_request
from .retained_rebuild_input import _plain
from .workspace_paths import WorkspacePaths


# Only these installed tables have a permanent place in the scientific Store.
# All private build, normalization and catch-up control rows remain in the job.
_TABLES = (
    ("rhx_index_meta", "singleton", ("singleton", "manifest", "next_page")),
    ("rhx_index_pages", "id", ("id", "body")),
    ("rhx_index_blobs", "digest", ("digest", "body")),
    ("rhx_index_blob_refs", "digest", ("digest", "refs")),
    ("rhx_rebuild_job", "singleton", ("singleton", "request_sha256", "request_json", "state_json")),
)
_BATCH_ROWS = 256


def _require(condition, message):
    if not condition:
        raise store.WorkspaceIntegrityError("schema13 native index placement: " + message)


def _identity(database):
    state = _plain(database)
    return state.st_dev, state.st_ino


def _inspect_definitions(donor):
    declared = profile.declared_schema()
    declarations = (*declared["main"], *declared["store"])
    _require(len(declarations) == len(_TABLES), "bounded native transfer schema changed")
    for (table, _key, _columns), ddl in zip(_TABLES, declarations):
        _require(ddl.startswith(f"CREATE TABLE {table}(") or ddl.startswith(f"CREATE TABLE {table} ("),
                 "native table declaration differs from the installed schema")
        definition = donor.execute("SELECT type,sql FROM main.sqlite_schema WHERE name=?", (table,)).fetchone()
        _require(definition is not None and definition[0] == "table" and
                 " ".join(definition[1].split()) == " ".join(ddl.split()), f"prepared {table} schema differs")
    return declarations


@contextmanager
def _read_shadow(database, *, with_native=False):
    database = Path(database)
    original = _identity(database)
    with closing(schema.open_snapshot_connection(database)) as reader:
        if with_native:
            native_store.attach(reader)
        reader.execute("PRAGMA query_only=ON")
        reader.execute("BEGIN")
        _inspect_definitions(reader)
        _require(_identity(database) == original, "prepared index file was replaced")
        yield reader
        _require(_identity(database) == original, "prepared index file changed during transfer")


def _sizes(donor, progress):
    """Count the actual row payload and largest row without loading any body."""
    sizes = {}
    for table, _key, columns in _TABLES:
        fields = "+".join(f"length(CAST({column} AS BLOB))" for column in columns)
        count, total, largest = donor.execute(
            f"SELECT count(*),coalesce(sum({fields}),0),coalesce(max({fields}),0) FROM {table}").fetchone()
        sizes[table] = {"rows": count, "value_bytes": total, "largest_value_row_bytes": largest}
        if progress:
            progress({"phase": "measure", "table": table, **sizes[table]})
    return sizes


def inspect_transfer(shadow_database, *, progress=None):
    """Read the exact permanent tables' row counts and value bytes before the pause."""
    with _read_shadow(shadow_database) as donor:
        return _sizes(donor, progress)


def _same_row(left, right):
    # SQLite can compare TEXT/INTEGER/REAL as equivalent in expressions.
    # Retrieval here preserves the exact storage class, BLOB bytes and TEXT.
    return (len(left) == len(right)
            and all(type(a) is type(b) and a == b for a, b in zip(left, right)))


_PRODUCER_SCHEMA = "research_core.schema13_native_producer_inventory.v1"
_EVENTS = "born13_native_producer_event"
_SEAL = "born13_native_producer_seal"
_EVENT_DDL = f"CREATE TABLE {_EVENTS}(seq INTEGER PRIMARY KEY, role TEXT NOT NULL, item NOT NULL, digest BLOB)"
_SEAL_DDL = f"CREATE TABLE {_SEAL}(singleton INTEGER PRIMARY KEY CHECK(singleton=1), request TEXT NOT NULL, events INTEGER NOT NULL, chain BLOB NOT NULL)"
_BY_ITEM = f"CREATE INDEX born13_native_producer_by_item ON {_EVENTS}(role,item,seq DESC)"
_NATIVE_TABLES = _TABLES[:-1]


def _frame(value):
    if type(value) is int:
        tag, data = b"i", str(value).encode("ascii")
    elif type(value) is str:
        tag, data = b"t", value.encode("utf-8")
    elif type(value) is bytes:
        tag, data = b"b", value
    elif value is None:
        tag, data = b"n", b""
    else:
        raise ValueError("unsupported private native value type")
    return tag + len(data).to_bytes(8, "big"), data


def _digest(*values):
    digest = hashlib.sha256()
    for value in values:
        header, raw = _frame(value)
        digest.update(header)
        digest.update(raw)
    return digest.digest()


def _initial_chain(request):
    return _digest(_PRODUCER_SCHEMA, request)


def _event_sql(role, key, digest):
    # NEW values are issued by this producer statement. A subsequent native
    # page overwrite or retirement is another event in the same transaction.
    return (f"INSERT INTO {_EVENTS}(role,item,digest) VALUES('{role}',{key},{digest}); "
            f"UPDATE {_SEAL} SET chain=born13_producer_hash(chain,events+1,'{role}',{key},"
            f"(SELECT digest FROM {_EVENTS} WHERE seq=last_insert_rowid())),events=events+1 WHERE singleton=1; ")


def _enable_hooks(connection):
    connection.create_function("born13_producer_hash", -1, _digest, deterministic=True)
    for role, key, columns in _NATIVE_TABLES:
        values = ",".join(f"NEW.{name}" for name in columns)
        upsert = _event_sql(role, f"NEW.{key}", f"born13_producer_hash({values})")
        remove = _event_sql(role, f"OLD.{key}", "NULL")
        for name, event, when, action in (
            ("insert", "INSERT", "", upsert),
            ("update", "UPDATE", "", upsert),
            ("move", "UPDATE", f"WHEN NEW.{key} != OLD.{key}", remove),
            ("delete", "DELETE", "", remove),
        ):
            connection.execute(f"CREATE TEMP TRIGGER born13_track_{role}_{name} AFTER {event} ON main.{role} "
                               f"{when} BEGIN {action} END")


def require_empty_native_producer(connection, request_sha256):
    """Verify that the native initializer has an empty main graph under observation."""
    _inspect_definitions(connection)
    state = producer_inventory(connection, request_sha256)
    _require(state["events"] == 0 and state["chain_sha256"] == _initial_chain(request_sha256).hex()
             and not connection.execute(f"SELECT 1 FROM {_EVENTS} LIMIT 1").fetchone(),
             "construction requires the initial enrolled private graph")
    hooks = {row[0] for row in connection.execute("SELECT name FROM temp.sqlite_schema WHERE type='trigger'")}
    for role, _key, _columns in _NATIVE_TABLES:
        _require(not connection.execute(f"SELECT 1 FROM main.{role} LIMIT 1").fetchone() and
                 all(f"born13_track_{role}_{name}" in hooks for name in ("insert", "update", "move", "delete")),
                 f"construction requires an empty observed {role}")


def _private_producer(connection, request_sha256):
    _require(profile._is_digest(request_sha256), "producer observation requires the exact request")
    _require(not connection.execute(
        "SELECT 1 FROM main.sqlite_schema WHERE name IN ('workspace_metadata','rhx_store_profile') LIMIT 1"
    ).fetchone(), "producer observation requires separate private construction storage")
    job = connection.execute("SELECT request_sha256 FROM main.rhx_rebuild_job WHERE singleton=1").fetchone()
    _require(job is not None and job[0] == request_sha256, "private producer belongs to a different request")


def observe_empty_native_tables(connection, *, request_sha256):
    """Enroll the exact native DDL between origin import and its first durable native write.

    This borrows the caller's transaction. The native engine has created main
    tables and staged the genesis pages in TEMP. Finalization then records every
    main-row change, including that first manifest, in this same transaction.
    """
    _require(connection.in_transaction, "native origin observation requires its existing import transaction")
    _private_producer(connection, request_sha256)
    _inspect_definitions(connection)
    _require(not connection.execute(
        "SELECT 1 FROM main.sqlite_schema WHERE name IN (?,?,?) LIMIT 1",
        (_EVENTS, _SEAL, "born13_native_producer_by_item")).fetchone(), "private origin is already enrolled")
    for role, _key, _columns in _NATIVE_TABLES:
        _require(not connection.execute(f"SELECT 1 FROM main.{role} LIMIT 1").fetchone(),
                 "cannot retroactively attest existing native data")
    connection.execute(_EVENT_DDL)
    connection.execute(_BY_ITEM)
    connection.execute(_SEAL_DDL)
    connection.execute(f"INSERT INTO {_SEAL} VALUES(1,?,0,?)", (request_sha256, _initial_chain(request_sha256)))
    _enable_hooks(connection)


def observe_native_writes(connection, *, request_sha256, initialize=False):
    """Restore connection-local TEMP observers for an already enrolled private writer."""
    _require(initialize is False and not connection.in_transaction,
             "restoring native write observation requires an idle connection with an issued origin")
    connection.execute("BEGIN IMMEDIATE")
    try:
        _private_producer(connection, request_sha256)
        _inspect_definitions(connection)
        _require(connection.execute("SELECT 1 FROM main.sqlite_schema WHERE name=?", (_SEAL,)).fetchone(),
                 "private native graph lacks its origin receipts")
        producer_inventory(connection, request_sha256=request_sha256)
        _enable_hooks(connection)
        connection.commit()
    finally:
        if connection.in_transaction:
            connection.rollback()


def producer_inventory(connection, request_sha256):
    """Read the constant-size commitment produced by the authorized native writes."""
    row = connection.execute(f"SELECT request,events,chain FROM {_SEAL} WHERE singleton=1").fetchone()
    _require(row is not None and row[0] == request_sha256 and type(row[1]) is int and row[1] >= 0 and
             type(row[2]) is bytes and len(row[2]) == 32, "private producer seal is invalid")
    state = {"schema": _PRODUCER_SCHEMA, "request_sha256": request_sha256, "events": row[1], "chain_sha256": row[2].hex()}
    return {**state, "inventory_sha256": hashlib.sha256(canonical_json_bytes(state)).hexdigest()}


def _verify_producer_chain(donor, request_sha256, expected, progress):
    proof = producer_inventory(donor, request_sha256)
    _require(proof["inventory_sha256"] == expected, "private producer seal differs from the verified shadow")
    chain, seq = _initial_chain(request_sha256), 0
    for event in donor.execute(f"SELECT seq,role,item,digest FROM {_EVENTS} ORDER BY seq"):
        seq += 1
        _require(event[0] == seq and event[1] in _ROLE_KEYS and type(event[2]) is _ROLE_KEYS[event[1]]
                 and (event[3] is None or type(event[3]) is bytes and len(event[3]) == 32),
                 "private producer event type, sequence or object identity differs")
        chain = _digest(chain, seq, event[1], event[2], event[3])
        if progress and seq % 4096 == 0:
            progress({"phase": "verify_producer_history", "completed": seq, "total": proof["events"]})
    _require(chain.hex() == proof["chain_sha256"] and seq == proof["events"], "private producer history differs")


_ROLE_KEYS = {role: int if key in {"id","singleton"} else str for role, key, _ in _NATIVE_TABLES}


def _expected_values(donor, role):
    # Read the final issued value of every key in PK order. Tombstones and
    # superseded values remain authenticated by the ordered producer history.
    return donor.execute(
        f"SELECT e.item,e.digest FROM {_EVENTS} e WHERE e.role=? AND e.digest IS NOT NULL AND e.seq=("
        f"SELECT n.seq FROM {_EVENTS} n WHERE n.role=e.role AND n.item=e.item ORDER BY n.seq DESC LIMIT 1) "
        "ORDER BY e.item", (role,))


def _transfer(donor, target, *, request_sha256, inventory_sha256, progress=None):
    """Check producer-issued values, copy only fixed DDL, then compare the transferred rows."""
    _require(donor.in_transaction and target.in_transaction, "requires both held transactions")
    declarations = _inspect_definitions(donor)
    _verify_producer_chain(donor, request_sha256, inventory_sha256, progress)
    sizes = _sizes(donor, progress)
    for (table, key, columns), ddl in zip(_TABLES, declarations):
        fields = ",".join(columns)
        order = f"SELECT {fields} FROM {table} ORDER BY {key}"
        batch = max(1, min(_BATCH_ROWS, (2 * 1024 * 1024) // max(1, sizes[table]["largest_value_row_bytes"])))
        total = sizes[table]["rows"]
        for phase in ("copy", "compare"):
            done = 0
            if phase == "copy":
                target.execute(ddl)
            # Binding to the actual checked producer is required for each of the four
            # tables it wrote. The job singleton is authenticated separately from
            # its request/assembly checkpoint and still compared on transfer.
            expected = _expected_values(donor, table) if phase == "copy" and table in _ROLE_KEYS else None
            with closing(donor.execute(order)) as source:
                destination = target.execute(order) if phase == "compare" else target.cursor()
                with closing(destination):
                    while rows := source.fetchmany(batch):
                        if expected is not None:
                            stamps = expected.fetchmany(len(rows))
                            _require(len(stamps) == len(rows) and all(
                                row[0] == stamp[0] and _digest(*row) == stamp[1] for row, stamp in zip(rows, stamps)),
                                f"prepared {table} differs from checked producer output")
                        if phase == "copy":
                            destination.executemany(
                                f"INSERT INTO {table}({fields}) VALUES({','.join('?' for _ in columns)})", rows)
                        else:
                            actual = destination.fetchmany(len(rows))
                            _require(len(actual) == len(rows) and all(_same_row(a,b) for a,b in zip(rows, actual)),
                                     f"transferred {table} contents differ")
                        done += len(rows)
                        if progress:
                            progress({"phase": phase, "table": table, "rows": done, "total": total})
                    if expected is not None:
                        _require(expected.fetchone() is None, f"prepared {table} is missing producer output")
                        expected.close()
                    if phase == "compare":
                        _require(destination.fetchone() is None, f"unexpected transferred {table} row")
            _require(done == total, f"transferred {table} row count differs")
    return sizes


def _mission(connection, project_id, mission_id, paths):
    row = connection.execute(
        "SELECT project_id, root_identity FROM workspace_metadata WHERE singleton=1"
    ).fetchone()
    _require(row is not None and tuple(row) == (project_id, paths.root_identity),
             "target project or physical Store identity differs")
    row = store._typed_head_from_connection(connection, schema.TypedWorkspaceId(schema.IdentityKind.MISSION, mission_id))
    _require(row is not None and row["object_id"] == mission_id, "bound Mission head is absent")


def _receipt(connection, *, request, paths, mission_id, command_id, already_committed):
    schema.verify_schema_contract(connection, schema_version=13)
    value = profile.witness(connection)
    _require(value["contract_version"] == 3, "existing introduction did not originate in this transition")
    proof = value["construction"]
    captured = proof["captured_source_tail"]
    issued = request["source"]
    _require(value["command_id"] == command_id
             and value["project_id"] == request["source"]["project_id"] and value["root_identity"] == paths.root_identity
             and tuple(value["source_database_identity"]) == _identity(paths.database)
             and value["request_sha256"] == proof["request_sha256"] == request_digest(request)
             and proof["zero_tail"]["project_commit"] == 0 and proof["zero_tail"]["project_id"] == value["project_id"]
             and proof["original_root_identity"] == paths.root_identity
             and proof["source_cut"] == proof["catchup_count"] == value["source_project_commit"]
             and all(captured[key] == issued[key] for key in (
                 "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")),
             "existing introduction belongs to another operation, source, or Store")
    _mission(connection, value["project_id"], mission_id, paths)
    cut = value["source_project_commit"] + 1
    commit = connection.execute(
        "SELECT command_id,root_digest FROM project_commit WHERE commit_no=?", (cut,)).fetchone()
    _require(commit is not None and commit[0] == command_id, "introduction lacks its original scientific root")
    return {"command_id": command_id, "project_id": value["project_id"], "mission_id": mission_id,
            "store_identity": paths.root_identity, "project_commit": cut, "root_digest": commit[1],
            "request_sha256": value["request_sha256"], "qualification_sha256": value["construction"]["qualification_sha256"],
            "already_committed": already_committed}


def install(workspace_root, *, project_id, mission_id, request, shadow_database,
            expected_database_identity, command_id, created_at, progress=None):
    """Install the enrolled original Store under its last genuine service principal.

    The caller supplies the original database (device, inode) enrolled by its
    fixed-cut capture and the checked journal request for that same Store. A
    lost acknowledgment is reconciled against the durable source-bound command,
    even when research has subsequently advanced. Poll/stop callbacks may
    interrupt before COMMIT. On failure all pre-publication changes roll back.
    """
    from . import native_schema13_introduction as introduction
    from .schema13_index_transition import verified_index
    from .schema13_index_snapshot import validate_enrollment

    request = validate_request(request)
    paths = WorkspacePaths.from_root(workspace_root)
    paths.revalidate_physical(require_root=True, require_database=True)
    expected = tuple(expected_database_identity)
    _require(len(expected) == 2 and all(type(item) is int for item in expected) and
             _identity(paths.database) == expected, "original enrolled database inode differs")
    _require(request["source"]["project_id"] == project_id, "journal request belongs to another project")
    digest = request_digest(request)
    original = store.WorkspaceStore(paths, project_id)
    with original._checkpoint_source_operation(), closing(schema._connect_workspace(paths.database)) as target:
        native_store.attach(target)
        target.execute("BEGIN IMMEDIATE")
        try:
            _mission(target, project_id, mission_id, paths)
            _require(_identity(paths.database) == expected, "original database changed during admission")
            if profile.has_profile(target):
                return _receipt(target, request=request, paths=paths, mission_id=mission_id, command_id=command_id,
                                already_committed=True)
            enrollment = validate_enrollment(Path(request["source"]["backup_root"]), workspace_root=paths.root,
                                             project_id=project_id, mission_id=mission_id,
                                             manifest_sha256=request["source"]["manifest_sha256"])
            _require(tuple(enrollment["original_database_identity"]) == expected
                     and enrollment["root_identity"] == paths.root_identity, "source enrollment names another Store")
            anchor = introduction.anchor_source(target, paths)
            _require(_identity(Path(shadow_database)) != expected, "original and prepared index files coincide")
            with _read_shadow(shadow_database, with_native=True) as donor:
                verified = verified_index(donor, request=request, source=anchor)
                _transfer(donor, target, request_sha256=digest,
                          inventory_sha256=verified.publication_binding()["producer_inventory_sha256"], progress=progress)
                target.execute("DROP TABLE owner_content_index_node")
                if progress:
                    progress({"phase": "retired_original_index"})
                introduction.publish(target, source=anchor, verified_index=verified, command_id=command_id, created_at=created_at)
            paths.revalidate_physical(require_root=True, require_database=True)
            _require(_identity(paths.database) == expected, "original database changed before commit")
            if progress:
                progress({"phase": "committing"})
            target.execute("COMMIT")
            if progress:
                progress({"phase": "committed"})
        finally:
            if target.in_transaction:
                target.rollback()
    # Verify through a genuinely new, normally admitted native reader.
    with closing(schema.open_snapshot_connection(paths.database)) as cold:
        cold.execute("BEGIN")
        _require(_identity(paths.database) == expected, "original database changed after commit")
        return _receipt(cold, request=request, paths=paths, mission_id=mission_id, command_id=command_id,
                        already_committed=False)
