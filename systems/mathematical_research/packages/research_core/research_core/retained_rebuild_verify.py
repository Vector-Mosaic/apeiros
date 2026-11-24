"""Independent, restartable semantic checks for a retained native index.

Only authenticated scientific source projections and journal selections may be
fed to this owner.  It never reads construction facts to create expectations.
Its timeline algorithm deliberately differs from the builder: first make the
selection spans, then join each span to source facts, then coalesce adjacency.
An endpoint match is an additional check, not a substitute for history.

The verifier connection is a separate retained workspace, never the sealed
target.  Every public mutation requires the caller's transaction; output and
cursor therefore commit together.  This module does not commit, delete files,
install signals, or claim structural graph qualification from semantic equality.
The execution owner supplies bounded calls, commits, progress and interruption.
"""
from __future__ import annotations

import codecs
from collections.abc import Iterable, Mapping
import hashlib
import json
import sqlite3
import tempfile
import time
from typing import Any

from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .research_model import deep_thaw


VERSION = 2
# A scheduling quantum, not a field/source limit. At most 256 new raw bytes
# are casefolded and expanded into lexical SQL per admitted subpiece; arbitrary
# fields continue from their durable UTF-8 and folded-scalar state.
_INPUT_PREFIX_BYTES = 256
PRESENT = "01" * 32
ROLES = ("occurrences", "heads", "current", "events", "ordinary")
METADATA_FIELDS = (
    "project_id", "mission_id", "kind", "identity", "revision", "payload_digest",
    "origin_commit", "source_origin_commit", "selected_at_commit",
    "retired_at_commit", "inventory_metadata",
)


class VerificationError(ValueError):
    """Safe diagnostics deliberately omit source text and SQL parameters."""


def _fail(message):
    raise VerificationError(message)


def _natural(value):
    # This is a scientific integer, not a physical SQLite row number.
    if type(value) is not int or value < 0:
        _fail("expected an exact nonnegative integer")
    return value


def _key(parts):
    """Independent encoding of the published typed tuple ordering.

    Decimal length precedes digits, so 2 < 10 < 2**100 without int64 coercion.
    NUL escaping preserves UTF-8 lexicographic identity and tuple boundaries.
    """
    result = bytearray()
    for value in parts:
        if type(value) is str:
            result.extend(b"s" + value.encode("utf-8").replace(b"\0", b"\0\xff") + b"\0\0")
        elif type(value) is int and value >= 0:
            digits = str(value).encode("ascii")
            result.extend(b"i" + b"\1" * len(digits) + b"\0" + digits)
        else:
            _fail("unsupported typed tuple component")
    return bytes(result)


def _json(value):
    return canonical_json_bytes(value)


def _load(value):
    return loads_strict_json_bytes(bytes(value))


def _digest(value):
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        _fail("expected a canonical SHA-256 digest")
    return value


def admit_derivation_boundary(connection, stop_before):
    """Read-only invocation admission; never migrate or rewind private work.

    The closed boundary is operational, not part of scientific expectations or
    the stable evaluation binding. It may be requested again at the untouched
    boundary, but not after even one span-expansion unit has been committed.
    """
    if stop_before is None:
        return
    if stop_before != "derive_spans":
        _fail("unsupported verifier derivation boundary")
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rq_state'").fetchone() is not None:
        row = connection.execute("SELECT state FROM rq_state WHERE singleton=1").fetchone()
        if row is None or _load(row[0]).get("phase") not in {"input", "derive"}:
            _fail("qualification has already passed the requested derivation boundary")
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rv_state'").fetchone() is None:
        return  # A fresh verifier has no saved work to cross the boundary.
    row = connection.execute("SELECT version,state FROM rv_state WHERE singleton=1").fetchone()
    if row is None or row[0] != VERSION:
        _fail("derivation boundary requires the current private verifier schema")
    state = _load(row[1])
    if state.get("phase") not in {"input", "derive_relation", "derive_selections", "derive_spans"}:
        _fail("verification has already passed the requested derivation boundary")
    work = connection.execute("SELECT value FROM rv_cursor WHERE name='semantic_work'").fetchone()
    if (work is not None and _load(work[0]).get("span_rows", 0) != 0
            or connection.execute("SELECT 1 FROM rv_interval WHERE side='expected' LIMIT 1").fetchone() is not None):
        _fail("span expansion has already passed the requested derivation boundary")


_DDL = (
    "CREATE TABLE IF NOT EXISTS rv_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
    "version INTEGER NOT NULL,binding BLOB NOT NULL,state BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rv_source(id INTEGER PRIMARY KEY,key BLOB NOT NULL UNIQUE,owner BLOB NOT NULL,"
    "key_json BLOB NOT NULL,kind TEXT NOT NULL,identity TEXT NOT NULL,revision BLOB NOT NULL,"
    "variant TEXT NOT NULL,origin INTEGER NOT NULL,metadata BLOB NOT NULL,"
    "current INTEGER NOT NULL,retained INTEGER NOT NULL,fact_count INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX IF NOT EXISTS rv_source_lookup ON rv_source(kind,identity,revision,variant)",
    "CREATE INDEX IF NOT EXISTS rv_source_owner ON rv_source(owner,key)",
    "CREATE TABLE IF NOT EXISTS rv_field(source INTEGER NOT NULL,name TEXT NOT NULL,"
    "raw_offset INTEGER NOT NULL,folded_offset INTEGER NOT NULL,scalars INTEGER NOT NULL,"
    "pending BLOB NOT NULL,tail TEXT NOT NULL,complete INTEGER NOT NULL,"
    "PRIMARY KEY(source,name)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_text(source INTEGER NOT NULL,name TEXT NOT NULL,"
    "offset INTEGER NOT NULL,body BLOB NOT NULL,PRIMARY KEY(source,name,offset)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_fact(source INTEGER NOT NULL,name TEXT NOT NULL,gram TEXT NOT NULL,width INTEGER NOT NULL,"
    "PRIMARY KEY(source,name,gram)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_position(source INTEGER NOT NULL,name TEXT NOT NULL,gram TEXT NOT NULL,"
    "position INTEGER NOT NULL,PRIMARY KEY(source,name,gram,position)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_expected(role TEXT NOT NULL,key BLOB NOT NULL,"
    "value BLOB NOT NULL,PRIMARY KEY(role,key)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_source_ordinary(source INTEGER NOT NULL,scope TEXT NOT NULL,key BLOB NOT NULL,"
    "value BLOB NOT NULL,PRIMARY KEY(source,scope,key)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_expected_json(key BLOB PRIMARY KEY,body BLOB NOT NULL,sha256 TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_json_check(key BLOB PRIMARY KEY,reference BLOB NOT NULL,offset INTEGER NOT NULL,"
    "checked INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rv_json_pending ON rv_json_check(checked,key)",
    "CREATE TABLE IF NOT EXISTS rv_selection(kind TEXT NOT NULL,identity TEXT NOT NULL,lane TEXT NOT NULL,"
    "cut INTEGER NOT NULL,revision BLOB,retired BLOB,unsearchable INTEGER NOT NULL,"
    "PRIMARY KEY(kind,identity,lane,cut)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_span(id INTEGER PRIMARY KEY,source INTEGER NOT NULL,"
    "born INTEGER NOT NULL,end INTEGER)",
    "CREATE TABLE IF NOT EXISTS rv_term(id INTEGER PRIMARY KEY,key BLOB NOT NULL UNIQUE,kind TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rv_owner(id INTEGER PRIMARY KEY,value TEXT NOT NULL UNIQUE)",
    "CREATE TABLE IF NOT EXISTS rv_value(id INTEGER PRIMARY KEY,value BLOB NOT NULL UNIQUE)",
    "CREATE TABLE IF NOT EXISTS rv_interval(side TEXT NOT NULL,term INTEGER NOT NULL,"
    "owner INTEGER NOT NULL,value INTEGER NOT NULL,born INTEGER NOT NULL,end INTEGER,head INTEGER NOT NULL,"
    "PRIMARY KEY(side,term,owner,born)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rv_interval_value ON rv_interval(side,value) WHERE head=1",
    "CREATE INDEX IF NOT EXISTS rv_interval_endpoint ON rv_interval(side,term,owner,end) WHERE head=1",
    "CREATE TABLE IF NOT EXISTS rv_native_term(id TEXT PRIMARY KEY,term INTEGER NOT NULL UNIQUE) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_native_target(digest TEXT PRIMARY KEY,value INTEGER NOT NULL UNIQUE) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_content(source INTEGER PRIMARY KEY,digest TEXT NOT NULL,"
    "checked INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rv_content_pending ON rv_content(checked,source)",
    "CREATE TABLE IF NOT EXISTS rv_extracted_source(id INTEGER PRIMARY KEY,key_json BLOB NOT NULL,"
    "metadata_sha256 TEXT NOT NULL,current INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rv_native_field(source INTEGER NOT NULL,name TEXT NOT NULL,digest TEXT NOT NULL,"
    "PRIMARY KEY(source,name)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rv_cursor(name TEXT PRIMARY KEY,value BLOB NOT NULL) WITHOUT ROWID",
)


