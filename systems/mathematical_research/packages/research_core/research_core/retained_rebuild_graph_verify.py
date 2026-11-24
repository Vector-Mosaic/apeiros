"""Durable whole-graph accounting over bounded authenticated native probes.

The native codec authenticates each physical object and its local invariants.
This owner proves the properties a local probe cannot: exhaustive reachability,
reference multiplicity, allocation inventory, temporal incoming coverage and
role-dependent density. Scientific source equality is a separate qualification.

The caller holds one immutable target and a separate retained SQLite workspace.
Every step requires its transaction: newly checked facts and the successor
cursor commit together. No method commits, removes files or mutates the target.
"""
from __future__ import annotations

from collections.abc import Mapping
import sqlite3
import time

from .native_store import POSTING_SEGMENT_FORMAT_ID
from .json_support import canonical_json_bytes, loads_strict_json_bytes


CONTRACT = "rhx.graph-probe.v1"
OPEN_END = (1 << 64) - 1
PRESENT = "01" * 32
ROLES = frozenset(("current", "events", "heads", "occurrences", "ordinary",
    "temporal_directory", "temporal_roots", "terms", "owner_keys", "targets",
    "owner_by_digest", "owner_by_id", "target_by_digest", "target_by_id", "term_by_id"))


POSTING_ROLES = ("current", "events", "temporal")


def _posting_root_name(role):
    if type(role) is not str:
        _fail("posting root role is missing")
    parts = role.split("_")
    if (len(parts) != 3 or parts[0] != "posting" or parts[1] not in POSTING_ROLES
            or not 1 <= len(parts[2]) <= 19 or not parts[2].isascii() or not parts[2].isdecimal()
            or len(parts[2]) > 1 and parts[2][0] == "0"):
        _fail("posting root has an invalid group or ordinal")
    return POSTING_ROLES.index(parts[1]), int(parts[2])


class GraphVerificationError(ValueError):
    """Content-free diagnostics for an invalid graph or checkpoint."""


def _fail(message):
    raise GraphVerificationError(message)


def _nat(value, *, positive=False):
    if type(value) is not int or value < int(positive):
        _fail("graph integer is outside its exact natural domain")
    return value


def _digest(value):
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        _fail("graph digest is not canonical SHA-256")
    return value


def _raw(value):
    return canonical_json_bytes(value)


def _load(value):
    return loads_strict_json_bytes(bytes(value))


def _time(value):
    _nat(value)
    if value > OPEN_END:
        _fail("graph time exceeds the native time domain")
    return value.to_bytes(8, "big")


def _number(value):
    return int.from_bytes(value, "big")


def _key(parts):
    out = bytearray()
    for part in parts:
        if type(part) is str:
            out.extend(b"s" + part.encode("utf-8").replace(b"\0", b"\0\xff") + b"\0\0")
        elif type(part) is int and part >= 0:
            digits = str(part).encode("ascii")
            out.extend(b"i" + b"\1" * len(digits) + b"\0" + digits)
        else:
            _fail("graph logical key has an unsupported typed component")
    return bytes(out)


_DDL = (
    "CREATE TABLE IF NOT EXISTS rgv_state(id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL,binding BLOB NOT NULL,state BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rgv_object(key TEXT PRIMARY KEY,priority INTEGER NOT NULL,request BLOB NOT NULL,expected BLOB NOT NULL,incoming INTEGER NOT NULL,cursor INTEGER NOT NULL DEFAULT 0,total INTEGER,node BLOB,done INTEGER NOT NULL DEFAULT 0,body_seen INTEGER NOT NULL DEFAULT 0,refs_seen INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rgv_pending ON rgv_object(done,priority,key)",
    "CREATE TABLE IF NOT EXISTS rgv_domain(role TEXT PRIMARY KEY,expected INTEGER NOT NULL,seen INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_temporal(id INTEGER PRIMARY KEY,height INTEGER NOT NULL,lo BLOB NOT NULL,hi BLOB NOT NULL,born BLOB NOT NULL,end BLOB NOT NULL,q INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rgv_epoch(page INTEGER NOT NULL,born BLOB NOT NULL,end BLOB NOT NULL,live INTEGER NOT NULL,branch INTEGER NOT NULL,PRIMARY KEY(page,born)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_incoming(serial INTEGER PRIMARY KEY,child INTEGER NOT NULL,born BLOB NOT NULL,end BLOB NOT NULL,root INTEGER NOT NULL,height INTEGER,lo BLOB NOT NULL,hi BLOB NOT NULL)",
    "CREATE INDEX IF NOT EXISTS rgv_incoming_order ON rgv_incoming(child,born,end,serial)",
    "CREATE TABLE IF NOT EXISTS rgv_roots(cut BLOB PRIMARY KEY,child INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_head(side TEXT NOT NULL,owner BLOB NOT NULL,revision BLOB NOT NULL,PRIMARY KEY(side,owner)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_posting_mutation(role TEXT NOT NULL,key BLOB NOT NULL,cut BLOB NOT NULL,value BLOB NOT NULL,PRIMARY KEY(role,key,cut)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_posting_current(key BLOB PRIMARY KEY,owner BLOB NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_event(key BLOB PRIMARY KEY,prefix BLOB NOT NULL,present INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_occurrence(key BLOB PRIMARY KEY,digest TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rgv_term(id INTEGER PRIMARY KEY,value BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rgv_target(digest TEXT PRIMARY KEY,value BLOB NOT NULL,used INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
)


