"""Independent scientific selection history for the disposable native Store.

This is explicit conversion/qualification work, never save-time history replay.
The source oracle reads authenticated scientific records and journal selections,
not native heads, retained-index metadata or answers at a few chosen endpoints.
Private disk scratch is discarded by the caller; it is not another research DB.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from research_core import owner_content_access as access
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes
from research_core.research_model import deep_thaw


PRESENT = "01" * 32
SQLITE_MAX_INTEGER = (1 << 63) - 1


def _key(parts):
    # Independently encoded published experimental tuple transport, not a call
    # into the candidate engine being checked.
    value = bytearray()
    for part in parts:
        if type(part) is str:
            value.extend(b"s" + part.encode("utf-8").replace(b"\0", b"\0\xff") + b"\0\0")
        elif type(part) is int and part >= 0:
            digits = str(part).encode("ascii")
            value.extend(b"i" + b"\1" * len(digits) + b"\0" + digits)
        else:
            raise AssertionError("temporal audit key has an unsupported component")
    return bytes(value)


def _natural(value):
    return type(value) is int and value >= 0


def _store_integer(value):
    # Scientific Store cuts/revisions are persisted in SQLite INTEGER columns.
    # The isolated native codec can represent wider natural integers, but this
    # Store fixture must refuse them explicitly rather than coerce or narrow.
    return _natural(value) and value <= SQLITE_MAX_INTEGER


class TemporalSourceHistory:
    """One exact held source cut, with complete disk-backed event ordering.

    Typed/annotation creation is also selection under their actual writer
    contract. Evidence creation is not selection: every Evidence head advance
    comes from the authenticated journal, including an unsearchable successor.
    Capture root revisions are projection occurrences, never custody revision 0.
    """

    def __init__(self, database, *, project_id, cut):
        if not _store_integer(cut) or not project_id:
            raise ValueError("temporal history needs an exact project and source cut in the SQLite INTEGER domain")
        self.db, self.project_id, self.cut = database, project_id, cut
        self.built = False
        database.execute("PRAGMA temp_store=FILE")
        database.executescript("""
            CREATE TABLE temporal_sources(
                kind TEXT NOT NULL, identity TEXT NOT NULL, revision INTEGER NOT NULL,
                variant TEXT NOT NULL, owner BLOB NOT NULL, fields BLOB NOT NULL,
                origin INTEGER NOT NULL, current INTEGER NOT NULL,
                PRIMARY KEY(kind,identity,revision,variant)) WITHOUT ROWID;
            CREATE TABLE temporal_selections(
                kind TEXT NOT NULL, identity TEXT NOT NULL, lane TEXT NOT NULL,
                cut INTEGER NOT NULL, revision INTEGER, retired_revision INTEGER,
                PRIMARY KEY(kind,identity,lane,cut)) WITHOUT ROWID;
            CREATE TABLE temporal_events(
                owner_key BLOB NOT NULL, owner BLOB NOT NULL, cut INTEGER NOT NULL,
                revision INTEGER, PRIMARY KEY(owner_key,cut)) WITHOUT ROWID;
            CREATE TABLE temporal_endpoint(owner_key BLOB PRIMARY KEY,revision INTEGER NOT NULL) WITHOUT ROWID;
            CREATE TABLE temporal_expected_endpoint(
                owner_key BLOB NOT NULL,revision INTEGER NOT NULL,
                PRIMARY KEY(owner_key,revision)) WITHOUT ROWID;
        """)

    def _selection(self, kind, identity, lane, cut, revision, retired_revision=None):
        if (not _store_integer(cut)
                or (revision is not None and not _store_integer(revision))
                or (retired_revision is not None and not _store_integer(retired_revision))):
            raise ValueError("temporal source selection is outside the SQLite INTEGER domain")
        if cut > self.cut:
            raise AssertionError("source selection is outside its authenticated horizon")
        old = self.db.execute("SELECT revision,retired_revision FROM temporal_selections "
            "WHERE kind=? AND identity=? AND lane=? AND cut=?", (kind, identity, lane, cut)).fetchone()
        if old is not None and tuple(old) != (revision, retired_revision):
            raise AssertionError("one scientific cut has conflicting owner selections")
        self.db.execute("INSERT OR IGNORE INTO temporal_selections VALUES(?,?,?,?,?,?)",
            (kind, identity, lane, cut, revision, retired_revision))

    def add_source(self, source, *, current=False):
        if not _store_integer(source.revision) or not _store_integer(source.origin_commit):
            raise ValueError("temporal source revision/origin is outside the SQLite INTEGER domain")
        if self.built or source.project_id != self.project_id or source.origin_commit > self.cut:
            raise AssertionError("temporal source differs from its held history")
        for variant, fields in source.fields.items():
            owner = canonical_json_bytes([source.project_id, source.mission_id, variant,
                source.kind, source.identity])
            raw = canonical_json_bytes(deep_thaw(fields))
            key = (source.kind, source.identity, source.revision, variant)
            old = self.db.execute("SELECT owner,fields,origin FROM temporal_sources WHERE "
                "kind=? AND identity=? AND revision=? AND variant=?", key).fetchone()
            if old is not None and tuple(old) != (owner, raw, source.origin_commit):
                raise AssertionError("exact source occurrence changed during temporal derivation")
            self.db.execute("INSERT OR IGNORE INTO temporal_sources VALUES(?,?,?,?,?,?,?,0)",
                (*key, owner, raw, source.origin_commit))
            if current:
                self.db.execute("UPDATE temporal_sources SET current=1 WHERE "
                    "kind=? AND identity=? AND revision=? AND variant=?", key)
            if source.kind != "evidence":
                # Dynamic Capture variants have different revisions/times.
                lane = variant if source.kind in {"capture", "capture-artifact"} else ""
                self._selection(source.kind, source.identity, lane,
                    source.origin_commit, source.revision)

    def add_journals(self, connection, journals):
        """Only accept a chain already authenticated in this exact snapshot."""
        for journal in journals:
            cut = journal.row["project_commit_no"]
            if not _store_integer(cut):
                raise ValueError("temporal journal cut is outside the SQLite INTEGER domain")
            if cut > self.cut:
                continue
            for advance in journal.evidence_head_advances:
                identity, revision = str(advance["evidence_id"]), advance["target_revision"]
                if not _store_integer(revision):
                    raise ValueError("temporal Evidence revision is outside the SQLite INTEGER domain")
                present = self.db.execute("SELECT 1 FROM temporal_sources WHERE kind='evidence' "
                    "AND identity=? AND revision=? LIMIT 1", (identity, revision)).fetchone()
                if present is None:
                    # Missing ordinary projection must be proved unsearchable,
                    # not guessed from absence in the retained source stream.
                    try:
                        access.read_authenticated_source(connection, project_id=self.project_id,
                            reference={"kind": "evidence", "identity": identity,
                                "revision": revision, "payload_sha256": str(advance["target_payload_digest"])},
                            allow_legacy_fallback=True)
                    except access._NotSearchableSource:
                        pass
                    else:
                        raise AssertionError("journal-selected Evidence was omitted from authenticated sources")
                self._selection("evidence", identity, "", cut, revision)
            if str(journal.row["command_kind"]) == store_module._ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND:
                authorization = json.loads(str(journal.row["authorization_json"]))
                for retired in authorization.get("retired_heads", ()):
                    kind, identity = str(retired["kind"]), str(retired["object_id"])
                    if kind in access.PROJECTION_FIELDS["root"] and kind != "capture":
                        self._selection(kind, identity, "", cut, None, retired["revision"])

    def _variants(self, kind, identity, lane, revision):
        if revision is None:
            return {}
        rows = self.db.execute("SELECT variant,owner FROM temporal_sources WHERE kind=? AND identity=? "
            "AND revision=?" + (" AND variant=?" if lane else ""),
            (kind, identity, revision, lane) if lane else (kind, identity, revision))
        return {str(variant): bytes(owner) for variant, owner in rows}

    def build(self):
        if self.built:
            raise AssertionError("temporal source history was already finalized")
        previous_group, previous_revision, prior = None, None, {}
        for kind, identity, lane, cut, revision, retired in self.db.execute(
                "SELECT * FROM temporal_selections ORDER BY kind,identity,lane,cut"):
            group = kind, identity, lane
            if group != previous_group:
                previous_group, previous_revision, prior = group, None, {}
            if retired is not None and retired != previous_revision:
                raise AssertionError("retirement does not name the historically selected revision")
            selected = self._variants(kind, identity, lane, revision)
            if revision is not None and not selected and kind != "evidence":
                raise AssertionError("selected source has no authenticated projection")
            # A scope/variant withdrawal closes the old qualified owner. A new
            # Mission scope is not a revision of the old scope's temporal head.
            changes = {owner: None for owner in prior.values() if owner not in selected.values()}
            changes.update({owner: revision for owner in selected.values()})
            for owner, value in changes.items():
                key = _key(json.loads(owner))
                self.db.execute("INSERT INTO temporal_events VALUES(?,?,?,?)", (key, owner, cut, value))
                self.db.execute("DELETE FROM temporal_endpoint WHERE owner_key=?", (key,))
                if value is not None:
                    self.db.execute("INSERT INTO temporal_endpoint VALUES(?,?)", (key, value))
            previous_revision, prior = revision, selected
        # The source-derived endpoint is also checked against independently
        # authenticated current heads. This is necessary but not our history proof.
        for owner, revision in self.db.execute("SELECT owner,revision FROM temporal_sources WHERE current=1"):
            self.db.execute("INSERT INTO temporal_expected_endpoint VALUES(?,?)", (_key(json.loads(owner)), revision))
        missing = self.db.execute("SELECT owner_key,revision FROM temporal_expected_endpoint "
            "EXCEPT SELECT owner_key,revision FROM temporal_endpoint LIMIT 1").fetchone()
        extra = self.db.execute("SELECT owner_key,revision FROM temporal_endpoint "
            "EXCEPT SELECT owner_key,revision FROM temporal_expected_endpoint LIMIT 1").fetchone()
        if missing is not None or extra is not None:
            raise AssertionError("complete source timeline differs from authenticated current heads")
        self.built = True

    def events(self):
        if not self.built:
            raise AssertionError("temporal source history has not been finalized")
        for owner, cut, revision in self.db.execute(
                "SELECT owner,cut,revision FROM temporal_events ORDER BY cut,owner_key"):
            yield {"cut": cut, "owner": json.loads(owner), "revision": revision}

    def expected_intervals(self):
        """Independent complete head and lexical intervals, including empty cuts."""
        if not self.built:
            raise AssertionError("temporal source history has not been finalized")
        owners = self.db.execute("SELECT DISTINCT owner_key,owner FROM temporal_events ORDER BY owner_key")
        for owner_key, raw in owners:
            owner = json.loads(raw)
            prior, born = {}, {}
            for cut, revision in self.db.execute(
                    "SELECT cut,revision FROM temporal_events WHERE owner_key=? ORDER BY cut", (owner_key,)):
                facts = {}
                if revision is not None:
                    source = self.db.execute("SELECT fields,owner FROM temporal_sources "
                        "WHERE kind=? AND identity=? AND revision=? AND variant=?",
                        (owner[3], owner[4], revision, owner[2])).fetchone()
                    if source is None or bytes(source[1]) != bytes(raw):
                        raise AssertionError("selected temporal source lost exact scope")
                    facts[tuple(["head", *owner[:4]])] = tuple([*owner, revision])
                    for field, text in json.loads(source[0]).items():
                        folded = text.casefold()
                        for width in (1, 2, 3):
                            for offset in range(max(0, len(folded) - width + 1)):
                                facts[("lexical", *owner[:4], field, folded[offset:offset + width])] = PRESENT
                for term in prior.keys() | facts.keys():
                    if prior.get(term) == facts.get(term):
                        continue
                    if term in prior:
                        yield term, owner[4], prior[term], born.pop(term), cut
                    if term in facts:
                        born[term] = cut
                prior = facts
            for term, value in prior.items():
                yield term, owner[4], value, born[term], None


def collect_temporal_history(connection, history, *, progress=None):
    audit = store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get()
    if (not connection.in_transaction or audit is None or audit.connection is not connection
            or audit.project_id != history.project_id):
        raise AssertionError("temporal derivation requires its exact authenticated held source scope")
    count = 0
    for scope in ("retained_history", "current_at_cut"):
        for source in access.iter_authenticated_sources(connection, project_id=history.project_id,
                source_project_commit=history.cut, revision_scope=scope):
            history.add_source(source, current=scope == "current_at_cut")
            count += 1
            if progress is not None and count % 32 == 0:
                progress(audit_sources=count)
    history.add_journals(connection, audit.journals)
    history.build()
    return count


def _export(index, role):
    cursor, previous_cursor_key = None, None
    while True:
        page = index.audit_temporal(role, after=cursor, limit=128)
        yield from page["items"]
        if not page["has_more"]:
            if page["next_after"] is not None:
                raise AssertionError("exhausted temporal export retains a cursor")
            return
        next_cursor = page["next_after"]
        if (not page["items"] or not isinstance(next_cursor, (list, tuple)) or not next_cursor
                or (role == "fragments" and (len(next_cursor) != 2
                    or any(not _natural(part) for part in next_cursor)))):
            raise AssertionError("temporal export failed to advance")
        next_cursor_key = _key(next_cursor)
        if previous_cursor_key is not None and next_cursor_key <= previous_cursor_key:
            raise AssertionError("temporal export failed to advance")
        previous_cursor_key, cursor = next_cursor_key, next_cursor


def _merge_intervals(rows):
    """Coalesce physical splits only for the same term/owner/value and adjacency."""
    previous = None
    for term, owner, value, born, end in rows:
        row = (bytes(term), str(owner), bytes(value), born, end)
        if previous is not None and previous[:2] == row[:2]:
            if previous[4] is None or born < previous[4]:
                raise AssertionError("temporal intervals overlap or repeat")
            if previous[2] == row[2] and previous[4] == born:
                previous = (*previous[:4], end)
                continue
        if previous is not None:
            yield previous
        previous = row
    if previous is not None:
        yield previous


def audit_temporal_history(history, index):
    """Compare every native temporal term, target and logical interval to source."""
    db = history.db
    if index.temporal_info() != {"enabled": True, "project_id": history.project_id, "latest_cut": history.cut}:
        raise AssertionError("native temporal horizon differs from actual Store cut")
    db.executescript("""
        CREATE TABLE temporal_terms(id INTEGER PRIMARY KEY,key BLOB UNIQUE NOT NULL);
        CREATE TABLE temporal_targets(digest TEXT PRIMARY KEY,value BLOB UNIQUE NOT NULL);
        CREATE TABLE temporal_expected_terms(key BLOB PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE temporal_expected_targets(value BLOB PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE temporal_expected(term BLOB,owner TEXT,value BLOB,born INTEGER,end INTEGER);
        CREATE TABLE temporal_actual(term BLOB,owner TEXT,value BLOB,born INTEGER,end INTEGER);
    """)
    for term, owner, value, born, end in history.expected_intervals():
        term_raw, value_raw = canonical_json_bytes(term), canonical_json_bytes(value)
        db.execute("INSERT OR IGNORE INTO temporal_expected_terms VALUES(?)", (term_raw,))
        if term[0] == "head":
            db.execute("INSERT OR IGNORE INTO temporal_expected_targets VALUES(?)", (value_raw,))
        db.execute("INSERT INTO temporal_expected VALUES(?,?,?,?,?)", (term_raw, owner, value_raw, born, end))
    counts = {"terms": 0, "targets": 0, "fragments": 0}
    for item in _export(index, "terms"):
        if set(item) != {"key", "value"} or not _store_integer(item["value"]) or item["value"] == 0:
            raise AssertionError("native temporal term shape differs")
        term = canonical_json_bytes(item["key"])
        if db.execute("SELECT 1 FROM temporal_expected_terms WHERE key=?", (term,)).fetchone() is None:
            raise AssertionError("native temporal term has no scientific source")
        db.execute("INSERT INTO temporal_terms VALUES(?,?)", (item["value"], term))
        counts["terms"] += 1
    for item in _export(index, "targets"):
        if set(item) != {"key", "value"} or not isinstance(item["key"], list) or len(item["key"]) != 1:
            raise AssertionError("native temporal target shape differs")
        digest, value = item["key"][0], canonical_json_bytes(item["value"])
        if hashlib.sha256(_key(item["value"])).hexdigest() != digest:
            raise AssertionError("native temporal target digest differs from its exact identity")
        if db.execute("SELECT 1 FROM temporal_expected_targets WHERE value=?", (value,)).fetchone() is None:
            raise AssertionError("native temporal target has no selected scientific source")
        db.execute("INSERT INTO temporal_targets VALUES(?,?)", (digest, value))
        counts["targets"] += 1
    for role, table in (("terms", "temporal_expected_terms"), ("targets", "temporal_expected_targets")):
        if counts[role] != db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]:
            raise AssertionError("native temporal catalogue omits source history")
    for item in _export(index, "fragments"):
        if set(item) != {"page_id", "term", "owner", "born", "end", "value"}:
            raise AssertionError("native temporal fragment shape differs")
        if (not _natural(item["page_id"]) or not _store_integer(item["born"]) or item["born"] > history.cut
                or (item["end"] is not None and (not _store_integer(item["end"])
                    or not item["born"] < item["end"] <= history.cut))
                or not isinstance(item["owner"], list) or len(item["owner"]) != 1
                or type(item["owner"][0]) is not str):
            raise AssertionError("native temporal fragment scope or interval differs")
        found = db.execute("SELECT key FROM temporal_terms WHERE id=?", (item["term"],)).fetchone()
        if found is None:
            raise AssertionError("native temporal fragment names an absent term")
        term = json.loads(found[0])
        if term[0] == "head":
            target = db.execute("SELECT value FROM temporal_targets WHERE digest=?", (item["value"],)).fetchone()
            if target is None or json.loads(target[0])[:5] != [*term[1:5], item["owner"][0]]:
                raise AssertionError("native temporal head target crosses qualified scope")
            value = bytes(target[0])
        else:
            if term[0] != "lexical" or item["value"] != PRESENT:
                raise AssertionError("native temporal lexical presence is invalid")
            value = canonical_json_bytes(PRESENT)
        db.execute("INSERT INTO temporal_actual VALUES(?,?,?,?,?)",
            (found[0], item["owner"][0], value, item["born"], item["end"]))
        counts["fragments"] += 1
    expected = iter(_merge_intervals(db.execute(
        "SELECT * FROM temporal_expected ORDER BY term,owner,born,end,value")))
    logical = 0
    for actual in _merge_intervals(db.execute("SELECT * FROM temporal_actual ORDER BY term,owner,born,end,value")):
        if next(expected, None) != actual:
            raise AssertionError("native temporal history differs from complete scientific source intervals")
        logical += 1
    if next(expected, None) is not None:
        raise AssertionError("native temporal history omits scientific source intervals")
    return {**counts, "logical_intervals": logical, "complete_source_timeline_checked": True}


def audit_native_temporal_source_relation(store, *, scratch_file: Path, progress=None):
    """Standalone full-history audit; current-source/field audit remains separate."""
    from research_core.native_store_profile import index as native_index
    from rust_store_profile import authenticated_source_scope, graph_audit_snapshot
    from rust_source_relation_audit import store_module_binding
    scratch_file = Path(scratch_file)
    if not scratch_file.is_absolute() or scratch_file.exists() or not scratch_file.parent.is_dir():
        raise ValueError("temporal audit requires a new explicit owned scratch file")
    started = time.perf_counter()
    with (closing(sqlite3.connect(scratch_file)) as db,
          graph_audit_snapshot(store) as connection):
        cut = connection.execute("SELECT current_project_commit FROM workspace_metadata WHERE singleton=1").fetchone()[0]
        history = TemporalSourceHistory(db, project_id=store.project_id, cut=cut)
        with authenticated_source_scope(connection, project_id=store.project_id):
            count = collect_temporal_history(connection, history, progress=progress)
        index = native_index(connection, store_module_binding(connection, store.project_id, cut))
        graph = index.audit_structure()
        if (graph.get("contract") != "rhx.audit.v1" or graph.get("complete_graph") is not True
                or graph.get("source_relation_checked") is not False):
            raise AssertionError("native structural audit has the wrong qualification scope")
        result = audit_temporal_history(history, index)
        db.commit()
    return {**result, "complete_graph": True, "store_cut": cut, "authenticated_sources": count,
        "qualification_wall_seconds": time.perf_counter() - started,
        "qualification_scratch_bytes": scratch_file.stat().st_size}
