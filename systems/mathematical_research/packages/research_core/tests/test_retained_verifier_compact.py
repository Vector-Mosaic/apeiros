"""Compact private verifier storage must preserve exact scientific equality.

Run on RH staging. These bounded fixtures use literal source selections and
transport rows, not builder/native output as their expectation oracle. They
exercise private storage and continuation, not full-corpus scale feasibility.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.retained_rebuild_verify import (  # noqa: E402
    PRESENT, RetainedVerifier, VerificationError, _key,
)


DESCRIPTOR = {"fixture": "compact-independent-verifier"}
CUT = 63
IDENTITY = "owner\0\U00010000-" + "long-qualified-identity-" * 8
MISSION = "mission\0\U00010000"
SCOPE = ["project", MISSION, "root", "evidence"]


def binding():
    return {"request_sha256": "a" * 64, "target_descriptor": DESCRIPTOR,
            "project_id": "project", "source_cut": CUT, "target_cut": CUT}


def metadata(revision, *, identity=IDENTITY):
    return {"project_id": "project", "mission_id": MISSION,
            "variant": "root", "kind": "evidence", "identity": identity,
            "revision": revision, "payload_digest": "b" * 64,
            "origin_commit": 0, "source_origin_commit": None,
            "selected_at_commit": None, "retired_at_commit": None,
            "inventory_metadata": {}}


def literal_history(*, split=False):
    """Sixteen cycles: select R1, retire it, then select R2.

    R1 has literal facts a/b/ab; R2 has a/c/ac. The retirement interval is
    a real one-cut hole. A shared a across a cycle boundary may coalesce,
    but the hole must never disappear. Only R2 is current at the endpoint.
    """
    rows = []
    for cycle in range(16):
        start = 4 * cycle
        for revision, born, end, grams in (
                (1, start, start + 1, ("a", "b", "ab")),
                (2, start + 2, None if cycle == 15 else start + 4, ("a", "c", "ac"))):
            fragments = [(born, end)]
            if split and revision == 2:
                fragments = [(born, born + 1), (born + 1, end)]
            for left, right in fragments:
                rows.append((["head", *SCOPE], IDENTITY,
                             [*SCOPE, IDENTITY, revision], left, right))
                rows.extend((["lexical", *SCOPE, "body", gram], IDENTITY,
                             PRESENT, left, right) for gram in grams)
    return rows


class LiteralIndex:
    """Literal exports with native IDs unrelated to private insertion order."""

    descriptor = DESCRIPTOR

    def __init__(self, rows):
        terms = sorted({tuple(row[0]) for row in rows}, key=_key)
        # Large, sparse, reverse-ranked IDs prevent accidental reliance on
        # int64 coercion, native dictionary order or shared private IDs.
        term_ids = {term: 2**63 + 1000003 * (len(terms) - ordinal)
                    for ordinal, term in enumerate(terms)}
        targets = sorted({tuple(row[2]) for row in rows if row[0][0] == "head"}, key=_key)
        self.pages = {
            "terms": [{"key": list(term), "value": term_ids[term]} for term in terms],
            "targets": [{"key": [hashlib.sha256(_key(target)).hexdigest()],
                         "value": list(target)} for target in targets],
            "fragments": [{"page_id": ordinal + 1, "term": term_ids[tuple(term)],
                           "owner": [owner], "born": born, "end": end,
                           "value": (hashlib.sha256(_key(value)).hexdigest()
                                     if term[0] == "head" else value)}
                          for ordinal, (term, owner, value, born, end) in enumerate(rows)],
        }
        # The compact union must handle arbitrary physical fragment arrival.
        self.pages["fragments"].reverse()

    def temporal_info(self):
        return {"enabled": True, "project_id": "project", "latest_cut": CUT}

    def audit_temporal(self, role, *, after=None, limit=128):
        offset = 0 if after is None else after[0]
        items = self.pages[role][offset:offset + limit]
        end = offset + len(items)
        more = end < len(self.pages[role])
        return {"items": items, "has_more": more,
                "next_after": [end] if more else None}


class CompactVerifierTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "verifier.sqlite3"
        self._open()
        self.verifier = RetainedVerifier(self.db, binding())

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def _open(self):
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("BEGIN")

    def checkpoint(self):
        self.db.execute("COMMIT")
        self.db.close()
        self._open()
        self.verifier = RetainedVerifier(self.db, binding())

    @staticmethod
    def snapshot(connection):
        # SQL dump/quote helpers truncate TEXT at embedded NUL. Preserve the
        # actual SQLite values here, including the deliberately qualified NUL
        # owner strings, instead of comparing a lossy text serialization.
        schema = tuple(connection.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE name LIKE 'rv_%' ORDER BY name"))
        tables = tuple((name, tuple(sorted(connection.execute(f'SELECT * FROM "{name}"'), key=repr)))
                       for name, kind, _ in schema if kind == "table")
        return schema, tables

    def derive(self, *, timeline=True):
        self.verifier.finish_sources(include_timeline=timeline)
        for _ in range(4096):
            if self.verifier.progress()["phase"] == "observe":
                return
            self.verifier.derive_step(max_units=7)
        self.fail("bounded independent fixture did not finish derivation")

    def history(self):
        # Reverse scientific order is deliberate: IDs are private storage,
        # never revision order or selection order.
        for revision, text in ((2, "ac"), (1, "ab")):
            key = self.verifier.add_source(metadata(revision), current=revision == 2)
            self.verifier.add_field_chunk(key, "body", offset=0, body=text.encode(), final=True)
        for cycle in range(16):
            start = 4 * cycle
            self.verifier.add_selection("evidence", IDENTITY, "", start, 1)
            self.verifier.add_selection("evidence", IDENTITY, "", start + 1, None, retired_revision=1)
            self.verifier.add_selection("evidence", IDENTITY, "", start + 2, 2)
        self.derive()

    def observe(self, index, *, reopen=False):
        for _ in range(4096):
            if self.verifier.progress()["timeline_done"]:
                return
            self.verifier.observe_timeline_step(index, limit=7, max_units=7)
            if reopen:
                self.checkpoint()
        self.fail("bounded independent fixture did not finish timeline comparison")

    def decoded_intervals(self, side):
        rows = self.db.execute(
            "SELECT t.key,o.value,v.value,i.born,i.end FROM rv_interval i "
            "JOIN rv_term t ON t.id=i.term JOIN rv_owner o ON o.id=i.owner "
            "JOIN rv_value v ON v.id=i.value WHERE i.side=?", (side,))
        return {(bytes(term), owner, bytes(value), born, end)
                for term, owner, value, born, end in rows}

    def test_dense_sources_preserve_external_keys_and_scientific_order(self):
        revisions = (2**100, 2, 10, 2**63 + 17)
        for revision in revisions:
            key = self.verifier.add_source(metadata(revision), current=revision == 2**100)
            self.assertEqual(key, [*SCOPE, IDENTITY, revision])
            self.verifier.add_field_chunk(key, "body", offset=0, body=b"aba", final=True)
            self.verifier.add_ordinary(["fixture"], [revision], {"revision": revision},
                                      source_key=key, scope="retained")
        ids = [row[0] for row in self.db.execute("SELECT id FROM rv_source ORDER BY id")]
        self.assertEqual(ids, [1, 2, 3, 4])
        self.assertEqual(self.db.execute("SELECT fact_count FROM rv_source ORDER BY id").fetchall(),
                         [(5,), (5,), (5,), (5,)])
        scientific_order = [json.loads(row[0])[-1]
                            for row in self.db.execute("SELECT key_json FROM rv_source ORDER BY key")]
        self.assertEqual(scientific_order, sorted(revisions))
        for table in ("rv_field", "rv_text", "rv_fact", "rv_position", "rv_source_ordinary",
                      "rv_span", "rv_content", "rv_native_field"):
            with self.subTest(table=table):
                columns = {row[1]: row[2] for row in self.db.execute(f"PRAGMA table_info({table})")}
                self.assertEqual(columns["source"].upper(), "INTEGER")
                self.assertFalse(self.db.execute(
                    f"SELECT 1 FROM {table} WHERE typeof(source)!='integer' LIMIT 1").fetchone())
        self.derive(timeline=False)
        self.assertNotIn("key_json", {row[1] for row in self.db.execute("PRAGMA table_info(rv_expected)")})
        head = self.db.execute("SELECT value FROM rv_expected WHERE role='heads'").fetchone()[0]
        self.assertEqual(json.loads(head), {"revision": 2**100})
        self.assertEqual(self.verifier.progress()["sources"], 4)

    def test_repeated_source_keeps_one_id_and_conflicting_metadata_fails(self):
        value = metadata(1)
        self.verifier.add_source(value, current=True, retained=False)
        first = self.db.execute("SELECT id FROM rv_source").fetchone()[0]
        self.verifier.add_source(value, retained=True)
        self.assertEqual(self.db.execute("SELECT id,current,retained FROM rv_source").fetchall(), [(first, 1, 1)])
        with self.assertRaisesRegex(VerificationError, "conflicting qualification"):
            self.verifier.add_source({**value, "payload_digest": "c" * 64})
        self.assertEqual(self.verifier.progress()["sources"], 1)

    def test_compact_expected_relation_preserves_duplicate_conflict_check(self):
        self.verifier.add_ordinary(["fixture\0"], [2], {"value": "\U00010000"})
        self.verifier.add_ordinary(["fixture\0"], [2], {"value": "\U00010000"})
        self.verifier.add_ordinary(["fixture\0"], ["2"], {"value": "\U00010000"})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_expected").fetchone()[0], 2)
        with self.assertRaisesRegex(VerificationError, "conflicting duplicate keys"):
            self.verifier.add_ordinary(["fixture\0"], [2], {"value": "changed"})

    def test_out_of_order_bridge_and_dictionary_allocations_rollback_and_reopen(self):
        term = ["lexical", *SCOPE, "body", "a"]
        self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, 0, 2)
        self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, 4, 6)
        self.checkpoint()
        before = self.snapshot(self.db)
        self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, 2, 4)
        self.verifier.add_source(metadata(2**100, identity="new-source\0\U00010000"))
        self.verifier._raw_interval("expected", ["head", *SCOPE], "new-source\0\U00010000",
                                    [*SCOPE, "new-source\0\U00010000", 2**100], 0, None)
        after = self.snapshot(self.db)
        self.db.execute("ROLLBACK")
        self.db.close()
        self._open()
        self.verifier = RetainedVerifier(self.db, binding())
        self.assertEqual(self.snapshot(self.db), before)
        self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, 2, 4)
        self.verifier.add_source(metadata(2**100, identity="new-source\0\U00010000"))
        self.verifier._raw_interval("expected", ["head", *SCOPE], "new-source\0\U00010000",
                                    [*SCOPE, "new-source\0\U00010000", 2**100], 0, None)
        self.assertEqual(self.snapshot(self.db), after)
        self.checkpoint()
        self.assertEqual(self.snapshot(self.db), after)
        intervals = self.decoded_intervals("expected")
        self.assertIn((canonical_json_bytes(term), IDENTITY, canonical_json_bytes(PRESENT), 0, 6), intervals)
        self.assertEqual(len(intervals), 2)

    def test_adjacency_does_not_erase_gap_or_value_change(self):
        term = ["head", *SCOPE]
        first, second = [*SCOPE, IDENTITY, 1], [*SCOPE, IDENTITY, 2]
        for value, born, end in ((first, 4, 5), (second, 5, 7), (first, 0, 2), (first, 2, 3)):
            self.verifier._raw_interval("expected", term, IDENTITY, value, born, end)
        self.assertEqual(self.decoded_intervals("expected"), {
            (canonical_json_bytes(term), IDENTITY, canonical_json_bytes(first), 0, 3),
            (canonical_json_bytes(term), IDENTITY, canonical_json_bytes(first), 4, 5),
            (canonical_json_bytes(term), IDENTITY, canonical_json_bytes(second), 5, 7),
        })

    def test_duplicate_overlap_and_open_interval_overlap_fail_before_coalescence(self):
        term = ["lexical", *SCOPE, "body", "a"]
        self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, 2, 6)
        self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, 8, None)
        for born, end in ((2, 6), (1, 3), (3, 5), (5, 7), (7, 9), (9, None)):
            with self.subTest(born=born, end=end):
                before = self.snapshot(self.db)
                with self.assertRaisesRegex(VerificationError, "overlap|repeat"):
                    self.verifier._raw_interval("expected", term, IDENTITY, PRESENT, born, end)
                self.assertEqual(self.snapshot(self.db), before)

    def test_dictionary_identity_is_exact_canonical_bytes_not_normalized_text(self):
        values = ("x\0y", "x", "\u00e9", "e\u0301", "\U00010000")
        for value in values:
            self.verifier._raw_interval("expected", ["lexical", *SCOPE, "body", value],
                                        value, PRESENT, 0, 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_term").fetchone()[0], len(values))
        self.assertEqual({row[0] for row in self.db.execute("SELECT value FROM rv_owner")}, set(values))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_value").fetchone()[0], 1)
        self.assertEqual({bytes(row[0]) for row in self.db.execute("SELECT key FROM rv_term")},
                         {canonical_json_bytes(["lexical", *SCOPE, "body", value]) for value in values})

    def test_high_multiplicity_literal_history_accepts_reversed_physical_splits(self):
        self.history()
        self.observe(LiteralIndex(literal_history(split=True)), reopen=True)
        status = self.verifier.progress()
        self.assertTrue(status["timeline_done"])
        self.assertFalse(status["qualification_complete"])
        self.assertEqual(status["selections"], 48)
        self.assertEqual(status["spans"], 32)
        self.assertEqual(status["span_rows_total"], 128)
        self.assertEqual(status["span_rows"], 128)
        self.assertEqual(status["expected_normalized_rows"], 128)
        self.assertEqual(status["actual_raw_intervals"], 192)
        self.assertEqual(status["actual_normalized_rows"], 192)
        # 32 head intervals, 17 intervals for shared a (16 true holes),
        # and 16 intervals each for b/ab/c/ac.
        self.assertEqual(status["expected_normalized_intervals"], 113)
        self.assertEqual(status["actual_normalized_intervals"], 113)
        self.assertEqual(status["compared_intervals"], 113)
        self.assertEqual(self.decoded_intervals("expected"), self.decoded_intervals("actual"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_term").fetchone()[0], 6)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_owner").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_value").fetchone()[0], 3)
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rv_interval_raw'").fetchone())
        indices = {row[1]: row for row in self.db.execute("PRAGMA index_list(rv_interval)")}
        for name in ("rv_interval_value", "rv_interval_endpoint"):
            self.assertEqual(indices[name][4], 1, name)
            sql = self.db.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
            self.assertIn("WHEREhead=1", "".join(sql.split()))
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM rv_interval i JOIN rv_term t ON t.id=i.term "
            "WHERE i.head!=(t.kind='head') LIMIT 1").fetchone())

    def test_missing_middle_fragment_is_detected_despite_unchanged_endpoint(self):
        self.history()
        rows = [row for row in literal_history(split=True)
                if not (row[0][-1] == "a" and row[3] == 6)]
        with self.assertRaisesRegex(VerificationError, "complete temporal relation"):
            self.observe(LiteralIndex(rows))

    def test_spurious_bridge_across_retirement_gap_is_detected(self):
        self.history()
        rows = literal_history(split=True)
        rows.append((["lexical", *SCOPE, "body", "a"], IDENTITY, PRESENT, 5, 6))
        with self.assertRaisesRegex(VerificationError, "complete temporal relation"):
            self.observe(LiteralIndex(rows))

    def test_unselected_target_cannot_use_lexical_membership_as_head_evidence(self):
        self.history()
        index = LiteralIndex(literal_history())
        target = [*SCOPE, "unselected", 1]
        index.pages["targets"].append({"key": [hashlib.sha256(_key(target)).hexdigest()], "value": target})
        with self.assertRaisesRegex(VerificationError, "selected source interval"):
            self.observe(index)

    def test_wrong_fragment_kind_is_not_a_shared_dictionary_value(self):
        self.history()
        index = LiteralIndex(literal_history())
        lexical_id = next(item["value"] for item in index.pages["terms"] if item["key"][0] == "lexical")
        fragment = next(item for item in index.pages["fragments"] if item["term"] == lexical_id)
        fragment["value"] = index.pages["targets"][0]["key"][0]
        with self.assertRaisesRegex(VerificationError, "wrong kind"):
            self.observe(index)

    def test_old_private_schema_refuses_before_new_ddl_or_data_changes(self):
        path = Path(self.directory.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(path, isolation_level=None)) as old:
            old.execute("BEGIN")
            old.execute("CREATE TABLE rv_state(singleton INTEGER PRIMARY KEY,version INTEGER NOT NULL,"
                        "binding BLOB NOT NULL,state BLOB NOT NULL)")
            old.execute("CREATE TABLE rv_source(key BLOB PRIMARY KEY,metadata BLOB NOT NULL) WITHOUT ROWID")
            old.execute("INSERT INTO rv_state VALUES(1,1,?,?)",
                        (canonical_json_bytes(binding()), canonical_json_bytes({"sentinel": 17})))
            old.execute("INSERT INTO rv_source VALUES(?,?)", (b"retained-key", b"retained-metadata"))
            old.execute("COMMIT")
            old.execute("BEGIN")
            before = self.snapshot(old)
            with self.assertRaisesRegex(VerificationError, "version"):
                RetainedVerifier(old, binding())
            self.assertEqual(self.snapshot(old), before)
            old.execute("ROLLBACK")


if __name__ == "__main__":
    unittest.main()