class RetainedVerifier:
    """Durable semantic expectation/observation workspace.

    ``binding`` contains exact ``request_sha256``, ``target_descriptor``,
    ``project_id``, ``source_cut`` and ``target_cut``. The latter distinguishes
    a nonsemantic format-introduction commit from the frozen scientific cut.
    The driver authenticates/seals those external resources;
    matching JSON alone does not authenticate a database.  This owner rejects
    cross-request reuse rather than clearing a checkpoint.

    Input calls are small units.  A field may have arbitrarily many chunks, and
    its lexical continuation lives in SQLite.  Source metadata is a canonical
    authentication unit, not subject to a new scientific size ceiling.
    """

    def __init__(self, connection: sqlite3.Connection, binding: Mapping[str, Any]):
        self.db = connection
        self._transaction()
        if set(binding) != {"request_sha256", "target_descriptor", "project_id", "source_cut", "target_cut"}:
            _fail("verifier binding fields differ")
        _digest(binding["request_sha256"])
        _natural(binding["source_cut"])
        _natural(binding["target_cut"])
        if (type(binding["project_id"]) is not str or not binding["project_id"]
                or binding["target_cut"] < binding["source_cut"]):
            _fail("verifier project or target horizon is invalid")
        if not isinstance(binding["target_descriptor"], Mapping):
            _fail("verifier target descriptor is absent")
        self.binding = _load(_json(binding))
        # A private representation change never migrates or partially rewrites
        # an earlier verifier checkpoint. Refuse it before issuing any new DDL.
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rv_state'").fetchone():
            prior = connection.execute("SELECT version,binding FROM rv_state WHERE singleton=1").fetchone()
            if prior is not None and (prior[0] != VERSION or bytes(prior[1]) != _json(binding)):
                _fail("verifier checkpoint belongs to another request, target or version")
        for statement in _DDL:
            connection.execute(statement)
        row = connection.execute("SELECT version,binding FROM rv_state WHERE singleton=1").fetchone()
        if row is None:
            connection.execute("INSERT INTO rv_state VALUES(1,?,?,?)", (VERSION, _json(binding), _json({
                "phase": "input", "sources": 0, "field_bytes": 0, "units": 0,
                "facts": 0, "positions": 0, "selections": 0, "spans": 0,
                "relation_done": False, "timeline_done": False, "content_done": False,
                "observed_relation_rows": 0, "observed_content_items": 0, "observed_content_bytes": 0,
                "observed_timeline_rows": 0, "compared_intervals": 0, "descriptor_bytes": 0,
            })))
            # Additive diagnostics have their own existing cursor row, saved
            # once per admitted call rather than enlarging every fact's state
            # write. Old workspaces keep absent counters unknown; never scan
            # their corpus or invent a zero prefix to backfill diagnostics.
            self._set_cursor("semantic_work", {
                "max_source_key_bytes": 0,
                "current_only_sources": 0, "relation_sources_complete": 0,
                "relation_fact_visits": 0, "relation_fact_visits_upper_bound": None,
                "selections_complete": 0, "spans_complete": 0, "span_rows": 0,
                "span_rows_upper_bound": 0, "span_rows_total": 0, "expected_normalized_rows": 0,
                "expected_normalized_intervals": 0, "timeline_terms": 0,
                "timeline_targets": 0, "actual_raw_intervals": 0,
                "actual_normalized_rows": 0, "actual_normalized_intervals": 0,
                "endpoint_sources_complete": 0,
            })
        elif row[0] != VERSION or bytes(row[1]) != _json(binding):
            _fail("verifier checkpoint belongs to another request, target or version")

    def _transaction(self):
        if not self.db.in_transaction:
            _fail("verifier requires the caller's durable workspace transaction")

    def _state(self):
        return _load(self.db.execute("SELECT state FROM rv_state WHERE singleton=1").fetchone()[0])

    def _save(self, state):
        self.db.execute("UPDATE rv_state SET state=? WHERE singleton=1", (_json(state),))

    def _cursor(self, name, default=None):
        row = self.db.execute("SELECT value FROM rv_cursor WHERE name=?", (name,)).fetchone()
        return default if row is None else _load(row[0])

    def _set_cursor(self, name, value):
        self.db.execute("INSERT INTO rv_cursor VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                        (name, _json(value)))

    @staticmethod
    def _count_work(work, name, amount=1):
        if work is not None:
            work[name] += amount

    def _input(self):
        self._transaction()
        if self._state()["phase"] != "input":
            _fail("authenticated input is already sealed")

    def _source_id(self, key):
        row = self.db.execute("SELECT id FROM rv_source WHERE key=?", (_key(key),)).fetchone()
        if row is None:
            _fail("field or membership has no authenticated source")
        return row[0]

    def _term_id(self, term, *, create=False):
        raw = _json(term)
        row = self.db.execute("SELECT id FROM rv_term WHERE key=?", (raw,)).fetchone()
        if row is None and create:
            if not isinstance(term, list) or not term or term[0] not in {"head", "lexical"}:
                _fail("temporal term kind is invalid")
            row = (self.db.execute("INSERT INTO rv_term(key,kind) VALUES(?,?)", (raw, term[0])).lastrowid,)
        return None if row is None else row[0]

    def _owner_id(self, owner, *, create=False):
        if type(owner) is not str:
            _fail("temporal owner is not an exact string")
        row = self.db.execute("SELECT id FROM rv_owner WHERE value=?", (owner,)).fetchone()
        if row is None and create:
            row = (self.db.execute("INSERT INTO rv_owner(value) VALUES(?)", (owner,)).lastrowid,)
        return None if row is None else row[0]

    def _value_id(self, value, *, create=False):
        raw = _json(value)
        row = self.db.execute("SELECT id FROM rv_value WHERE value=?", (raw,)).fetchone()
        if row is None and create:
            row = (self.db.execute("INSERT INTO rv_value(value) VALUES(?)", (raw,)).lastrowid,)
        return None if row is None else row[0]

    def _extracted_header(self, source_id):
        row = self.db.execute("SELECT metadata_sha256,current_at_cut FROM rebuild_source_item "
                              "WHERE source_id=?", (source_id,)).fetchone()
        if row is None:
            _fail("independent extractor chunk has no source header")
        prior = self.db.execute("SELECT key_json,metadata_sha256,current FROM rv_extracted_source WHERE id=?", (source_id,)).fetchone()
        if prior is not None and prior[1] != row[0]:
            _fail("independent source header changed after intake")
        if prior is not None and prior[2] == row[1]:
            return _load(prior[0])
        metadata_raw = self.db.execute("SELECT metadata_json FROM rebuild_source_item WHERE source_id=?", (source_id,)).fetchone()[0]
        raw = metadata_raw.encode("utf-8") if isinstance(metadata_raw, str) else bytes(metadata_raw)
        if hashlib.sha256(raw).hexdigest() != row[0]:
            _fail("independent extractor source header digest differs")
        metadata = _load(raw)
        key = self.add_source({name: metadata[name] for name in (*METADATA_FIELDS, "variant")},
                              current=bool(row[1]), retained=True)
        for scope, directory, posting_key, value, member in self.db.execute(
                "SELECT scope,directory_json,posting_key_json,value_json,member FROM rebuild_source_ordinary "
                "WHERE source_id=? ORDER BY scope,directory_json,posting_key_json", (source_id,)):
            if scope not in {"current_at_cut", "retained_history"} or member not in (0, 1):
                _fail("independent extractor ordinary membership scope differs")
            decode = lambda item: _load(item.encode("utf-8") if isinstance(item, str) else item)
            self.add_ordinary(decode(directory), decode(posting_key), decode(value), source_key=key,
                              scope="current" if scope == "current_at_cut" else "retained", selected=bool(member))
        self.db.execute("INSERT INTO rv_extracted_source VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET current=excluded.current",
                        (source_id, _json(key), row[0], row[1]))
        return key

    def consume_extractor_chunk(self, extractor, chunk):
        """Consume one independently extracted queue item in the SAME database.

        The caller then acknowledges this exact queue prefix through the source
        owner's same-transaction sink route. This deliberately cannot consume a
        native builder's prepared facts, runs, positions or interval output.
        """
        self._input()
        if (extractor.target is not self.db
                or extractor.binding["request_sha256"] != self.binding["request_sha256"]
                or extractor.binding["source"]["project_commit"] != self.binding["source_cut"]):
            _fail("independent source extractor is not bound to this verifier transaction")
        if set(chunk) != {"source_id", "field", "segment", "offset", "end", "utf8", "is_last"}:
            _fail("independent extractor chunk shape differs")
        if chunk["end"] != chunk["offset"] + len(chunk["utf8"]):
            _fail("independent extractor chunk length differs")
        key = self._extracted_header(chunk["source_id"])
        field = self.db.execute("SELECT field_name FROM rebuild_source_field WHERE source_id=? AND field_no=?",
                                (chunk["source_id"], chunk["field"])).fetchone()
        if field is None:
            _fail("independent extractor field inventory is absent")
        self.add_field_chunk(key, field[0], offset=chunk["offset"], body=chunk["utf8"], final=chunk["is_last"])

    def input_step(self, extractor, budget, *, prefix_completion=None):
        """Drive a fresh canonical extractor into this independent workspace.

        One call either authenticates/extracts source, consumes a bounded queue
        prefix, or advances final membership intake. It does not secretly do all
        three budgets at once. The driver commits this same SQLite transaction.
        """
        self._input()
        if extractor.target is not self.db or extractor.binding["request_sha256"] != self.binding["request_sha256"]:
            _fail("independent source extractor is not this verifier's owner")
        if not isinstance(budget, Mapping) or not {"max_units", "max_bytes"} <= set(budget):
            _fail("verifier input requires unit and byte budgets")
        if any(type(budget[name]) is not int or budget[name] < 1 for name in ("max_units", "max_bytes")):
            _fail("verifier input requires positive unit and byte budgets")
        if prefix_completion is not None and not callable(prefix_completion):
            _fail("input prefix completion must be callable")
        # Fetch only the original first queue item. A partial lexical prefix
        # never changes that item's identity or acknowledges a synthetic slice.
        queue = extractor.ready_chunks({"max_units": 1, "max_bytes": budget["max_bytes"]})
        if queue["chunks"]:
            return self._input_prefix(extractor, queue["chunks"][0], budget, prefix_completion)
        if queue["required_bytes"]:
            return {**self.progress(), "required_bytes": queue["required_bytes"]}
        if self._cursor("input_chunk") is not None:
            _fail("partial verifier input lost its original queued chunk")
        raw = self.db.execute("SELECT state_json FROM rebuild_source_state WHERE singleton=1").fetchone()[0]
        state = _load(raw.encode("utf-8") if isinstance(raw, str) else raw)
        if state["phase"] == "complete":
            return self.finish_extractor_step(extractor, max_units=budget["max_units"],
                deadline_monotonic=budget.get("deadline_monotonic"), stop_requested=budget.get("stop_requested"))
        result = extractor.step(budget)
        return {**self.progress(), "source_progress": result}

    def _input_prefix(self, extractor, chunk, budget, completion):
        stopped, deadline = budget.get("stop_requested"), budget.get("deadline_monotonic")
        def pending():
            return ((stopped is not None and stopped())
                    or (deadline is not None and time.monotonic() >= deadline))
        def result(size=0, acknowledged=False):
            return {**self.progress(), "input_prefix": True,
                    "input_units": int(acknowledged), "input_bytes": size}
        if pending():
            return result()
        if (extractor.binding["source"]["project_commit"] != self.binding["source_cut"]
                or set(chunk) != {"source_id", "field", "segment", "offset", "end", "utf8", "is_last"}
                or type(chunk["utf8"]) is not bytes or type(chunk["is_last"]) is not bool
                or chunk["end"] != chunk["offset"] + len(chunk["utf8"])
                or len(chunk["utf8"]) > 65536):
            _fail("independent extractor chunk binding differs")
        identity = {key: chunk[key] for key in ("source_id", "field", "segment", "offset", "end", "is_last")}
        identity["sha256"] = hashlib.sha256(chunk["utf8"]).hexdigest()
        prior = self._cursor("input_chunk")
        if prior is not None and prior != identity:
            _fail("partial verifier input differs from its queued chunk")
        # Header authentication retains ordinary deadline interruption. Only
        # lexical work below, after binding/cursor validation, may finish late.
        key = self._extracted_header(chunk["source_id"])
        field = self.db.execute("SELECT field_name FROM rebuild_source_field WHERE source_id=? AND field_no=?",
                                (chunk["source_id"], chunk["field"])).fetchone()
        if field is None:
            _fail("independent extractor field inventory is absent")
        cursor = self.db.execute("SELECT raw_offset,complete FROM rv_field WHERE source=? AND name=?",
                                 (self._source_id(key), field[0])).fetchone()
        offset = cursor[0] if cursor is not None else 0
        if (cursor is not None and cursor[1]) or not chunk["offset"] <= offset <= chunk["end"]:
            _fail("partial verifier field cursor differs from its queued chunk")
        if ((prior is None and offset != chunk["offset"])
                or (prior is not None and not chunk["offset"] < offset < chunk["end"])):
            _fail("partial verifier chunk and field cursor disagree")
        used = 0
        complete = False
        for unit in range(budget["max_units"]):
            # Many bounded pieces may share a transaction, without inheriting
            # admission for the next piece after target/stop. No next source,
            # header, queue item or extraction phase runs under this mask.
            if pending() or used >= budget["max_bytes"]:
                break
            if unit == 0 and completion is not None:
                completion()
            size = min(_INPUT_PREFIX_BYTES, budget["max_bytes"] - used, chunk["end"] - offset)
            end = offset + size
            complete = end == chunk["end"]
            self.add_field_chunk(key, field[0], offset=offset,
                body=chunk["utf8"][offset - chunk["offset"]:end - chunk["offset"]],
                final=chunk["is_last"] and complete)
            self._set_cursor("input_chunk", None if complete else identity)
            used += size
            offset = end
            if complete:
                break
        if complete:
            extractor.acknowledge_consumed([chunk], consumer_reference={
                    "owner": "research_core.retained_verifier.v1", "request_sha256": self.binding["request_sha256"],
                    "last_chunk": {key: chunk[key] for key in ("source_id", "field", "segment", "end")},
                })
        return result(used, complete)

    def finish_extractor_step(self, extractor, *, max_units=128, deadline_monotonic=None, stop_requested=None):
        """Bounded final membership and raw-journal intake after extraction.

        Source authentication/journal-prefix closure must already be complete
        in this independent extraction, and all emitted chunks consumed. Creation
        and actual head selection remain distinct inputs to the interval oracle.
        """
        self._input()
        if extractor.target is not self.db or extractor.binding["request_sha256"] != self.binding["request_sha256"]:
            _fail("independent extractor binding differs")
        row = self.db.execute("SELECT state_json FROM rebuild_source_state WHERE singleton=1").fetchone()
        decode = lambda item: _load(item.encode("utf-8") if isinstance(item, str) else item)
        source_state = decode(row[0]) if row is not None else {}
        if (source_state.get("phase") != "complete" or not source_state.get("journal_prefix_complete")
                or not source_state.get("source_authentication_complete") or not source_state.get("capture_complete")
                or self.db.execute("SELECT 1 FROM rebuild_source_chunk LIMIT 1").fetchone() is not None):
            _fail("independent source extraction or queue consumption is incomplete")
        if type(max_units) is not int or max_units <= 0:
            _fail("source intake budget must be positive")
        cursor = self._cursor("extractor_finish", {"stage": "sources", "after": 0})
        for _ in range(max_units):
            if ((stop_requested is not None and stop_requested())
                    or (deadline_monotonic is not None and time.monotonic() >= deadline_monotonic)):
                break
            stage = cursor["stage"]
            if stage == "sources":
                found = self.db.execute("SELECT source_id FROM rebuild_source_item WHERE source_id>? "
                                        "ORDER BY source_id LIMIT 1", (cursor["after"],)).fetchone()
                if found is None:
                    cursor.update(stage="selections", after=["", "", -1])
                else:
                    self._extracted_header(found[0])
                    cursor["after"] = found[0]
            elif stage == "selections":
                found = self.db.execute("SELECT kind,identity,project_commit,revision,payload_digest FROM rebuild_source_selection "
                                        "WHERE (kind,identity,project_commit)>(?,?,?) ORDER BY kind,identity,project_commit LIMIT 1",
                                        cursor["after"]).fetchone()
                if found is None:
                    cursor.update(stage="capture_selections", after=["", "", "", -1])
                else:
                    kind, identity, cut, revision, digest = found
                    # Exclusion is a positive canonical authentication result,
                    # not a guess from an absent searchable occurrence.
                    excluded = self.db.execute("SELECT payload_digest FROM rebuild_source_exclusion "
                        "WHERE kind=? AND identity=? AND revision=?", (kind, identity, revision)).fetchone()
                    if excluded is not None and digest is not None and excluded[0] != digest:
                        _fail("journal-selected excluded source has a different payload")
                    from .owner_content_projection import PROJECTION_FIELDS
                    if kind in PROJECTION_FIELDS["root"] and kind not in {"capture", "capture-artifact"}:
                        self.add_selection(kind, identity, "", cut, revision, unsearchable=excluded is not None)
                    cursor["after"] = list(found[:3])
            elif stage == "capture_selections":
                found = self.db.execute("SELECT kind,identity,variant,project_commit,revision,source_id "
                    "FROM rebuild_source_capture_selection WHERE (kind,identity,variant,project_commit)>(?,?,?,?) "
                    "ORDER BY kind,identity,variant,project_commit LIMIT 1", cursor["after"]).fetchone()
                if found is None:
                    cursor.update(stage="retirements", after=["", "", -1])
                else:
                    kind, identity, variant, cut, revision, source_id = found
                    key = self._extracted_header(source_id)
                    if kind not in {"capture", "capture-artifact"} or key[2:] != [variant, kind, identity, revision]:
                        _fail("authenticated Capture selection differs from its qualified source")
                    self.add_selection(kind, identity, variant, cut, revision)
                    cursor["after"] = list(found[:4])
            elif stage == "retirements":
                found = self.db.execute("SELECT kind,identity,project_commit,revision FROM rebuild_source_retirement "
                                        "WHERE (kind,identity,project_commit)>(?,?,?) ORDER BY kind,identity,project_commit LIMIT 1",
                                        cursor["after"]).fetchone()
                if found is None:
                    cursor.update(stage="done", after=None)
                else:
                    from .owner_content_projection import PROJECTION_FIELDS
                    if found[0] in PROJECTION_FIELDS["root"] and found[0] not in {"capture", "capture-artifact"}:
                        self.add_selection(found[0], found[1], "", found[2], None, retired_revision=found[3])
                    cursor["after"] = list(found[:3])
            else:
                self._set_cursor("extractor_finish", cursor)
                self.finish_sources()
                return self.progress()
            self._set_cursor("extractor_finish", cursor)
        return self.progress()

    def add_source(self, metadata, *, current=False, retained=True):
        """Admit one independently authenticated projection variant header.

        Returns its typed key.  Fields must subsequently be supplied in exact
        byte-offset chunks.  Multiple source streams may repeat a header only
        with exactly the same qualification; the selection flags are unioned.
        """
        self._input()
        if set(metadata) != {*METADATA_FIELDS, "variant"}:
            _fail("source metadata fields differ from canonical projection")
        for name in ("project_id", "mission_id", "kind", "identity", "variant"):
            if type(metadata[name]) is not str or not metadata[name]:
                _fail("source qualified identity is malformed")
        if metadata["project_id"] != self.binding["project_id"]:
            _fail("source project differs from the frozen verifier binding")
        _natural(metadata["revision"])
        origin = _natural(metadata["origin_commit"])
        if origin > self.binding["source_cut"]:
            _fail("source origin escapes the frozen cut")
        _digest(metadata["payload_digest"])
        if type(current) is not bool or type(retained) is not bool or not (current or retained):
            _fail("source selection flags are invalid")
        key = [metadata[name] for name in ("project_id", "mission_id", "variant", "kind", "identity", "revision")]
        encoded, raw = _key(key), _json(metadata)
        prior = self.db.execute("SELECT metadata,retained FROM rv_source WHERE key=?", (encoded,)).fetchone()
        if prior is not None and bytes(prior[0]) != raw:
            _fail("one exact source occurrence has conflicting qualification")
        self.db.execute("INSERT OR IGNORE INTO rv_source(key,owner,key_json,kind,identity,revision,variant,origin,metadata,current,retained) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
            encoded, _key(key[:5]), _json(key), metadata["kind"], metadata["identity"],
            _json(metadata["revision"]), metadata["variant"], origin, raw, int(current), int(retained)))
        self.db.execute("UPDATE rv_source SET current=MAX(current,?),retained=MAX(retained,?) WHERE key=?",
                        (int(current), int(retained), encoded))
        current_only_delta = int(prior is None and not retained) - int(prior is not None and not prior[1] and retained)
        if current_only_delta or prior is None:
            work = self._cursor("semantic_work")
            if work is not None:
                self._count_work(work, "current_only_sources", current_only_delta)
                if "max_source_key_bytes" in work:
                    # Earned during ordinary authenticated intake, never a
                    # sampled width or a later whole-source census. Older
                    # checkpoints lacking this metric remain unknown.
                    work["max_source_key_bytes"] = max(work["max_source_key_bytes"], len(encoded))
                self._set_cursor("semantic_work", work)
        # Retention/creation is NOT evidence that a source was ever selected.
        # In particular, retained pre-cutover headless Strategy records do not
        # acquire a synthetic genesis lifetime. Canonical authenticated owner
        # and Capture selection events enter through add_selection separately.
        if prior is None:
            state = self._state()
            state["sources"] += 1
            self._save(state)
        return key

    def add_field_chunk(self, source_key, name, *, offset, body, final):
        """Derive lexical expectations with a persisted UTF-8/casefold tail.

        Python's source-side casefold is intentionally independent of the
        native worker's implementation.  Positions count folded Unicode
        scalars, not bytes or the original unexpanded text.
        """
        self._input()
        encoded = self._source_id(source_key)
        if (type(name) is not str or not name or type(body) is not bytes
                or type(final) is not bool):
            _fail("field chunk shape differs")
        if len(body) > 65536:
            _fail("field transport chunk must be split at the 65536-byte unit boundary")
        _natural(offset)
        self.db.execute("INSERT OR IGNORE INTO rv_field VALUES(?,?,0,0,0,X'', '',0)", (encoded, name))
        row = self.db.execute("SELECT raw_offset,folded_offset,scalars,pending,tail,complete "
                              "FROM rv_field WHERE source=? AND name=?", (encoded, name)).fetchone()
        if offset != row[0] or row[5]:
            _fail("field chunk repeats, skips, or follows completion")
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        decoder.setstate((bytes(row[3]), 0))
        try:
            folded = decoder.decode(body, final=final).casefold()
        except UnicodeError:
            # UnicodeDecodeError retains the source bytes; do not make those
            # an accidental operator-visible diagnostic chain.
            raise VerificationError("authenticated field is not exact UTF-8") from None
        pending = decoder.getstate()[0]
        raw = folded.encode("utf-8")
        if raw:
            self.db.execute("INSERT INTO rv_text VALUES(?,?,?,?)", (encoded, name, row[1], raw))
        tail, scalars = row[4], row[2]
        added_facts = added_positions = 0
        for character in folded:
            window = tail + character
            for width in (1, 2, 3):
                if len(window) >= width:
                    gram = window[-width:]
                    added_facts += self.db.execute("INSERT OR IGNORE INTO rv_fact VALUES(?,?,?,?)", (encoded, name, gram, width)).rowcount
                    if width == 3:
                        self.db.execute("INSERT INTO rv_position VALUES(?,?,?,?)", (encoded, name, gram, scalars - 2))
                        added_positions += 1
            tail = window[-2:]
            scalars += 1
        self.db.execute("UPDATE rv_field SET raw_offset=?,folded_offset=?,scalars=?,pending=?,tail=?,complete=? "
                        "WHERE source=? AND name=?", (offset + len(body), row[1] + len(raw), scalars,
                        pending, tail, int(final), encoded, name))
        state = self._state()
        state["field_bytes"] += len(body)
        state["facts"] += added_facts
        state["positions"] += added_positions
        self.db.execute("UPDATE rv_source SET fact_count=fact_count+? WHERE id=?", (added_facts, encoded))
        self._save(state)

    def add_ordinary(self, directory, posting_key, value, *, source_key=None, scope=None, selected=True):
        self._input()
        key = [*directory, *posting_key]
        if selected:
            envelope = value
            metadata = value.get("metadata") if isinstance(value, Mapping) else None
            if isinstance(metadata, Mapping) and "capture_descriptor" in metadata:
                raw = _json(metadata["capture_descriptor"])
                digest = hashlib.sha256(raw).hexdigest()
                prior = self.db.execute("SELECT sha256 FROM rv_expected_json WHERE key=?", (_key(key),)).fetchone()
                if prior is not None and prior[0] != digest:
                    _fail("ordinary membership has conflicting Capture descriptor bytes")
                self.db.execute("INSERT OR IGNORE INTO rv_expected_json VALUES(?,?,?)", (_key(key), raw, digest))
                envelope = {**value, "metadata": {**metadata, "capture_descriptor": None}}
            self._put("ordinary", key, envelope)
        if source_key is not None:
            if scope not in {"current", "retained"}:
                _fail("immutable source ordinary scope is malformed")
            raw = _json(value)
            prior = self.db.execute("SELECT value FROM rv_source_ordinary WHERE source=? AND scope=? AND key=?",
                                   (self._source_id(source_key), scope, _key(key))).fetchone()
            if prior is not None and bytes(prior[0]) != raw:
                _fail("immutable source ordinary memberships conflict")
            self.db.execute("INSERT OR IGNORE INTO rv_source_ordinary VALUES(?,?,?,?)",
                            (self._source_id(source_key), scope, _key(key), raw))

    def add_selection(self, kind, identity, lane, cut, revision, *, retired_revision=None, unsearchable=False):
        """Accept a canonical journal selection, never a builder-derived interval.

        ``unsearchable`` requires positive authentication of an excluded source;
        it must not be inferred from absence in a projected source inventory.
        """
        self._input()
        if any(type(v) is not str for v in (kind, identity, lane)) or not kind or not identity:
            _fail("selection identity is malformed")
        _natural(cut)
        if cut > self.binding["source_cut"]:
            _fail("selection escapes the frozen cut")
        if revision is not None:
            _natural(revision)
        if retired_revision is not None:
            _natural(retired_revision)
        if type(unsearchable) is not bool or unsearchable and (kind != "evidence" or revision is None):
            _fail("unsearchable selection has the wrong scope")
        values = (None if revision is None else _json(revision),
                  None if retired_revision is None else _json(retired_revision), int(unsearchable))
        prior = self.db.execute("SELECT revision,retired,unsearchable FROM rv_selection "
                               "WHERE kind=? AND identity=? AND lane=? AND cut=?", (kind, identity, lane, cut)).fetchone()
        if prior is not None and tuple(prior) != values:
            _fail("one scientific cut has conflicting selections")
        self.db.execute("INSERT OR IGNORE INTO rv_selection VALUES(?,?,?,?,?,?,?)", (kind, identity, lane, cut, *values))
        if prior is None:
            state = self._state()
            state["selections"] += 1
            self._save(state)

    def _put(self, role, key, value):
        encoded, raw = _key(key), _json(value)
        prior = self.db.execute("SELECT value FROM rv_expected WHERE role=? AND key=?", (role, encoded)).fetchone()
        if prior is not None and bytes(prior[0]) != raw:
            _fail("source relation has conflicting duplicate keys")
        self.db.execute("INSERT OR IGNORE INTO rv_expected VALUES(?,?,?)", (role, encoded, raw))

    def finish_sources(self, *, include_timeline=True):
        self._input()
        if type(include_timeline) is not bool:
            _fail("timeline selection must be explicit")
        state = self._state()
        state["include_timeline"] = bool(include_timeline)
        state["phase"] = "derive_relation"
        self._save(state)
        work = self._cursor("semantic_work")
        if work is not None:
            # Each fact is current once and previous for at most the next
            # retained source plus intervening current-only variants. This is
            # a visit bound, not an exact row total or a wall-time estimate.
            work["relation_fact_visits_upper_bound"] = state["facts"] * (2 + work["current_only_sources"])
            self._set_cursor("semantic_work", work)

    def _derive_relation(self, work):
        cursor = self._cursor("relation", {"source": None, "fact": None, "header": False})
        bound = b"" if cursor["source"] is None else _key(cursor["source"])
        row = self.db.execute("SELECT key,key_json,current,retained,id FROM rv_source WHERE key>=? "
                              "ORDER BY key LIMIT 1", (bound,)).fetchone()
        if row is None:
            return False
        key = _load(row[1])
        if cursor["source"] != key:
            cursor = {"source": key, "fact": None, "header": False}
        owner = key[:5]
        if not cursor["header"]:
            if self.db.execute("SELECT 1 FROM rv_field WHERE source=? AND complete=0 LIMIT 1", (row[4],)).fetchone():
                _fail("authenticated source field stream is incomplete")
            if self.db.execute("SELECT 1 FROM rv_field WHERE source=? LIMIT 1", (row[4],)).fetchone() is None:
                _fail("authenticated source lacks its field inventory")
            self._put("occurrences", key, {"current": bool(row[2]), "retained": bool(row[3])})
            if row[2]:
                self._put("heads", owner, {"revision": key[5]})
            cursor["header"] = True
            self._set_cursor("relation", cursor)
            return True
        # Compare sorted source fact sets directly.  This is retained revision
        # ordering, not the scientific selection timeline.
        prior = self.db.execute("SELECT id FROM rv_source WHERE owner=? AND key<? AND retained=1 "
                                "ORDER BY key DESC LIMIT 1", (_key(owner), row[0])).fetchone()
        prior_key = 0 if prior is None else prior[0]
        after = cursor["fact"] or ["", ""]
        candidates = [self.db.execute("SELECT name,gram FROM rv_fact WHERE source=? AND (name,gram)>(?,?) "
                                     "ORDER BY name,gram LIMIT 1", (source, *after)).fetchone()
                      for source in (row[4], prior_key)]
        facts = min((tuple(value) for value in candidates if value is not None), default=None)
        if facts is None:
            self._count_work(work, "relation_sources_complete")
            next_row = self.db.execute("SELECT key_json FROM rv_source WHERE key>? ORDER BY key LIMIT 1", (row[0],)).fetchone()
            if next_row is None:
                return False
            self._set_cursor("relation", {"source": _load(next_row[0]), "fact": None, "header": False})
            return True
        name, gram = facts
        contains = lambda source: self.db.execute("SELECT 1 FROM rv_fact WHERE source=? AND name=? AND gram=?",
                                                  (source, name, gram)).fetchone() is not None
        present, previous = contains(row[4]), contains(prior_key)
        relation_key = [*owner[:4], name, gram, owner[4]]
        if row[2] and present:
            self._put("current", relation_key, True)
        if row[3] and present != previous:
            self._put("events", [*relation_key, key[5]], present)
        cursor["fact"] = [name, gram]
        self._count_work(work, "relation_fact_visits")
        self._set_cursor("relation", cursor)
        return True

    def _derive_selection(self, work):
        after = self._cursor("selection", ["", "", "", -1])
        row = self.db.execute("SELECT kind,identity,lane,cut,revision,retired,unsearchable FROM rv_selection "
                              "WHERE (kind,identity,lane,cut)>(?,?,?,?) ORDER BY kind,identity,lane,cut LIMIT 1", after).fetchone()
        if row is None:
            return False
        kind, identity, lane, cut, revision, retired, unsearchable = row
        prior = self.db.execute("SELECT revision FROM rv_selection WHERE kind=? AND identity=? AND lane=? AND cut<? "
                                "ORDER BY cut DESC LIMIT 1", (kind, identity, lane, cut)).fetchone()
        if retired is not None and (prior is None or prior[0] != retired or revision is not None):
            _fail("retirement differs from the previously selected exact revision")
        following = self.db.execute("SELECT cut FROM rv_selection WHERE kind=? AND identity=? AND lane=? AND cut>? "
                                    "ORDER BY cut LIMIT 1", (kind, identity, lane, cut)).fetchone()
        end = None if following is None else following[0]
        if revision is not None:
            sources = self.db.execute("SELECT id,origin,fact_count FROM rv_source WHERE kind=? AND identity=? AND revision=? "
                                      "AND (?='' OR variant=?) ORDER BY key", (kind, identity, revision, lane, lane)).fetchall()
            if not sources and not unsearchable:
                _fail("selected searchable revision is absent from authenticated source")
            if sources and unsearchable:
                _fail("unsearchable selection also has a searchable projection")
            for source, origin, fact_count in sources:
                if origin > cut:
                    _fail("selection predates its authenticated source origin")
                self.db.execute("INSERT INTO rv_span(source,born,end) VALUES(?,?,?)", (source, cut, end))
                if work is not None:
                    # The canonical extractor supplies its fixed field set.
                    # This indexed source-local metadata sum never scans facts
                    # or intervals. Distinct 1/2/3-grams cannot exceed three
                    # per folded scalar; one additional row carries the head.
                    scalars = self.db.execute("SELECT COALESCE(SUM(scalars),0) FROM rv_field WHERE source=?",
                                              (source,)).fetchone()[0]
                    self._count_work(work, "span_rows_upper_bound", 1 + 3 * scalars)
                    # Exact before span expansion: lexical intake maintains this
                    # source-local count atomically with its fact insertions.
                    self._count_work(work, "span_rows_total", 1 + fact_count)
            state = self._state()
            state["spans"] += len(sources)
            self._save(state)
        self._set_cursor("selection", list(row[:4]))
        self._count_work(work, "selections_complete")
        return True

    def _raw_interval(self, side, term, owner, value, born, end, *, work=None):
        """Admit every raw span and coalesce exactly, in the cursor transaction.

        Exact dictionaries retain scientific identities once; their private IDs
        never inherit a native dictionary's identity or order. Two indexed
        neighbors suffice because committed rows are disjoint and normalized.
        Overlap/repeated starts are checked BEFORE adjacency can erase a raw
        boundary, so a replay inside a previously merged span still fails.
        Arrival order need not be chronological (native pages need not be).
        """
        _natural(born)
        # The nonsemantic introduction extends the serving horizon by one cut.
        # Native physical fragments may split there without creating a new
        # scientific selection. Adjacent equal values normalize back together.
        horizon = self.binding["source_cut" if side == "expected" else "target_cut"]
        if end is not None and (type(end) is not int or end <= born or end > horizon):
            _fail("temporal interval has an invalid end")
        if born > horizon:
            _fail("temporal interval escapes the frozen horizon")
        if side not in {"expected", "actual"}:
            _fail("temporal interval side is invalid")
        term_id = self._term_id(term, create=True)
        owner_id = self._owner_id(owner, create=True)
        value_id = self._value_id(value, create=True)
        prefix = (side, term_id, owner_id)
        prior = self.db.execute("SELECT born,end,value FROM rv_interval WHERE side=? AND term=? AND owner=? "
                                "AND born<=? ORDER BY born DESC LIMIT 1", (*prefix, born)).fetchone()
        following = self.db.execute("SELECT born,end,value FROM rv_interval WHERE side=? AND term=? AND owner=? "
                                    "AND born>? ORDER BY born LIMIT 1", (*prefix, born)).fetchone()
        if prior is not None and (prior[0] == born or prior[1] is None or prior[1] > born):
            _fail("temporal intervals overlap or repeat")
        if following is not None and (end is None or end > following[0]):
            _fail("temporal intervals overlap or repeat")
        delta = 1
        if prior is not None and prior[1] == born and prior[2] == value_id:
            self.db.execute("DELETE FROM rv_interval WHERE side=? AND term=? AND owner=? AND born=?",
                            (*prefix, prior[0]))
            born = prior[0]
            delta -= 1
        if following is not None and end == following[0] and following[2] == value_id:
            self.db.execute("DELETE FROM rv_interval WHERE side=? AND term=? AND owner=? AND born=?",
                            (*prefix, following[0]))
            end = following[1]
            delta -= 1
        self.db.execute("INSERT INTO rv_interval VALUES(?,?,?,?,?,?,?)",
                        (side, term_id, owner_id, value_id, born, end, int(term[0] == "head")))
        self._count_work(work, side + "_normalized_rows")
        self._count_work(work, side + "_normalized_intervals", delta)

    def _derive_span(self, work):
        cursor = self._cursor("span", {"id": 0, "fact": None, "head": False})
        row = self.db.execute("SELECT p.id,p.source,p.born,p.end,s.key_json FROM rv_span p "
                              "JOIN rv_source s ON s.id=p.source WHERE p.id>=? ORDER BY p.id LIMIT 1",
                              (max(1, cursor["id"]),)).fetchone()
        if row is None:
            return False
        number, source, born, end, raw_key = row
        key = _load(raw_key)
        if cursor["id"] != number:
            cursor = {"id": number, "fact": None, "head": False}
        if not cursor["head"]:
            self._raw_interval("expected", ["head", *key[:4]], key[4], key, born, end, work=work)
            self._count_work(work, "span_rows")
            cursor["head"] = True
            self._set_cursor("span", cursor)
            return True
        fact = self.db.execute("SELECT name,gram FROM rv_fact WHERE source=? AND (name,gram)>(?,?) "
                               "ORDER BY name,gram LIMIT 1", (source, *(cursor["fact"] or ["", ""]))).fetchone()
        if fact is None:
            self._count_work(work, "spans_complete")
            self._set_cursor("span", {"id": number + 1, "fact": None, "head": False})
            return self.db.execute("SELECT 1 FROM rv_span WHERE id>? LIMIT 1", (number,)).fetchone() is not None
        self._raw_interval("expected", ["lexical", *key[:4], *fact], key[4], PRESENT, born, end, work=work)
        self._count_work(work, "span_rows")
        cursor["fact"] = list(fact)
        self._set_cursor("span", cursor)
        return True

    def _normalize(self, side, work):
        # Raw spans were individually checked/coalesced at admission. Retain
        # this named transition for progress/continuity, not a second corpus.
        return False

    def derive_step(self, *, max_units=128, deadline_monotonic=None, stop_requested=None, stop_before=None):
        """Checkpointable derivation; each unit is one fact/span/interval row."""
        self._transaction()
        admit_derivation_boundary(self.db, stop_before)
        if type(max_units) is not int or max_units <= 0:
            _fail("derivation budget must be positive")
        state = self._state()
        handlers = {"derive_relation": (self._derive_relation, "derive_selections"),
                    "derive_selections": (self._derive_selection, "derive_spans"),
                    "derive_spans": (self._derive_span, "normalize_expected"),
                    "normalize_expected": (lambda work: self._normalize("expected", work), "observe")}
        work = self._cursor("semantic_work")
        completed = 0
        while state["phase"] in handlers and completed < max_units:
            # Test before the handler, including a successor reached inside
            # this same batch. The exact span denominator is now durable with
            # its selection cursor; no span expansion is admitted here.
            if state["phase"] == stop_before:
                break
            if stop_requested is not None and stop_requested():
                break
            if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                break
            handler, successor = handlers[state["phase"]]
            has_more = handler(work)
            state = self._state()
            if not has_more:
                if state["phase"] == "derive_relation" and not state.get("include_timeline", True):
                    successor = "observe"
                state["phase"] = successor
            completed += 1
            state["units"] += 1
            self._save(state)
        if work is not None:
            self._set_cursor("semantic_work", work)
        return self.progress()

    def progress(self):
        state = self._state()
        semantic_complete = all(state[name] for name in ("relation_done", "timeline_done", "content_done"))
        return {"contract": "research_core.retained_verifier_progress.v1", **state, **(self._cursor("semantic_work") or {}),
                "timeline_phase": self._cursor("observe_timeline", {"stage": "terms"})["stage"],
                "phase": "semantic_complete" if semantic_complete else state["phase"],
                "semantic_complete": semantic_complete,
                "complete_graph": False, "qualification_complete": False}

    def _index(self, index):
        self._transaction()
        if self._state()["phase"] not in {"observe", "semantic_complete"}:
            _fail("source derivation has not reached observation")
        if _json(index.descriptor) != _json(self.binding["target_descriptor"]):
            _fail("native observation belongs to another sealed target")

    @staticmethod
    def _page(page, previous_cursor, *, content_export=False, allow_scanned_records=False):
        shape = {"items", "has_more", "next_after"}
        if (not isinstance(page, Mapping) or set(page) not in (
                shape, shape | {"scanned_records"} if content_export else shape)
                or type(page["items"]) is not list or type(page["has_more"]) is not bool):
            _fail("native export page shape differs")
        scanned = page.get("scanned_records", 0)
        if type(scanned) is not int or not 0 <= scanned <= 1024:
            _fail("native filtered export scan count is invalid")
        if scanned and not allow_scanned_records:
            _fail("native unfiltered export reported filtered scan work")
        if page["has_more"]:
            if ((not page["items"] and not (allow_scanned_records and scanned > 0))
                    or page["next_after"] is None or page["next_after"] == previous_cursor):
                _fail("native export cursor did not advance")
        elif page["next_after"] is not None:
            _fail("exhausted native export retained a continuation")

    def observe_relation_step(self, index, *, limit=128, limit_bytes=65536):
        """Compare one full ordered native relation page with source facts."""
        self._index(index)
        if type(limit_bytes) is not int or not 1 <= limit_bytes <= 65536:
            _fail("descriptor byte budget must be 1..65536")
        state = self._state()
        if state["relation_done"]:
            return self.progress()
        cursor = self._cursor("observe_relation", {"role": 0, "native": None, "key": None})
        if cursor["role"] == len(ROLES):
            copied = self._observe_json_value(index, limit_bytes)
            state["relation_done"] = copied is None
            state["descriptor_bytes"] = state.get("descriptor_bytes", 0) + (copied or 0)
            state["units"] += 1
            self._save(state)
            return self.progress()
        role = ROLES[cursor["role"]]
        page = index.audit_rows(role, after=cursor["native"], limit=limit)
        self._page(page, cursor["native"])
        previous = b"" if cursor["key"] is None else _key(cursor["key"])
        for item in page["items"]:
            if not isinstance(item, Mapping) or set(item) != {"key", "value"}:
                _fail("native relation row shape differs")
            encoded = _key(item["key"])
            if encoded <= previous:
                _fail("native relation rows repeat or are unordered")
            wanted = self.db.execute("SELECT key,value FROM rv_expected WHERE role=? AND key>? ORDER BY key LIMIT 1",
                                     (role, previous)).fetchone()
            if wanted is None or bytes(wanted[0]) != encoded:
                _fail("native relation has an extra or missing source-derived key")
            value = item["value"]
            if role == "occurrences":
                if not isinstance(value, Mapping) or set(value) != {"source", "current", "retained"}:
                    _fail("native occurrence qualification shape differs")
                _digest(value["source"])
                self.db.execute("INSERT INTO rv_content(source,digest) VALUES(?,?)", (self._source_id(item["key"]), value["source"]))
                value = {name: value[name] for name in ("current", "retained")}
            elif role == "ordinary" and self.db.execute("SELECT 1 FROM rv_expected_json WHERE key=?", (encoded,)).fetchone():
                metadata = value.get("metadata") if isinstance(value, Mapping) else None
                reference = metadata.get("capture_descriptor") if isinstance(metadata, Mapping) else None
                if not isinstance(reference, Mapping) or reference.get("type") != "json-value-v2":
                    _fail("native ordinary Capture descriptor lacks its bounded authenticated reference")
                self.db.execute("INSERT INTO rv_json_check VALUES(?,?,0,0)", (encoded, _json(reference)))
                value = {**value, "metadata": {**metadata, "capture_descriptor": None}}
            if _json(value) != bytes(wanted[1]):
                _fail("native relation differs from authenticated source qualification")
            previous, cursor["key"] = encoded, item["key"]
        if not page["has_more"]:
            if self.db.execute("SELECT 1 FROM rv_expected WHERE role=? AND key>? LIMIT 1", (role, previous)).fetchone():
                _fail("native relation ended before all source-derived keys")
            cursor = {"role": cursor["role"] + 1, "native": None, "key": None}
            if cursor["role"] == len(ROLES):
                state["relation_done"] = self.db.execute("SELECT 1 FROM rv_json_check WHERE checked=0 LIMIT 1").fetchone() is None
        else:
            if page["next_after"] != cursor["key"]:
                _fail("native relation continuation differs from its last key")
            cursor["native"] = page["next_after"]
        self._set_cursor("observe_relation", cursor)
        state["units"] += len(page["items"]) + 1
        state["observed_relation_rows"] = state.get("observed_relation_rows", 0) + len(page["items"])
        self._save(state)
        return self.progress()

    def _observe_json_value(self, index, limit_bytes):
        """Compare one authenticated descriptor byte slice, never its SHA alone."""
        pending = self.db.execute(
            "SELECT c.key,c.reference,c.offset,length(e.body),e.sha256 "
            "FROM rv_json_check c JOIN rv_expected_json e ON e.key=c.key "
            "WHERE c.checked=0 ORDER BY c.key LIMIT 1"
        ).fetchone()
        if pending is None:
            return None
        key, raw_reference, offset, total, digest = pending
        reference = _load(raw_reference)
        if (set(reference) != {"type", "utf8_bytes", "sha256", "tree"}
                or reference["type"] != "json-value-v2"
                or type(reference["utf8_bytes"]) is not int
                or reference["utf8_bytes"] != total or reference["sha256"] != digest):
            _fail("native descriptor reference differs from authenticated source bytes")
        page = index.audit_json_value(reference, offset=offset, limit_bytes=limit_bytes)
        if (not isinstance(page, Mapping) or set(page) != {
                "offset", "body_hex", "total_bytes", "sha256", "has_more", "next_offset"}
                or type(page["offset"]) is not int or page["offset"] != offset
                or type(page["total_bytes"]) is not int or page["total_bytes"] != total
                or page["sha256"] != digest or type(page["has_more"]) is not bool
                or type(page["body_hex"]) is not str):
            _fail("native descriptor stream qualification differs")
        try:
            body = bytes.fromhex(page["body_hex"])
        except ValueError:
            _fail("native descriptor stream bytes are malformed")
        end = offset + len(body)
        if not body or len(body) > limit_bytes or end > total:
            _fail("native descriptor stream did not make bounded progress")
        wanted = self.db.execute("SELECT substr(body,?,?) FROM rv_expected_json WHERE key=?",
                                 (offset + 1, len(body), key)).fetchone()[0]
        if body != bytes(wanted):
            _fail("native descriptor stream differs from authenticated source bytes")
        more = end < total
        if (page["has_more"] != more or (more and (type(page["next_offset"]) is not int
                or page["next_offset"] != end)) or (not more and page["next_offset"] is not None)):
            _fail("native descriptor stream ended early or retained an invalid continuation")
        self.db.execute("UPDATE rv_json_check SET offset=?,checked=? WHERE key=?", (end, not more, key))
        return len(body)

    def _temporal_item(self, role, item, *, work=None):
        if role == "terms":
            if set(item) != {"key", "value"} or not _natural(item["value"]):
                _fail("native temporal term shape differs")
            term = self._term_id(item["key"])
            if term is None or self.db.execute("SELECT 1 FROM rv_interval WHERE side='expected' AND term=? LIMIT 1", (term,)).fetchone() is None:
                _fail("native temporal term has no source interval")
            self.db.execute("INSERT INTO rv_native_term VALUES(?,?)", (str(item["value"]), term))
        elif role == "targets":
            if set(item) != {"key", "value"} or type(item["key"]) is not list or len(item["key"]) != 1:
                _fail("native temporal target shape differs")
            digest, target = _digest(item["key"][0]), item["value"]
            if hashlib.sha256(_key(target)).hexdigest() != digest:
                _fail("native temporal target digest differs from canonical occurrence")
            value = self._value_id(target)
            if value is None or self.db.execute("SELECT 1 FROM rv_interval WHERE side='expected' AND head=1 AND value=? LIMIT 1", (value,)).fetchone() is None:
                _fail("native temporal target has no selected source interval")
            self.db.execute("INSERT INTO rv_native_target VALUES(?,?)", (digest, value))
        else:
            if set(item) != {"page_id", "term", "owner", "born", "end", "value"}:
                _fail("native temporal fragment shape differs")
            _natural(item["page_id"])
            _natural(item["term"])
            if type(item["owner"]) is not list or len(item["owner"]) != 1 or type(item["owner"][0]) is not str:
                _fail("native temporal owner shape differs")
            found = self.db.execute("SELECT t.key FROM rv_native_term n JOIN rv_term t ON t.id=n.term WHERE n.id=?", (str(item["term"]),)).fetchone()
            if found is None:
                _fail("native temporal fragment references an absent term")
            term, owner = _load(found[0]), item["owner"][0]
            if term[0] == "head":
                found = self.db.execute("SELECT v.value FROM rv_native_target n JOIN rv_value v ON v.id=n.value WHERE n.digest=?", (item["value"],)).fetchone()
                if found is None:
                    _fail("native temporal head references an absent target")
                value = _load(found[0])
                if value[:5] != [*term[1:5], owner]:
                    _fail("native temporal head target crosses qualified scope")
            elif term[0] == "lexical" and item["value"] == PRESENT:
                value = PRESENT
            else:
                _fail("native temporal value has the wrong kind")
            self._raw_interval("actual", term, owner, value, item["born"], item["end"], work=work)

    def _temporal_fragment_page(self, index, page, previous, limit):
        """Check physical-page handoff and bounded v4 key-major change cursors."""
        def tagged(value):
            return type(value) is list and bool(value) and value[0] == "posting_segments"

        def position(value):
            if (not tagged(value) or len(value) != 4 or type(value[1]) is not int or value[1] <= 0
                    or type(value[2]) is not str or type(value[3]) is not int
                    or not 0 <= value[3] <= self.binding["target_cut"]):
                _fail("temporal posting fragment cursor is malformed")
            return value[1], _key([value[2]]), value[3]

        next_after = page.get("next_after") if isinstance(page, Mapping) else None
        extended = isinstance(page, Mapping) and "scanned_records" in page
        if not (extended or tagged(previous) or tagged(next_after)):
            self._page(page, previous)
            return
        from .native_store import POSTING_SEGMENT_FORMAT_ID
        bridge = getattr(index, "bridge", None)
        profile = index.descriptor.get("projection_profile_digest")
        if (getattr(bridge, "format_id", None) != POSTING_SEGMENT_FORMAT_ID or not profile
                or profile != bridge.profile_digest):
            _fail("temporal posting fragment page belongs to another descriptor profile")
        if not extended:
            self._page(page, previous)
            if (tagged(previous) or next_after != ["posting_segments"]
                    or any(not isinstance(item, Mapping) or type(item.get("page_id")) is not int
                           or item["page_id"] <= 0 for item in page["items"])):
                _fail("invalid boundary between physical and posting fragments")
            return
        self._page(page, previous, content_export=True, allow_scanned_records=True)
        scanned, items = page["scanned_records"], page["items"]
        if (scanned > 128 or len(items) > min(scanned, limit)
                or (previous is not None and not tagged(previous))):
            _fail("temporal posting scan count or predecessor differs")
        prior = None if previous is None or previous == ["posting_segments"] else position(previous)
        last = prior
        for item in items:
            if (not isinstance(item, Mapping) or type(item.get("page_id")) is not int or item["page_id"] != 0
                    or type(item.get("owner")) is not list or len(item["owner"]) != 1):
                _fail("temporal posting export contains a physical or malformed fragment")
            here = position(["posting_segments", item.get("term"), item["owner"][0], item.get("born")])
            if last is not None and here <= last:
                _fail("temporal posting export did not advance in qualified key order")
            last = here
        if page["has_more"]:
            end = position(next_after)
            if ((prior is not None and end <= prior) or (last is not None and end < last)
                    or (scanned == len(items) and end != last)):
                _fail("temporal posting scan did not account for its last change")

    def observe_timeline_step(self, index, *, limit=128, max_units=128,
                              deadline_monotonic=None, stop_requested=None):
        """Export, normalize and compare the complete temporal relation.

        Physical fragmentation may differ. Only adjacent equal-value spans can
        coalesce; duplicate, overlapping, missing or spuriously bridged history
        is rejected. Native dictionary IDs are never scientific identities.
        """
        self._index(index)
        stopped = lambda: ((deadline_monotonic is not None and time.monotonic() >= deadline_monotonic)
                           or (stop_requested is not None and stop_requested()))
        state = self._state()
        if state["timeline_done"] or stopped():
            return self.progress()
        if index.temporal_info() != {"enabled": True, "project_id": self.binding["project_id"],
                                     "latest_cut": self.binding["target_cut"]}:
            _fail("native temporal horizon differs from its exact retained binding")
        cursor = self._cursor("observe_timeline", {"stage": "terms", "native": None, "after": None})
        stage = cursor["stage"]
        work = self._cursor("semantic_work")
        if stage in ("terms", "targets", "fragments"):
            page = index.audit_temporal(stage, after=cursor["native"], limit=limit)
            if stage == "fragments":
                self._temporal_fragment_page(index, page, cursor["native"], limit)
            else:
                self._page(page, cursor["native"])
            for item in page["items"]:
                try:
                    self._temporal_item(stage, item, work=work)
                except sqlite3.IntegrityError as error:
                    raise VerificationError("native temporal export repeats dictionary or interval identity") from error
            if page["has_more"]:
                cursor["native"] = page["next_after"]
            else:
                # Missing dictionaries necessarily omit/reject a referenced
                # interval. The bounded complete interval merge below proves
                # that coverage without a second unbounded anti-join scan.
                cursor.update(stage={"terms": "targets", "targets": "fragments", "fragments": "normalize"}[stage], native=None)
            state["units"] += len(page["items"]) + 1
            state["observed_timeline_rows"] = state.get("observed_timeline_rows", 0) + len(page["items"])
            self._count_work(work, {"terms": "timeline_terms", "targets": "timeline_targets",
                                    "fragments": "actual_raw_intervals"}[stage], len(page["items"]))
        elif stage == "normalize":
            for _ in range(max_units):
                if stopped():
                    break
                state["units"] += 1
                if not self._normalize("actual", work):
                    cursor.update(stage="compare", after=None)
                    break
        elif stage == "compare":
            for _ in range(max_units):
                if stopped():
                    break
                after = cursor["after"]
                suffix = "" if after is None else " AND (term,owner,born)>(?,?,?)"
                args = () if after is None else tuple(after)
                query = "SELECT term,owner,value,born,end FROM rv_interval WHERE side=?" + suffix + " ORDER BY term,owner,born LIMIT 1"
                expected = self.db.execute(query, ("expected", *args)).fetchone()
                actual = self.db.execute(query, ("actual", *args)).fetchone()
                if expected != actual:
                    _fail("complete temporal relation differs from independent scientific spans")
                state["units"] += 1
                if expected is None:
                    cursor["stage"] = "endpoint"
                    break
                state["compared_intervals"] = state.get("compared_intervals", 0) + 1
                cursor["after"] = [expected[0], expected[1], expected[3]]
        elif stage == "endpoint":
            # This separate anti-join is indexed by the owner/source relation.
            # It validates extraction selection semantics, not just candidate
            # agreement with an accidentally incomplete expected timeline.
            last = self._cursor("endpoint", None)
            encoded = b"" if last is None else _key(last)
            row = self.db.execute("SELECT key_json,current FROM rv_source WHERE key>? ORDER BY key LIMIT 1", (encoded,)).fetchone()
            if row is None:
                state["timeline_done"] = True
                cursor["stage"] = "done"
            else:
                key = _load(row[0])
                selected = self.db.execute("SELECT v.value FROM rv_interval i JOIN rv_value v ON v.id=i.value "
                                          "WHERE i.side='expected' AND i.head=1 AND i.term=? "
                                          "AND i.owner=? AND i.end IS NULL",
                                          (self._term_id(["head", *key[:4]]), self._owner_id(key[4]))).fetchone()
                current = selected is not None and bytes(selected[0]) == _json(key)
                if bool(row[1]) != current:
                    _fail("source-derived timeline endpoint differs from authenticated current selection")
                self._set_cursor("endpoint", key)
                self._count_work(work, "endpoint_sources_complete")
            state["units"] += 1
        self._set_cursor("observe_timeline", cursor)
        if work is not None:
            self._set_cursor("semantic_work", work)
        self._save(state)
        return self.progress()

    def _text_slice(self, source, field, offset, length):
        """At most one export page, across any number of smaller source chunks."""
        output = bytearray()
        while len(output) < length:
            row = self.db.execute("SELECT offset,body FROM rv_text WHERE source=? AND name=? AND offset<=? "
                                  "ORDER BY offset DESC LIMIT 1", (source, field, offset)).fetchone()
            if row is None or offset >= row[0] + len(row[1]):
                break
            piece = bytes(row[1])[offset - row[0]:offset - row[0] + length - len(output)]
            output.extend(piece)
            offset += len(piece)
        return bytes(output)

    def observe_content_step(self, index, *, limit_bytes=65536):
        """Compare one native source/field export page without a whole block.

        ``audit_content`` is the native immutable-block reader's closed export;
        it authenticates its source/directory/chunk closure.  Cursor tokens remain
        opaque here.  Independently persisted logical offsets/order check that a
        reader cannot omit, repeat or reorder rows by advancing its own token.
        """
        self._index(index)
        if type(limit_bytes) is not int or not 4 <= limit_bytes <= 65536:
            _fail("content export byte budget must be 4..65536")
        state = self._state()
        if state["content_done"]:
            return self.progress()
        if not state["relation_done"]:
            _fail("complete occurrence relation must precede content qualification")
        row = self.db.execute("SELECT c.source,c.digest,length(s.metadata) FROM rv_content c JOIN rv_source s ON s.id=c.source "
                              "WHERE c.checked=0 ORDER BY c.source LIMIT 1").fetchone()
        if row is None:
            state["content_done"] = True
            self._save(state)
            return self.progress()
        source, digest, metadata_length = row[0], row[1], row[2]
        cursor = self._cursor("content", {"source": source, "kind": "metadata", "field": None,
                                         "native": None, "offset": 0, "scalars": 0, "key": None})
        if cursor["source"] != source:
            _fail("content checkpoint belongs to another occurrence")
        kind, field = cursor["kind"], cursor["field"]
        page = index.audit_content(source=digest, kind=kind, field=field, after=cursor["native"], limit_bytes=limit_bytes)
        self._page(page, cursor["native"], content_export=True,
                   allow_scanned_records=kind in {"short_grams", "positions"})
        for item in page["items"]:
            if kind in {"metadata", "text"}:
                shape = {"offset", "body_hex"} | ({"scalar_offset"} if kind == "text" else set())
                if set(item) != shape or item["offset"] != cursor["offset"] or type(item["body_hex"]) is not str:
                    _fail("native content byte stream shape or offset differs")
                try:
                    chunk = bytes.fromhex(item["body_hex"])
                except ValueError as error:
                    raise VerificationError("native content byte stream is malformed") from error
                if not chunk or len(chunk) > limit_bytes:
                    _fail("native content byte stream failed its bounded advancement")
                expected = (bytes(self.db.execute("SELECT substr(metadata,?,?) FROM rv_source WHERE id=?",
                            (cursor["offset"] + 1, len(chunk), source)).fetchone()[0]) if kind == "metadata"
                            else self._text_slice(source, field, cursor["offset"], len(chunk)))
                if chunk != expected:
                    _fail("native source metadata or folded text differs from authenticated source")
                if kind == "text":
                    if item["scalar_offset"] != cursor["scalars"]:
                        _fail("native field scalar offset differs")
                    try:
                        cursor["scalars"] += len(chunk.decode("utf-8"))
                    except UnicodeError:
                        raise VerificationError("native text chunk splits UTF-8 or contains invalid text") from None
                cursor["offset"] += len(chunk)
                state["observed_content_bytes"] = state.get("observed_content_bytes", 0) + len(chunk)
            elif kind == "fields":
                if set(item) != {"name", "digest"} or type(item["name"]) is not str:
                    _fail("native source field directory shape differs")
                _digest(item["digest"])
                expected = self.db.execute("SELECT name FROM rv_field WHERE source=? AND name>? ORDER BY name LIMIT 1",
                                           (source, cursor["key"] or "")).fetchone()
                if expected is None or item["name"] != expected[0]:
                    _fail("native source field inventory has an extra or missing field")
                self.db.execute("INSERT INTO rv_native_field VALUES(?,?,?)", (source, item["name"], item["digest"]))
                cursor["key"] = item["name"]
            elif kind.startswith("ordinary_"):
                if set(item) != {"directory", "key", "offset", "body_hex"}:
                    _fail("native source ordinary membership shape differs")
                logical_key = [*item["directory"], *item["key"]]
                encoded = _key(logical_key)
                previous = b"" if cursor["key"] is None else _key(cursor["key"])
                expected = self.db.execute("SELECT key,length(value) FROM rv_source_ordinary WHERE source=? AND scope=? "
                    "AND key>? ORDER BY key LIMIT 1", (source, kind.removeprefix("ordinary_"), previous)).fetchone()
                if expected is None or bytes(expected[0]) != encoded or item["offset"] != cursor["offset"]:
                    _fail("native source immutable ordinary membership differs")
                try:
                    chunk = bytes.fromhex(item["body_hex"])
                except (TypeError, ValueError) as error:
                    raise VerificationError("native ordinary value byte stream is malformed") from error
                if not chunk or len(chunk) > limit_bytes:
                    _fail("native ordinary value byte stream failed bounded advancement")
                wanted = self.db.execute("SELECT substr(value,?,?) FROM rv_source_ordinary "
                    "WHERE source=? AND scope=? AND key=?", (cursor["offset"] + 1, len(chunk), source,
                    kind.removeprefix("ordinary_"), encoded)).fetchone()[0]
                if bytes(wanted) != chunk:
                    _fail("native immutable ordinary value differs from authenticated source")
                cursor["offset"] += len(chunk)
                state["observed_content_bytes"] = state.get("observed_content_bytes", 0) + len(chunk)
                if cursor["offset"] == expected[1]:
                    cursor["key"], cursor["offset"] = logical_key, 0
            else:
                if kind == "short_grams":
                    if set(item) != {"gram"} or type(item["gram"]) is not str:
                        _fail("native short-gram shape differs")
                    expected = self.db.execute("SELECT gram FROM rv_fact WHERE source=? AND name=? AND width<3 "
                        "AND gram>? ORDER BY gram LIMIT 1", (source, field, cursor["key"] or "")).fetchone()
                    observed = (item["gram"],)
                else:
                    if set(item) != {"gram", "position"} or type(item["gram"]) is not str:
                        _fail("native trigram position shape differs")
                    _natural(item["position"])
                    expected = self.db.execute("SELECT gram,position FROM rv_position WHERE source=? AND name=? "
                        "AND (gram,position)>(?,?) ORDER BY gram,position LIMIT 1",
                        (source, field, *(cursor["key"] or ["", -1]))).fetchone()
                    observed = (item["gram"], item["position"])
                if expected is None or tuple(expected) != observed:
                    _fail("native field gram membership or position differs from source text")
                cursor["key"] = observed[0] if kind == "short_grams" else list(observed)
        if page["has_more"]:
            cursor["native"] = page["next_after"]
        else:
            self._finish_content_page(source, metadata_length, cursor)
        self._set_cursor("content", cursor)
        state["units"] += max(len(page["items"]), page.get("scanned_records", 0)) + 1
        state["observed_content_items"] = state.get("observed_content_items", 0) + len(page["items"])
        self._save(state)
        return self.progress()

    def _finish_content_page(self, source, metadata_length, cursor):
        kind, field = cursor["kind"], cursor["field"]
        if kind == "metadata" and cursor["offset"] != metadata_length:
            _fail("native source metadata stream ended early")
        if kind == "fields" and self.db.execute("SELECT 1 FROM rv_field WHERE source=? AND name>? LIMIT 1",
                                                (source, cursor["key"] or "")).fetchone():
            _fail("native source field directory ended early")
        if kind == "text":
            expected = self.db.execute("SELECT folded_offset,scalars FROM rv_field WHERE source=? AND name=?", (source, field)).fetchone()
            if tuple(expected) != (cursor["offset"], cursor["scalars"]):
                _fail("native folded field ended early")
        if kind == "short_grams" and self.db.execute("SELECT 1 FROM rv_fact WHERE source=? AND name=? "
                "AND width<3 AND gram>? LIMIT 1", (source, field, cursor["key"] or "")).fetchone():
            _fail("native field omitted a short gram")
        if kind == "positions" and self.db.execute("SELECT 1 FROM rv_position WHERE source=? AND name=? "
                "AND (gram,position)>(?,?) LIMIT 1", (source, field, *(cursor["key"] or ["", -1]))).fetchone():
            _fail("native field omitted a trigram occurrence")
        if kind.startswith("ordinary_"):
            if cursor["offset"]:
                _fail("native source ordinary value stream ended early")
            previous = b"" if cursor["key"] is None else _key(cursor["key"])
            if self.db.execute("SELECT 1 FROM rv_source_ordinary WHERE source=? AND scope=? AND key>? LIMIT 1",
                               (source, kind.removeprefix("ordinary_"), previous)).fetchone():
                _fail("native source ordinary membership stream ended early")
        successor = {"metadata": "ordinary_current", "ordinary_current": "ordinary_retained",
                     "ordinary_retained": "fields", "fields": "text", "text": "short_grams",
                     "short_grams": "positions", "positions": "text"}[kind]
        if kind in {"fields", "positions"}:
            next_field = self.db.execute("SELECT name FROM rv_field WHERE source=? AND name>? ORDER BY name LIMIT 1",
                                         (source, field or "")).fetchone()
            if next_field is None:
                self.db.execute("UPDATE rv_content SET checked=1 WHERE source=?", (source,))
                next_source = self.db.execute("SELECT source FROM rv_content WHERE checked=0 ORDER BY source LIMIT 1").fetchone()
                cursor.update(source=None if next_source is None else next_source[0], kind="metadata", field=None,
                              native=None, offset=0, scalars=0, key=None)
                return
            field = next_field[0]
        cursor.update(kind=successor, field=field, native=None, offset=0, scalars=0, key=None)


