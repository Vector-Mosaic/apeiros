"""Independent, restartable preservation of the original scientific database.

This compares original rows, not builder inventories or copied row digests. The
only permitted differences are the exact nonsemantic native-profile publication.
The source-prefix authenticator and native-profile authenticator are prerequisites:
their immutable identities belong in ``binding`` and the latter supplies
``introduction``. Calling the ordinary profile witness here would hide a possibly
large source-transition parse inside initialization, so this module does not do it.

Source and target must be separate, held read-only snapshots of immutable admitted
artifacts. The caller owns their admission, SQLite cancellation/progress handlers,
and a third writable verification database. Each initialize/step requires the
caller's verification transaction and never commits. Checkpoint and completed-table
evidence are updated together; rollback repeats only that unit. No target is
changed, deleted, activated, or declared scientifically correct. CAS file bytes,
source authentication, native graph correctness and semantic search equivalence
have other verification owners.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
import re
import sqlite3
import struct
from typing import Any


VERSION = "research_core.scientific_preservation.v1"
_BINDING_KEYS = frozenset({
    "request_sha256", "source_authenticated_sha256", "introduction_sha256",
    "project_id", "source_cut", "target_cut", "target_root_identity",
})


class PreservationError(ValueError):
    """Safe diagnostic: never contains a scientific value or SQL bindings."""


def _fail(reason: str, table: str | None = None, column: str | None = None) -> None:
    location = "" if table is None else f" ({table}" + (f".{column}" if column else "") + ")"
    raise PreservationError("scientific preservation: " + reason + location)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _dict_row(connection: sqlite3.Connection, sql: str, args: tuple = ()) -> dict[str, Any]:
    cursor = connection.execute(sql, args)
    row = cursor.fetchone()
    if row is None:
        _fail("required publication binding is absent")
    return dict(zip((item[0] for item in cursor.description), row, strict=True))


def _scalar_equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        return struct.pack("!d", left) == struct.pack("!d", right)
    return left == right


def _value_type(value: Any) -> str:
    return {type(None): "null", int: "integer", float: "real", str: "text", bytes: "blob"}[type(value)]


@dataclass(frozen=True)
class _Table:
    name: str
    columns: tuple[str, ...]
    foreign_keys: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]


def _table(connection: sqlite3.Connection, name: str) -> _Table:
    info = tuple(connection.execute(f"PRAGMA main.table_xinfo({_q(name)})"))
    if not info or any(row[6] != 0 for row in info):
        _fail("unsupported hidden or generated column topology", name)
    columns = tuple(str(row[1]) for row in info)
    if {value.casefold() for value in columns} & {"rowid", "_rowid_", "oid"}:
        _fail("unsupported shadowed rowid topology", name)
    # The current closed scientific schema has only ordinary rowid tables. Do
    # not silently replace rowid preservation with PK equality for a new format.
    try:
        connection.execute(f"SELECT rowid FROM main.{_q(name)} LIMIT 0")
    except sqlite3.DatabaseError as exc:
        raise PreservationError("scientific preservation: unsupported rowid topology") from exc
    groups: dict[int, list[tuple]] = {}
    for row in connection.execute(f"PRAGMA main.foreign_key_list({_q(name)})"):
        groups.setdefault(int(row[0]), []).append(tuple(row))
    foreign_keys = []
    for group in groups.values():
        rows = sorted(group, key=lambda row: row[1])
        if any(row[4] is None or row[2] != rows[0][2] for row in rows):
            _fail("unsupported implicit or inconsistent foreign key", name)
        foreign_keys.append((str(rows[0][2]), tuple((str(row[3]), str(row[4])) for row in rows)))
    return _Table(name, columns, tuple(foreign_keys))


def _objects(connection: sqlite3.Connection) -> tuple[dict[str, str], ...]:
    return tuple(dict(type=row[0], name=row[1], table=row[2], sql=" ".join(row[3].split()))
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM main.sqlite_master "
            "WHERE name NOT GLOB 'sqlite_*' AND sql IS NOT NULL ORDER BY type,name"))


def _connection_guard(source: sqlite3.Connection, target: sqlite3.Connection,
                      verifier: sqlite3.Connection) -> None:
    from .workspace_schema import _is_read_only_workspace_snapshot

    if len({id(source), id(target), id(verifier)}) != 3:
        _fail("source, target and verifier connections must be distinct")
    files = []
    for connection in (source, target, verifier):
        if not connection.in_transaction:
            _fail("caller-held source/target snapshots and verifier transaction are required")
        databases = tuple(connection.execute("PRAGMA database_list"))
        if any(row[1] not in {"main", "temp"} for row in databases):
            _fail("attached databases are not admitted")
        paths = [row[2] for row in databases if row[1] == "main" and row[2]]
        files.append(paths[0] if paths else None)
    for index, path in enumerate(files):
        if path and any(other and os.path.samefile(path, other) for other in files[:index]):
            _fail("source, target and verifier files must be distinct")
    for connection in (source, target):
        if not (_is_read_only_workspace_snapshot(connection)
                or connection.execute("PRAGMA query_only").fetchone()[0] == 1):
            _fail("source and target must be read-only connections")
        if connection.execute("PRAGMA encoding").fetchone()[0] != "UTF-8":
            _fail("scientific schema requires UTF-8 storage")
    if verifier.execute("PRAGMA query_only").fetchone()[0] != 0:
        _fail("verification connection must be writable")


def _publication(source: sqlite3.Connection, binding: Mapping[str, Any],
                 introduction: Mapping[str, Any]) -> tuple[dict, dict]:
    """Derive exact allowed values from original source plus authenticated intro.

    No target row or builder copy commitment is used as the expected value.
    Canonical root/row digest primitives are reused, not the publication writer.
    """
    from . import native_store_profile as profile
    from . import workspace_store as store

    if set(binding) != _BINDING_KEYS:
        _fail("binding fields differ")
    if any(not isinstance(binding[key], str) or re.fullmatch(r"[0-9a-f]{64}", binding[key]) is None
           for key in ("request_sha256", "source_authenticated_sha256", "introduction_sha256", "target_root_identity")):
        _fail("binding digests differ")
    if (type(binding["source_cut"]) is not int or binding["source_cut"] < 0
            or type(binding["target_cut"]) is not int or binding["target_cut"] != binding["source_cut"] + 1
            or not isinstance(binding["project_id"], str) or not binding["project_id"]):
        _fail("binding project or cuts differ")
    intro = dict(introduction)
    # The authenticated introduction keeps its original construction format;
    # a newer runtime does not relabel retained v2 publication history as v3.
    if (set(intro) != profile._WITNESS_FIELDS or _sha(intro) != binding["introduction_sha256"]
            or intro["project_id"] != binding["project_id"]
            or intro["source_project_commit"] != binding["source_cut"]
            or intro["profile"] != profile.TAG
            or intro["format_id"] not in (profile.LEGACY_FORMAT_ID, profile.FORMAT_ID)
            or type(intro["contract_version"]) is not int or intro["contract_version"] != 1):
        _fail("authenticated introduction binding differs")
    old = _dict_row(source,
        "SELECT project_id,current_project_commit,current_root_digest,transition_head_digest,"
        "canonical_authority_digest,root_identity,current_writer_epoch,lifecycle "
        "FROM main.workspace_metadata WHERE singleton=1")
    if (old["project_id"] != binding["project_id"] or old["current_project_commit"] != binding["source_cut"]
            or old["current_root_digest"] != intro["source_root_digest"]
            or old["transition_head_digest"] != intro["source_transition_head_digest"]
            or old["canonical_authority_digest"] != intro["canonical_authority_digest"]
            or old["current_writer_epoch"] is not None or old["lifecycle"] not in {"offline", "quiesced"}):
        _fail("original source metadata differs from admitted inactive cut")
    cut = binding["target_cut"]
    epoch = source.execute("SELECT epoch FROM main.writer_epoch ORDER BY epoch DESC LIMIT 1").fetchone()
    predecessor = None if epoch is None else epoch[0]
    writer_epoch = 1 if predecessor is None else predecessor + 1
    if type(intro["writer_epoch"]) is not int or intro["writer_epoch"] != writer_epoch:
        _fail("publication writer is not the exact closed successor")
    if source.execute("SELECT 1 FROM main.command_result WHERE command_id=? LIMIT 1", (intro["command_id"],)).fetchone():
        _fail("publication command already belongs to the source")
    writer = dict(epoch=writer_epoch, project_id=binding["project_id"], owner=intro["actor"],
        lifecycle="quiesced", creation_basis=intro["command_id"], predecessor_epoch=predecessor,
        takeover_evidence_json=None, created_at=intro["created_at"], closed_at=intro["created_at"])
    writer["row_digest"] = store._writer_digest(writer)
    if binding["source_cut"]:
        dependencies = _dict_row(source,
            "SELECT current_dependency_root_digest,current_dependency_entry_count,"
            "capture_coverage_root_digest,capture_coverage_entry_count "
            "FROM main.transition_journal WHERE sequence_no=? AND project_commit_no=?",
            (binding["source_cut"], binding["source_cut"]))
    else:
        dependencies = dict(current_dependency_root_digest=store._CURRENT_DEPENDENCY_EMPTY_ROOT,
            current_dependency_entry_count=0, capture_coverage_root_digest=store._capture_coverage_empty_root(binding["project_id"]),
            capture_coverage_entry_count=0)
    projection = _dict_row(source,
        "SELECT project_id,current_project_commit,root_digest,entry_count "
        "FROM main.current_dependency_projection WHERE singleton=1")
    if (projection["project_id"] != binding["project_id"]
            or projection["current_project_commit"] != binding["source_cut"]
            or projection["root_digest"] != dependencies["current_dependency_root_digest"]
            or projection["entry_count"] != dependencies["current_dependency_entry_count"]):
        _fail("source dependency projection does not match the authenticated cut")
    authorization = store.canonical_payload({"profile": profile.TAG, "witness_sha256": binding["introduction_sha256"]})
    request = store.canonical_payload({"command_kind": profile.COMMAND, "profile": profile.TAG,
        "witness_sha256": binding["introduction_sha256"]})
    empty = store.canonical_payload([])
    journal_body = dict(sequence_no=cut, project_id=binding["project_id"], project_commit_no=cut,
        command_id=intro["command_id"], command_kind=profile.COMMAND, request_digest=request.sha256,
        actor=intro["actor"], writer_epoch=writer_epoch, changed_heads=[],
        auxiliary_writes_digest=empty.sha256, evidence_head_advances_digest=empty.sha256,
        authorization_digest=authorization.sha256, canonical_effect="none",
        predecessor_digest=old["transition_head_digest"], created_at=intro["created_at"],
        result_payload_digest=store.canonical_payload(profile.RESULT).sha256, changed_head_rows_digest=empty.sha256,
        **dependencies, owner_content_index=intro["initial_index_descriptor"])
    digest = store.canonical_payload(journal_body).sha256
    root = store._root6_commitment(project_id=binding["project_id"], schema_contract=intro["target_schema_contract"],
        project_commit_no=cut, canonical_authority_digest=old["canonical_authority_digest"],
        predecessor_project_commit_no=binding["source_cut"], predecessor_root_digest=old["current_root_digest"],
        predecessor_transition_head_digest=old["transition_head_digest"], transition_head_digest=digest)
    commit = dict(commit_no=cut, project_id=binding["project_id"], root_digest=root,
        canonical_authority_digest=old["canonical_authority_digest"], transition_head_digest=digest,
        command_id=intro["command_id"], created_by=intro["actor"], created_at=intro["created_at"])
    journal = {key: value for key, value in journal_body.items()
        if key not in {"changed_heads", "authorization_digest", "changed_head_rows_digest", "owner_content_index"}}
    journal.update(changed_heads_json="[]", changed_head_rows_json="[]", auxiliary_writes_json="[]",
        evidence_head_advances_json="[]", authorization_json=authorization.text,
        owner_content_index_json=store.canonical_payload(intro["initial_index_descriptor"]).text, digest_sha256=digest)
    result = store.canonical_payload(dict(result=profile.RESULT, project_commit=cut, root_digest=root,
        transition_digest=digest, changed_heads=[], auxiliary_writes_digest=empty.sha256,
        evidence_head_advances_digest=empty.sha256, auxiliary_write_count=0, canonical_effect="none"))
    command = dict(command_id=intro["command_id"], actor=intro["actor"], request_digest=request.sha256,
        writer_epoch=writer_epoch, result_digest=result.sha256, result_json=result.text,
        project_commit_no=cut, created_at=intro["created_at"])
    replacements = {
        "workspace_metadata": {1: dict(current_project_commit=cut, current_root_digest=root,
            transition_head_digest=digest, updated_at=intro["created_at"], root_identity=binding["target_root_identity"])},
        "current_dependency_projection": {1: dict(current_project_commit=cut)},
    }
    extras = {"project_commit": ("commit_no", cut, commit),
        "transition_journal": ("sequence_no", cut, journal),
        "command_result": ("command_id", intro["command_id"], command),
        "writer_epoch": ("epoch", writer_epoch, writer)}
    return replacements, extras


class ScientificPreservationVerifier:
    """Closed schema12 preservation, with caller-owned atomic verification units.

    ``introduction`` must already be authenticated by the profile owner, bound by
    ``introduction_sha256``. ``source_authenticated_sha256`` identifies completed
    original-source authentication, not a builder inventory. Reopening requires
    the same request, authenticated inputs, sealed artifacts and verifier DB.
    Source and target remain held immutable snapshots throughout each attempt.
    """

    def __init__(self, source: sqlite3.Connection, target: sqlite3.Connection,
                 verifier_db: sqlite3.Connection, *, binding: Mapping[str, Any],
                 introduction: Mapping[str, Any]):
        self.source, self.target, self.db = source, target, verifier_db
        self.binding, self.introduction = dict(binding), dict(introduction)
        self.tables: tuple[_Table, ...] = ()
        self.replacements: dict = {}
        self.extras: dict = {}
        self.identity = ""
        self._literal_bytes: dict[tuple[str, str, str], bytes] = {}
        self.target_only: frozenset[str] = frozenset()

    def initialize(self) -> dict[str, Any]:
        from . import native_store_profile as profile

        _connection_guard(self.source, self.target, self.db)
        for connection in (self.source, self.target, self.db):
            if not any(row[1] == "main" and row[2] for row in connection.execute("PRAGMA database_list")):
                _fail("production preservation requires file-backed artifacts and verifier")
        expected = tuple(profile.scientific_schema_objects())
        actual = tuple(item for item in _objects(self.source) if item["table"] not in profile.OMITTED_TABLES)
        if actual != expected or _objects(self.target) != tuple(profile.expected_schema_objects()[0]):
            _fail("source or target scientific schema differs from the closed format")
        if any(connection.execute("PRAGMA user_version").fetchone()[0] != 12
               for connection in (self.source, self.target)):
            _fail("scientific schema version differs")
        self.tables = tuple(_table(self.source, item["name"]) for item in expected if item["type"] == "table")
        if any(table != _table(self.target, table.name) for table in self.tables):
            _fail("source and target column or foreign-key topology differs")
        self.replacements, self.extras = _publication(self.source, self.binding, self.introduction)
        witness_rows = tuple(self.target.execute(
            "SELECT singleton,witness_sha256 FROM main.rhx_store_profile LIMIT 2"))
        if len(witness_rows) != 1 or tuple(witness_rows[0]) != (1, self.binding["introduction_sha256"]):
            _fail("target witness differs from the authenticated introduction")
        # Exact target witness bytes are verified by the same resumable scanner,
        # not by accepting its stored digest or parsing its body in initialize.
        self.target_only = frozenset({"rhx_store_profile"})
        self.tables += (_table(self.target, "rhx_store_profile"),)
        self.extras["rhx_store_profile"] = ("singleton", 1, dict(singleton=1,
            witness_json=_json(self.introduction), witness_sha256=self.binding["introduction_sha256"]))
        for table in self.tables:
            if table.name in self.extras and set(self.extras[table.name][2]) != set(table.columns):
                _fail("publication expected row does not cover the complete table", table.name)
        self.identity = _sha(dict(version=VERSION, binding=self.binding, schema=expected,
            replacements=self.replacements, extras=self.extras))
        return self._initialize_state()

    def _initialize_state(self) -> dict[str, Any]:
        self.db.execute("CREATE TABLE IF NOT EXISTS main.rr_preservation_checkpoint("
            "singleton INTEGER PRIMARY KEY CHECK(singleton=1), binding_sha256 TEXT NOT NULL, state_json TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS main.rr_preservation_table_result("
            "table_name TEXT PRIMARY KEY, source_rows INTEGER NOT NULL, target_rows INTEGER NOT NULL, "
            "cells INTEGER NOT NULL, bytes INTEGER NOT NULL, foreign_keys INTEGER NOT NULL)")
        row = self.db.execute("SELECT binding_sha256,state_json FROM main.rr_preservation_checkpoint WHERE singleton=1").fetchone()
        if row is None:
            if self.db.execute("SELECT 1 FROM main.rr_preservation_table_result LIMIT 1").fetchone():
                _fail("orphan completed-table evidence has no checkpoint")
            state = self._new_state()
            self.db.execute("INSERT INTO main.rr_preservation_checkpoint VALUES(1,?,?)", (self.identity, _json(state)))
        else:
            if row[0] != self.identity:
                _fail("checkpoint belongs to different authenticated artifacts or format")
            state = json.loads(row[1])
            self._validate_state(state)
        return self._progress(state)

    @staticmethod
    def _new_state() -> dict:
        return dict(table_index=0, phase="source", last_rowid=None, active_rowid=None,
            column_index=0, byte_offset=0, cell_bytes=None, fk_index=0, extra_seen=False,
            source_rows=0, target_rows=0, cells=0, bytes=0, foreign_keys=0,
            total_source_rows=0, total_target_rows=0, total_cells=0, total_bytes=0, total_foreign_keys=0)

    def _validate_state(self, state: dict) -> None:
        template = self._new_state()
        if not isinstance(state, dict) or set(state) != set(template):
            _fail("checkpoint fields differ")
        if (type(state["table_index"]) is not int or not 0 <= state["table_index"] <= len(self.tables)
                or state["phase"] not in {"source", "target", "done"}
                or (state["phase"] == "done") != (state["table_index"] == len(self.tables))
                or type(state["extra_seen"]) is not bool):
            _fail("checkpoint table or phase differs")
        for key in ("last_rowid", "active_rowid"):
            if state[key] is not None and (type(state[key]) is not int or not -(2**63) <= state[key] < 2**63):
                _fail("checkpoint row cursor differs")
        for key, default in template.items():
            if type(default) is int and (type(state[key]) is not int or state[key] < 0):
                _fail("checkpoint counter differs")
        if state["cell_bytes"] is not None and (type(state["cell_bytes"]) is not int
                or state["cell_bytes"] < state["byte_offset"]):
            _fail("checkpoint byte cursor differs")
        if ((state["cell_bytes"] is None and state["byte_offset"] != 0)
                or (state["active_rowid"] is None and any(state[key] != 0
                    for key in ("column_index", "byte_offset", "fk_index")))
                or (state["active_rowid"] is not None and state["last_rowid"] is not None
                    and state["active_rowid"] <= state["last_rowid"])):
            _fail("checkpoint continuation cursor is inconsistent")
        completed = self.db.execute("SELECT table_name FROM main.rr_preservation_table_result ORDER BY table_name").fetchall()
        if [row[0] for row in completed] != sorted(table.name for table in self.tables[:state["table_index"]]):
            _fail("checkpoint and completed-table coverage differ")
        if state["table_index"] < len(self.tables):
            table = self.tables[state["table_index"]]
            if state["column_index"] > len(table.columns) or state["fk_index"] > len(table.foreign_keys):
                _fail("checkpoint column or foreign-key cursor differs")

    def _progress(self, state: dict) -> dict[str, Any]:
        return dict(version=VERSION, done=state["phase"] == "done", phase=state["phase"],
            tables_complete=state["table_index"], tables_total=len(self.tables),
            table=None if state["phase"] == "done" else self.tables[state["table_index"]].name,
            source_rows=state["total_source_rows"], target_rows=state["total_target_rows"],
            cells=state["total_cells"], bytes=state["total_bytes"], foreign_keys=state["total_foreign_keys"],
            cursor={key: state[key] for key in ("last_rowid", "active_rowid", "column_index", "byte_offset", "cell_bytes", "fk_index")})

    def step(self, *, max_bytes: int = 1024 * 1024, max_cells: int = 128,
             stop_requested: Callable[[], bool] | None = None) -> dict[str, Any]:
        """Advance bounded cells/byte chunks/FK checks, without committing.

        Limits bound work units and application buffers, not scientific content.
        SQLite progress handlers/interrupt are caller-owned to bound an individual
        statement on the qualified host. ``stop_requested`` stops between units.
        On any error the caller rolls back this verification transaction.
        """
        if type(max_bytes) is not int or max_bytes <= 0 or type(max_cells) is not int or max_cells <= 0:
            raise ValueError("preservation unit budgets must be positive integers")
        if not self.identity:
            _fail("initialize is required before step")
        _connection_guard(self.source, self.target, self.db)
        saved = self.db.execute("SELECT binding_sha256,state_json FROM main.rr_preservation_checkpoint WHERE singleton=1").fetchone()
        if saved is None or saved[0] != self.identity:
            _fail("checkpoint identity differs")
        state = json.loads(saved[1])
        self._validate_state(state)
        used_bytes = units = 0
        while state["phase"] != "done" and units < max_cells and used_bytes < max_bytes:
            if stop_requested is not None and stop_requested():
                break
            table = self.tables[state["table_index"]]
            if state["active_rowid"] is None:
                if state["phase"] == "source" and table.name in self.target_only:
                    self._end_pass(table, state)
                    units += 1
                    continue
                connection = self.source if state["phase"] == "source" else self.target
                if state["last_rowid"] is None:
                    row = connection.execute(f"SELECT rowid FROM main.{_q(table.name)} ORDER BY rowid LIMIT 1").fetchone()
                else:
                    row = connection.execute(f"SELECT rowid FROM main.{_q(table.name)} WHERE rowid>? ORDER BY rowid LIMIT 1",
                        (state["last_rowid"],)).fetchone()
                units += 1
                if row is None:
                    self._end_pass(table, state)
                    continue
                state["active_rowid"] = row[0]
                continue
            rowid = state["active_rowid"]
            if state["phase"] == "source":
                used_bytes += self._source_cell(table, rowid, state, max_bytes - used_bytes)
            else:
                used_bytes += self._target_unit(table, rowid, state, max_bytes - used_bytes)
            units += 1
        self.db.execute("UPDATE main.rr_preservation_checkpoint SET state_json=? WHERE singleton=1", (_json(state),))
        result = self._progress(state)
        result.update(unit_bytes=used_bytes, unit_operations=units)
        return result

    @staticmethod
    def _cell(connection: sqlite3.Connection, table: _Table, column: str, rowid: int) -> tuple:
        name = _q(column)
        row = connection.execute(f"SELECT typeof({name}), CASE WHEN typeof({name}) IN ('integer','real') "
            f"THEN {name} END FROM main.{_q(table.name)} WHERE rowid=?", (rowid,)).fetchone()
        if row is None:
            _fail("original rowid is missing from target", table.name)
        size = None
        if row[0] in {"text", "blob"}:
            # Incremental BLOB access also accepts TEXT storage. Unlike
            # length(CAST(value AS BLOB)), it does not materialize a large field
            # for each unit; embedded NUL and invalid UTF-8 remain exact bytes.
            with connection.blobopen(table.name, column, rowid, readonly=True, name="main") as blob:
                size = len(blob)
        return row[0], size, row[1]

    @staticmethod
    def _chunk(connection: sqlite3.Connection, table: _Table, column: str,
               rowid: int, offset: int, length: int) -> bytes:
        with connection.blobopen(table.name, column, rowid, readonly=True, name="main") as blob:
            blob.seek(offset)
            return blob.read(length)

    def _compare(self, table: _Table, rowid: int, column: str, state: dict,
                 budget: int, *, expected: Any = None, literal: bool = False) -> int:
        actual = self._cell(self.target, table, column, rowid)
        raw = None
        if literal:
            kind = _value_type(expected)
            if kind in {"text", "blob"}:
                if kind == "text":
                    key = (table.name, column, expected)
                    if key not in self._literal_bytes:
                        self._literal_bytes[key] = expected.encode("utf-8")
                    raw = self._literal_bytes[key]
                else:
                    raw = expected
            wanted = (kind, None if raw is None else len(raw), expected if kind in {"integer", "real"} else None)
        else:
            wanted = self._cell(self.source, table, column, rowid)
        if actual[:2] != wanted[:2] or not _scalar_equal(actual[2], wanted[2]):
            _fail("storage type, length or scalar value changed", table.name, column)
        size = wanted[1]
        used = 0
        if size is not None:
            if state["cell_bytes"] is not None and state["cell_bytes"] != size:
                _fail("resumed byte length differs", table.name, column)
            state["cell_bytes"] = size
            offset = state["byte_offset"]
            used = min(budget, size - offset)
            expected_chunk = (raw[offset:offset + used] if literal else
                self._chunk(self.source, table, column, rowid, offset, used))
            actual_chunk = self._chunk(self.target, table, column, rowid, offset, used)
            if len(expected_chunk) != used or actual_chunk != expected_chunk:
                _fail("exact byte content changed", table.name, column)
            state["byte_offset"] += used
            state["bytes"] += used
            state["total_bytes"] += used
            if state["byte_offset"] < size:
                return used
        state["column_index"] += 1
        state["byte_offset"], state["cell_bytes"] = 0, None
        state["cells"] += 1
        state["total_cells"] += 1
        return used

    def _source_cell(self, table: _Table, rowid: int, state: dict, budget: int) -> int:
        if state["column_index"] == len(table.columns):
            self._finish_row(state)
            return 0
        column = table.columns[state["column_index"]]
        changes = self.replacements.get(table.name, {}).get(rowid, {})
        return self._compare(table, rowid, column, state, budget,
            expected=changes.get(column), literal=column in changes)

    def _target_unit(self, table: _Table, rowid: int, state: dict, budget: int) -> int:
        original = (None if table.name in self.target_only else
            self.source.execute(f"SELECT 1 FROM main.{_q(table.name)} WHERE rowid=?", (rowid,)).fetchone())
        if original is None:
            allowance = self.extras.get(table.name)
            if allowance is None or state["extra_seen"]:
                _fail("unpermitted extra target row", table.name)
            if state["column_index"] < len(table.columns):
                column = table.columns[state["column_index"]]
                return self._compare(table, rowid, column, state, budget, expected=allowance[2][column], literal=True)
        if state["fk_index"] < len(table.foreign_keys):
            self._foreign_key(table, rowid, state["fk_index"])
            state["fk_index"] += 1
            state["foreign_keys"] += 1
            state["total_foreign_keys"] += 1
        else:
            if original is None:
                state["extra_seen"] = True
            self._finish_row(state)
        return 0

    def _foreign_key(self, table: _Table, rowid: int, index: int) -> None:
        parent, columns = table.foreign_keys[index]
        nullable = " OR ".join(f"c.{_q(child)} IS NULL" for child, _ in columns)
        equality = " AND ".join(f"p.{_q(key)} = +c.{_q(child)}" for child, key in columns)
        # Parent-left comparison retains parent collation; unary + removes child
        # affinity, matching SQLite FK coercion. ANY NULL child component exempts
        # the composite reference. Only one scalar, never key/body bytes, leaves SQL.
        row = self.target.execute(f"SELECT CASE WHEN {nullable} THEN 1 ELSE EXISTS("
            f"SELECT 1 FROM main.{_q(parent)} AS p WHERE {equality}) END "
            f"FROM main.{_q(table.name)} AS c WHERE c.rowid=?", (rowid,)).fetchone()
        if row is None or row[0] != 1:
            _fail("foreign-key closure failed", table.name)

    @staticmethod
    def _finish_row(state: dict) -> None:
        key = "source_rows" if state["phase"] == "source" else "target_rows"
        state[key] += 1
        state["total_" + key] += 1
        state["last_rowid"], state["active_rowid"] = state["active_rowid"], None
        state["column_index"], state["byte_offset"], state["cell_bytes"], state["fk_index"] = 0, 0, None, 0

    def _end_pass(self, table: _Table, state: dict) -> None:
        if state["phase"] == "source":
            state["phase"], state["last_rowid"] = "target", None
            return
        expected_extra = int(table.name in self.extras)
        if state["extra_seen"] != bool(expected_extra) or state["target_rows"] != state["source_rows"] + expected_extra:
            _fail("exact publication extra-row coverage differs", table.name)
        self.db.execute("INSERT INTO main.rr_preservation_table_result VALUES(?,?,?,?,?,?)",
            (table.name, state["source_rows"], state["target_rows"], state["cells"], state["bytes"], state["foreign_keys"]))
        state["table_index"] += 1
        state["phase"] = "done" if state["table_index"] == len(self.tables) else "source"
        state["last_rowid"], state["extra_seen"] = None, False
        for key in ("source_rows", "target_rows", "cells", "bytes", "foreign_keys"):
            state[key] = 0
