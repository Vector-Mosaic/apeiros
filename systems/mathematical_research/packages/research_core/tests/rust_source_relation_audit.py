"""Explicit conversion/qualification audit, never ordinary save-time work.

The Store's authenticated scientific/custody enumeration supplies expectations.
Native complete graph/reference validation and exhaustive ordered role export
supply observations. An extra/missing occurrence, membership or qualification
fails even if every expected query happens to return a plausible answer.
Temporary relational state is an owned disk file, not an in-memory corpus copy
or a second retained research index. Its time/size belong to qualification.
The inherited authenticated-journal/Capture source scope still retains its own
memory; this spool does not establish a whole-audit constant-memory bound.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from research_core.native_store import bridge_for
from research_core.owner_content_access import iter_authenticated_sources, source_descriptor_entries
from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
from research_core.research_model import deep_thaw
from rust_store_profile import authenticated_source_scope, graph_audit_snapshot


ROLES = ("current", "events", "heads", "occurrences", "ordinary")


def _key(parts):
    """Independent typed-order encoding for this experimental audit transport."""
    output = bytearray()
    for item in parts:
        if type(item) is str:
            output.extend(b"s" + item.encode().replace(b"\0", b"\0\xff") + b"\0\0")
        elif type(item) is int and item >= 0:
            digits = str(item).encode("ascii")
            output.extend(b"i" + b"\1" * len(digits) + b"\0" + digits)
        else:
            raise AssertionError("audit key contains an unsupported typed component")
    return bytes(output)


def _put(db, role, key, value):
    encoded, raw = _key(key), canonical_json_bytes(value)
    old = db.execute("SELECT value FROM expected WHERE role=? AND key=?", (role, encoded)).fetchone()
    if old is not None and bytes(old[0]) != raw:
        raise AssertionError("independent source relation has conflicting duplicate keys")
    db.execute("INSERT OR IGNORE INTO expected VALUES(?,?,?)", (role, encoded, raw))


def _grams(text):
    folded = text.casefold()
    short = sorted({folded[i:i + width] for width in (1, 2)
                    for i in range(max(0, len(folded) - width + 1))})
    positions = {}
    for offset in range(max(0, len(folded) - 2)):
        positions.setdefault(folded[offset:offset + 3], []).append(offset)
    return {"type": "field", "text": folded, "short_grams": short, "positions": positions}


def _presence_grams(text):
    """Complete membership facts without allocating unused position arrays."""
    folded = text.casefold()
    return {folded[offset:offset + width] for width in (1, 2, 3)
            for offset in range(max(0, len(folded) - width + 1))}


def _source_expectations(source, variant):
    metadata = {name: deep_thaw(getattr(source, name)) for name in (
        "project_id", "mission_id", "kind", "identity", "revision", "payload_digest",
        "origin_commit", "source_origin_commit", "selected_at_commit", "retired_at_commit", "inventory_metadata")}
    metadata["variant"] = variant
    presence_variant = "root" if "root" in source.fields else sorted(source.fields)[0]
    ordinary = {}
    for short, scope in (("current", "current_at_cut"), ("retained", "retained_history")):
        rows = []
        for directory, posting in source_descriptor_entries(source, scope):
            include = (directory[0] == "current_field_presence" and variant == presence_variant
                       or directory[0] != "current_field_presence" and directory[4] == variant)
            if include:
                rows.append([list(directory), list(posting.key), deep_thaw(posting.to_mapping())])
        ordinary[short] = sorted(rows, key=canonical_json_bytes)
    return {"metadata": metadata, "fields": deep_thaw(source.fields[variant]), "ordinary": ordinary}


def _expected_relation(connection, db, *, project_id, cut, progress=None):
    counts = {"retained": 0, "current": 0}
    for short, scope in (("retained", "retained_history"), ("current", "current_at_cut")):
        for source in iter_authenticated_sources(connection, project_id=project_id,
                source_project_commit=cut, revision_scope=scope):
            counts[short] += 1
            if progress is not None and sum(counts.values()) % 32 == 0:
                progress(audit_sources=sum(counts.values()))
            for variant in source.fields:
                key = [source.project_id, source.mission_id, variant, source.kind, source.identity, source.revision]
                expected = _source_expectations(source, variant)
                encoded, raw = _key(key), canonical_json_bytes(expected)
                prior = db.execute("SELECT body FROM sources WHERE key=?", (encoded,)).fetchone()
                if prior is not None and bytes(prior[0]) != raw:
                    raise AssertionError("current and retained projections differ for one exact occurrence")
                db.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?,0,0)",
                           (encoded, canonical_json_bytes(key), raw))
                db.execute(f"UPDATE sources SET {short}=1 WHERE key=?", (encoded,))
    prior_owner, prior_facts = None, set()
    for _, key_raw, body, current, retained in db.execute("SELECT * FROM sources ORDER BY key"):
        key, source = json.loads(key_raw), json.loads(body)
        owner = key[:5]
        if owner != prior_owner:
            prior_owner, prior_facts = owner, set()
        facts = set()
        for field, text in source["fields"].items():
            facts.update((field, gram) for gram in _presence_grams(text))
        _put(db, "occurrences", key, {"current": bool(current), "retained": bool(retained)})
        if current:
            _put(db, "heads", owner, {"revision": key[5]})
            for field, gram in facts:
                _put(db, "current", owner[:4] + [field, gram, owner[4]], True)
        if retained:
            for field, gram in facts ^ prior_facts:
                _put(db, "events", owner[:4] + [field, gram, owner[4], key[5]], (field, gram) in facts)
            prior_facts = facts
        for scope, selected in (("current", current), ("retained", retained)):
            if selected:
                for directory, posting_key, value in source["ordinary"][scope]:
                    _put(db, "ordinary", directory + posting_key, value)
    db.commit()
    return counts


def _read_blob(call, digest):
    raw, offset, size = bytearray(), 0, None
    while True:
        result = call({"op": "audit_blob", "digest": digest, "offset": offset, "limit_bytes": 1048576})
        if result["digest"] != digest or result["offset"] != offset or result["refs"] <= 0:
            raise AssertionError("native audit block lost exact identity/custody")
        if size is None:
            size = result["total_bytes"]
        if result["total_bytes"] != size:
            raise AssertionError("native audit block changed during one held view")
        chunk = bytes.fromhex(result["body_hex"])
        raw.extend(chunk)
        offset += len(chunk)
        if not result["has_more"]:
            if offset != size:
                raise AssertionError("native audit block export is incomplete")
            break
        if not chunk or result["next_offset"] != offset or offset >= size:
            raise AssertionError("native audit block pagination failed to advance")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise AssertionError("native audit block bytes fail their digest")
    return loads_strict_json_bytes(bytes(raw))


def _verify_field(db, call, digest, text):
    """Reuse a complete proof only within this held audit, not candidate trust.

    Every occurrence supplies its own independently authenticated source text.
    Equality with an earlier proved block therefore still discharges that exact
    occurrence's obligation. No field digest or native count alone suffices.
    """
    if (type(digest) is not str or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)):
        raise AssertionError("native field reference is not a canonical digest")
    folded = text.casefold().encode("utf-8")
    prior = db.execute("SELECT folded_text FROM verified_fields WHERE digest=?", (digest,)).fetchone()
    if prior is not None:
        if bytes(prior[0]) != folded:
            raise AssertionError("shared native field differs from this authenticated source occurrence")
        return False
    if _read_blob(call, digest) != _grams(text):
        raise AssertionError("native field text/short presence/trigram positions differ")
    db.execute("INSERT INTO verified_fields VALUES(?,?)", (digest, folded))
    return True


def audit_native_source_relation(store, *, scratch_file: Path, progress=None):
    """Full currently committed relation; old-cut temporal semantics are separate.

    The caller supplies a new file under its disposable scratch and owns cleanup.
    The original corpus is only read. Native callbacks export a complete ordered
    relation; no candidate-supplied expected count or selective keys close this audit.
    """
    scratch_file = Path(scratch_file)
    if not scratch_file.is_absolute() or scratch_file.exists() or not scratch_file.parent.is_dir():
        raise ValueError("audit requires a new explicit owned scratch file")
    started = time.perf_counter()
    with (closing(sqlite3.connect(scratch_file)) as expected,
          graph_audit_snapshot(store) as connection):
        expected.execute("CREATE TABLE sources(key BLOB PRIMARY KEY,key_json BLOB NOT NULL,body BLOB NOT NULL,current INTEGER NOT NULL,retained INTEGER NOT NULL) WITHOUT ROWID")
        expected.execute("CREATE TABLE expected(role TEXT NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL,PRIMARY KEY(role,key)) WITHOUT ROWID")
        expected.execute("CREATE TABLE verified_fields(digest TEXT PRIMARY KEY,folded_text BLOB NOT NULL) WITHOUT ROWID")
        metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
        cut = int(metadata["current_project_commit"])
        with authenticated_source_scope(connection, project_id=store.project_id):
            source_counts = _expected_relation(connection, expected, project_id=store.project_id, cut=cut, progress=progress)
        binding = store_module_binding(connection, store.project_id, cut)
        bridge = bridge_for(connection)
        def call(request):
            return bridge.call("rhx_read", binding, request)
        graph = call({"op": "audit_structure"})
        if (graph.get("contract") != "rhx.audit.v1" or graph.get("complete_graph") is not True
                or graph.get("source_relation_checked") is not False):
            raise AssertionError("native structural audit has the wrong scope")
        role_counts = {}
        field_checks = field_blocks_verified = 0
        for role in ROLES:
            cursor, previous_key, count = None, None, 0
            rows = iter(expected.execute("SELECT key,value FROM expected WHERE role=? ORDER BY key", (role,)))
            while True:
                page = call({"op": "audit_rows", "role": role, "after": cursor, "limit": 128})
                for item in page["items"]:
                    key = _key(item["key"])
                    if previous_key is not None and key <= previous_key:
                        raise AssertionError("native role export is duplicated or unordered")
                    previous_key = key
                    wanted = next(rows, None)
                    if wanted is None or bytes(wanted[0]) != key:
                        raise AssertionError("native full role has an extra or missing source-derived key")
                    actual = item["value"]
                    if role == "occurrences":
                        if set(actual) != {"source", "current", "retained"}:
                            raise AssertionError("occurrence binding shape differs")
                        source = json.loads(expected.execute("SELECT body FROM sources WHERE key=?", (key,)).fetchone()[0])
                        block = _read_blob(call, actual["source"])
                        if (set(block) != {"type", "metadata", "fields", "ordinary_retained", "ordinary_current"}
                                or block["type"] != "source" or block["metadata"] != source["metadata"]
                                or set(block["fields"]) != set(source["fields"])):
                            raise AssertionError("source block differs from authenticated Store qualification")
                        for scope in ("current", "retained"):
                            if sorted(block["ordinary_" + scope], key=canonical_json_bytes) != source["ordinary"][scope]:
                                raise AssertionError("source ordinary relation differs")
                        for field, text in source["fields"].items():
                            field_checks += 1
                            field_blocks_verified += int(_verify_field(expected, call, block["fields"][field], text))
                        actual = {name: actual[name] for name in ("current", "retained")}
                    if canonical_json_bytes(actual) != bytes(wanted[1]):
                        raise AssertionError("native role qualification differs from independent source relation")
                    count += 1
                if progress is not None:
                    progress(audit_rows=sum(role_counts.values()) + count)
                if not page["has_more"]:
                    break
                if not page["items"] or page["next_after"] != page["items"][-1]["key"]:
                    raise AssertionError("native role export cursor failed to advance")
                cursor = page["next_after"]
            if next(rows, None) is not None or count != graph["roles"][role]["rows"]:
                raise AssertionError("native role export is incomplete")
            role_counts[role] = count
        expected.commit()
    return {"source_relation_checked": True, "complete_graph": True, "store_cut": cut,
            "source_counts": source_counts, "role_rows": role_counts,
            "field_occurrence_checks": field_checks, "distinct_field_blocks_verified": field_blocks_verified,
            "reused_field_proofs": field_checks - field_blocks_verified,
            "qualification_wall_seconds": time.perf_counter() - started,
            "qualification_scratch_bytes": scratch_file.stat().st_size}


def store_module_binding(connection, project, cut):
    from research_core.workspace_store import _root6_transition_bindings_at_cut
    # Store owns and freezes this authenticated descriptor. Materialize its
    # small transport value once, not the source corpus or every audit request.
    return deep_thaw(_root6_transition_bindings_at_cut(connection, project_id=project,
        project_commit_no=cut).owner_content_index)
