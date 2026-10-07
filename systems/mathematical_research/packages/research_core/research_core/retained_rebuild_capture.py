"""Durable, transaction-coupled replay of exact Capture source projections.

The source extractor must finish its pinned journal/auxiliary authentication
before this owner runs. Its authenticated construction tables are prerequisites,
not a replacement authority. No global journal index or serving-index fact is
read here. The caller holds the source snapshot and target transaction and owns
commit/rollback, including callback writes.

A unit is one admitted journal, auxiliary row, scope, fanout member, complete
Capture projection group, or durable cursor transition. A group's immutable artifact inventory is indivisible
in the canonical projector: its incrementally accumulated byte count is checked
before loading it, and projected bytes are admitted before any callback. An
oversized unit stays pending with required_bytes; that is not invalid source.
These are input/output byte budgets, not wall-time or interpreter-memory bounds.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import sqlite3
import time
from typing import Any

from . import owner_content_access as access
from . import owner_content_capture as capture_owner
from . import workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_object


_VERSION = 1
_RELEVANT = {
    "raw_capture": 0, "raw_capture_artifact": 1,
    "evidence_capture_source": 2, "capture_scope_annotation_revision": 3,
    "executive_epoch_event": 4, "continuation_checkpoint": 5,
}
_DDL = (
    "CREATE TABLE IF NOT EXISTS rebuild_capture_state(singleton INTEGER PRIMARY KEY "
    "CHECK(singleton=1),version INTEGER NOT NULL,binding_json TEXT NOT NULL,state_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_work(work_id INTEGER PRIMARY KEY,stage INTEGER NOT NULL,"
    "payload_json TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS rebuild_capture_work_order ON rebuild_capture_work(stage,work_id)",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_item(capture_id TEXT PRIMARY KEY,mission_id TEXT NOT NULL,"
    "epoch_id TEXT,capture_kind TEXT NOT NULL,origin INTEGER NOT NULL,row_json TEXT NOT NULL,"
    "material_bytes INTEGER NOT NULL,artifact_count INTEGER NOT NULL DEFAULT 0,descriptor_json TEXT,"
    "last_occurrence INTEGER,immutable_emitted INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_capture_origin ON rebuild_capture_item(mission_id,origin,capture_id)",
    "CREATE INDEX IF NOT EXISTS rebuild_capture_epoch ON rebuild_capture_item(mission_id,epoch_id,capture_id)",
    "CREATE INDEX IF NOT EXISTS rebuild_capture_epoch_kind ON rebuild_capture_item(mission_id,epoch_id,capture_kind,capture_id)",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_artifact(capture_id TEXT NOT NULL,ordinal INTEGER NOT NULL,"
    "row_json TEXT NOT NULL,coverer_count INTEGER NOT NULL CHECK(coverer_count>=0),"
    "PRIMARY KEY(capture_id,ordinal)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_scope(evidence_id TEXT NOT NULL,revision INTEGER NOT NULL,"
    "mission_id TEXT NOT NULL,capture_id TEXT NOT NULL,ordinal INTEGER NOT NULL,"
    "PRIMARY KEY(evidence_id,revision,mission_id,capture_id,ordinal)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_evidence_head(evidence_id TEXT PRIMARY KEY,revision INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_annotation(annotation_id TEXT PRIMARY KEY,revision INTEGER NOT NULL,scope_json TEXT) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_terminal(epoch_id TEXT PRIMARY KEY,mission_id TEXT NOT NULL,"
    "project_commit INTEGER NOT NULL,event_kind TEXT NOT NULL) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_capture_terminal_boundary ON rebuild_capture_terminal(mission_id,event_kind,project_commit,epoch_id)",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_checkpoint(mission_id TEXT PRIMARY KEY,project_commit INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_capture_affected(capture_id TEXT PRIMARY KEY) WITHOUT ROWID",
)


def _text(value: Any) -> str:
    return canonical_json_bytes(value).decode("utf-8")


def _size(value: str) -> int:
    return len(value.encode("utf-8"))


def _fail(message: str) -> None:
    raise store.WorkspaceIntegrityError(message)


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


class CaptureReplay:
    """Resume after durable work; never commit, publish, or read Capture bodies.

    Canonical Store readers require ``source.row_factory = sqlite3.Row``. The
    caller rolls back the target transaction on any exception (including an
    emitter exception), and rechecks the pinned source before each step.
    """

    def __init__(self, source: sqlite3.Connection, target: sqlite3.Connection,
                 binding: Mapping[str, Any], *, emit_source: Callable[..., Any]):
        if source is target:
            raise ValueError("Capture replay requires distinct source and construction connections")
        self.source, self.target, self.emit_source = source, target, emit_source
        self.binding = json.loads(_text(binding))
        self.project_id = str(binding["source"]["project_id"])
        self.cut = binding["source"]["project_commit"]
        if type(self.cut) is not int or self.cut < 0:
            raise ValueError("Capture replay cut must be a nonnegative integer")
        self._columns: dict[str, tuple[str, ...]] = {}
        self._require_transactions()
        for statement in _DDL:
            target.execute(statement)
        row = target.execute("SELECT version,binding_json FROM rebuild_capture_state WHERE singleton=1").fetchone()
        if row is None:
            target.execute("INSERT INTO rebuild_capture_state VALUES(1,?,?,?)", (
                _VERSION, _text(self.binding), _text({"phase": "journals", "sequence": 0,
                    "pending_commit": None, "last_current": ""}),
            ))
        elif tuple(row) != (_VERSION, _text(self.binding)):
            raise ValueError("Capture replay checkpoint belongs to another request or version")

    def _require_transactions(self) -> None:
        if not self.source.in_transaction or not self.target.in_transaction:
            raise ValueError("Capture replay requires a held source snapshot and target transaction")

    def _require_authentication(self) -> None:
        row = self.target.execute("SELECT binding_json,state_json FROM rebuild_source_state WHERE singleton=1").fetchone()
        if row is None or row[0] != _text(self.binding):
            _fail("Capture replay lost its exact authenticated source binding")
        state = loads_strict_json_object(row[1])
        if not state.get("journal_prefix_complete") or not state.get("source_authentication_complete"):
            raise ValueError("Capture replay requires completed source authentication")

    def _row(self, table: str, primary: Mapping[str, Any], available: int) -> tuple[dict | None, int]:
        # Table and key names come only from closed Store specifications.
        spec = store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable(table)]
        if set(primary) != set(spec.primary_key):
            _fail("Capture replay auxiliary key differs from the Store contract")
        columns = self._columns.get(table)
        if columns is None:
            columns = tuple(str(row[1]) for row in self.source.execute(f"PRAGMA table_info({_quote(table)})"))
            if not columns:
                _fail("Capture replay source table is absent")
            self._columns[table] = columns
        where = " AND ".join(f"{_quote(key)}=?" for key in primary)
        params = tuple(primary.values())
        expression = "+".join(f"coalesce(length(CAST({_quote(key)} AS BLOB)),0)" for key in columns)
        result = self.source.execute(f"SELECT {expression} FROM {_quote(table)} WHERE {where}", params).fetchone()
        if result is None:
            _fail("Capture replay lost an authenticated source row")
        size = int(result[0])
        if size > available:
            return None, size
        cursor = self.source.execute(f"SELECT * FROM {_quote(table)} WHERE {where}", params)
        row = cursor.fetchone()
        return {column[0]: row[index] for index, column in enumerate(cursor.description)}, size

    def _origin(self, table: str, primary: Mapping[str, Any], *, sequence: int | None = None) -> int:
        sql = "SELECT project_commit FROM rebuild_source_auxiliary WHERE table_name=? AND primary_key_json=?"
        params: tuple = (table, _text(primary))
        if sequence is not None:
            sql += " AND sequence_no=?"
            params += (sequence,)
        rows = self.target.execute(sql + " LIMIT 2", params).fetchall()
        if len(rows) != 1:
            _fail("Capture replay dependency has no exact authenticated journal origin")
        return int(rows[0][0])

    def _epoch_bytes(self, epoch: str | None, available: int) -> tuple[tuple | None, int]:
        if epoch is None:
            return (), 0
        ordinals = self.source.execute("SELECT event_ordinal FROM executive_epoch_event "
            "WHERE executive_epoch_id=? ORDER BY event_ordinal LIMIT 4", (epoch,)).fetchall()
        size = 0
        for ordinal in ordinals:
            _row, length = self._row("executive_epoch_event", {
                "executive_epoch_id": epoch, "event_ordinal": ordinal[0]}, available - size)
            size += length
            if size > available:
                return None, size
        chain = store._read_executive_epoch_events_from_connection(self.source, executive_epoch_id=epoch)
        for item in chain:
            if self._origin("executive_epoch_event", {"executive_epoch_id": epoch,
                    "event_ordinal": item["event_ordinal"]}) != int(item["project_commit_no"]):
                _fail("Capture replay Epoch dependency changed its origin")
        return chain, size

    @staticmethod
    def _bound_epoch(chain: tuple, *, mission: str, origin: int, annotation: bool) -> None:
        kinds = tuple(str(item["event_kind"]) for item in chain)
        if (kinds not in {("authorized", "bound"), ("authorized", "bound", "checkpointed"),
                         ("authorized", "bound", "failed_before_checkpoint")}
                or any(str(item["mission_id"]) != mission for item in chain)
                or any(int(a["project_commit_no"]) >= int(b["project_commit_no"]) for a, b in zip(chain, chain[1:]))
                or int(chain[1]["project_commit_no"]) >= origin
                or annotation and len(chain) == 3 and int(chain[2]["project_commit_no"]) <= origin):
            _fail("Capture replay lost its exact then-bound Executive Epoch")

    def _queue(self, stage: int, value: Mapping[str, Any]) -> None:
        self.target.execute("INSERT INTO rebuild_capture_work(stage,payload_json) VALUES(?,?)", (stage, _text(value)))

    def _affected(self, identity: str) -> None:
        self.target.execute("INSERT OR IGNORE INTO rebuild_capture_affected VALUES(?)", (identity,))

    def _coverage(self, scope: tuple | list, delta: int) -> None:
        mission, identity, ordinal = scope
        item = self.target.execute("SELECT mission_id FROM rebuild_capture_item WHERE capture_id=?", (identity,)).fetchone()
        row = self.target.execute("SELECT coverer_count FROM rebuild_capture_artifact WHERE capture_id=? AND ordinal=?",
                                  (identity, ordinal)).fetchone()
        if item is None or item[0] != mission or row is None or int(row[0]) + delta < 0:
            _fail("Capture replay has an invalid exact-artifact coverage delta")
        self.target.execute("UPDATE rebuild_capture_artifact SET coverer_count=coverer_count+? "
                            "WHERE capture_id=? AND ordinal=?", (delta, identity, ordinal))
        self._affected(str(identity))

    def lookup(self, *, mission_id: str, capture_id: str, artifact_ordinal: int) -> int | None:
        row = self.target.execute("SELECT a.coverer_count FROM rebuild_capture_artifact a "
            "JOIN rebuild_capture_item c ON c.capture_id=a.capture_id "
            "WHERE a.capture_id=? AND a.ordinal=? AND c.mission_id=?",
            (capture_id, artifact_ordinal, mission_id)).fetchone()
        return None if row is None else int(row[0])

    def _journal(self, state: dict, available: int) -> tuple[int, int | None]:
        sequence = state["sequence"] + 1
        size_row = self.target.execute("SELECT length(CAST(row_json AS BLOB)) FROM rebuild_source_journal WHERE sequence_no=?",
                                       (sequence,)).fetchone()
        if size_row is None:
            if state["sequence"] != self.cut:
                _fail("Capture replay journal prefix ended before its pinned cut")
            state["phase"] = "current"
            return 0, None
        size = int(size_row[0])
        if size > available:
            return 0, size
        row = self.target.execute("SELECT project_commit,row_json FROM rebuild_source_journal WHERE sequence_no=?", (sequence,)).fetchone()
        commit, journal = int(row[0]), loads_strict_json_object(row[1])
        if commit != sequence or commit > self.cut:
            _fail("Capture replay journal sequence escaped its pinned prefix")
        refs = json.loads(journal["auxiliary_writes_json"])
        captures = [ref for ref in refs if ref["table"] == "raw_capture"]
        artifacts = [ref for ref in refs if ref["table"] == "raw_capture_artifact"]
        if captures or artifacts:
            if (len(captures) != 1 or not artifacts or any(
                    ref["primary_key"]["capture_id"] != captures[0]["primary_key"]["capture_id"]
                    for ref in artifacts)):
                _fail("Capture replay event lacks one complete custody inventory")
            if (journal["command_kind"] != "commit_raw_capture"
                    or refs[-1]["primary_key"].get("capture_id") != captures[0]["primary_key"]["capture_id"]):
                _fail("Capture replay custody has no exact Capture command origin")
        for ref in sorted((ref for ref in refs if ref["table"] in _RELEVANT), key=lambda ref: _RELEVANT[ref["table"]]):
            self._queue(0, {"kind": "auxiliary", "table": ref["table"], "primary": ref["primary_key"], "sequence": sequence})
        for advance in json.loads(journal["evidence_head_advances_json"]):
            self._queue(1, {"kind": "head", "advance": advance, "side": "old", "after": None})
        state.update(sequence=sequence, pending_commit=commit, phase="event")
        return size, None

    def _auxiliary(self, task: dict, commit: int, available: int) -> tuple[int, int | None]:
        table, primary = task["table"], task["primary"]
        row, cost = self._row(table, primary, available)
        if row is None:
            return 0, cost
        if self._origin(table, primary, sequence=task["sequence"]) != commit:
            _fail("Capture replay row escaped its event origin")
        if table in {"raw_capture", "capture_scope_annotation_revision"}:
            epoch = row["executive_epoch_id"] if table == "raw_capture" else row["created_epoch_id"]
            chain, epoch_cost = self._epoch_bytes(epoch, available - cost)
            cost += epoch_cost
            if chain is None:
                return 0, cost
        if table == "raw_capture":
            if row["project_id"] != self.project_id:
                _fail("Capture replay crossed its project")
            if epoch is not None:
                self._bound_epoch(chain, mission=str(row["mission_id"]), origin=commit, annotation=False)
            encoded = _text(row)
            self.target.execute("INSERT INTO rebuild_capture_item(capture_id,mission_id,epoch_id,capture_kind,origin,row_json,material_bytes) "
                "VALUES(?,?,?,?,?,?,?)", (row["capture_id"], row["mission_id"], epoch, row["capture_kind"], commit, encoded, _size(encoded)))
            self._affected(str(row["capture_id"]))
        elif table == "raw_capture_artifact":
            capture = self.target.execute("SELECT origin FROM rebuild_capture_item WHERE capture_id=?", (row["capture_id"],)).fetchone()
            if capture is None or int(capture[0]) != commit:
                _fail("Capture replay artifact is outside its immutable custody event")
            self._origin("blob", {"sha256": row["blob_sha256"]}, sequence=task["sequence"])
            encoded = _text(row)
            self.target.execute("INSERT INTO rebuild_capture_artifact VALUES(?,?,?,0)", (row["capture_id"], row["ordinal"], encoded))
            self.target.execute("UPDATE rebuild_capture_item SET material_bytes=material_bytes+?,artifact_count=artifact_count+1 WHERE capture_id=?",
                                (_size(encoded), row["capture_id"]))
        elif table == "evidence_capture_source":
            evidence, extra = self._row("evidence_item_revision", {"evidence_id": row["evidence_id"], "revision": row["evidence_revision"]}, available - cost)
            cost += extra
            if evidence is None:
                return 0, cost
            self._origin("evidence_item_revision", {"evidence_id": row["evidence_id"], "revision": row["evidence_revision"]})
            # The canonical scope helper takes prepared rows to avoid its historical
            # origin fallback. Here both rows already passed complete source auth.
            prepared = tuple(store._PreparedAuxiliary(store.AuxiliaryTable(name), value, "")
                for name, value in (("evidence_item_revision", evidence), (table, row)))
            scopes = store._capture_coverage_evidence_scopes_from_connection(self.source,
                project_id=self.project_id, evidence_id=str(row["evidence_id"]), revision=int(row["evidence_revision"]), prepared_auxiliary=prepared)
            for mission, identity, ordinal in scopes:
                self.target.execute("INSERT OR IGNORE INTO rebuild_capture_scope VALUES(?,?,?,?,?)",
                    (row["evidence_id"], row["evidence_revision"], mission, identity, ordinal))
        elif table == "capture_scope_annotation_revision":
            capture = self.target.execute("SELECT mission_id,origin FROM rebuild_capture_item WHERE capture_id=?", (row["capture_id"],)).fetchone()
            if capture is None or int(capture[1]) >= commit:
                _fail("Capture annotation lost its exact prior custody")
            self._bound_epoch(chain, mission=str(capture[0]), origin=commit, annotation=True)
            previous = self.target.execute("SELECT revision,scope_json FROM rebuild_capture_annotation WHERE annotation_id=?", (row["annotation_id"],)).fetchone()
            predecessor = row["predecessor_revision"]
            if (None if previous is None else int(previous[0])) != predecessor:
                _fail("Capture annotation replay lost its exact predecessor")
            old = None if previous is None or previous[1] is None else tuple(json.loads(previous[1]))
            new = store._capture_coverage_annotation_scope_from_row(self.source, project_id=self.project_id, row=row)
            if old != new:
                if old is not None:
                    self._coverage(old, -1)
                if new is not None:
                    self._coverage(new, 1)
            self.target.execute("INSERT INTO rebuild_capture_annotation VALUES(?,?,?) ON CONFLICT(annotation_id) "
                "DO UPDATE SET revision=excluded.revision,scope_json=excluded.scope_json",
                (row["annotation_id"], row["revision"], None if new is None else _text(new)))
        elif table == "executive_epoch_event" and row["event_kind"] in {"checkpointed", "failed_before_checkpoint"}:
            if int(row["project_commit_no"]) != commit:
                _fail("Capture terminal origin differs from its event")
            self.target.execute("INSERT INTO rebuild_capture_terminal VALUES(?,?,?,?)",
                (row["executive_epoch_id"], row["mission_id"], commit, row["event_kind"]))
            self._queue(2, {"kind": "epoch", "mission": row["mission_id"], "epoch": row["executive_epoch_id"], "outputs_only": False, "after": ""})
        elif table == "continuation_checkpoint":
            if int(row["project_commit_no"]) != commit:
                _fail("Capture checkpoint origin differs from its event")
            previous = self.target.execute("SELECT project_commit FROM rebuild_capture_checkpoint WHERE mission_id=?", (row["mission_id"],)).fetchone()
            old = None if previous is None else int(previous[0])
            self.target.execute("INSERT INTO rebuild_capture_checkpoint VALUES(?,?) ON CONFLICT(mission_id) "
                "DO UPDATE SET project_commit=excluded.project_commit", (row["mission_id"], commit))
            self._queue(2, {"kind": "origins", "mission": row["mission_id"], "end": commit, "after": [0 if old is None else old, ""], "old": old})
            if old is not None:
                self._queue(2, {"kind": "failed", "mission": row["mission_id"], "end": commit, "old": old, "after": [old, ""]})
        return cost, None

    def _head(self, task: dict, available: int) -> tuple[int, int | None, bool]:
        advance = task["advance"]
        identity = str(advance["evidence_id"])
        old, new = advance["expected_revision"], int(advance["target_revision"])
        head = self.target.execute("SELECT revision FROM rebuild_capture_evidence_head WHERE evidence_id=?", (identity,)).fetchone()
        if (None if head is None else int(head[0])) != old:
            _fail("Capture coverage replay lost its exact Evidence head")
        revision = old if task["side"] == "old" else new
        if revision is not None:
            after = task["after"]
            sql = "SELECT mission_id,capture_id,ordinal FROM rebuild_capture_scope WHERE evidence_id=? AND revision=?"
            params: tuple = (identity, revision)
            if after is not None:
                sql += " AND (mission_id,capture_id,ordinal)>(?,?,?)"
                params += tuple(after)
            scope = self.target.execute(sql + " ORDER BY mission_id,capture_id,ordinal LIMIT 1", params).fetchone()
            if scope is not None:
                scope = tuple(scope)
                size = _size(_text(scope))
                if size > available:
                    return 0, size, False
                other = new if task["side"] == "old" else old
                same = None if other is None else self.target.execute("SELECT 1 FROM rebuild_capture_scope "
                    "WHERE evidence_id=? AND revision=? AND mission_id=? AND capture_id=? AND ordinal=?", (identity, other, *scope)).fetchone()
                if same is None:
                    self._coverage(scope, -1 if task["side"] == "old" else 1)
                task["after"] = list(scope)
                return size, None, False
        if task["side"] == "old":
            task.update(side="new", after=None)
            return 0, None, False
        self.target.execute("INSERT INTO rebuild_capture_evidence_head VALUES(?,?) ON CONFLICT(evidence_id) DO UPDATE SET revision=excluded.revision", (identity, new))
        return 0, None, True

    def _fanout(self, task: dict, available: int) -> tuple[int, int | None, bool]:
        kind = task["kind"]
        if kind == "epoch":
            sql = "SELECT capture_id FROM rebuild_capture_item WHERE mission_id=? AND epoch_id=? AND capture_id>?"
            if task["outputs_only"]:
                sql += " AND capture_kind='output'"
            row = self.target.execute(sql + " ORDER BY capture_id LIMIT 1", (task["mission"], task["epoch"], task["after"])).fetchone()
        elif kind == "origins":
            row = self.target.execute("SELECT origin,capture_id FROM rebuild_capture_item "
                "WHERE mission_id=? AND origin>? AND origin<=? AND (origin,capture_id)>(?,?) ORDER BY origin,capture_id LIMIT 1",
                (task["mission"], 0 if task["old"] is None else task["old"], task["end"], *task["after"])).fetchone()
        else:
            row = self.target.execute("SELECT project_commit,epoch_id FROM rebuild_capture_terminal "
                "WHERE mission_id=? AND project_commit>? AND project_commit<=? AND event_kind='failed_before_checkpoint' "
                "AND (project_commit,epoch_id)>(?,?) ORDER BY project_commit,epoch_id LIMIT 1",
                (task["mission"], task["old"], task["end"], *task["after"])).fetchone()
        if row is None:
            return 0, None, True
        size = _size(_text(tuple(row)))
        if size > available:
            return 0, size, False
        if kind == "failed":
            self._queue(2, {"kind": "epoch", "mission": task["mission"], "epoch": row[1], "outputs_only": True, "after": ""})
        else:
            self._affected(str(row[-1]))
        task["after"] = row[0] if kind == "epoch" else list(row)
        return size, None, False

    def _emit(self, identity: str, commit: int | None, available: int) -> tuple[int, int | None]:
        row = self.target.execute("SELECT material_bytes FROM rebuild_capture_item WHERE capture_id=?", (identity,)).fetchone()
        if row is None:
            _fail("Capture projection event precedes immutable custody")
        size = int(row[0])
        if size > available:
            return 0, size
        cursor = self.target.execute("SELECT * FROM rebuild_capture_item WHERE capture_id=?", (identity,))
        item = dict(zip((column[0] for column in cursor.description), cursor.fetchone()))
        artifacts = [loads_strict_json_object(row[0]) for row in self.target.execute(
            "SELECT row_json FROM rebuild_capture_artifact WHERE capture_id=? ORDER BY ordinal", (identity,))]
        if not artifacts or len(artifacts) != int(item["artifact_count"]):
            _fail("Capture replay lacks its complete immutable artifact inventory")
        payload = store._raw_capture_payload_from_rows(loads_strict_json_object(item["row_json"]), artifacts)
        capture = {**payload["record"], "artifacts": payload["artifacts"]}
        origin = int(item["origin"])
        if commit is None:
            if item["descriptor_json"] is None or item["last_occurrence"] is None:
                _fail("Capture replay current projection lost its last occurrence")
            descriptor = loads_strict_json_object(item["descriptor_json"])
            projections = (capture_owner._root_source(self.project_id, capture, origin, descriptor, int(item["last_occurrence"])),)
        else:
            terminal = self.target.execute("SELECT event_kind,project_commit FROM rebuild_capture_terminal WHERE epoch_id=?", (item["epoch_id"],)).fetchone()
            checkpoint = self.target.execute("SELECT project_commit FROM rebuild_capture_checkpoint WHERE mission_id=?", (item["mission_id"],)).fetchone()
            descriptor = capture_owner._descriptor(capture, origin, coverage=self,
                checkpoint=None if checkpoint is None else {"project_commit_no": int(checkpoint[0])},
                terminal=None if terminal is None else {"event_kind": terminal[0], "project_commit_no": int(terminal[1])})
            if item["descriptor_json"] == _text(descriptor):
                return size, None
            if not item["immutable_emitted"]:
                if origin != commit:
                    _fail("Capture replay failed to emit immutable custody at its origin")
                projections = access.capture_source_projections(project_id=self.project_id, capture=capture,
                    origin_commit=origin, root_descriptor=descriptor, projection_commit=commit)
            else:
                projections = (capture_owner._root_source(self.project_id, capture, origin, descriptor, commit),)
        # Include material and all rendered field/document/descriptor bytes before
        # the first callback; no partially emitted inventory can escape the cursor.
        cost = size + sum(len(canonical_json_bytes({"document": source.document,
            "fields": source.fields, "inventory_metadata": source.inventory_metadata})) for source in projections)
        if cost > available:
            return 0, cost
        for source in projections:
            self.emit_source(source, current=commit is None or "delegated" in source.fields)
        if commit is not None:
            self.target.execute("UPDATE rebuild_capture_item SET descriptor_json=?,last_occurrence=?,immutable_emitted=1 WHERE capture_id=?",
                                (_text(descriptor), commit, identity))
        return cost, None

    def step(self, budget: Mapping[str, Any]) -> dict[str, Any]:
        """Advance admitted units; deadline/stop are cooperative between units.

        Neither option interrupts canonical work inside a row or projection
        group. The caller still owns committing the returned saved boundary.
        """
        self._require_transactions()
        self._require_authentication()
        if set(budget) - {"max_units", "max_bytes", "deadline_monotonic", "stop_requested"}:
            raise ValueError("unknown Capture replay budget field")
        max_units, max_bytes = budget["max_units"], budget["max_bytes"]
        if any(type(value) is not int or value <= 0 for value in (max_units, max_bytes)):
            raise ValueError("Capture replay budgets must be positive integers")
        deadline, stop_requested = budget.get("deadline_monotonic"), budget.get("stop_requested")
        if deadline is not None and (type(deadline) not in (int, float) or not 0 < deadline < float("inf")):
            raise ValueError("deadline_monotonic must be finite and positive")
        if stop_requested is not None and not callable(stop_requested):
            raise ValueError("stop_requested must be callable")
        row = self.target.execute("SELECT state_json FROM rebuild_capture_state WHERE singleton=1").fetchone()
        state = loads_strict_json_object(row[0])
        units = used = 0
        required = None
        stopped = False
        while units < max_units and state["phase"] != "complete":
            if ((deadline is not None and time.monotonic() >= deadline)
                    or (stop_requested is not None and stop_requested())):
                stopped = True
                break
            available = max_bytes - used
            if state["phase"] == "journals":
                cost, required = self._journal(state, available)
            elif state["phase"] == "current":
                row = self.target.execute("SELECT capture_id FROM rebuild_capture_item WHERE capture_id>? ORDER BY capture_id LIMIT 1", (state["last_current"],)).fetchone()
                if row is None:
                    state["phase"] = "complete"
                    cost = 0
                else:
                    cost, required = self._emit(str(row[0]), None, available)
                    if required is None:
                        state["last_current"] = str(row[0])
            else:
                row = self.target.execute("SELECT work_id,length(CAST(payload_json AS BLOB)) FROM rebuild_capture_work ORDER BY stage,work_id LIMIT 1").fetchone()
                if row is not None:
                    task_bytes = int(row[1])
                    if task_bytes > available:
                        cost, required = 0, task_bytes
                    else:
                        encoded = self.target.execute("SELECT payload_json FROM rebuild_capture_work WHERE work_id=?", (row[0],)).fetchone()[0]
                        task = loads_strict_json_object(encoded)
                        if task["kind"] == "auxiliary":
                            cost, required = self._auxiliary(task, int(state["pending_commit"]), available - task_bytes)
                            done = True
                        elif task["kind"] == "head":
                            cost, required, done = self._head(task, available - task_bytes)
                        else:
                            cost, required, done = self._fanout(task, available - task_bytes)
                        if required is None:
                            cost += task_bytes
                            if done:
                                self.target.execute("DELETE FROM rebuild_capture_work WHERE work_id=?", (row[0],))
                            else:
                                self.target.execute("UPDATE rebuild_capture_work SET payload_json=? WHERE work_id=?", (_text(task), row[0]))
                        else:
                            required += task_bytes
                else:
                    affected = self.target.execute("SELECT capture_id FROM rebuild_capture_affected ORDER BY capture_id LIMIT 1").fetchone()
                    if affected is None:
                        state.update(phase="journals", pending_commit=None)
                        cost = 0
                    else:
                        cost, required = self._emit(str(affected[0]), int(state["pending_commit"]), available)
                        if required is None:
                            self.target.execute("DELETE FROM rebuild_capture_affected WHERE capture_id=?", (affected[0],))
            if required is not None:
                break
            units += 1
            used += cost
        self.target.execute("UPDATE rebuild_capture_state SET state_json=? WHERE singleton=1", (_text(state),))
        result = {"complete": state["phase"] == "complete", "phase": "capture_" + state["phase"],
                  "units": units, "bytes": used, "journal_sequence": state["sequence"],
                  "completed_journal_sequence": state["sequence"] - int(state["pending_commit"] is not None),
                  "pending_commit": state["pending_commit"]}
        if required is not None:
            result["required_bytes"] = required
        if stopped:
            result["stopped"] = True
        return result
