"""Independent, tiny graph-orchestration fixtures; execute only in RH staging.

These hand-authored rhx.graph-probe.v1 responses stand in for authenticated
native objects. They do not test native hashes, codecs, local page validation,
or scientific source equality. In particular, opaque map digests below are
fixture identities, not encodings of Rust pages. Expected graph outcomes and
incoming intervals are literal; no production graph/oracle helpers build them.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.native_store import FORMAT_ID, POSTING_SEGMENT_FORMAT_ID  # noqa: E402
from research_core.retained_rebuild_contract import project_qualification, qualification_advanced  # noqa: E402
from research_core.retained_rebuild_qualification import RetainedQualification  # noqa: E402
from research_core.retained_rebuild_graph_verify import (  # noqa: E402
    GraphVerificationError,
    RetainedGraphVerifier,
)


OPEN = 18446744073709551615
MINUS, PLUS = {"kind": "minus"}, {"kind": "plus"}
PRESENT = "01" * 32
ROLES = (
    "current", "events", "heads", "occurrences", "ordinary",
    "temporal_directory", "temporal_roots", "terms", "owner_keys", "targets",
    "owner_by_digest", "owner_by_id", "target_by_digest", "target_by_id", "term_by_id",
)
DESCRIPTOR = {"fixture": "independent-graph-target", "sealed": "31" * 32}
BINDING = {
    "request_sha256": "42" * 32,
    "target_descriptor": DESCRIPTOR,
    "project_id": "project",
    "target_cut": 5,
}
IDENTITY = ["project", "mission", "root", "evidence", "a", 1]
LEXICAL = ["lexical", "project", "mission", "root", "evidence", "content", "a"]
HEAD = ["head", "project", "mission", "root", "evidence"]
SOURCE, FIELD = "aa" * 32, "bb" * 32
TEXT_ROOT, TEXT_LEAF, GRAMS = "cc" * 32, "dd" * 32, "ee" * 32


def encoded_strings(parts):
    """Only fixture strings, using the published typed-key wire spelling."""
    return b"".join(b"s" + part.encode("ascii") + b"\0\0" for part in parts)


def owner_digest(owner):
    return hashlib.sha256(b"rhx.temporal.owner-key.v1\0" + encoded_strings([owner])).hexdigest()


def opaque_digest(label):
    return hashlib.sha256(label.encode("ascii")).hexdigest()


def envelope(**fields):
    return {"contract": "rhx.graph-probe.v1", "complete_graph": False,
            "source_relation": False, **fields}


def blob_ref(digest, kind, summary=None):
    return {"kind": "blob", "digest": digest, "multiplicity": 1,
            "expected_kind": kind, "expected_summary": summary}


def epoch(born, end, live, *, branch=False):
    return {"type": "epoch", "born": born, "end": end, "live": live,
            "branch_partition": branch}


def leaf(owner, owner_id, *, end=OPEN, value=PRESENT, value_id=1):
    return {"type": "leaf", "term": 1, "owner_id": owner_id,
            "owner_key_hex": encoded_strings([owner]).hex(), "born": 0, "end": end,
            "value_id": value_id, "value_digest": value}


def router(child, lo, hi, *, born=0, end=OPEN, height=0):
    return {"type": "branch", "child": child, "lo": lo, "hi": hi,
            "born": born, "end": end, "height": height}


class FakeGraphIndex:
    """Transport-only fake: pages literal rows/edges, never derives validity."""

    def __init__(self):
        self.descriptor = deepcopy(DESCRIPTOR)
        self.nodes = {}
        self.roots = []
        self.domains = {role: 0 for role in ROLES}
        self.temporal = {"project_id": "project", "latest_cut": 5, "current_root": 50,
                         "leaf_q": 2, "branch_q": 3,
                         "next_term": 1, "next_owner": 1, "next_target": 2}
        self.inventory = {"pages": [], "blobs": [], "blob_refs": []}
        self.requests = []
        self.rewrite_response = None

    def map_page(self, role, page_id, records, *, manifest=True):
        # records are (physical key, decoded row, physical outgoing references).
        records = sorted(records, key=lambda item: item[0])
        root = {"id": page_id, "digest": list(bytes.fromhex(opaque_digest(f"map-{page_id}"))),
                "count": len(records), "first": list(records[0][0]),
                "last": list(records[-1][0]), "height": 0}
        node = {"kind": "map_page", "role": role, "root": root,
                "manifest_root": manifest, "authenticated": True}
        self.nodes[("map_page", page_id)] = (node, [(row, refs) for _, row, refs in records])
        if manifest:
            self.roots.append({"kind": "map_page", "role": role, "root": root})
            self.domains[role] = len(records)
        return root

    def temporal_page(self, page_id, records, *, height=0, lo=MINUS, hi=PLUS,
                      born=0, end=OPEN, q=2):
        self.nodes[("temporal_page", page_id)] = (
            {"kind": "temporal_page", "id": page_id, "height": height,
             "lo": deepcopy(lo), "hi": deepcopy(hi), "born": born, "end": end,
             "q": q, "authenticated": True},
            [(deepcopy(row), []) for row in records],
        )

    def temporal_maps(self, ids, selections):
        self.map_page("temporal_directory", 1, [
            (number.to_bytes(8, "big"),
             {"type": "directory", "id": number, "digest": opaque_digest(f"time-{number}")},
             [{"kind": "temporal_page", "id": number}]) for number in ids
        ])
        self.map_page("temporal_roots", 2, [
            (cut.to_bytes(8, "big"), {"type": "temporal_root", "cut": cut, "child": child}, [])
            for cut, child in selections
        ])

    def dictionaries(self, owners, *, term=LEXICAL):
        term_raw = encoded_strings(term)
        for role, number, key in (("terms", 10, term_raw), ("term_by_id", 11, (1).to_bytes(8, "big"))):
            self.map_page(role, number, [(key, {"type": "term", "role": role, "id": 1,
                                              "key": term, "key_hex": term_raw.hex()}, [])])
        owner_rows, digest_rows, id_rows = [], [], []
        for number, owner in enumerate(owners, 1):
            digest = owner_digest(owner)
            owner_rows.append((bytes.fromhex(digest), {"type": "identity", "role": "owner_keys",
                               "id": number, "digest": digest, "key": [owner],
                               "key_hex": encoded_strings([owner]).hex()}, []))
            for role, key, records in (("owner_by_digest", bytes.fromhex(digest), digest_rows),
                                       ("owner_by_id", number.to_bytes(8, "big"), id_rows)):
                records.append((key, {"type": "dictionary", "role": role,
                                      "id": number, "digest": digest}, []))
        for role, number, records in (("owner_keys", 12, owner_rows),
                                      ("owner_by_digest", 13, digest_rows),
                                      ("owner_by_id", 14, id_rows)):
            self.map_page(role, number, records)
        self.temporal.update(next_term=2, next_owner=len(owners) + 1)

    def finish_inventory(self):
        self.inventory["pages"] = [{"id": number, "bytes": 128}
                                   for kind, number in self.nodes if kind != "blob"]
        self.inventory["pages"].sort(key=lambda row: row["id"])
        blobs = [node for (kind, _), (node, _) in self.nodes.items() if kind == "blob"]
        self.inventory["blobs"] = sorted(
            ({"digest": node["digest"], "bytes": node["bytes"]} for node in blobs), key=lambda row: row["digest"])
        self.inventory["blob_refs"] = sorted(
            ({"digest": node["digest"], "refs": node["stored_refs"]} for node in blobs), key=lambda row: row["digest"])
        return self

    def audit_graph_probe(self, request):
        request = deepcopy(request)
        self.requests.append(request)
        limit = request["limit"]
        if request["op"] == "audit_graph_roots":
            result = envelope(descriptor=self.descriptor, next_page=100, roots=self.roots,
                              domains=[{"role": role, "count": self.domains[role]} for role in ROLES],
                              temporal=self.temporal)
            if hasattr(self, "posting_roots"):
                result["posting_segments"] = {"contract": 1, "base_cut": 2, "root_count": len(self.posting_roots)}
        elif request["op"] == "audit_graph_posting_roots":
            start = request["cursor"]
            rows = self.posting_roots[start:start + limit]
            end = start + len(rows)
            done = end == len(self.posting_roots)
            result = envelope(rows=rows, done=done, next_cursor=None if done else end, total=len(self.posting_roots))
        elif request["op"] == "audit_graph_posting_history":
            changes = self.posting_history[request["role"]]
            cursors = [[row["key"], row["cut"]] for row in changes]
            start = 0 if request["after"] is None else cursors.index(request["after"]) + 1
            rows = changes[start:start + limit]
            end = start + len(rows)
            done = end == len(changes)
            result = envelope(rows=rows, done=done, next_after=None if done else cursors[end - 1])
        elif request["op"] == "audit_graph_node":
            kind = request["kind"]
            identity = request["root"]["id"] if kind == "map_page" else request["digest"] if kind == "blob" else request["id"]
            node, records = self.nodes[(kind, identity)]
            cursor = request["cursor"]
            selected = []
            used = 0
            for row, refs in records[cursor:cursor + limit]:
                size = len(json.dumps(row, separators=(",", ":")).encode()) + len(json.dumps(refs, separators=(",", ":")).encode())
                if used + size > request["byte_limit"]:
                    if not selected:
                        raise AssertionError("fixture byte budget cannot hold one record")
                    break
                selected.append((row, refs))
                used += size
            end = cursor + len(selected)
            result = envelope(node=node, rows=[row for row, _ in selected],
                              refs=[ref for _, refs in selected for ref in refs],
                              cursor=cursor, total_rows=len(records), done=end == len(records),
                              next_cursor=None if end == len(records) else end)
        elif request["op"] == "audit_graph_inventory":
            table = request["table"]
            key = "id" if table == "pages" else "digest"
            after = request["after"]
            records = [row for row in self.inventory[table] if after is None or row[key] > after]
            rows = records[:limit]
            done = len(rows) == len(records)
            result = envelope(table=table, rows=rows, done=done,
                              next_after=None if done else rows[-1][key])
        else:
            raise AssertionError(f"unexpected fixture request {request!r}")
        result = deepcopy(result)
        if self.rewrite_response is not None:
            self.rewrite_response(request, result)
        return result


def empty_graph(*, selections=((0, 50),)):
    index = FakeGraphIndex()
    index.temporal_page(50, [epoch(0, 6, 0)])
    index.temporal_maps([50], selections)
    return index.finish_inventory()


def branch_graph(*, density_drop=False):
    index = FakeGraphIndex()
    split = {"kind": "key", "term": 1, "owner_key_hex": encoded_strings(["c"]).hex()}
    index.dictionaries(["a", "b", "c", "d"])
    index.temporal_page(50, [router(60, MINUS, split), router(70, split, PLUS),
                             epoch(0, 6, 2, branch=True)], height=1, q=3)
    left = [leaf("a", 1), leaf("b", 2, end=3 if density_drop else OPEN)]
    left += [epoch(0, 3, 2), epoch(3, 6, 1)] if density_drop else [epoch(0, 6, 2)]
    index.temporal_page(60, left, hi=split)
    index.temporal_page(70, [leaf("c", 3), leaf("d", 4), epoch(0, 6, 2)], lo=split)
    index.temporal_maps([50, 60, 70], [(0, 50)])
    return index.finish_inventory()


def source_graph(*, revision=1):
    """One used head target; four physical source edges share one empty field."""
    index = FakeGraphIndex()
    index.dictionaries(["a"], term=HEAD)
    identity = IDENTITY[:5] + [revision]
    digits = str(revision).encode("ascii")
    identity_raw = encoded_strings(identity[:5]) + b"i" + b"\1" * len(digits) + b"\0" + digits
    target = hashlib.sha256(identity_raw).hexdigest()
    index.temporal_page(50, [leaf("a", 1, value=target, value_id=2), epoch(0, 6, 1)])
    index.temporal_maps([50], [(0, 50)])
    index.map_page("targets", 15, [(bytes.fromhex(target), {"type": "identity", "role": "targets",
                   "id": 2, "digest": target, "key": identity, "key_hex": identity_raw.hex()}, [])])
    for role, number, key in (("target_by_digest", 16, bytes.fromhex(target)),
                              ("target_by_id", 17, (2).to_bytes(8, "big"))):
        index.map_page(role, number, [(key, {"type": "dictionary", "role": role,
                                           "id": 2, "digest": target}, [])])
    index.temporal["next_target"] = 3
    index.map_page("heads", 18, [(encoded_strings(identity[:5]), {"type": "map_row", "role": "heads",
                   "key": identity[:5], "value": {"revision": revision}}, [])])
    index.map_page("occurrences", 19, [(identity_raw, {"type": "map_row", "role": "occurrences",
                   "key": identity, "value": {"source": SOURCE, "current": True, "retained": True}},
                   [blob_ref(SOURCE, "source-v2")])])
    fields = []
    for name in ("content", "id", "relationships", "title"):
        fields.append(({"type": "blob_edge", "edge_role": "field:" + name, "digest": FIELD,
                        "expected_kind": "field-v2", "expected_summary": None}, [blob_ref(FIELD, "field-v2")]))
    index.nodes[("blob", SOURCE)] = ({"kind": "blob", "digest": SOURCE, "bytes": 512,
        "stored_refs": 1, "authenticated": True, "summary": None, "blob_type": "source-v2",
        "identity": identity}, fields)
    index.nodes[("blob", FIELD)] = ({"kind": "blob", "digest": FIELD, "bytes": 128,
        "stored_refs": 4, "authenticated": True, "summary": None, "blob_type": "field-v2",
        "utf8_bytes": 0, "characters": 0}, [])
    return index.finish_inventory()


def content_tree_graph():
    """Literal structural summaries, not a content/extractor oracle."""
    index = source_graph()
    summaries = {
        TEXT_ROOT: {"digest": TEXT_ROOT, "height": 1, "count": 1, "first": [0] * 8, "last": [0] * 8},
        TEXT_LEAF: {"digest": TEXT_LEAF, "height": 0, "count": 1, "first": [0] * 8, "last": [0] * 8},
        GRAMS: {"digest": GRAMS, "height": 0, "count": 1, "first": [97], "last": [97]},
    }
    def edge(role, digest):
        summary = deepcopy(summaries[digest])
        return ({"type": "blob_edge", "edge_role": role, "digest": digest,
                 "expected_kind": "content-tree-v2", "expected_summary": summary},
                [blob_ref(digest, "content-tree-v2", deepcopy(summary))])
    field = index.nodes[("blob", FIELD)][0]
    field.update(utf8_bytes=1, characters=1)
    index.nodes[("blob", FIELD)] = (field, [edge("text", TEXT_ROOT), edge("grams", GRAMS)])
    for digest, summary in summaries.items():
        index.nodes[("blob", digest)] = (
            {"kind": "blob", "digest": digest, "bytes": 128, "stored_refs": 1,
             "authenticated": True, "summary": deepcopy(summary), "blob_type": "content-tree-v2"},
            [edge("child", TEXT_LEAF)] if digest == TEXT_ROOT else [],
        )
    return index.finish_inventory()


def posting_graph():
    index = source_graph()
    index.binding = {"format_id": POSTING_SEGMENT_FORMAT_ID}
    old_key = IDENTITY[:4] + ["content", "old", "a"]
    new_key = IDENTITY[:4] + ["title", "new", "a"]
    index.map_page("current", 20, [(b"k", {"type": "map_row", "role": "current",
                   "key": old_key.copy(), "value": True}, [])])
    index.map_page("events", 21, [(b"e", {"type": "map_row", "role": "events",
                   "key": old_key + [1], "value": True}, [])])
    index.temporal_page(50, [epoch(0, 6, 0)])
    target = index.nodes[("map_page", 15)][1][0][0]["digest"]
    index.posting_history = {
        "current": [{"key": old_key, "cut": 3, "value": None}, {"key": new_key, "cut": 3, "value": True}],
        "events": [{"key": old_key + [1], "cut": 3, "value": None},
                   {"key": new_key + [1], "cut": 3, "value": True},
                   {"key": new_key + [2], "cut": 4, "value": False}],
        "temporal": [{"key": [1, "a"], "cut": 3, "value": target},
                     {"key": [1, "a"], "cut": 5, "value": None}],
    }
    index.posting_roots = []
    for n, (domain, changes) in enumerate(index.posting_history.items()):
        role = f"posting_{domain}_0"
        records = []
        for i, change in enumerate(changes, 1):
            physical = bytes([i])
            records.append((physical, {"type": "posting_storage_row", "role": role,
                "key_hex": physical.hex(), "value_sha256": opaque_digest(f"{role}-{i}"), "value_bytes": 12,
                "mutation": change}, []))
        root = index.map_page(role, 30 + n, records, manifest=False)
        index.posting_roots.append({"kind": "map_page", "role": role, "root": root})
    return index.finish_inventory()


class RetainedGraphVerifierTests(unittest.TestCase):
    def database(self, binding=BINDING, path=":memory:"):
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("BEGIN")
        return db, RetainedGraphVerifier(db, deepcopy(binding))

    def finish(self, verifier, index, *, limit=1):
        for _ in range(1000):
            before = verifier.progress()
            result = verifier.step(index, max_units=1, limit=limit, byte_limit=8192)
            self.assertEqual(result["units"], before["units"] + (not before["complete_graph"]))
            self.assertFalse(result["source_relation"])
            self.assertFalse(result["qualification_complete"])
            if result["complete_graph"]:
                return result
        self.fail("tiny literal graph did not terminate within 1000 bounded units")

    def rejects(self, index, message):
        _, verifier = self.database()
        with self.assertRaisesRegex(GraphVerificationError, message):
            self.finish(verifier, index)
        self.assertFalse(verifier.progress()["complete_graph"])

    def test_empty_temporal_root_closes_all_manifest_and_physical_domains(self):
        db, verifier = self.database()
        index = empty_graph()
        result = self.finish(verifier, index)
        self.assertEqual((result["objects"], result["pages"], result["blobs"]), (3, 3, 0))
        self.assertEqual((result["incoming_edges"], result["edges_checked"]), (1, 1))
        self.assertEqual((result["inventory_pages"], result["inventory_blobs"], result["inventory_blob_refs"]), (3, 0, 0))
        self.assertEqual(db.execute("SELECT count(*) FROM rgv_domain").fetchone()[0], 15)
        self.assertEqual([r["table"] for r in index.requests if r["op"] == "audit_graph_inventory"],
                         ["pages", "pages", "pages", "blobs", "blob_refs"])
        calls = len(index.requests)
        self.assertEqual(verifier.step(index), result)
        self.assertEqual(len(index.requests), calls)

    def test_posting_tree_resume_and_apply_tombstones_to_final_membership(self):
        index = posting_graph()
        last = None
        expected_extents = {"posting_roots": 3, "posting_history": 7, "effective_current": 1}
        seen = set()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "check.sqlite3"
            for _ in range(1000):
                with sqlite3.connect(path) as db:
                    db.execute("BEGIN")
                    verifier = RetainedGraphVerifier(db, BINDING)
                    result = verifier.step(index, max_units=1, limit=1, byte_limit=8192)
                    projected = project_qualification("graph", result)
                    if result["phase"] in expected_extents:
                        phase, work = RetainedQualification._work("graph", result)
                        seen.add(phase)
                        self.assertEqual((work["completed_units"], work["total_units"], work["unit"]),
                                         (projected["posting_rows_checked"], expected_extents[phase], "checked_graph_rows"))
                        self.assertLessEqual(projected["posting_rows_checked"], projected["posting_rows_total"])
                        if last and last["phase"] == phase and work["completed_units"] > last["posting_rows_checked"]:
                            self.assertTrue(qualification_advanced(last, projected))
                    last = projected
                    if result["complete_graph"]:
                        self.assertEqual(seen, set(expected_extents))
                        self.assertEqual(result["domains_checked"], 18)
                        self.assertEqual(result["posting_history_checked"], 7)
                        self.assertEqual(result["events_checked"], 2)
                        self.assertEqual(result["domain_totals"]["events"], 2)
                        self.assertEqual(result["effective_current_checked"], 1)
                        self.assertEqual(db.execute("SELECT used FROM rgv_target").fetchone()[0], 1)
                        break
            else:
                self.fail("retained bounded graph did not finish across process-style reopen")
        self.assertTrue(all(q["limit"] == 1 for q in index.requests))
        self.assertEqual(len([q for q in index.requests if q["op"] == "audit_graph_posting_roots"]), 3)
        self.assertEqual(len([q for q in index.requests if q["op"] == "audit_graph_posting_history"]), 7)

    def test_posting_roots_reject_aliased_repeated_unbound_undercounted_or_malformed_graphs(self):
        for case, message in (("alias", "aliased"), ("ordinal", "ordinal"), ("under", "allocator|extent|cardinality|orphan"),
                ("foreign", "sealed artifact"), ("omitted", "sealed artifact"), ("leaf", "posting storage"),
                ("cursor", "continuation")):
            with self.subTest(case=case):
                index = posting_graph()
                if case == "foreign":
                    index.binding["format_id"] = FORMAT_ID
                def change(request, result):
                    op = request["op"]
                    if op == "audit_graph_roots" and case == "omitted":
                        del result["posting_segments"]
                    if op == "audit_graph_roots" and case == "under":
                        result["posting_segments"]["root_count"] -= 1
                    if op == "audit_graph_posting_roots" and request["cursor"] == 0:
                        if case == "alias":
                            result["rows"][0]["root"]["id"] = 1
                        if case == "ordinal":
                            result["rows"][0]["role"] = "posting_current_1"
                        if case == "cursor":
                            result["next_cursor"] += 1
                    if op == "audit_graph_node" and request.get("role") == "posting_current_0" and case == "leaf":
                        result["rows"][0]["key_hex"] = "fX"
                index.rewrite_response = change
                self.rejects(index, message)

    def test_posting_history_rejects_false_membership_unbound_targets_and_bad_ranges(self):
        for case, message in (("range", "sealed range"), ("duplicate", "repeats or reorders|repeats an immutable"),
                ("no_prior", "no predecessor"), ("bad_owner", "no selected owner"), ("target", "absent target"),
                ("owner", "crosses scope"), ("event", "presence events"), ("cursor", "continuation"),
                ("ineligible", "not presence")):
            with self.subTest(case=case):
                index = posting_graph()
                current, events, temporal = (index.posting_history[r] for r in ("current", "events", "temporal"))
                if case == "range":
                    current[0]["cut"] = 2
                elif case == "duplicate":
                    current[1]["key"] = current[0]["key"]
                elif case == "no_prior":
                    current[0]["key"][-1] = "ghost"
                elif case == "bad_owner":
                    current[1]["key"][-1] = "ghost"
                elif case == "event":
                    events[-1]["value"] = True
                elif case == "target":
                    temporal[0]["value"] = "ef" * 32
                elif case == "owner":
                    temporal[0]["key"][1] = "b"
                elif case == "ineligible":
                    current[1]["value"] = False
                elif case == "cursor":
                    def corrupt(request, result):
                        if request["op"] == "audit_graph_posting_history" and not result["done"]:
                            result["next_after"] = None
                    index.rewrite_response = corrupt
                self.rejects(index, message)

    def test_posting_physical_and_logical_changes_bind_every_key_cut_and_value(self):
        for case in ("omitted", "extra", "swapped", "metadata_only"):
            with self.subTest(case=case):
                index = posting_graph()
                if case == "omitted":
                    index.posting_history["temporal"].pop()
                    self.rejects(index, "omits an authenticated physical mutation")
                elif case == "extra":
                    index.posting_history["temporal"].append({"key": [1, "a"], "cut": 5, "value": None})
                    self.rejects(index, "repeats or reorders")
                elif case == "swapped":
                    index.posting_history["temporal"][0] = {"key": [1, "a"], "cut": 3, "value": "ef" * 32}
                    self.rejects(index, "matching physical mutation")
                else:
                    # A physical auxiliary/consumed slot can only be omitted
                    # when the independent logical stream has no such mutation.
                    index.nodes[("map_page", 32)][1][1][0]["mutation"] = None
                    self.rejects(index, "matching physical mutation")

    def test_temporal_disabled_or_missing_domain_is_not_complete_graph(self):
        for modification in ("no_temporal", "five_domains", "missing_root"):
            with self.subTest(modification=modification):
                index = empty_graph()
                def change(request, result):
                    if request["op"] != "audit_graph_roots":
                        return
                    if modification == "no_temporal":
                        result["temporal"] = None
                    elif modification == "five_domains":
                        result["domains"] = result["domains"][:5]
                    else:
                        result["roots"] = result["roots"][:1]
                index.rewrite_response = change
                self.rejects(index, "temporal|manifest")

    def test_valid_branch_root_may_be_below_q_but_both_children_meet_q(self):
        _, verifier = self.database()
        result = self.finish(verifier, branch_graph())
        self.assertEqual((result["pages"], result["blobs"], result["incoming_edges"], result["edges_checked"]),
                         (10, 0, 3, 3))

    def test_map_branch_children_are_exhausted_before_inventory_completion(self):
        index = empty_graph()
        children = []
        for number, name in ((21, "a"), (22, "b")):
            children.append(index.map_page("ordinary", number, [(encoded_strings([name]),
                {"type": "map_row", "role": "ordinary", "key": [name], "value": {"fixture": name}}, [])],
                manifest=False))
        root = {"id": 20, "digest": list(bytes.fromhex(opaque_digest("map-20"))),
                "count": 2, "first": children[0]["first"], "last": children[1]["last"], "height": 1}
        index.nodes[("map_page", 20)] = (
            {"kind": "map_page", "role": "ordinary", "root": root,
             "manifest_root": True, "authenticated": True},
            [({"type": "map_child", "root": child}, [{"kind": "map_page", "role": "ordinary", "root": child}])
             for child in children],
        )
        index.roots.append({"kind": "map_page", "role": "ordinary", "root": root})
        index.domains["ordinary"] = 2
        _, verifier = self.database()
        result = self.finish(verifier, index.finish_inventory())
        self.assertEqual((result["pages"], result["objects_checked"], result["inventory_pages"]), (6, 6, 6))
        self.assertEqual([r["cursor"] for r in index.requests if r.get("root", {}).get("id") == 20], [0, 1])

    def test_nonroot_density_is_checked_at_later_local_epoch(self):
        self.rejects(branch_graph(density_drop=True), "density")

    def test_nonroot_branch_uses_branch_q_not_leaf_q_or_root_minimum(self):
        index = FakeGraphIndex()
        index.dictionaries(list("abcdefgh"))
        bounds = [MINUS] + [{"kind": "key", "term": 1,
                            "owner_key_hex": encoded_strings([owner]).hex()} for owner in "ceg"] + [PLUS]
        index.temporal_page(50, [router(60, MINUS, bounds[2], height=1),
            router(70, bounds[2], PLUS, height=1), epoch(0, 6, 2, branch=True)], height=2, q=3)
        for number, start in ((60, 0), (70, 2)):
            index.temporal_page(number, [router(80 + start, bounds[start], bounds[start + 1]),
                router(81 + start, bounds[start + 1], bounds[start + 2]), epoch(0, 6, 2, branch=True)],
                height=1, lo=bounds[start], hi=bounds[start + 2], q=3)
        for slot, owners in enumerate(("ab", "cd", "ef", "gh")):
            index.temporal_page(80 + slot, [leaf(owners[0], 2 * slot + 1),
                leaf(owners[1], 2 * slot + 2), epoch(0, 6, 2)], lo=bounds[slot], hi=bounds[slot + 1])
        index.temporal_maps([50, 60, 70, 80, 81, 82, 83], [(0, 50)])
        _, verifier = self.database()
        with self.assertRaisesRegex(GraphVerificationError, "density"):
            self.finish(verifier, index.finish_inventory())
        # The failing unit first loads page60, so its tentative cursor rolls
        # back. Only the completed root-page checkpoint remains durable.
        progress = verifier.progress()
        self.assertIsNone(progress["coverage"])
        self.assertEqual(progress["page_after"], 50)
        self.assertEqual(progress["edges_checked"], 1)

    def test_branch_root_exception_does_not_allow_a_unary_root(self):
        index = FakeGraphIndex()
        index.dictionaries(["a", "b"])
        index.temporal_page(50, [router(60, MINUS, PLUS), epoch(0, 6, 1, branch=True)], height=1, q=3)
        index.temporal_page(60, [leaf("a", 1), leaf("b", 2), epoch(0, 6, 2)])
        index.temporal_maps([50, 60], [(0, 50)])
        self.rejects(index.finish_inventory(), "density")

    def test_density_exemption_is_interval_local_not_ever_a_root(self):
        # Isolated coverage checkpoint, NOT an otherwise-valid complete graph:
        # a full-range page becoming nonroot would require a unary ancestor root.
        # That ancestor's rejection could mask an incorrect "ever root" exemption.
        db, verifier = self.database()
        state = json.loads(db.execute("SELECT state FROM rgv_state").fetchone()[0])
        state.update(phase="coverage", page_after=0, coverage=None,
                     incoming_edges=2, edges_checked=0)
        db.execute("UPDATE rgv_state SET state=?", (json.dumps(state).encode(),))
        lo, hi = json.dumps(MINUS).encode(), json.dumps(PLUS).encode()
        db.execute("INSERT INTO rgv_temporal VALUES(?,?,?,?,?,?,?)",
                   (50, 0, lo, hi, (0).to_bytes(8, "big"), OPEN.to_bytes(8, "big"), 2))
        db.execute("INSERT INTO rgv_epoch VALUES(?,?,?,?,?)",
                   (50, (0).to_bytes(8, "big"), (6).to_bytes(8, "big"), 1, 0))
        for born, end, root, height in ((0, 3, 1, None), (3, OPEN, 0, 0)):
            db.execute("INSERT INTO rgv_incoming(child,born,end,root,height,lo,hi) VALUES(?,?,?,?,?,?,?)",
                       (50, born.to_bytes(8, "big"), end.to_bytes(8, "big"), root, height, lo, hi))
        index = empty_graph()
        first = verifier.step(index)
        self.assertEqual(first["edges_checked"], 1)  # Root interval permits live1<q2.
        with self.assertRaisesRegex(GraphVerificationError, "density"):
            verifier.step(index)  # The same epoch is nonroot from cut3 onward.
        self.assertFalse(verifier.progress()["complete_graph"])
        self.assertEqual(index.requests, [])

    def test_sparse_root_leaf_remains_exempt_from_leaf_q(self):
        _, verifier = self.database()
        index = FakeGraphIndex()
        index.dictionaries(["a"])
        index.temporal_page(50, [leaf("a", 1), epoch(0, 6, 1)])
        index.temporal_maps([50], [(0, 50)])
        result = self.finish(verifier, index.finish_inventory())
        self.assertEqual(result["edges_checked"], 1)

    def test_consecutive_same_root_selections_coalesce_without_alias(self):
        _, verifier = self.database()
        result = self.finish(verifier, empty_graph(selections=((0, 50), (2, 50), (4, 50))))
        self.assertEqual((result["incoming_edges"], result["edges_checked"]), (1, 1))

    def test_root_timeline_requires_genesis_and_current_root(self):
        self.rejects(empty_graph(selections=((1, 50),)), "genesis")
        index = empty_graph()
        index.temporal["current_root"] = 90
        self.rejects(index, "current root")

    def test_root_switch_rejects_uncovered_tail_and_interior_lifetime(self):
        # Each leaf is a locally valid full-range root; no malformed router gaps.
        for interior in (False, True):
            with self.subTest(interior=interior):
                index = FakeGraphIndex()
                if interior:
                    index.temporal_page(50, [epoch(0, 6, 0)])
                    index.temporal_page(60, [epoch(2, 3, 0)], born=2, end=3)
                    selections = [(0, 50), (2, 60), (3, 50)]
                else:
                    index.temporal_page(50, [epoch(0, 4, 0)], end=4)
                    index.temporal_page(60, [epoch(3, 6, 0)], born=3)
                    index.temporal["current_root"] = 60
                    selections = [(0, 50), (3, 60)]
                index.temporal_maps([50, 60], selections)
                self.rejects(index.finish_inventory(), "coverage.*(gap|tail)")

    def test_temporal_child_key_rectangle_and_height_must_match_parent(self):
        index = branch_graph()
        index.nodes[("temporal_page", 60)][0]["hi"] = {
            "kind": "key", "term": 1, "owner_key_hex": encoded_strings(["d"]).hex()}
        self.rejects(index, "rectangle")
        # A locally valid root of height2 has locally valid height1 routers;
        # those routers point at actual leaf bodies, exposing cross-page height.
        index = branch_graph()
        node, records = index.nodes[("temporal_page", 50)]
        node["height"] = 2
        records[0][0]["height"] = records[1][0]["height"] = 1
        self.rejects(index, "rectangle")

    def test_overlapping_incoming_parents_are_not_collapsed_to_a_set(self):
        index = FakeGraphIndex()
        split = {"kind": "key", "term": 1, "owner_key_hex": encoded_strings(["c"]).hex()}
        index.dictionaries(["a", "b", "c", "d"])
        index.temporal_page(50, [leaf("a", 1), leaf("b", 2), epoch(0, 6, 2)], hi=split)
        index.temporal_page(60, [leaf("c", 3), leaf("d", 4), epoch(0, 6, 2)], lo=split)
        for number, born, end, epoch_end in ((80, 0, 4, 4), (90, 3, OPEN, 6)):
            index.temporal_page(number, [router(50, MINUS, split, born=born, end=end),
                router(60, split, PLUS, born=born, end=end), epoch(born, epoch_end, 2, branch=True)],
                height=1, born=born, end=end, q=3)
        index.temporal["current_root"] = 90
        index.temporal_maps([50, 60, 80, 90], [(0, 80), (3, 90)])
        _, verifier = self.database()
        with self.assertRaisesRegex(GraphVerificationError, "coverage.*overlap"):
            self.finish(verifier, index.finish_inventory())
        # P80 also has a root-tail gap; child50 sorts first, so this assertion
        # proves rejection is the child incoming overlap, not that other defect.
        progress = verifier.progress()
        self.assertEqual(progress["coverage"]["id"], 50)
        self.assertEqual(progress["coverage"]["next"], 4)
        self.assertEqual(progress["edges_checked"], 1)

    def test_missing_child_ids_before_between_and_after_directory_bodies(self):
        for missing in (40, 65, 90):
            with self.subTest(missing=missing):
                index = branch_graph()
                # Remove the old child's directory entry and body too: otherwise
                # an earlier orphan failure would mask the absent-edge check.
                node, records = index.nodes[("temporal_page", 50)]
                records[0][0]["child"] = missing
                del index.nodes[("temporal_page", 60)]
                index.roots = [root for root in index.roots if root["role"] not in {"temporal_directory", "temporal_roots"}]
                index.temporal_maps([50, 70], [(0, 50)])
                self.rejects(index.finish_inventory(), "absent child")

    def test_duplicate_physical_page_across_manifest_roles_is_rejected(self):
        index = empty_graph()
        alias = deepcopy(index.roots[0])
        alias["role"] = "ordinary"
        index.roots.append(alias)
        index.domains["ordinary"] = 1
        self.rejects(index, "aliased")

    def test_source_field_edges_count_multiplicity_not_distinct_digests(self):
        _, verifier = self.database()
        index = source_graph()
        result = self.finish(verifier, index)
        self.assertEqual((result["pages"], result["blobs"], result["objects_checked"]), (13, 2, 15))
        self.assertEqual((result["inventory_blobs"], result["inventory_blob_refs"]), (2, 2))
        self.assertEqual((result["heads_checked"], result["events_checked"], result["root_records_checked"],
                          result["targets_checked"], result["domains_checked"]), (1, 0, 1, 1, 15))
        self.assertEqual(result["domain_totals"], {"heads": 1, "events": 0, "temporal_roots": 1, "targets": 1})
        field_calls = [r for r in index.requests if r.get("digest") == FIELD]
        self.assertEqual(len(field_calls), 1)
        # Literal decoded presence events exercise the verifier's actual ordered
        # alternation checks; native event encoding remains outside this fake.
        _, event_verifier = self.database()
        event_index = source_graph()
        event_index.map_page("events", 20, [(bytes([ordinal]),
            {"type": "map_row", "role": "events", "key": LEXICAL + [ordinal], "value": present}, [])
            for ordinal, present in ((1, True), (2, False))])
        checked = self.finish(event_verifier, event_index.finish_inventory())
        self.assertEqual(checked["events_checked"], 2)
        self.assertEqual(checked["domain_totals"]["events"], 2)

    def test_revision_identity_is_not_narrowed_to_a_sqlite_or_u64_integer(self):
        # Scientific revision naturals are distinct from the bounded cut domain.
        revision = 1208925819614629174706193
        db, verifier = self.database()
        result = self.finish(verifier, source_graph(revision=revision))
        self.assertTrue(result["complete_graph"])
        rows = db.execute("SELECT revision FROM rgv_head ORDER BY side").fetchall()
        self.assertEqual([bytes(row[0]) for row in rows],
                         [b"1208925819614629174706193", b"1208925819614629174706193"])

    def test_content_tree_graph_closes_every_summary_and_physical_child(self):
        _, verifier = self.database()
        result = self.finish(verifier, content_tree_graph())
        self.assertEqual((result["pages"], result["blobs"], result["objects_checked"]), (13, 5, 18))
        self.assertEqual((result["inventory_blobs"], result["inventory_blob_refs"]), (5, 5))

    def test_content_tree_actual_summary_must_equal_complete_parent_reference(self):
        for changed in ("count", "fences"):
            with self.subTest(changed=changed):
                index = content_tree_graph()
                summary = index.nodes[("blob", TEXT_LEAF)][0]["summary"]
                # Keep the returned child summary locally possible: two keys
                # with distinct fences, or one key with equal shifted fences.
                summary["last"] = [1] * 8
                if changed == "count":
                    summary["count"] = 2
                else:
                    summary["first"] = [1] * 8
                self.rejects(index, "referenced kind, summary or identity")

    def test_content_tree_reference_cannot_preserve_or_increase_height(self):
        for height in (1, 2):
            with self.subTest(height=height):
                index = content_tree_graph()
                row, refs = index.nodes[("blob", TEXT_ROOT)][1][0]
                row["expected_summary"]["height"] = height
                refs[0]["expected_summary"]["height"] = height
                self.rejects(index, "strictly descend")

    def test_refcount_locally_consistent_but_not_equal_to_incoming_edges_fails(self):
        index = source_graph()
        index.nodes[("blob", FIELD)][0]["stored_refs"] = 5
        index.finish_inventory()
        self.rejects(index, "multiplicity")

    def test_orphan_page_or_blob_or_bodiless_ref_inventory_cannot_close(self):
        for table, row in (("pages", {"id": 90, "bytes": 128}),
                           ("blobs", {"digest": "ee" * 32, "bytes": 32}),
                           ("blob_refs", {"digest": "ee" * 32, "refs": 1})):
            with self.subTest(table=table):
                index = source_graph()
                index.inventory[table].append(row)
                self.rejects(index, "orphan")

    def test_inventory_must_include_every_previously_authenticated_body_and_ref(self):
        for table in ("pages", "blobs", "blob_refs"):
            with self.subTest(table=table):
                index = source_graph()
                index.inventory[table].pop()
                self.rejects(index, "omits")

    def test_head_target_and_source_qualified_identity_are_checked(self):
        index = source_graph()
        index.nodes[("blob", SOURCE)][0]["identity"] = IDENTITY[:5] + [2]
        self.rejects(index, "identity")
        index = source_graph()
        index.nodes[("map_page", 18)][1][0][0]["value"]["revision"] = 2
        self.rejects(index, "heads differ")

    def test_native_local_success_cannot_promote_whole_graph_success(self):
        index = empty_graph()
        def promote(_request, result):
            result["complete_graph"] = True
        index.rewrite_response = promote
        self.rejects(index, "qualification scope")

    def test_node_continuation_cannot_skip_rows_or_make_no_progress(self):
        for skip in (True, False):
            with self.subTest(skip=skip):
                index = branch_graph()
                def change(request, result):
                    if request["op"] != "audit_graph_node":
                        return
                    if skip:
                        result["next_cursor"] = request["cursor"] + 2
                    else:
                        result.update(rows=[], refs=[], done=False, next_cursor=request["cursor"])
                index.rewrite_response = change
                self.rejects(index, "omits|progress")

    def test_immutable_node_header_cannot_change_between_bounded_pages(self):
        index = branch_graph()
        def change(request, result):
            if request.get("kind") == "temporal_page" and request.get("cursor") == 1:
                result["node"]["born"] = 1
        index.rewrite_response = change
        self.rejects(index, "changed during immutable traversal")

    def test_failed_unit_rolls_back_rows_and_frontier_even_if_caller_commits(self):
        db, verifier = self.database()
        index = branch_graph()
        verifier.step(index)  # Commit the root frontier separately.
        db.commit()
        before = "\n".join(db.iterdump())
        def mismatch(request, result):
            if request["op"] == "audit_graph_node":
                result["refs"] = []  # Directory rows enqueue only after validation.
        index.rewrite_response = mismatch
        db.execute("BEGIN")
        with self.assertRaisesRegex(GraphVerificationError, "references"):
            verifier.step(index, limit=3)
        db.commit()
        self.assertEqual("\n".join(db.iterdump()), before)
        index.rewrite_response = None
        db.execute("BEGIN")
        db.execute("CREATE TEMP TRIGGER fail_graph_counter BEFORE UPDATE ON rgv_domain BEGIN SELECT RAISE(ABORT,'fixture graph write'); END")
        before_error = "\n".join(db.iterdump())
        with self.assertRaises(GraphVerificationError) as caught:
            verifier.step(index, max_units=3, limit=3)
        self.assertIsInstance(caught.exception.__cause__, sqlite3.IntegrityError)
        self.assertEqual("\n".join(db.iterdump()), before_error)
        self.assertFalse(verifier.progress()["complete_graph"])
        db.execute("DROP TRIGGER fail_graph_counter")
        self.finish(verifier, index)

    def test_stop_and_expired_deadline_do_no_work_or_probe(self):
        db, verifier = self.database()
        index = empty_graph()
        before = "\n".join(db.iterdump())
        initial = verifier.progress()
        self.assertEqual(verifier.step(index, stop_requested=lambda: True), initial)
        self.assertEqual(verifier.step(index, deadline_monotonic=0.0), initial)
        self.assertEqual(index.requests, [])
        self.assertEqual("\n".join(db.iterdump()), before)
        # The caller's aggregate row budget is not multiplied by the requested
        # page width. Three returned rows exhaust it in one native response.
        index = branch_graph()
        verifier.step(index)  # Fixed root manifest is its own phase boundary.
        prior = verifier.progress()
        calls = len(index.requests)
        after = verifier.step(index, max_units=3, limit=128)
        self.assertEqual(len(index.requests) - calls, 1)
        self.assertEqual(index.requests[-1]["limit"], 3)
        self.assertEqual(after["map_rows_checked"] - prior["map_rows_checked"], 3)
        self.assertEqual(after["units"] - prior["units"], 1)

    def test_stop_is_polled_between_units_within_one_step(self):
        _, verifier = self.database()
        index = empty_graph()
        stops = iter((False, True))
        result = verifier.step(index, max_units=64, stop_requested=lambda: next(stops))
        self.assertEqual((result["units"], result["phase"]), (1, "walk"))
        self.assertEqual(len(index.requests), 1)

    def test_reopen_every_unit_preserves_exact_probe_and_coverage_checkpoint(self):
        def many_epochs():
            index = branch_graph()
            node, rows = index.nodes[("temporal_page", 60)]
            rows[-1:] = [(epoch(0, 3, 2), []), (epoch(3, 6, 2), [])]
            return index.finish_inventory()
        _, baseline = self.database()
        baseline_index = many_epochs()
        expected = self.finish(baseline, baseline_index)
        self.assertEqual((expected["coverage_epochs_checked"], expected["edges_checked"]), (4, 3))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.sqlite"
            index = many_epochs()
            db = sqlite3.connect(path)
            try:
                db.execute("BEGIN")
                verifier = RetainedGraphVerifier(db, deepcopy(BINDING))
                db.commit()
                for _ in range(1000):
                    before = verifier.progress()
                    db.execute("BEGIN")
                    after = verifier.step(index, max_units=1, limit=1, byte_limit=8192)
                    self.assertEqual(after["units"], before["units"] + 1)
                    if after["phase"] == "walk" and after["last_object"] is not None:
                        local = after["last_object"]
                        self.assertLessEqual(local["checked_rows"], local["total_rows"])
                        self.assertNotIn("id", local)
                    db.commit()
                    db.close()
                    db = sqlite3.connect(path)
                    db.execute("BEGIN")
                    verifier = RetainedGraphVerifier(db, deepcopy(BINDING))
                    self.assertEqual(verifier.progress(), after)
                    db.commit()
                    if after["complete_graph"]:
                        break
                else:
                    self.fail("reopened graph fixture did not finish")
                self.assertEqual(after, expected)
                self.assertEqual(index.requests, baseline_index.requests)
                self.assertTrue(any(r.get("cursor", 0) > 0 for r in index.requests))
            finally:
                db.close()
        # Absent additive counters on a compatible old continuation remain
        # unknown through real later work, rather than acquiring a false zero.
        db, legacy = self.database()
        state = legacy._state()
        for key in ("domains_checked", "heads_checked", "events_checked", "root_records_checked", "targets_checked", "coverage_epochs_checked"):
            del state[key]
        legacy._save(state)
        result = self.finish(legacy, source_graph())
        for key in ("domains_checked", "heads_checked", "root_records_checked", "targets_checked", "coverage_epochs_checked"):
            self.assertIsNone(result[key])
        for stop_during_response in (False, True):
            with self.subTest(stop_during_response=stop_during_response):
                self._late_response_reopens_exact_prefix(stop_during_response)

    def _late_response_reopens_exact_prefix(self, stop_during_response):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "deadline.sqlite"
            index = branch_graph()
            db = sqlite3.connect(path)
            try:
                db.execute("BEGIN")
                verifier = RetainedGraphVerifier(db, deepcopy(BINDING))
                verifier.step(index)
                db.commit()
                before, calls = verifier.progress(), len(index.requests)
                clock = [100.0]
                stopped = [False]
                def late_during_response(_request, _response):
                    if stop_during_response:
                        stopped[0] = True
                    else:
                        clock[0] = 102.0
                index.rewrite_response = late_during_response
                db.execute("BEGIN")
                with patch("research_core.retained_rebuild_graph_verify.time.monotonic", side_effect=lambda: clock[0]):
                    after = verifier.step(index, max_units=256, limit=2, deadline_monotonic=101.0,
                                          stop_requested=lambda: stopped[0])
                self.assertEqual(len(index.requests), calls + 1)
                self.assertEqual(after["units"], before["units"] + 1)
                self.assertEqual(after["map_rows_checked"], before["map_rows_checked"] + 2)
                self.assertFalse(after["complete_graph"])
                first = index.requests[-1]
                key = f"p:{first['root']['id']:020d}"
                self.assertEqual(db.execute("SELECT cursor FROM rgv_object WHERE key=?", (key,)).fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT seen FROM rgv_domain WHERE role='temporal_directory'").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM rgv_object WHERE priority=1").fetchone()[0], 2)
                db.commit()
                saved = "\n".join(db.iterdump())
                db.close()
                db = sqlite3.connect(path)
                db.execute("BEGIN")
                verifier = RetainedGraphVerifier(db, deepcopy(BINDING))
                self.assertEqual(verifier.progress(), after)
                self.assertEqual("\n".join(db.iterdump()), saved)
                index.rewrite_response = None
                verifier.step(index, max_units=1, limit=128)
                self.assertEqual(index.requests[-1]["cursor"], 2)
                db.rollback()
                db.execute("BEGIN")
                self.assertEqual(verifier.progress(), after)
                self.finish(verifier, index)
            finally:
                db.close()

    def test_outer_rollback_replays_only_the_uncommitted_probe(self):
        db, verifier = self.database()
        index = branch_graph()
        verifier.step(index, limit=1)
        db.commit()
        saved = verifier.progress()
        db.execute("BEGIN")
        verifier.step(index, limit=1)
        request = deepcopy(index.requests[-1])
        db.rollback()
        db.execute("BEGIN")
        verifier = RetainedGraphVerifier(db, deepcopy(BINDING))
        self.assertEqual(verifier.progress(), saved)
        verifier.step(index, limit=1)
        self.assertEqual(index.requests[-1], request)
        self.assertEqual(request["op"], "audit_graph_node")

    def test_checkpoint_binding_and_live_descriptor_cannot_be_swapped(self):
        db, verifier = self.database()
        db.commit()
        for key, value in (("request_sha256", "99" * 32), ("target_descriptor", {"other": "target"}),
                           ("project_id", "another-project"), ("target_cut", 4)):
            with self.subTest(key=key):
                binding = deepcopy(BINDING)
                binding[key] = value
                db.execute("BEGIN")
                with self.assertRaisesRegex(GraphVerificationError, "another request"):
                    RetainedGraphVerifier(db, binding)
                db.rollback()
        index = empty_graph()
        index.descriptor = {"different": "target"}
        db.execute("BEGIN")
        with self.assertRaisesRegex(GraphVerificationError, "descriptor"):
            verifier.step(index)
        self.assertEqual(index.requests, [])

    def test_descriptor_is_rechecked_during_a_nonprobe_phase(self):
        _, verifier = self.database()
        index = empty_graph()
        for _ in range(20):
            if verifier.progress()["phase"] == "domains":
                break
            verifier.step(index)
        self.assertEqual(verifier.progress()["phase"], "domains")
        saved = verifier.progress()
        calls = len(index.requests)
        index.descriptor = {"different": "target"}
        with self.assertRaisesRegex(GraphVerificationError, "descriptor"):
            verifier.step(index)
        self.assertEqual(verifier.progress(), saved)
        self.assertEqual(len(index.requests), calls)

    def test_work_requires_outer_transaction_and_bounded_arguments(self):
        db, verifier = self.database()
        db.commit()
        with self.assertRaisesRegex(GraphVerificationError, "transaction"):
            verifier.step(empty_graph())
        for arguments in ({"max_units": 0}, {"limit": 0}, {"limit": 129},
                          {"byte_limit": 1023}, {"byte_limit": 16777217}):
            with self.subTest(arguments=arguments):
                db.execute("BEGIN")
                with self.assertRaisesRegex(GraphVerificationError, "budget"):
                    verifier.step(empty_graph(), **arguments)
                db.rollback()


if __name__ == "__main__":
    unittest.main()