class RetainedGraphVerifier:
    """Restartable accounting, bound to one request, project, cut and target.

    A unit is one bounded native response or one indexed cross-page fact. The
    caller commits units and supplies stop/deadline callbacks; those callbacks
    are checked between units. Counters describe actual durable work, not a
    measured latency, scale-feasibility or signal-response guarantee.
    """

    def __init__(self, connection, binding):
        self.db = connection
        self._transaction()
        if set(binding) != {"request_sha256", "target_descriptor", "project_id", "target_cut"}:
            _fail("graph binding has the wrong closed shape")
        _digest(binding["request_sha256"])
        if not isinstance(binding["target_descriptor"], Mapping) or type(binding["project_id"]) is not str or not binding["project_id"]:
            _fail("graph target or project binding is absent")
        if _nat(binding["target_cut"]) >= OPEN_END:
            _fail("graph horizon cannot be represented")
        self.binding = _load(_raw(binding))
        for sql in _DDL:
            self.db.execute(sql)
        row = self.db.execute("SELECT version,binding FROM rgv_state WHERE id=1").fetchone()
        if row is None:
            self.db.execute("INSERT INTO rgv_state VALUES(1,1,?,?)", (_raw(binding), _raw({
                "phase": "roots", "units": 0, "objects": 0, "objects_checked": 0,
                "pages": 0, "blobs": 0, "incoming_edges": 0, "edges_checked": 0,
                "map_rows_total": 0, "map_rows_checked": 0,
                "temporal_pages_total": 0, "temporal_pages_checked": 0,
                "inventory_pages": 0, "inventory_blobs": 0, "inventory_blob_refs": 0,
                "domains_checked": 0, "heads_checked": 0, "events_checked": 0,
                "root_records_checked": 0, "targets_checked": 0, "coverage_epochs_checked": 0,
                "domain_totals": None, "last_object": None,
            })))
        elif row[0] != 1 or bytes(row[1]) != _raw(binding):
            _fail("graph checkpoint belongs to another request, target or version")

    def _transaction(self):
        if not self.db.in_transaction:
            _fail("graph verification requires the caller's durable transaction")

    def _state(self):
        return _load(self.db.execute("SELECT state FROM rgv_state WHERE id=1").fetchone()[0])

    def _save(self, state):
        self.db.execute("UPDATE rgv_state SET state=? WHERE id=1", (_raw(state),))

    @staticmethod
    def _checked(state, name):
        # Additive diagnostic counters do not invent prior work on an older
        # checkpoint. Overflow/absence stays unknown, never a science failure.
        value = state.get(name)
        state[name] = value + 1 if type(value) is int and 0 <= value < (1 << 63) - 1 else None

    def progress(self):
        state = self._state()
        if state["phase"] == "posting_roots":
            state.update(posting_rows_checked=state["posting_cursor"], posting_rows_total=state["posting_segments"]["root_count"])
        elif state["phase"] == "posting_history":
            state.update(posting_rows_checked=state["posting_history_checked"], posting_rows_total=state["posting_history_total"])
        elif state["phase"] == "effective_current":
            state.update(posting_rows_checked=state["effective_current_checked"], posting_rows_total=state["effective_current_total"])
        return {"contract": "research_core.retained_graph_verifier.v1", **state,
                "complete_graph": state["phase"] == "complete", "source_relation": False,
                "qualification_complete": False}

    def _probe(self, index, request, limit, byte_limit):
        if _raw(index.descriptor) != _raw(self.binding["target_descriptor"]):
            _fail("graph reader belongs to another sealed descriptor")
        value = index.audit_graph_probe({**request, "limit": limit, "byte_limit": byte_limit})
        if (not isinstance(value, Mapping) or value.get("contract") != CONTRACT
                or value.get("complete_graph") is not False or value.get("source_relation") is not False):
            _fail("native graph probe has the wrong qualification scope")
        return value

    def _enqueue(self, reference, state, *, identity=None):
        kind = reference.get("kind")
        if kind == "map_page":
            if set(reference) != {"kind", "role", "root"}:
                _fail("map frontier reference differs")
            if reference["role"] not in ROLES and (not state.get("posting_segments")
                    or self.db.execute("SELECT 1 FROM rgv_domain WHERE role=?", (reference["role"],)).fetchone() is None):
                _fail("map frontier reference differs")
            number = _nat(reference["root"]["id"], positive=True)
            key, priority, expected = f"p:{number:020d}", 0, {}
            request = {"op": "audit_graph_node", **reference}
        elif kind == "temporal_page":
            if set(reference) != {"kind", "id"}:
                _fail("temporal frontier reference differs")
            number = _nat(reference["id"], positive=True)
            key, priority, expected = f"p:{number:020d}", 1, {}
            request = {"op": "audit_graph_node", **reference}
        elif kind == "blob":
            if set(reference) != {"kind", "digest", "multiplicity", "expected_kind", "expected_summary"}:
                _fail("blob frontier reference differs")
            digest = _digest(reference["digest"])
            if reference["multiplicity"] != 1 or type(reference["multiplicity"]) is not int:
                _fail("each physical blob edge must retain its exact multiplicity")
            if reference["expected_kind"] not in {"source-v2", "field-v2", "content-tree-v2"}:
                _fail("blob frontier kind is unsupported")
            key, priority = "b:" + digest, 2
            expected = {"blob_type": reference["expected_kind"], "summary": reference["expected_summary"], "identity": identity}
            request = {"op": "audit_graph_node", "kind": "blob", "digest": digest}
        else:
            _fail("unsupported graph frontier kind")
        prior = self.db.execute("SELECT expected FROM rgv_object WHERE key=?", (key,)).fetchone()
        if prior is not None:
            if kind != "blob":
                _fail("physical page is repeated, cyclic or aliased across graph roles")
            if bytes(prior[0]) != _raw(expected):
                _fail("one blob has conflicting kind, summary or qualified identity")
            self.db.execute("UPDATE rgv_object SET incoming=incoming+1 WHERE key=?", (key,))
        else:
            self.db.execute("INSERT INTO rgv_object(key,priority,request,expected,incoming) VALUES(?,?,?,?,1)",
                            (key, priority, _raw(request), _raw(expected)))
            state["objects"] += 1
            state["blobs" if kind == "blob" else "pages"] += 1

    def _roots(self, index, state, limit, byte_limit):
        result = self._probe(index, {"op": "audit_graph_roots"}, limit, byte_limit)
        if _raw(result.get("descriptor")) != _raw(self.binding["target_descriptor"]):
            _fail("native graph root binding differs")
        temporal = result.get("temporal")
        if (not isinstance(temporal, Mapping) or temporal.get("project_id") != self.binding["project_id"]
                or temporal.get("latest_cut") != self.binding["target_cut"]):
            _fail("native temporal project or serving horizon differs")
        for name in ("current_root", "leaf_q", "branch_q", "next_term", "next_owner", "next_target"):
            _nat(temporal[name], positive=True)
        _nat(result["next_page"], positive=True)
        domains = result.get("domains")
        if (type(domains) is not list or len(domains) != len(ROLES)
                or {item.get("role") for item in domains} != ROLES):
            _fail("native manifest omits or repeats a graph domain")
        for domain in domains:
            self.db.execute("INSERT INTO rgv_domain(role,expected) VALUES(?,?)", (domain["role"], _nat(domain["count"])))
            state["map_rows_total"] += domain["count"]
            if domain["role"] == "temporal_directory":
                state["temporal_pages_total"] = domain["count"]
        state["domain_totals"] = {d["role"]: d["count"] for d in domains
                                  if d["role"] in {"heads", "events", "temporal_roots", "targets"}}
        state["domains_total"] = len(domains)
        roots = result.get("roots")
        if type(roots) is not list:
            _fail("native manifest root stream differs")
        root_roles = set()
        for reference in roots:
            role = reference.get("role")
            if role in root_roles:
                _fail("native manifest repeats a role root")
            root_roles.add(role)
            count = self.db.execute("SELECT expected FROM rgv_domain WHERE role=?", (role,)).fetchone()
            if count is None or count[0] != reference["root"]["count"] or not count[0]:
                _fail("native manifest root/domain cardinality differs")
            self._enqueue(reference, state)
        if root_roles != {d["role"] for d in domains if d["count"]}:
            _fail("native manifest nonempty domain has no exact root")
        state.update(phase="walk", temporal=dict(temporal), next_page=result["next_page"])

        # The graph-only reader binds the exact sealed artifact. Ordinary native
        # readers can select an older descriptor on a newer writer binary.
        bound = getattr(index, "binding", None)
        if isinstance(bound, Mapping) and "format_id" in bound:
            segmented = bound["format_id"] == POSTING_SEGMENT_FORMAT_ID
        elif getattr(index, "bridge", None) is not None:
            segmented = (index.bridge.format_id == POSTING_SEGMENT_FORMAT_ID
                         and index.descriptor["projection_profile_digest"] == index.bridge.profile_digest)
        else:
            segmented = None
        if segmented is not None and segmented != ("posting_segments" in result):
            _fail("posting root metadata differs from the sealed artifact profile")
        if "posting_segments" in result:
            posting = result["posting_segments"]
            if (not isinstance(posting, Mapping) or set(posting) != {"contract", "base_cut", "root_count"}
                    or type(posting["contract"]) is not int or posting["contract"] != 1
                    or _nat(posting["base_cut"]) > self.binding["target_cut"]
                    or _nat(posting["root_count"]) >= result["next_page"]):
                _fail("posting segment base or physical root count differs")
            state.update(phase="posting_roots", posting_segments=dict(posting), posting_cursor=0,
                         posting_group=-1, posting_ordinal=-1, posting_history_checked=0, posting_history_total=0,
                         effective_current_checked=0,
                         effective_current_total=next(d["count"] for d in domains if d["role"] == "current"))

    def _posting_roots(self, index, state, limit, byte_limit):
        start = state["posting_cursor"]
        total = state["posting_segments"]["root_count"]
        page = self._probe(index, {"op": "audit_graph_posting_roots", "cursor": start}, limit, byte_limit)
        rows, done = page.get("rows"), page.get("done")
        if (type(rows) is not list or len(rows) > limit or _nat(page.get("total")) != total
                or type(done) is not bool or "next_cursor" not in page or start + len(rows) > total
                or done != (start + len(rows) == total)
                or (page.get("next_cursor") is not None if done else
                    not rows or _nat(page.get("next_cursor")) != start + len(rows))):
            _fail("posting root page has an invalid extent or continuation")
        for ref in rows:
            if not isinstance(ref, Mapping) or set(ref) != {"kind", "role", "root"} or ref["kind"] != "map_page":
                _fail("posting root reference differs")
            group, ordinal = _posting_root_name(ref["role"])
            if (group < state["posting_group"]
                    or ordinal != (state["posting_ordinal"] + 1 if group == state["posting_group"] else 0)):
                _fail("posting root group or ordinal is missing or repeated")
            root = ref["root"]
            if (not isinstance(root, Mapping) or _nat(root.get("id"), positive=True) >= state["next_page"]):
                _fail("posting root exceeds its authenticated page allocator")
            count = _nat(root.get("count"), positive=True)
            self.db.execute("INSERT INTO rgv_domain(role,expected) VALUES(?,?)", (ref["role"], count))
            self._enqueue(ref, state)
            state["map_rows_total"] += count
            state["domains_total"] += 1
            state.update(posting_group=group, posting_ordinal=ordinal)
        state["posting_cursor"] += len(rows)
        if done:
            state.update(phase="walk")
        return len(rows)

    def _selected_temporal_value(self, term_id, owner_hex, value):
        term = self.db.execute("SELECT value FROM rgv_term WHERE id=?", (_nat(term_id, positive=True),)).fetchone()
        if term is None:
            _fail("temporal leaf references an absent term")
        term = _load(term[0])
        if value is None:
            return
        _digest(value)
        if term[0] == "lexical":
            if value != PRESENT:
                _fail("lexical temporal value is not presence")
            return
        target = self.db.execute("SELECT value FROM rgv_target WHERE digest=?", (value,)).fetchone()
        if target is None:
            _fail("temporal leaf references an absent target")
        target = _load(target[0])
        if (target[:4] != term[1:5] or _key([target[4]]).hex() != owner_hex
                or self.db.execute("SELECT 1 FROM rgv_occurrence WHERE key=?", (_key(target),)).fetchone() is None):
            _fail("temporal head target crosses scope or has no exact occurrence")
        self.db.execute("UPDATE rgv_target SET used=1 WHERE digest=?", (value,))

    def _posting_change(self, state, role, item):
        if not isinstance(item, Mapping) or set(item) != {"key", "cut", "value"} or type(item["key"]) is not list:
            _fail("posting history row has an invalid shape")
        key, cut, value = item["key"], _nat(item["cut"]), item["value"]
        if not state["posting_segments"]["base_cut"] < cut <= self.binding["target_cut"]:
            _fail("posting history mutation is outside its sealed range")
        if role == "temporal":
            if len(key) != 2 or _nat(key[0], positive=True) >= state["temporal"]["next_term"] or type(key[1]) is not str:
                _fail("temporal posting identity differs")
            if value is not None:
                _digest(value)
        else:
            if (len(key) != (7 if role == "current" else 8) or any(type(k) is not str for k in key[:7])
                    or role == "events" and (type(key[7]) is not int or key[7] < 0)):
                _fail("ordinary posting history key differs")
            if role == "current" and value is not None and value is not True:
                _fail("current posting membership is not presence")
            if role == "events" and value is not None and type(value) is not bool:
                _fail("event posting is not boolean or absent")
        return key, cut, value

    def _posting_history(self, index, state, limit, byte_limit):
        role = state["history_role"]
        after = state["history_after"]
        page = self._probe(index, {"op": "audit_graph_posting_history", "role": role, "after": after},
                           limit, byte_limit)
        rows, done = page.get("rows"), page.get("done")
        if type(rows) is not list or len(rows) > limit or type(done) is not bool:
            _fail("posting history page is invalid")
        previous = (_key(after[0]), after[1]) if after is not None else None
        last = None
        for item in rows:
            key, cut, value = self._posting_change(state, role, item)
            encoded = _key(key)
            if previous is not None and (encoded, cut) <= previous:
                _fail("posting history repeats or reorders a key and cut")
            previous, last = (encoded, cut), [key, cut]
            matched = self.db.execute("DELETE FROM rgv_posting_mutation WHERE role=? AND key=? AND cut=? AND value=?",
                                      (role, encoded, _time(cut), _raw(value)))
            if matched.rowcount != 1:
                _fail("posting history change has no matching physical mutation")
            if role == "temporal":
                self._selected_temporal_value(key[0], _key(key[1:]).hex(), value)
            elif role == "current":
                if value is None:
                    if self.db.execute("DELETE FROM rgv_posting_current WHERE key=?", (encoded,)).rowcount != 1:
                        _fail("posting removal has no predecessor")
                    state["effective_current_total"] -= 1
                elif value is True:
                    state["effective_current_total"] += 1
                    self.db.execute("INSERT INTO rgv_posting_current VALUES(?,?)", (encoded, _key(key[:4] + key[6:7])))
            else:
                old = self.db.execute("SELECT present FROM rgv_event WHERE key=?", (encoded,)).fetchone()
                if value is None:
                    if old is None:
                        _fail("event removal has no predecessor")
                    self.db.execute("DELETE FROM rgv_event WHERE key=?", (encoded,))
                    state["domain_totals"]["events"] -= 1
                elif type(value) is bool and (old is None or bool(old[0]) != value):
                    if old is None:
                        state["domain_totals"]["events"] += 1
                    self.db.execute("INSERT INTO rgv_event VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET present=excluded.present",
                                    (encoded, _key(key[:7]), int(value)))
                else:
                    _fail("event posting is malformed or repeats its predecessor")
            self._checked(state, "posting_history_checked")
        if "next_after" not in page or (page["next_after"] is not None if done else
                last is None or _raw(page["next_after"]) != _raw(last)):
            _fail("posting history continuation does not name the last change")
        if done:
            if self.db.execute("SELECT 1 FROM rgv_posting_mutation WHERE role=? LIMIT 1", (role,)).fetchone():
                _fail("posting history omits an authenticated physical mutation")
            group = POSTING_ROLES.index(role) + 1
            if group == len(POSTING_ROLES):
                state.update(phase="effective_current", after=None)
            else:
                state.update(history_role=POSTING_ROLES[group], history_after=None)
        else:
            state["history_after"] = last
        return len(rows)

    def _effective_current(self, state):
        after = b"" if state["after"] is None else bytes.fromhex(state["after"])
        row = self.db.execute("SELECT key,owner FROM rgv_posting_current WHERE key>? ORDER BY key LIMIT 1", (after,)).fetchone()
        if row is None:
            state.update(phase="domains", after="")
        else:
            if self.db.execute("SELECT 1 FROM rgv_head WHERE side='head' AND owner=?", (row[1],)).fetchone() is None:
                _fail("effective current posting has no selected owner")
            state["after"] = bytes(row[0]).hex()
            self._checked(state, "effective_current_checked")

    def _incoming(self, state, child, born, end, root, height, lo, hi):
        _nat(child, positive=True)
        if not _nat(born) < _nat(end):
            _fail("temporal incoming interval is empty")
        self.db.execute("INSERT INTO rgv_incoming(child,born,end,root,height,lo,hi) VALUES(?,?,?,?,?,?,?)",
                        (child, _time(born), _time(end), int(root), height, _raw(lo), _raw(hi)))
        state["incoming_edges"] += 1

    def _row(self, row, node, state):
        """Return exact physical edges represented by this one decoded row."""
        kind, tag = node["kind"], row.get("type")
        if kind == "blob":
            if tag != "blob_edge" or set(row) != {"type", "edge_role", "digest", "expected_kind", "expected_summary"}:
                _fail("native blob edge has an unsupported shape")
            role, expected_kind = row["edge_role"], row["expected_kind"]
            if node["blob_type"] == "source-v2":
                if not (role in {"field:id", "field:title", "field:content", "field:relationships"}
                        and expected_kind == "field-v2" and row["expected_summary"] is None
                        or role == "capture_descriptor" and expected_kind == "content-tree-v2"):
                    _fail("source block edge is outside its ownership grammar")
            elif node["blob_type"] == "field-v2":
                if role not in {"text", "grams"} or expected_kind != "content-tree-v2":
                    _fail("field block edge is outside its ownership grammar")
            elif node["blob_type"] == "content-tree-v2":
                if (role != "child" or expected_kind != "content-tree-v2"
                        or _nat(row["expected_summary"]["height"]) + 1 != _nat(node["summary"]["height"])):
                    _fail("content tree edge does not strictly descend one height")
            else:
                _fail("native blob ownership grammar is unsupported")
            return [({"kind": "blob", "digest": row["digest"], "multiplicity": 1,
                     "expected_kind": row["expected_kind"], "expected_summary": row["expected_summary"]}, None)]
        if kind == "temporal_page":
            if tag == "branch":
                if row["height"] != node["height"] - 1:
                    _fail("temporal router expected height differs from its parent")
                self._incoming(state, row["child"], row["born"], row["end"], False,
                               row["height"], row["lo"], row["hi"])
            elif tag == "epoch":
                if type(row["branch_partition"]) is not bool or row["branch_partition"] != (node["height"] > 0):
                    _fail("temporal local epoch has the wrong page role")
                self.db.execute("INSERT INTO rgv_epoch VALUES(?,?,?,?,?)", (node["id"], _time(row["born"]),
                                _time(row["end"]), _nat(row["live"]), int(row["branch_partition"])))
            elif tag == "leaf":
                self._selected_temporal_value(row["term"], row["owner_key_hex"], _digest(row["value_digest"]))
            else:
                _fail("native temporal row is unsupported")
            return []
        role = node["role"]
        if tag == "map_child":
            return [({"kind": "map_page", "role": role, "root": row["root"]}, None)]
        self.db.execute("UPDATE rgv_domain SET seen=seen+1 WHERE role=?", (role,))
        state["map_rows_checked"] += 1
        if role not in ROLES and state.get("posting_segments"):
            group, _ = _posting_root_name(role)
            if (tag != "posting_storage_row" or set(row) != {"type", "role", "key_hex", "value_sha256", "value_bytes", "mutation"}
                    or row["role"] != role or type(row["key_hex"]) is not str or not row["key_hex"]
                    or len(row["key_hex"]) % 2 or any(c not in "0123456789abcdef" for c in row["key_hex"])):
                _fail("posting storage leaf has an invalid shape")
            _digest(row["value_sha256"])
            _nat(row["value_bytes"])
            if row["mutation"] is not None:
                domain = POSTING_ROLES[group]
                key, cut, value = self._posting_change(state, domain, row["mutation"])
                state["posting_history_total"] += 1
                self.db.execute("INSERT INTO rgv_posting_mutation VALUES(?,?,?,?)",
                                (domain, _key(key), _time(cut), _raw(value)))
            return []
        if tag == "directory" and role == "temporal_directory":
            return [({"kind": "temporal_page", "id": row["id"]}, None)]
        if tag == "temporal_root" and role == "temporal_roots":
            self.db.execute("INSERT INTO rgv_roots VALUES(?,?)", (_time(row["cut"]), row["child"]))
        elif tag == "term" and role in {"terms", "term_by_id"}:
            if role == "terms":
                self.db.execute("INSERT INTO rgv_term VALUES(?,?)", (row["id"], _raw(row["key"])))
        elif tag == "identity" and role in {"owner_keys", "targets"}:
            if role == "targets":
                self.db.execute("INSERT INTO rgv_target(digest,value) VALUES(?,?)", (row["digest"], _raw(row["key"])))
        elif tag == "dictionary" and role in {"owner_by_digest", "owner_by_id", "target_by_digest", "target_by_id"}:
            pass
        elif tag == "map_row" and role in {"current", "events", "heads", "occurrences", "ordinary"}:
            key, value = row["key"], row["value"]
            if role == "heads":
                self.db.execute("INSERT INTO rgv_head VALUES('head',?,?)", (_key(key), _raw(value["revision"])))
            elif role == "current" and state.get("posting_segments"):
                if type(key) is not list or len(key) != 7 or any(type(k) is not str for k in key) or value is not True:
                    _fail("frozen current posting differs")
                self.db.execute("INSERT INTO rgv_posting_current VALUES(?,?)", (_key(key), _key(key[:4] + key[6:7])))
            elif role == "events":
                self.db.execute("INSERT INTO rgv_event VALUES(?,?,?)", (_key(key), _key(key[:7]), int(value)))
            elif role == "occurrences":
                self.db.execute("INSERT INTO rgv_occurrence VALUES(?,?)", (_key(key), value["source"]))
                if value["current"]:
                    self.db.execute("INSERT INTO rgv_head VALUES('current',?,?)", (_key(key[:5]), _raw(key[5])))
                return [({"kind": "blob", "digest": value["source"], "multiplicity": 1,
                          "expected_kind": "source-v2", "expected_summary": None}, key)]
        else:
            _fail("native map row does not belong to its declared graph role")
        return []

    def _walk(self, index, state, limit, byte_limit):
        found = self.db.execute("SELECT key,request,expected,cursor,total,node FROM rgv_object WHERE done=0 "
                                "ORDER BY priority,key LIMIT 1").fetchone()
        if found is None:
            if state.get("posting_segments"):
                state.update(phase="posting_history", history_role=POSTING_ROLES[0], history_after=None, last_object=None)
            else:
                state.update(phase="domains", after="", last_object=None)
            return
        key, raw_request, raw_expected, cursor, total, previous = found
        request, expected = _load(raw_request), _load(raw_expected)
        result = self._probe(index, {**request, "cursor": cursor}, limit, byte_limit)
        node = result.get("node")
        if not isinstance(node, Mapping) or node.get("kind") != request["kind"] or node.get("authenticated") is not True:
            _fail("native graph node lacks local authentication")
        if previous is not None and bytes(previous) != _raw(node):
            _fail("native graph object changed during immutable traversal")
        if request["kind"] == "map_page":
            if node.get("role") != request["role"] or _raw(node.get("root")) != _raw(request["root"]):
                _fail("native map page differs from its exact frontier summary")
        elif request["kind"] == "temporal_page":
            if node.get("id") != request["id"] or node["q"] != state["temporal"]["leaf_q" if node["height"] == 0 else "branch_q"]:
                _fail("native temporal page identity or density configuration differs")
            if previous is None:
                self.db.execute("INSERT INTO rgv_temporal VALUES(?,?,?,?,?,?,?)", (node["id"], node["height"],
                                _raw(node["lo"]), _raw(node["hi"]), _time(node["born"]), _time(node["end"]), node["q"]))
        else:
            if (node.get("digest") != request["digest"] or node.get("blob_type") != expected["blob_type"]
                    or _raw(node.get("summary")) != _raw(expected["summary"])
                    or expected["identity"] is not None and node.get("identity") != expected["identity"]):
                _fail("native blob differs from its referenced kind, summary or identity")
            _nat(node["bytes"])
            _nat(node["stored_refs"], positive=True)
        rows, refs = result.get("rows"), result.get("refs")
        count = _nat(result.get("total_rows"))
        if (type(rows) is not list or type(refs) is not list or len(rows) > limit or result.get("cursor") != cursor
                or total is not None and total != count or type(result.get("done")) is not bool):
            _fail("native graph page continuation differs")
        end = cursor + len(rows)
        if end > count or result["done"] != (end == count) or result.get("next_cursor") != (None if end == count else end):
            _fail("native graph page omits or repeats physical rows")
        if not rows and end != count:
            _fail("native graph page made no durable progress")
        edges = []
        for row in rows:
            edges.extend(self._row(row, node, state))
        if _raw([reference for reference, _identity in edges]) != _raw(refs):
            _fail("native physical references differ from the returned edge rows")
        for reference, identity in edges:
            self._enqueue(reference, state, identity=identity)
        self.db.execute("UPDATE rgv_object SET cursor=?,total=?,node=?,done=? WHERE key=?",
                        (end, count, _raw(node), int(result["done"]), key))
        state["last_object"] = {"kind": request["kind"], "checked_rows": end,
                                "total_rows": count, "body_bytes": node.get("bytes")}
        if result["done"]:
            state["objects_checked"] += 1
            if request["kind"] == "temporal_page":
                state["temporal_pages_checked"] += 1
        return len(rows)

    def _domains(self, state):
        row = self.db.execute("SELECT role,expected,seen FROM rgv_domain WHERE role>? ORDER BY role LIMIT 1", (state["after"],)).fetchone()
        if row is None:
            state.update(phase="heads", after=None)
        elif row[1] != row[2]:
            _fail("graph domain row cardinality differs from its authenticated root")
        else:
            state["after"] = row[0]
            self._checked(state, "domains_checked")

    def _heads(self, state):
        after = b"" if state["after"] is None else bytes.fromhex(state["after"])
        rows = [self.db.execute("SELECT owner,revision FROM rgv_head WHERE side=? AND owner>? ORDER BY owner LIMIT 1",
                                (side, after)).fetchone() for side in ("head", "current")]
        if rows[0] != rows[1]:
            _fail("graph heads differ from current occurrences")
        if rows[0] is None:
            state.update(phase="events", after=None, event_prefix=None, event_present=None)
        else:
            state["after"] = bytes(rows[0][0]).hex()
            self._checked(state, "heads_checked")

    def _events(self, state):
        after = b"" if state["after"] is None else bytes.fromhex(state["after"])
        row = self.db.execute("SELECT key,prefix,present FROM rgv_event WHERE key>? ORDER BY key LIMIT 1", (after,)).fetchone()
        if row is None:
            state.update(phase="root_intervals", after=None, pending_root=None)
            return
        prefix, present = bytes(row[1]).hex(), bool(row[2])
        if (prefix == state["event_prefix"] and present == state["event_present"]
                or prefix != state["event_prefix"] and not present):
            _fail("retained presence events repeat or start with absence")
        state.update(after=bytes(row[0]).hex(), event_prefix=prefix, event_present=present)
        self._checked(state, "events_checked")

    def _root_intervals(self, state):
        after = b"" if state["after"] is None else _time(state["after"])
        row = self.db.execute("SELECT cut,child FROM rgv_roots WHERE cut>? ORDER BY cut LIMIT 1", (after,)).fetchone()
        pending = state["pending_root"]
        if row is None:
            if pending is None or pending[1] != state["temporal"]["current_root"]:
                _fail("temporal root timeline is empty or has the wrong current root")
            self._incoming(state, pending[1], pending[0], self.binding["target_cut"] + 1, True, None,
                           {"kind": "minus"}, {"kind": "plus"})
            state.update(phase="coverage", page_after=0, coverage=None)
            return
        cut, child = _number(row[0]), row[1]
        if cut > self.binding["target_cut"] or pending is None and cut != 0:
            _fail("temporal root timeline omits genesis or exceeds the horizon")
        if pending is not None and pending[1] != child:
            self._incoming(state, pending[1], pending[0], cut, True, None, {"kind": "minus"}, {"kind": "plus"})
        if pending is None or pending[1] != child:
            state["pending_root"] = [cut, child]
        state["after"] = cut
        self._checked(state, "root_records_checked")

    def _coverage(self, state):
        cursor = state["coverage"]
        if cursor is None:
            row = self.db.execute("SELECT id,height,lo,hi,born,end,q FROM rgv_temporal WHERE id>? ORDER BY id LIMIT 1",
                                  (state["page_after"],)).fetchone()
            if row is None:
                if state["edges_checked"] != state["incoming_edges"]:
                    _fail("temporal incoming edge references an absent child")
                state.update(phase="targets", after="")
                return
            cursor = {"id": row[0], "height": row[1], "lo": bytes(row[2]).hex(), "hi": bytes(row[3]).hex(),
                      "born": _number(row[4]), "end": _number(row[5]), "q": row[6],
                      "next": _number(row[4]), "edge_after": None, "edge": None}
            state["coverage"] = cursor
        horizon = self.binding["target_cut"] + 1
        if cursor["edge"] is None:
            previous = cursor["edge_after"]
            suffix = "" if previous is None else " AND (born,end,serial)>(?,?,?)"
            args = () if previous is None else (_time(previous[0]), _time(previous[1]), previous[2])
            edge = self.db.execute("SELECT serial,born,end,root,height,lo,hi FROM rgv_incoming WHERE child=?" + suffix +
                                   " ORDER BY born,end,serial LIMIT 1", (cursor["id"], *args)).fetchone()
            if edge is None:
                if cursor["next"] != min(cursor["end"], horizon):
                    _fail("temporal incoming coverage has an orphan, gap or missing tail")
                state.update(page_after=cursor["id"], coverage=None)
                return
            serial, born, end, root, height, lo, hi = edge
            born, end = _number(born), _number(end)
            if (bytes(lo).hex() != cursor["lo"] or bytes(hi).hex() != cursor["hi"]
                    or born < cursor["born"] or end > cursor["end"]
                    or not root and height != cursor["height"]
                    or root and (_load(lo) != {"kind": "minus"} or _load(hi) != {"kind": "plus"})):
                _fail("temporal child differs from its incoming key/time/height rectangle")
            if born != cursor["next"] or not born < min(end, horizon):
                _fail("temporal incoming coverage has a gap, overlap or excess")
            cursor["edge"] = {"serial": serial, "born": born, "end": end, "root": bool(root), "at": born}
        edge = cursor["edge"]
        epoch = self.db.execute("SELECT born,end,live,branch FROM rgv_epoch WHERE page=? AND born<=? ORDER BY born DESC LIMIT 1",
                                (cursor["id"], _time(edge["at"]))).fetchone()
        if epoch is None or _number(epoch[1]) <= edge["at"]:
            _fail("temporal local epochs do not cover the incoming lifetime")
        if (edge["root"] and cursor["height"] > 0 and epoch[2] < 2
                or not edge["root"] and epoch[2] < cursor["q"]):
            _fail("temporal live density violates its interval-local root role")
        edge["at"] = min(_number(epoch[1]), edge["end"], horizon)
        self._checked(state, "coverage_epochs_checked")
        if edge["at"] == min(edge["end"], horizon):
            cursor["next"] = edge["at"]
            cursor["edge_after"] = [edge["born"], edge["end"], edge["serial"]]
            cursor["edge"] = None
            state["edges_checked"] += 1

    def _targets(self, state):
        row = self.db.execute("SELECT digest,used FROM rgv_target WHERE digest>? ORDER BY digest LIMIT 1", (state["after"],)).fetchone()
        if row is None:
            state.update(phase="inventory", table="pages", after=None)
        elif row[1] != 1:
            _fail("temporal target dictionary contains an unused occurrence")
        else:
            state["after"] = row[0]
            self._checked(state, "targets_checked")

    def _inventory(self, index, state, limit, byte_limit):
        table, after = state["table"], state["after"]
        value = self._probe(index, {"op": "audit_graph_inventory", "table": table, "after": after}, limit, byte_limit)
        rows = value.get("rows")
        if value.get("table") != table or type(rows) is not list or len(rows) > limit or type(value.get("done")) is not bool:
            _fail("physical inventory page differs")
        previous = (0 if table == "pages" else "") if after is None else after
        for row in rows:
            identity = row["id"] if table == "pages" else row["digest"]
            if identity <= previous:
                _fail("physical inventory repeats or regresses")
            key = f"p:{identity:020d}" if table == "pages" else "b:" + _digest(identity)
            found = self.db.execute("SELECT incoming,node,done,body_seen,refs_seen FROM rgv_object WHERE key=?", (key,)).fetchone()
            if found is None or not found[2]:
                _fail("physical inventory contains an orphan or unchecked object")
            node = _load(found[1])
            if table == "blob_refs":
                if found[4] or row["refs"] != found[0] or row["refs"] != node["stored_refs"]:
                    _fail("physical blob reference count differs from exact incoming multiplicity")
                self.db.execute("UPDATE rgv_object SET refs_seen=1 WHERE key=?", (key,))
            else:
                if found[3] or table == "blobs" and row["bytes"] != node["bytes"]:
                    _fail("physical body inventory repeats or changes an object")
                self.db.execute("UPDATE rgv_object SET body_seen=1 WHERE key=?", (key,))
            state["inventory_" + table] += 1
            previous = identity
        if value["done"]:
            if value.get("next_after") is not None or state["inventory_" + table] != state["pages" if table == "pages" else "blobs"]:
                _fail("physical inventory omits a reachable body or paired reference row")
            if table == "blob_refs":
                state.update(phase="complete", after=None)
            else:
                state.update(table={"pages": "blobs", "blobs": "blob_refs"}[table], after=None)
        else:
            if not rows or value.get("next_after") != previous:
                _fail("physical inventory continuation does not advance exactly")
            state["after"] = previous
        return len(rows)

    def step(self, index, *, max_units=1, limit=64, byte_limit=1048576,
             deadline_monotonic=None, stop_requested=None):
        self._transaction()
        if _raw(index.descriptor) != _raw(self.binding["target_descriptor"]):
            _fail("graph reader belongs to another sealed descriptor")
        if type(max_units) is not int or max_units < 1 or type(limit) is not int or not 1 <= limit <= 128:
            _fail("graph step row budget is invalid")
        if type(byte_limit) is not int or not 1024 <= byte_limit <= 16 * 1024 * 1024:
            _fail("graph step byte budget is invalid")
        state = self._state()
        # One aggregate row/fact budget, not max_units native probes each with
        # another independent `limit` rows. Empty probes and indexed facts each
        # consume one slot so a zero-row phase cannot evade the execution bound.
        remaining = max_units
        while remaining:
            if state["phase"] == "complete" or stop_requested is not None and stop_requested():
                break
            if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                break
            # A rejected page may already have inserted several decoded rows.
            # Keep the unit atomic even if an operator catches that failure and
            # commits earlier completed units in the same caller transaction.
            self.db.execute("SAVEPOINT retained_graph_unit")
            try:
                phase = state["phase"]
                if phase in {"roots", "posting_roots", "posting_history", "walk", "inventory"}:
                    rows = getattr(self, "_" + phase)(index, state, min(limit, remaining), byte_limit)
                elif phase in {"effective_current", "domains", "heads", "events", "root_intervals", "coverage", "targets"}:
                    getattr(self, "_" + phase)(state)
                    rows = None
                else:
                    _fail("graph checkpoint phase is unsupported")
                state["units"] += 1
                self._save(state)
            except BaseException as error:
                self.db.execute("ROLLBACK TO retained_graph_unit")
                self.db.execute("RELEASE retained_graph_unit")
                if isinstance(error, sqlite3.IntegrityError):
                    raise GraphVerificationError("graph repeats an immutable identity or structural fact") from error
                raise
            self.db.execute("RELEASE retained_graph_unit")
            remaining -= max(1, rows or 0)
            if state["phase"] != phase:
                break  # Publish the phase boundary before admitting more work.
        return self.progress()