def _projection_metadata(source, variant):
    return {**{name: deep_thaw(getattr(source, name)) for name in METADATA_FIELDS}, "variant": variant}


def _feed_projection(verifier, scope, source):
    """Adapter for the ordinary Store's already authenticated source stream.

    The upstream canonical projector supplies a source object. This adapter
    adds no whole-field encoding/casefold copy; each new allocation is chunked.
    Canonical authentication itself remains with that existing upstream owner.
    """
    from .owner_content_access import source_descriptor_entries
    if scope not in {"current_at_cut", "retained_history"}:
        _fail("ordinary source audit received an unsupported scope")
    presence_variant = "root" if "root" in source.fields else sorted(source.fields)[0]
    for variant, fields in source.fields.items():
        key = verifier.add_source(_projection_metadata(source, variant),
                                  current=scope == "current_at_cut", retained=scope == "retained_history")
        for short, selected_scope in (("current", "current_at_cut"), ("retained", "retained_history")):
            for directory, posting in source_descriptor_entries(source, selected_scope):
                include = (directory[0] == "current_field_presence" and variant == presence_variant
                           or directory[0] != "current_field_presence" and directory[4] == variant)
                if include:
                    verifier.add_ordinary(list(directory), list(posting.key), deep_thaw(posting.to_mapping()),
                                          source_key=key, scope=short, selected=selected_scope == scope)
        for name, text in fields.items():
            existing = verifier.db.execute("SELECT complete,folded_offset FROM rv_field WHERE source=? AND name=?",
                                           (verifier._source_id(key), name)).fetchone()
            if existing is not None:
                if not existing[0]:
                    _fail("ordinary source audit repeated an unfinished field")
                offset = 0
                for start in range(0, len(text), 16384):
                    folded = text[start:start + 16384].casefold().encode("utf-8")
                    if verifier._text_slice(verifier._source_id(key), name, offset, len(folded)) != folded:
                        _fail("repeated source occurrence has different projected text")
                    offset += len(folded)
                if offset != existing[1]:
                    _fail("repeated source occurrence has different field length")
                continue
            offset = 0
            if not text:
                verifier.add_field_chunk(key, name, offset=0, body=b"", final=True)
            for start in range(0, len(text), 16384):
                raw = text[start:start + 16384].encode("utf-8")
                verifier.add_field_chunk(key, name, offset=offset, body=raw, final=start + 16384 >= len(text))
                offset += len(raw)


