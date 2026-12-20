"""Durable, source-only retained history authentication for one rebuild.

The source is the caller's held, immutable, independently pinned original
snapshot. The target contains construction state, never candidate index facts.
All cursors and proofs share the caller's transaction; this module never commits.
Completion authenticates retained source rows, not mathematical truth, CAS bytes,
or the subsequent Capture coverage replay. There is no whole-history fallback.

``max_bytes`` admits input bytes, not a time or interpreter-memory guarantee.
Canonical validation of one row (or its exact write envelope) is indivisible.
An oversized unit remains pending, with its required bytes reported. The driver
must qualify its practical runtime before increasing admission. Inventory hashes
use the shared native portable SHA state callback, not a Python hash dialect.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import sqlite3
import time
from typing import Any

from . import owner_content_access as access
from . import workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_object
from .workspace_schema import IdentityKind, TypedWorkspaceId
from .workspace_store import AuxiliaryTable


_DDL = (
    "CREATE TABLE IF NOT EXISTS rebuild_auth_state (singleton INTEGER PRIMARY KEY "
    "CHECK(singleton=1), binding_json TEXT NOT NULL, state_json TEXT NOT NULL, hash_state BLOB)",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_revision (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, project_commit INTEGER NOT NULL, payload_digest TEXT NOT NULL, "
    "row_digest TEXT NOT NULL, PRIMARY KEY(kind,identity,revision)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_auth_revision_cut ON rebuild_auth_revision "
    "(kind,identity,project_commit,revision)",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_auxiliary (table_name TEXT NOT NULL, primary_key_json TEXT NOT NULL, "
    "sequence_no INTEGER NOT NULL, project_commit INTEGER NOT NULL, row_digest TEXT NOT NULL, "
    "PRIMARY KEY(table_name,primary_key_json,sequence_no)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_value (section TEXT NOT NULL, ordinal INTEGER NOT NULL, "
    "identity TEXT NOT NULL, value_json TEXT NOT NULL, PRIMARY KEY(section,ordinal), "
    "UNIQUE(section,identity)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_lineage (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, headless INTEGER NOT NULL, PRIMARY KEY(kind,identity)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_hash_part (hash_name TEXT NOT NULL, ordinal INTEGER NOT NULL, "
    "section TEXT, raw BLOB, PRIMARY KEY(hash_name,ordinal)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_source_size (kind TEXT NOT NULL, identity TEXT NOT NULL, "
    "revision INTEGER NOT NULL, byte_count INTEGER NOT NULL, PRIMARY KEY(kind,identity,revision)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_auth_auxiliary_stat (table_name TEXT NOT NULL, primary_key_json TEXT NOT NULL, "
    "first_commit INTEGER NOT NULL, last_commit INTEGER NOT NULL, origin_count INTEGER NOT NULL, "
    "PRIMARY KEY(table_name,primary_key_json)) WITHOUT ROWID",
)


def _text(value: Any) -> str:
    return canonical_json_bytes(value).decode("utf-8")


def _fail(message: str) -> None:
    raise store.WorkspaceIntegrityError("retained rebuild: " + message)


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


class _Pending(Exception):
    def __init__(self, required: int):
        self.required = required


class RetainedSourceAuthentication:
    """Authenticate source history before the extractor projects any source.

    ``hash_step(state_or_none, bytes, final)`` returns ``(portable_state,
    digest_bytes_or_none)``. State belongs to the owning native codec.
    The caller revalidates pinned source custody on reopen. Persisted success is
    valid only within this exact binding and protected construction database.
    """

    def __init__(self, source: sqlite3.Connection, target: sqlite3.Connection,
                 binding: Mapping[str, Any], *, hash_step: Callable | None = None):
        self.source, self.target, self.binding = source, target, dict(binding)
        self.hash_step = hash_step
        self.project_id = str(binding["source"]["project_id"])
        self.cut = int(binding["source"]["project_commit"])
        self._columns: dict[str, tuple[str, ...]] = {}
        self._spent = self._available = 0
        self._require_snapshot()
        self._source_specs = (
            store._ROOT6_AUXILIARY_SPECS
            if int(self.metadata["root_digest_version"]) == 6
            else store._ROOT5_AUXILIARY_SPECS
        )
        if (int(self.metadata["schema_version"]), int(self.metadata["root_digest_version"])) in {(10, 6), (12, 6)}:
            # These two control families were introduced only by schema13.
            # Select the pinned source's contract, never infer optional tables
            # from physical absence or weaken required-table/origin checks.
            self._source_specs = {table: spec for table, spec in self._source_specs.items()
                                  if table not in {AuxiliaryTable.MISSION_ORGANIZATION_REVISION,
                                                   AuxiliaryTable.MISSION_ORGANIZATION_HEAD}}
        for statement in _DDL:
            target.execute(statement)
        existing = target.execute("SELECT binding_json FROM rebuild_auth_state WHERE singleton=1").fetchone()
        if existing is None:
            target.execute("INSERT INTO rebuild_auth_state VALUES(1,?,?,NULL)", (
                _text(binding), _text({"version": 1, "phase": "setup", "cursor": None,
                    "table_index": 0, "completed_units": 0, "completed_bytes": 0,
                    "root5_cutover": None, "root5_source": None}),
            ))
        elif existing[0] != _text(binding):
            _fail("authentication checkpoint belongs to another pinned request/source")

    def _require_snapshot(self) -> None:
        if self.source is self.target or not self.source.in_transaction or not self.target.in_transaction:
            raise ValueError("distinct held source snapshot and caller target transaction are required")
        metadata = self.source.execute("SELECT project_id,current_project_commit,current_root_digest,transition_head_digest,canonical_authority_digest,schema_version,root_digest_version,operating_mode FROM workspace_metadata WHERE singleton=1").fetchone()
        expected = self.binding["source"]
        if metadata is None or any(metadata[column] != expected[key] for column, key in (
            ("project_id", "project_id"), ("current_project_commit", "project_commit"),
            ("current_root_digest", "root_digest"), ("transition_head_digest", "transition_head_digest"),
            ("canonical_authority_digest", "canonical_authority_digest"),
        )):
            _fail("held snapshot differs from the independently pinned source")
        if metadata["schema_version"] != self.source.execute("PRAGMA user_version").fetchone()[0]:
            _fail("held source metadata and physical schema generations differ")
        self.metadata = metadata

    def _charge(self, size: int) -> None:
        self._spent += size
        if self._spent > self._available:
            raise _Pending(self._spent)

    def _row(self, connection: sqlite3.Connection, table: str, where: str,
             args: tuple = (), *, order: str = "") -> sqlite3.Row | None:
        # Admit the physical row before fetching its potentially large JSON.
        columns = self._columns.get(table)
        if columns is None:
            columns = tuple(str(r[1]) for r in connection.execute(f"PRAGMA table_info({_quote(table)})"))
            if not columns:
                _fail("required source/construction table is absent: " + table)
            self._columns[table] = columns
        sizes = "+".join(f"COALESCE(length(CAST({_quote(c)} AS BLOB)),0)" for c in columns)
        suffix = f" WHERE {where}" + (f" ORDER BY {order}" if order else "") + " LIMIT 1"
        size = connection.execute(f"SELECT {sizes} FROM {_quote(table)}" + suffix, args).fetchone()
        if size is None:
            return None
        self._charge(int(size[0]))
        return connection.execute(f"SELECT * FROM {_quote(table)}" + suffix, args).fetchone()

    def _journal(self, sequence: int):
        row = self._row(self.target, "rebuild_source_journal", "sequence_no=?", (sequence,))
        if row is None:
            _fail("row origin is absent from the authenticated journal prefix")
        original = loads_strict_json_object(row["row_json"])
        predecessor = self.target.execute("SELECT digest FROM rebuild_source_journal WHERE sequence_no=?", (sequence - 1,)).fetchone()
        journal = store._validated_transition_journal_row(original, project_id=self.project_id,
            expected_sequence=sequence, predecessor_digest=None if predecessor is None else predecessor[0])
        if journal.row["digest_sha256"] != row["digest"] or journal.row["project_commit_no"] != row["project_commit"]:
            _fail("normalized journal differs from its exact authenticated row")
        return journal

    def _value(self, section: str, identity: str, value: Any) -> None:
        ordinal = self.target.execute("SELECT COALESCE(MAX(ordinal),-1)+1 FROM rebuild_auth_value WHERE section=?", (section,)).fetchone()[0]
        self.target.execute("INSERT INTO rebuild_auth_value VALUES(?,?,?,?)", (section, ordinal, identity, _text(value)))

    def _advance(self, state: dict, phase: str) -> None:
        state.update(phase=phase, cursor=None, table_index=0)

    def _setup(self, state: dict) -> None:
        source_state = loads_strict_json_object(self.target.execute("SELECT state_json FROM rebuild_source_state WHERE singleton=1").fetchone()[0])
        if not source_state.get("journal_prefix_complete"):
            _fail("source journal owner has not completed prefix authentication")
        if not store.is_direct_mission_generation(int(self.metadata["schema_version"]), int(self.metadata["root_digest_version"]), str(self.metadata["operating_mode"])):
            _fail("source generation is not direct root5/root6")
        tail = self.target.execute("SELECT sequence_no,digest FROM rebuild_source_journal ORDER BY sequence_no DESC LIMIT 1").fetchone()
        if (self.cut == 0 and tail is not None) or (self.cut > 0 and (tail is None or tuple(tail) != (self.cut, self.binding["source"]["transition_head_digest"]))):
            _fail("complete authenticated journal prefix must precede retained authentication")
        transitions = ([] if int(self.metadata["root_digest_version"]) == 5 else
            self.source.execute("SELECT source_project_commit FROM workspace_root_contract_transition WHERE target_schema_version=10 LIMIT 2").fetchall())
        if len(transitions) > 1:
            _fail("root6 source transition is ambiguous")
        if transitions:
            source_cut = int(transitions[0][0])
            journal = self._journal(source_cut + 1)
            # Preflight every variable-size row consumed by the canonical exact
            # schema10 transition validator; its migration history is fixed at
            # ten registered schema records, not retained scientific history.
            self._row(self.source, "workspace_metadata", "singleton=1")
            transition_row = self._row(self.source, "workspace_root_contract_transition", "target_schema_version=10")
            self._row(self.source, "migration_execution", "execution_id=? AND attempt_id=?", (transition_row["migration_execution_id"], transition_row["migration_attempt_id"]))
            self._row(self.source, "writer_epoch", "epoch=?", (transition_row["writer_epoch"],))
            self._row(self.source, "project_commit", "commit_no=?", (source_cut,))
            self._row(self.source, "project_commit", "commit_no=?", (source_cut + 1,))
            self._row(self.source, "command_result", "command_id=?", (transition_row["command_id"],))
            for version in range(1, 11):
                self._row(self.source, "schema_migration", "version=?", (version,))
            transition = store._validated_schema_v10_root_transition(self.source, validated_journals=(journal,))
            state.update(root5_source=source_cut, transition_id=transition.transition_id,
                retained_root=transition.retained_head_root, retained_count=transition.retained_head_count)
        elif int(self.metadata["root_digest_version"]) == 5:
            state["root5_source"] = self.cut
        self._advance(state, "generation")

    def _generation(self, state: dict) -> None:
        sequence = 1 if state["cursor"] is None else state["cursor"] + 1
        if sequence > self.cut:
            self._advance(state, "typed")
            return
        journal = self._journal(sequence)
        if journal.row["command_kind"] == store._ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND:
            if state["root5_cutover"] is not None:
                _fail("root5 cutover is ambiguous")
            cutover = store._root5_auxiliary_cutover_project_commit((journal,))
            authorization = store._root5_cutover_authorization((journal,), cutover_project_commit=cutover)
            store._root5_cutover_retired_typed_heads(authorization)
            state["root5_cutover"] = cutover
        if int(self.metadata["root_digest_version"]) == 6:
            start = 0 if state["root5_source"] is None else state["root5_source"] + 1
            if sequence < start and journal.result_payload_digest is not None:
                _fail("pre-root6 journal invents a semantic-result commitment")
            if sequence >= start and any(value is None for value in (
                journal.changed_head_rows, journal.result_payload_digest,
                journal.current_dependency_root_digest, journal.current_dependency_entry_count,
                journal.capture_coverage_root_digest, journal.capture_coverage_entry_count,
            )):
                _fail("root6 journal lacks exact row/result/derived bindings")
        state["cursor"] = sequence

    def _typed(self, state: dict) -> None:
        kinds = tuple(store._REVISION_TABLES)
        if state["table_index"] == len(kinds):
            self._advance(state, "lineages")
            return
        kind = kinds[state["table_index"]]
        table, head_table = store._REVISION_TABLES[kind]
        cursor = state["cursor"] or ["", 0]
        row = self._row(self.source, table, "(object_id,revision)>(?,?)", tuple(cursor), order="object_id,revision")
        if row is None:
            state.update(table_index=state["table_index"] + 1, cursor=None)
            return
        identity, revision = str(row["object_id"]), int(row["revision"])
        store._validate_typed_revision_row(TypedWorkspaceId(kind, identity), row)
        previous = self.target.execute("SELECT revision,project_commit FROM rebuild_auth_revision WHERE kind=? AND identity=? ORDER BY revision DESC LIMIT 1", (kind.value, identity)).fetchone()
        if revision != (1 if previous is None else previous[0] + 1):
            _fail("typed persisted revision prefix is not contiguous")
        origin = self._row(self.target, "rebuild_source_origin", "kind=? AND identity=? AND revision=?", (kind.value, identity, revision))
        if origin is None:
            first = self.target.execute("SELECT revision FROM rebuild_source_origin WHERE kind=? AND identity=? ORDER BY revision LIMIT 1", (kind.value, identity)).fetchone()
            head = self.source.execute(f"SELECT project_commit_no FROM {head_table} WHERE object_id=?", (identity,)).fetchone()
            retired = self.target.execute("SELECT 1 FROM rebuild_source_retirement WHERE kind=? AND identity=?", (kind.value, identity)).fetchone()
            genesis = state["root5_cutover"] is not None and revision == 1 and (
                first is not None and first[0] == 2 or first is None and (
                    retired is not None or head is not None and head[0] == 0 or kind is IdentityKind.STRATEGY and head is None))
            if not genesis:
                _fail("typed revision lacks one authoritative origin")
            commit = 0
        else:
            commit = int(origin["project_commit"])
            if origin["row_binding_json"] is not None:
                binding = loads_strict_json_object(origin["row_binding_json"])
                if binding["payload_digest"] != row["payload_digest"] or binding["row_digest"] != row["row_digest"]:
                    _fail("typed revision differs from its journaled full-row binding")
            if state["root5_source"] is None or commit > state["root5_source"]:
                if origin["row_binding_json"] is None:
                    _fail("native root6 revision has no full-row binding")
        if previous is not None and commit <= previous[1]:
            _fail("typed revision origins are not strictly increasing")
        self.target.execute("INSERT INTO rebuild_auth_revision VALUES(?,?,?,?,?,?)", (kind.value, identity, revision, commit, row["payload_digest"], row["row_digest"]))
        self.target.execute("INSERT INTO rebuild_auth_lineage VALUES(?,?,?,0) ON CONFLICT(kind,identity) DO UPDATE SET revision=excluded.revision", (kind.value, identity, revision))
        state["cursor"] = [identity, revision]

    def _source_head(self, state: dict, kind: str, identity: str, cut: int, section: str) -> None:
        row = self.target.execute("SELECT revision,project_commit,payload_digest FROM rebuild_auth_revision WHERE kind=? AND identity=? AND project_commit<=? ORDER BY project_commit DESC,revision DESC LIMIT 1", (kind, identity, cut)).fetchone()
        if row is None:
            return
        self._value(section, kind + ":" + identity, {"kind": kind, "object_id": identity, "revision": row[0], "payload_digest": row[2]})
        if section == "root5_heads" and "transition_id" in state:
            source_row = self._row(self.source, store._REVISION_TABLES[IdentityKind(kind)][0], "object_id=? AND revision=?", (identity, row[0]))
            member = store._retained_head_member(state["transition_id"], TypedWorkspaceId(IdentityKind(kind), identity), source_row, source_project_commit=row[1])
            self._value("frontier", kind + ":" + identity, member)

    def _lineages(self, state: dict) -> None:
        cursor = state["cursor"] or ["", ""]
        line = self._row(self.target, "rebuild_auth_lineage", "(kind,identity)>(?,?)", tuple(cursor), order="kind,identity")
        if line is None:
            self._advance(state, "heads")
            return
        kind, identity, revision = line["kind"], line["identity"], line["revision"]
        head_table = store._REVISION_TABLES[IdentityKind(kind)][1]
        head = self._row(self.source, head_table, "object_id=?", (identity,))
        retired = self._row(self.target, "rebuild_source_retirement", "kind=? AND identity=?", (kind, identity))
        latest = self.target.execute("SELECT * FROM rebuild_auth_revision WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
        headless = head is None and retired is None
        if headless:
            if kind != "strategy" or state["root5_cutover"] is None or latest["project_commit"] >= state["root5_cutover"]:
                _fail("headless retained owner is not an exact pre-cutover Strategy lineage")
            self.target.execute("UPDATE rebuild_auth_lineage SET headless=1 WHERE kind=? AND identity=?", (kind, identity))
        elif head is not None:
            if retired is not None or (head["revision"], head["project_commit_no"], head["payload_digest"]) != (revision, latest["project_commit"], latest["payload_digest"]):
                _fail("typed head differs from authoritative current/retired history")
        elif (retired["revision"], retired["payload_digest"]) != (revision, latest["payload_digest"]):
            _fail("retired typed head differs from retained history")
        if state["root5_cutover"] is not None:
            if kind == "strategy" and (headless or self.target.execute("SELECT 1 FROM rebuild_auth_revision WHERE kind=? AND identity=? AND project_commit<? LIMIT 1", (kind, identity, state["root5_cutover"])).fetchone()):
                self._value("occupied", identity, identity)
            if not headless:
                self._source_head(state, kind, identity, state["root5_cutover"] - 1, "cutover_heads")
        if head is not None and state["root5_source"] is not None:
            self._source_head(state, kind, identity, state["root5_source"], "root5_heads")
        state["cursor"] = [kind, identity]

    def _heads(self, state: dict) -> None:
        kinds = tuple(store._REVISION_TABLES)
        if state["table_index"] == len(kinds):
            self._advance(state, "origins")
            return
        kind = kinds[state["table_index"]]
        row = self._row(self.source, store._REVISION_TABLES[kind][1], "object_id>?", (state["cursor"] or "",), order="object_id")
        if row is None:
            state.update(table_index=state["table_index"] + 1, cursor=None)
            return
        if not self.target.execute("SELECT 1 FROM rebuild_auth_lineage WHERE kind=? AND identity=?", (kind.value, row["object_id"])).fetchone():
            _fail("typed head has no persisted lineage")
        state["cursor"] = row["object_id"]

    def _origins(self, state: dict) -> None:
        cursor = state["cursor"] or ["", "", 0]
        row = self._row(self.target, "rebuild_source_origin", "(kind,identity,revision)>(?,?,?)", tuple(cursor), order="kind,identity,revision")
        if row is None:
            self._advance(state, "auxiliary_origins")
            return
        if row["kind"] in {k.value for k in store._REVISION_TABLES} and not self.target.execute("SELECT 1 FROM rebuild_auth_revision WHERE kind=? AND identity=? AND revision=?", (row["kind"], row["identity"], row["revision"])).fetchone():
            _fail("journaled typed revision is absent from persisted history")
        state["cursor"] = [row["kind"], row["identity"], row["revision"]]

    def _specs(self, state: dict, journal):
        return store._auxiliary_specs_for_journal(journal,
            current_root_digest_version=int(self.metadata["root_digest_version"]),
            current_specs=self._source_specs,
            root5_cutover_project_commit=state["root5_cutover"],
            root6_start_project_commit=None if state["root5_source"] is None else state["root5_source"] + 1)

    def _annotation(self, row: Mapping, journal, reference: Mapping) -> dict:
        spec = store._ROOT6_AUXILIARY_SPECS[AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION]
        digest = store._row_digest("capture_scope_annotation_revision", {c: row[c] for c in spec.columns})
        payload = {"annotation_id": row["annotation_id"], "capture_id": row["capture_id"],
            "exact_scope": loads_strict_json_object(row["exact_scope_json"]), "lifecycle": row["lifecycle"]}
        revision = int(row["revision"])
        if (row["row_digest"] != digest or reference["row_digest"] != digest
            or row["payload_digest"] != store.canonical_payload(payload).sha256
            or row["predecessor_revision"] != (None if revision == 1 else revision - 1)
            or row["created_actor"] != journal.row["actor"] or row["created_at"] != journal.row["created_at"]):
            _fail("annotation historical revision binding mismatch")
        return {"annotation_id": row["annotation_id"], "revision": revision,
            "payload_digest": row["payload_digest"], "project_commit_no": int(journal.row["project_commit_no"])}

    def _auxiliary_origins(self, state: dict) -> None:
        cursor = state["cursor"] or ["", "", 0]
        origin = self._row(self.target, "rebuild_source_auxiliary", "(table_name,primary_key_json,sequence_no)>(?,?,?)", tuple(cursor), order="table_name,primary_key_json,sequence_no")
        if origin is None:
            self._advance(state, "auxiliary_rows")
            return
        table = AuxiliaryTable(origin["table_name"])
        journal = self._journal(int(origin["sequence_no"]))
        specs = self._specs(state, journal)
        if table not in specs:
            _fail("auxiliary origin names a retired table")
        spec = specs[table]
        pk = loads_strict_json_object(origin["primary_key_json"])
        reference = loads_strict_json_object(origin["reference_json"])
        allowed = {"table", "primary_key", "row_digest"} | ({"history_project_commit"} if table is AuxiliaryTable.RESERVATION else set())
        if set(pk) != set(spec.primary_key) or set(reference) != allowed or reference["table"] != table.value or reference["primary_key"] != pk:
            _fail("auxiliary origin reference has a stale closed shape")
        if table is AuxiliaryTable.RESERVATION and reference["history_project_commit"] != origin["project_commit"]:
            _fail("reservation origin has a stale history commit")
        if table is AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD:
            refs = [ref for ref in journal.auxiliary_writes if ref.get("table") == "capture_scope_annotation_revision" and ref.get("primary_key", {}).get("annotation_id") == pk["annotation_id"]]
            if len(refs) != 1:
                _fail("annotation head requires exactly one same-journal revision")
            annotation_pk = refs[0]["primary_key"]
            row = self._row(self.source, "capture_scope_annotation_revision", "annotation_id=? AND revision=?", (pk["annotation_id"], annotation_pk["revision"]))
            if row is None:
                _fail("annotation head's exact revision is absent")
            values = self._annotation(row, journal, refs[0])
        else:
            row = self._row(self.source, table.value, " AND ".join(f"{c}=?" for c in spec.primary_key), tuple(pk[c] for c in spec.primary_key))
            if row is None:
                _fail("journaled auxiliary row is absent")
            values = {c: row[c] for c in spec.columns}
        digest = store._row_digest(table.value, values)
        if reference["row_digest"] != digest or spec.stored_row_digest and row["row_digest"] != digest:
            _fail("retained auxiliary row differs from its write-time journal digest")
        self.target.execute("INSERT INTO rebuild_auth_auxiliary VALUES(?,?,?,?,?)", (table.value, origin["primary_key_json"], origin["sequence_no"], origin["project_commit"], digest))
        self.target.execute("INSERT INTO rebuild_auth_auxiliary_stat VALUES(?,?,?,?,1) ON CONFLICT(table_name,primary_key_json) DO UPDATE SET last_commit=excluded.last_commit,origin_count=origin_count+1", (table.value, origin["primary_key_json"], origin["project_commit"], origin["project_commit"]))
        if table in {AuxiliaryTable.EVIDENCE_ITEM_REVISION, AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION}:
            kind, id_column = ("evidence", "evidence_id") if table is AuxiliaryTable.EVIDENCE_ITEM_REVISION else ("capture-annotation", "annotation_id")
            if kind == "capture-annotation":
                self._annotation(row, journal, reference)
            self.target.execute("INSERT INTO rebuild_auth_revision VALUES(?,?,?,?,?,?)", (kind, row[id_column], row["revision"], origin["project_commit"], row["payload_digest"], digest))
        state["cursor"] = [origin["table_name"], origin["primary_key_json"], origin["sequence_no"]]

    def _auxiliary_rows(self, state: dict) -> None:
        specs = self._source_specs
        tables = tuple(specs)
        if state["table_index"] == len(tables):
            self._advance(state, "selections")
            return
        table, spec = tables[state["table_index"]], specs[tables[state["table_index"]]]
        pk_columns = ",".join(spec.primary_key)
        cursor = state["cursor"]
        where = "1" if cursor is None else (f"({pk_columns})>(" + ",".join("?" for _ in cursor) + ")" if len(cursor) > 1 else f"{pk_columns}>?")
        row = self._row(self.source, table.value, where, () if cursor is None else tuple(cursor), order=pk_columns)
        if row is None:
            state.update(table_index=state["table_index"] + 1, cursor=None)
            return
        pk = {c: row[c] for c in spec.primary_key}
        origins = self.target.execute("SELECT first_commit,last_commit,origin_count FROM rebuild_auth_auxiliary_stat WHERE table_name=? AND primary_key_json=?", (table.value, _text(pk))).fetchone()
        origins = (None, None, 0) if origins is None else origins
        source_values = None
        if table is AuxiliaryTable.EVIDENCE_ITEM_HEAD:
            selection = self.target.execute("SELECT revision,project_commit,payload_digest FROM rebuild_source_selection WHERE kind='evidence' AND identity=? ORDER BY project_commit DESC LIMIT 1", (row["evidence_id"],)).fetchone()
            if selection is None or dict(row) != {"evidence_id": row["evidence_id"], "revision": selection[0], "project_commit_no": selection[1], "payload_digest": selection[2]}:
                _fail("Evidence head differs from exact latest journal selection")
            if state["root5_source"] is not None:
                selected = self.target.execute("SELECT revision,project_commit,payload_digest FROM rebuild_source_selection WHERE kind='evidence' AND identity=? AND project_commit<=? ORDER BY project_commit DESC LIMIT 1", (row["evidence_id"], state["root5_source"])).fetchone()
                if selected is not None:
                    source_values = {"evidence_id": row["evidence_id"], "revision": selected[0], "project_commit_no": selected[1], "payload_digest": selected[2]}
        elif table is AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD:
            latest = self.target.execute("SELECT revision,project_commit,payload_digest FROM rebuild_auth_revision WHERE kind='capture-annotation' AND identity=? ORDER BY revision DESC LIMIT 1", (row["annotation_id"],)).fetchone()
            if latest is None or dict(row) != {"annotation_id": row["annotation_id"], "revision": latest[0], "project_commit_no": latest[1], "payload_digest": latest[2]} or origins[2] != latest[0]:
                _fail("annotation heads differ from exact revision advancement history")
            if state["root5_source"] is not None:
                selected = self.target.execute("SELECT revision,project_commit,payload_digest FROM rebuild_auth_revision WHERE kind='capture-annotation' AND identity=? AND project_commit<=? ORDER BY project_commit DESC,revision DESC LIMIT 1", (row["annotation_id"], state["root5_source"])).fetchone()
                if selected is not None:
                    source_values = {"annotation_id": row["annotation_id"], "revision": selected[0], "project_commit_no": selected[1], "payload_digest": selected[2]}
        else:
            if not origins[2] and state["root5_source"] is None:
                _fail(table.value + " lacks a retained journal origin")
            if table in store._ROOT5_AUXILIARY_SPECS and state["root5_source"] is not None and (not origins[2] or origins[0] <= state["root5_source"]):
                old = store._ROOT5_AUXILIARY_SPECS[table]
                source_values = {c: row[c] for c in old.columns + (("row_digest",) if old.stored_row_digest else ())}
            if table in {AuxiliaryTable.EVIDENCE_ITEM_REVISION, AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION}:
                kind, identity = ("evidence", row["evidence_id"]) if table is AuxiliaryTable.EVIDENCE_ITEM_REVISION else ("capture-annotation", row["annotation_id"])
                revision = int(row["revision"])
                proof = self.target.execute("SELECT project_commit,payload_digest FROM rebuild_auth_revision WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
                previous = self.target.execute("SELECT project_commit FROM rebuild_auth_revision WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision - 1)).fetchone()
                if origins[2] != 1 or proof is None or proof[1] != row["payload_digest"] or revision > 1 and (previous is None or previous[0] > proof[0]):
                    _fail("Evidence/annotation revision origins are not exact and contiguous")
                if kind == "evidence" and int(self.metadata["root_digest_version"]) == 6:
                    pointer = proof[0] if state["root5_source"] is None or proof[0] > state["root5_source"] else None
                    if row["project_commit_no"] != pointer:
                        _fail("Evidence creating-commit pointer differs from its exact origin")
                if kind == "capture-annotation" and not self.source.execute("SELECT 1 FROM capture_scope_annotation_head WHERE annotation_id=?", (identity,)).fetchone():
                    _fail("annotation revision has no mutable head")
        if source_values is not None:
            self._value("root5_auxiliary", table.value + ":" + _text(pk), {"table": table.value, "values": source_values})
        if table is AuxiliaryTable.EVIDENCE_BLOB:
            byte_count = sum(len(str(value).encode("utf-8")) for value in row if value is not None)
            self.target.execute("INSERT INTO rebuild_auth_source_size VALUES('evidence',?,?,?) ON CONFLICT(kind,identity,revision) DO UPDATE SET byte_count=byte_count+excluded.byte_count", (row["evidence_id"], row["evidence_revision"], byte_count))
        state["cursor"] = [row[c] for c in spec.primary_key]

    def _selections(self, state: dict) -> None:
        cursor = state["cursor"] or ["", "", -1]
        row = self._row(self.target, "rebuild_source_selection", "(kind,identity,project_commit)>(?,?,?)", tuple(cursor), order="kind,identity,project_commit")
        if row is None:
            self._advance(state, "retirements")
            return
        kind, identity = row["kind"], row["identity"]
        proof = self.target.execute("SELECT * FROM rebuild_auth_revision WHERE kind=? AND identity=? AND revision=?", (kind, identity, row["revision"])).fetchone()
        if proof is None or proof["project_commit"] > row["project_commit"] or row["payload_digest"] is not None and row["payload_digest"] != proof["payload_digest"]:
            _fail("head selection precedes or differs from its exact revision origin")
        if kind == "evidence":
            previous = self.target.execute("SELECT revision,payload_digest FROM rebuild_source_selection WHERE kind=? AND identity=? AND project_commit<? ORDER BY project_commit DESC LIMIT 1", (kind, identity, row["project_commit"])).fetchone()
            if row["revision"] != (1 if previous is None else previous[0] + 1):
                _fail("Evidence selection history is not contiguous")
            journal = self._journal(int(row["project_commit"]))
            advance = next((v for v in journal.evidence_head_advances if v["evidence_id"] == identity), None)
            if advance is None or (advance["expected_revision"], advance["expected_payload_digest"]) != ((None, None) if previous is None else tuple(previous)):
                _fail("Evidence selection predecessor differs from journal history")
            if not self.source.execute("SELECT 1 FROM evidence_item_head WHERE evidence_id=?", (identity,)).fetchone():
                _fail("Evidence selection has no current head")
            if state["root5_cutover"] is not None and row["project_commit"] < state["root5_cutover"]:
                next_before = self.target.execute("SELECT 1 FROM rebuild_source_selection WHERE kind='evidence' AND identity=? AND project_commit>? AND project_commit<? LIMIT 1", (identity, row["project_commit"], state["root5_cutover"])).fetchone()
                if next_before is None:
                    self._value("cutover_heads", "evidence:" + identity, {"kind": "evidence", "object_id": identity, "revision": row["revision"], "payload_digest": row["payload_digest"]})
        state["cursor"] = [kind, identity, row["project_commit"]]

    def _retirements(self, state: dict) -> None:
        cursor = state["cursor"] or ["", "", -1]
        row = self._row(self.target, "rebuild_source_retirement", "(kind,identity,project_commit)>(?,?,?)", tuple(cursor), order="kind,identity,project_commit")
        if row is None:
            self._advance(state, "hash_cutover" if state["root5_cutover"] is not None else "hash_root5")
            return
        proof = self.target.execute("SELECT revision FROM rebuild_auth_lineage WHERE kind=? AND identity=?", (row["kind"], row["identity"])).fetchone()
        if proof is None or proof[0] != row["revision"] or row["project_commit"] != state["root5_cutover"]:
            _fail("retirement inventory is not the exact retained cutover frontier")
        state["cursor"] = [row["kind"], row["identity"], row["project_commit"]]

    def _components(self, state: dict, cutover: bool) -> tuple[list, str]:
        # Canonical object keys, literal framing, and original array ordering.
        # Each array element is canonicalized once, not as an independent hash.
        if cutover:
            journal = self._journal(state["root5_cutover"])
            authorization = store._root5_cutover_authorization((journal,), cutover_project_commit=state["root5_cutover"])
            mission = self.target.execute("SELECT value_json FROM rebuild_auth_value WHERE section='cutover_heads' AND identity>='mission:' AND identity<'mission;' ORDER BY identity LIMIT 2").fetchall()
            if len(mission) != 1:
                _fail("cutover source Mission head is ambiguous")
            head = loads_strict_json_object(mission[0][0])
            row = self._row(self.source, "mission_revision", "object_id=? AND revision=?", (head["object_id"], head["revision"]))
            payload = loads_strict_json_object(row["payload_json"])
            if payload.get("mission_id") != head["object_id"] or payload.get("project_id") != self.project_id:
                _fail("cutover source Mission differs from its exact head")
            source_root = self.source.execute("SELECT root_digest FROM project_commit WHERE commit_no=?", (state["root5_cutover"] - 1,)).fetchone()
            body = {"source_contract": authorization["source_contract"], "source_release": authorization["source_release"],
                "project_id": self.project_id, "mission_id": head["object_id"], "source_root_digest": source_root[0],
                "owner_heads": ("array", "cutover_sorted"), "occupied_strategy_ids": ("array", "occupied"), "mission_payload": payload}
            expected = authorization["source_digest"]
        else:
            commit = self.source.execute("SELECT canonical_authority_digest,root_digest FROM project_commit WHERE commit_no=?", (state["root5_source"],)).fetchone()
            body = {"project_id": self.project_id, "canonical_authority_digest": commit[0],
                "heads": ("array", "root5_heads"), "auxiliary_rows": ("array", "root5_auxiliary"),
                "root_digest_version": 5, "operating_mode": "mission_runtime", "execution_contract": store._ROOT5_EXECUTION_CONTRACT,
                "schema_contract": {"schema_version": 9,
                    "migration_set_digest": store.migration_set_digest(tuple(m for m in store.load_migrations() if m.version <= 9)),
                    "schema_object_digest": store._expected_schema_object_digest_for_version(9)}}
            expected = commit[1]
        components: list = [b"{"]
        for index, key in enumerate(sorted(body)):
            components.append((b"," if index else b"") + canonical_json_bytes(key) + b":")
            value = body[key]
            if isinstance(value, tuple) and value[0] == "array":
                components.extend((b"[", value[1], b"]"))
            else:
                components.append(canonical_json_bytes(value))
        components.append(b"}")
        return components, expected

    def _hash(self, state: dict, cutover: bool) -> None:
        if not cutover and state["root5_source"] is None:
            self._advance(state, "frontier")
            return
        if self.hash_step is None:
            raise ValueError("retained inventory requires the shared resumable native SHA-256 callback")
        # Components are bounded fixed metadata plus references to durable rows.
        # Persist them once so later hash steps never re-read the Mission payload.
        name = "cutover" if cutover else "root5"
        if state.get("hash_name") != name:
            components, expected = self._components(state, cutover)
            state.update(hash_name=name, hash_component=0, hash_row=-1, hash_offset=0, hash_expected=expected)
            for ordinal, component in enumerate(components):
                self.target.execute("INSERT INTO rebuild_auth_hash_part VALUES(?,?,?,?)", (
                    name, ordinal, None if isinstance(component, bytes) else component,
                    component if isinstance(component, bytes) else None))
            self.target.execute("UPDATE rebuild_auth_state SET hash_state=NULL WHERE singleton=1")
            return
        position = state["hash_component"]
        old_hash = self.target.execute("SELECT hash_state FROM rebuild_auth_state WHERE singleton=1").fetchone()[0]
        component = self.target.execute("SELECT section,length(raw) FROM rebuild_auth_hash_part WHERE hash_name=? AND ordinal=?", (name, position)).fetchone()
        if component is None:
            new_hash, digest = self.hash_step(old_hash, b"", True)
            if not isinstance(digest, bytes) or digest.hex() != state["hash_expected"]:
                _fail(name + " complete source inventory commitment mismatch")
            self.target.execute("UPDATE rebuild_auth_state SET hash_state=? WHERE singleton=1", (new_hash,))
            for key in tuple(state):
                if key.startswith("hash_"):
                    del state[key]
            self._advance(state, "hash_root5" if cutover else "frontier")
            return
        if component[0] is None:
            total = component[1]
            piece = bytes(self.target.execute("SELECT substr(raw,?,?) FROM rebuild_auth_hash_part WHERE hash_name=? AND ordinal=?", (state["hash_offset"] + 1, max(0, self._available - self._spent), name, position)).fetchone()[0])
        else:
            section = component[0]
            row = self.target.execute("SELECT ordinal,length(CAST(value_json AS BLOB)) FROM rebuild_auth_value WHERE section=? AND ordinal>? ORDER BY ordinal LIMIT 1", (section, state["hash_row"])).fetchone()
            if row is None:
                state.update(hash_component=position + 1, hash_row=-1, hash_offset=0)
                return
            comma = b"," if state["hash_row"] >= 0 else b""
            total = row[1] + len(comma)
            count = min(total - state["hash_offset"], max(0, self._available - self._spent))
            if state["hash_offset"] < len(comma):
                piece = comma
                count -= 1
            else:
                piece = b""
            if count:
                offset = max(0, state["hash_offset"] - len(comma))
                piece += bytes(self.target.execute("SELECT substr(CAST(value_json AS BLOB),?,?) FROM rebuild_auth_value WHERE section=? AND ordinal=?", (offset + 1, count, section, row[0])).fetchone()[0])
        if not piece:
            raise _Pending(self._spent + 1)
        self._charge(len(piece))
        new_hash, digest = self.hash_step(old_hash, piece, False)
        if digest is not None:
            _fail("native SHA callback finalized a nonfinal inventory chunk")
        self.target.execute("UPDATE rebuild_auth_state SET hash_state=? WHERE singleton=1", (new_hash,))
        state["hash_offset"] += len(piece)
        if state["hash_offset"] == total:
            state["hash_offset"] = 0
            if component[0] is None:
                state["hash_component"] += 1
            else:
                state["hash_row"] = row[0]

    def _frontier(self, state: dict) -> None:
        cursor = -1 if state["cursor"] is None else state["cursor"]
        expected = self._row(self.target, "rebuild_auth_value", "section='frontier' AND ordinal>?", (cursor,), order="ordinal")
        if expected is None:
            if cursor + 1 != state.get("retained_count", 0):
                _fail("retained frontier source count differs from authenticated transition")
            self._advance(state, "frontier_inventory")
            return
        member = loads_strict_json_object(expected["value_json"])
        actual = self._row(self.source, "workspace_root_transition_retained_head", "kind=? AND object_id=?", (member["kind"], member["object_id"]))
        if actual is None or set(actual.keys()) != set(member) | {"ordinal", "proof_json"} or any(actual[k] != v for k, v in member.items()) or actual["ordinal"] != expected["ordinal"]:
            _fail("retained frontier differs from exact canonical source member/rank")
        store._validate_retained_head_proof(self.project_id, actual, root=state["retained_root"], count=state["retained_count"])
        state["cursor"] = expected["ordinal"]

    def _frontier_inventory(self, state: dict) -> None:
        if int(self.metadata["root_digest_version"]) == 5:
            self._advance(state, "source_sizes")
            return
        row = self._row(self.source, "workspace_root_transition_retained_head", "(kind,object_id)>(?,?)", tuple(state["cursor"] or ["", ""]), order="kind,object_id")
        if row is None:
            self._advance(state, "source_sizes")
            return
        expected = self.target.execute("SELECT 1 FROM rebuild_auth_value WHERE section='frontier' AND identity=?", (row["kind"] + ":" + row["object_id"],)).fetchone()
        if expected is None or row["transition_id"] != state.get("transition_id"):
            _fail("retained frontier has extra or foreign-transition members")
        state["cursor"] = [row["kind"], row["object_id"]]

    def _source_sizes(self, state: dict) -> None:
        proof = self._row(self.target, "rebuild_auth_revision", "(kind,identity,revision)>(?,?,?)", tuple(state["cursor"] or ["", "", 0]), order="kind,identity,revision")
        if proof is None:
            self._advance(state, "complete")
            return
        kind, identity, revision = proof["kind"], proof["identity"], proof["revision"]
        if kind == "evidence":
            row = self._row(self.source, "evidence_item_revision", "evidence_id=? AND revision=?", (identity, revision))
        elif kind == "capture-annotation":
            row = self._row(self.source, "capture_scope_annotation_revision", "annotation_id=? AND revision=?", (identity, revision))
            self._row(self.source, "raw_capture", "capture_id=?", (row["capture_id"],))
        else:
            row = self._row(self.source, store._REVISION_TABLES[IdentityKind(kind)][0], "object_id=? AND revision=?", (identity, revision))
            # Only searchable typed owners need a Mission projection. Mission
            # and recovery-only typed families still retain exact row proofs.
            if kind in access.PROJECTION_FIELDS["root"]:
                self._mission_scope(kind, identity, loads_strict_json_object(row["payload_json"]), proof["project_commit"])
        self.target.execute("INSERT INTO rebuild_auth_source_size VALUES(?,?,?,?) ON CONFLICT(kind,identity,revision) DO UPDATE SET byte_count=byte_count+excluded.byte_count", (kind, identity, revision, self._spent))
        state["cursor"] = [kind, identity, revision]

    def step(self, budget: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require_snapshot()
        max_units, max_bytes = budget["max_units"], budget["max_bytes"]
        if type(max_units) is not int or max_units < 1 or type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("positive exact max_units/max_bytes are required")
        state = loads_strict_json_object(self.target.execute("SELECT state_json FROM rebuild_auth_state WHERE singleton=1").fetchone()[0])
        if state["version"] != 1:
            _fail("unsupported retained authentication checkpoint version")
        units = byte_count = 0
        pending: dict[str, Any] = {}
        while units < max_units and byte_count < max_bytes and state["phase"] != "complete":
            stop = budget.get("stop_requested")
            if (callable(stop) and stop()) or (not callable(stop) and stop) or budget.get("deadline_monotonic") is not None and time.monotonic() >= budget["deadline_monotonic"]:
                break
            before = _text(state)
            self._spent, self._available = 0, max_bytes - byte_count
            self.target.execute("SAVEPOINT retained_auth_unit")
            try:
                phase = state["phase"]
                if phase == "hash_cutover":
                    # Merge the already authenticated heads with one indexed
                    # keyset unit, never a materialized global sort in Python.
                    if not state.get("cutover_sorted"):
                        last = state.get("sort_cursor", "")
                        row = self._row(self.target, "rebuild_auth_value", "section='cutover_heads' AND identity>?", (last,), order="identity")
                        if row is None:
                            state["cutover_sorted"] = True
                        else:
                            self._value("cutover_sorted", row["identity"], loads_strict_json_object(row["value_json"]))
                            state["sort_cursor"] = row["identity"]
                    else:
                        self._hash(state, True)
                elif phase == "hash_root5":
                    self._hash(state, False)
                else:
                    getattr(self, "_" + phase)(state)
                self.target.execute("RELEASE retained_auth_unit")
            except _Pending as exc:
                self.target.execute("ROLLBACK TO retained_auth_unit")
                self.target.execute("RELEASE retained_auth_unit")
                state = loads_strict_json_object(before)
                pending = {"pending_unit": "indivisible_source_authentication", "required_bytes": exc.required,
                    "workload_qualified": False}
                break
            except BaseException:
                self.target.execute("ROLLBACK TO retained_auth_unit")
                self.target.execute("RELEASE retained_auth_unit")
                raise
            units += 1
            byte_count += self._spent
            state["completed_units"] += 1
            state["completed_bytes"] += self._spent
            self.target.execute("UPDATE rebuild_auth_state SET state_json=? WHERE singleton=1", (_text(state),))
        return {"phase": state["phase"], "complete": state["phase"] == "complete", "units": units,
            "bytes": byte_count, "completed_units": state["completed_units"], "completed_bytes": state["completed_bytes"], **pending}

    def _complete_proof(self) -> None:
        self._require_snapshot()
        state = loads_strict_json_object(self.target.execute("SELECT state_json FROM rebuild_auth_state WHERE singleton=1").fetchone()[0])
        if state["phase"] != "complete":
            _fail("retained source proof is not complete")

    def auxiliary_origin(self, table: str, primary_key: Mapping[str, Any]) -> int:
        self._complete_proof()
        rows = self.target.execute("SELECT project_commit FROM rebuild_auth_auxiliary WHERE table_name=? AND primary_key_json=? ORDER BY sequence_no LIMIT 2", (table, _text(primary_key))).fetchall()
        if len(rows) != 1:
            _fail("selected auxiliary row does not have one exact origin")
        return int(rows[0][0])

    def _scope_source(self, kind: IdentityKind, identity: str, cut: int) -> Mapping:
        proof = self.target.execute("SELECT revision FROM rebuild_auth_revision WHERE kind=? AND identity=? AND project_commit<=? ORDER BY project_commit DESC,revision DESC LIMIT 1", (kind.value, identity, cut)).fetchone()
        if proof is None:
            _fail("linked Mission scope source is absent at the exact source cut")
        row = self._row(self.source, store._REVISION_TABLES[kind][0], "object_id=? AND revision=?", (identity, proof[0]))
        store._validate_typed_revision_row(TypedWorkspaceId(kind, identity), row)
        return loads_strict_json_object(row["payload_json"])

    def _mission_scope(self, kind: str, identity: str, document: Mapping, origin: int) -> str:
        mission = access._mission_id(document, kind)
        if mission is not None:
            return mission
        if kind != "branch" or set(document) != {"branch_id", "revision", "project_id", "coordination_epoch", "current_strategy_id", "current_disposition", "disposition_actor_kind", "lifecycle"} or document.get("branch_id") != identity or document.get("project_id") != self.project_id or type(document.get("revision")) is not int or document["revision"] < 1 or not isinstance(document.get("current_strategy_id"), str) or not document["current_strategy_id"] or not isinstance(document.get("coordination_epoch"), str) or not document["coordination_epoch"]:
            _fail("typed owner has no supported Mission scope")
        strategy = self._scope_source(IdentityKind.STRATEGY, document["current_strategy_id"], origin)
        hint = strategy.get("mission_id")
        if not isinstance(hint, str) or not hint:
            _fail("predecessor Branch has no linked Mission scope")
        if (strategy.get("strategy_id") != document["current_strategy_id"] or strategy.get("mission_id") != hint
            or strategy.get("branch_id") != identity or type(strategy.get("branch_revision")) is not int
            or strategy["branch_revision"] != document["revision"] or strategy.get("is_current") is not True):
            _fail("predecessor Branch differs from exact linked Strategy")
        mission_source = self._scope_source(IdentityKind.MISSION, hint, origin)
        if (mission_source.get("mission_id") != hint or mission_source.get("project_id") != self.project_id
            or mission_source.get("coordination_epoch") != document["coordination_epoch"]
            or not isinstance(mission_source.get("strategy_ids"), list) or document["current_strategy_id"] not in mission_source["strategy_ids"]):
            _fail("predecessor Branch differs from exact Mission topology")
        return hint

    def authenticate_source(self, kind: str, row: Mapping[str, Any]) -> access.SourceProjection | None:
        self._complete_proof()
        # Caller has admitted source_unit_bytes before invoking this indivisible
        # canonical projector; the same keyed dependency reads were sized above.
        self._available, self._spent = (1 << 63) - 1, 0
        id_column = "evidence_id" if kind == "evidence" else "annotation_id" if kind == "capture-annotation" else "object_id"
        identity, revision = str(row[id_column]), int(row["revision"])
        proof = self.target.execute("SELECT * FROM rebuild_auth_revision WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
        if proof is None or proof["payload_digest"] != row["payload_digest"]:
            _fail("selected source is outside the exact completed retained proof")
        origin = int(proof["project_commit"])
        if kind == "evidence":
            state = loads_strict_json_object(self.target.execute("SELECT state_json FROM rebuild_auth_state WHERE singleton=1").fetchone()[0])
            specs = (store._ROOT4_AUXILIARY_SPECS if state["root5_cutover"] is not None and origin < state["root5_cutover"]
                else store._ROOT5_AUXILIARY_SPECS if state["root5_source"] is not None and origin <= state["root5_source"]
                else store._ROOT6_AUXILIARY_SPECS)
            row_digest = store._row_digest("evidence_item_revision", {c: row[c] for c in specs[AuxiliaryTable.EVIDENCE_ITEM_REVISION].columns})
        else:
            row_digest = row["row_digest"]
        if proof["row_digest"] != row_digest:
            _fail("selected source row differs from its completed write-time proof")
        selection = origin
        if kind == "evidence":
            document = dict(store._validated_evidence_payload_from_row(self.source, row))
            selected = self.target.execute("SELECT project_commit FROM rebuild_source_selection WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
            selection = None if selected is None else int(selected[0])
            mission = access._mission_id(document, kind)
        elif kind == "capture-annotation":
            document = {"annotation_id": identity, "capture_id": row["capture_id"],
                "exact_scope": loads_strict_json_object(row["exact_scope_json"]), "lifecycle": row["lifecycle"],
                "annotation_kind": row["annotation_kind"]}
            source_state = loads_strict_json_object(self.target.execute("SELECT state_json FROM rebuild_source_state WHERE singleton=1").fetchone()[0])
            if not source_state.get("capture_complete"):
                _fail("annotation source requires completed Capture dependency replay")
            capture = self.source.execute("SELECT mission_id FROM raw_capture WHERE capture_id=?", (row["capture_id"],)).fetchone()
            if capture is None:
                _fail("annotation source lost its authenticated Capture")
            mission = str(capture[0])
        else:
            store._validate_typed_revision_row(TypedWorkspaceId(IdentityKind(kind), identity), row)
            document = loads_strict_json_object(row["payload_json"])
            mission = self._mission_scope(kind, identity, document, origin)
        retirement = self.target.execute("SELECT project_commit FROM rebuild_source_retirement WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
        try:
            return access.owner_source_projection(project_id=self.project_id, kind=kind, identity=identity,
                revision=revision, payload_digest=row["payload_digest"], origin_commit=origin,
                document=document, row=row, mission_id=mission, selected_at_commit=selection,
                retired_at_commit=None if retirement is None else int(retirement[0]))
        except access._NotSearchableSource:
            return None

    def source_unit_bytes(self, kind: str, identity: str, revision: int) -> int:
        self._complete_proof()
        row = self.target.execute("SELECT byte_count FROM rebuild_auth_source_size WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
        if row is None:
            _fail("selected source has no completed indivisible-unit byte admission")
        return int(row[0])