def audit_sources(index, sources: Iterable, *, workspace_connection=None):
    """Ordinary complete Store relation audit; not the retained job route.

    It uses the existing full-audit lifetime: a private temporary disk spool and
    the caller's already authenticated held source/target view.  No resume or
    runtime bound is claimed for this synchronous compatibility owner. Retained
    qualification must instead supply a retained verifier workspace and call
    the bounded methods directly; it must not wrap this function as one unit.
    """
    del workspace_connection  # The caller's scientific DB is never our scratch.
    descriptor = deep_thaw(index.descriptor)
    row = index.connection.execute("SELECT project_id,current_project_commit FROM workspace_metadata WHERE singleton=1").fetchone()
    if row is None:
        _fail("ordinary native audit has no held Store cut")
    project_id, cut = row
    binding = {"request_sha256": hashlib.sha256(_json({"descriptor": descriptor, "cut": cut})).hexdigest(),
               "target_descriptor": descriptor, "source_cut": cut, "project_id": project_id, "target_cut": cut}
    # This spool is not a rebuilt target or replacement for scientific recovery
    # coverage. The full-audit owner already discards its derivable scratch.
    with tempfile.TemporaryDirectory(prefix="rh-native-source-audit-") as directory:
        db = sqlite3.connect(directory + "/expected.sqlite", isolation_level=None)
        try:
            db.execute("PRAGMA temp_store=FILE")
            db.execute("BEGIN")
            verifier = RetainedVerifier(db, binding)
            for scope, source in sources:
                _feed_projection(verifier, scope, source)
            verifier.finish_sources(include_timeline=False)
            while verifier.progress()["phase"] != "observe":
                verifier.derive_step()
            from .retained_rebuild_graph_verify import GraphVerificationError, RetainedGraphVerifier
            try:
                graph = RetainedGraphVerifier(db, {name: binding[name] for name in (
                    "request_sha256", "target_descriptor", "project_id", "target_cut")})
                while not graph.progress()["complete_graph"]:
                    # Use the existing bounded row batch. The default single
                    # unit is a caller checkpoint primitive, not a full-audit
                    # batch: it decodes a native temporal page for every row.
                    graph.step(index, max_units=128, limit=128)
            except GraphVerificationError as error:
                raise VerificationError(str(error)) from None
            while not verifier.progress()["relation_done"]:
                verifier.observe_relation_step(index)
            while not verifier.progress()["content_done"]:
                verifier.observe_content_step(index)
            return verifier.progress()["sources"]
        finally:
            db.close()
