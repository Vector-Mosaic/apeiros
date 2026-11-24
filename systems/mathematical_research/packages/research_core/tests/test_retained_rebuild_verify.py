"""Independent literal timelines and durable verifier continuation fixtures.

These tests belong on RH staging. They do not construct expected values with
the native builder or the retired prototype's TemporalSourceHistory class.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from research_core.retained_rebuild_verify import (
    PRESENT, RetainedVerifier, VerificationError, _key,
)
from research_core.json_support import canonical_json_bytes


DESCRIPTOR = {"test_fixture": "independent-semantic-target"}


def binding(cut=5):
    return {"request_sha256": "a" * 64, "target_descriptor": DESCRIPTOR, "source_cut": cut,
            "project_id": "project", "target_cut": cut}


def metadata(revision, origin, *, kind="evidence", mission="mission", variant="root", identity="E"):
    return {"project_id": "project", "mission_id": mission, "variant": variant, "kind": kind,
            "identity": identity, "revision": revision, "payload_digest": "b" * 64,
            "origin_commit": origin, "source_origin_commit": None,
            "selected_at_commit": None, "retired_at_commit": None, "inventory_metadata": {}}


def add_source(verifier, revision, origin, text, *, current=False, **scope):
    key = verifier.add_source(metadata(revision, origin, **scope), current=current)
    verifier.add_field_chunk(key, "body", offset=0, body=text.encode("utf-8"), final=True)
    if scope.get("kind", "evidence") != "evidence":
        # Explicit fixture fact: these particular typed owners were selected
        # by their creating transactions. Production never infers this merely
        # from retention/origin, since headless historical owners also exist.
        lane = scope.get("variant", "root") if scope.get("kind") in {"capture", "capture-artifact"} else ""
        verifier.add_selection(scope["kind"], scope.get("identity", "E"), lane, origin, revision)
    return key


def derive(verifier, *, units=1):
    verifier.finish_sources()
    while verifier.progress()["phase"] != "observe":
        verifier.derive_step(max_units=units)


def literal_intervals():
    owner = ["project", "mission", "root", "evidence"]
    rows = []
    for revision, born, end in ((1, 2, 4), (2, 4, 5), (3, 5, None)):
        rows.append((["head", *owner], "E", [*owner, "E", revision], born, end))
    rows.append((["lexical", *owner, "body", "a"], "E", PRESENT, 2, None))
    for gram in ("b", "ab", "ba", "aba"):
        rows.extend(((["lexical", *owner, "body", gram], "E", PRESENT, 2, 4),
                     (["lexical", *owner, "body", gram], "E", PRESENT, 5, None)))
    for gram in ("c", "ac", "ca", "aca"):
        rows.append((["lexical", *owner, "body", gram], "E", PRESENT, 4, 5))
    return rows


class LiteralTemporalIndex:
    """Transport fixture with independent literal interval input."""
    descriptor = DESCRIPTOR

    def temporal_info(self):
        return {"enabled": True, "project_id": "project", "latest_cut": 5}

    def __init__(self, rows):
        terms = sorted({tuple(row[0]) for row in rows}, key=_key)
        ids = {term: number for number, term in enumerate(terms, 1)}
        targets = {tuple(row[2]) for row in rows if row[0][0] == "head"}
        self.pages = {
            "terms": [{"key": list(term), "value": ids[term]} for term in terms],
            "targets": [{"key": [hashlib.sha256(_key(target)).hexdigest()], "value": list(target)}
                        for target in sorted(targets, key=_key)],
            "fragments": [{"page_id": number, "term": ids[tuple(term)], "owner": [owner],
                           "born": born, "end": end,
                           "value": hashlib.sha256(_key(value)).hexdigest() if term[0] == "head" else value}
                          for number, (term, owner, value, born, end) in enumerate(rows, 1)],
        }

    def audit_temporal(self, role, *, after=None, limit=128):
        offset = 0 if after is None else after[0]
        items = self.pages[role][offset:offset + limit]
        end = offset + len(items)
        more = end < len(self.pages[role])
        return {"items": items, "has_more": more, "next_after": [end] if more else None}


class ContentIndex:
    """Small export transport fixture; expectations remain literal source text."""
    descriptor = DESCRIPTOR

    def __init__(self, source_metadata, text, ordinary):
        self.metadata, self.text, self.ordinary = source_metadata, text, ordinary
        self.omit = None

    def audit_content(self, *, source, kind, field, after, limit_bytes):
        if kind == "metadata":
            raw = canonical_json_bytes(self.metadata)
            items = [{"offset": start, "body_hex": raw[start:start + limit_bytes].hex()}
                     for start in range(0, len(raw), limit_bytes)]
        elif kind.startswith("ordinary_"):
            items = []
            for directory, key, value in self.ordinary:
                raw = canonical_json_bytes(value)
                items.extend({"directory": directory, "key": key, "offset": start,
                              "body_hex": raw[start:start + limit_bytes].hex()}
                             for start in range(0, len(raw), limit_bytes))
        elif kind == "fields":
            items = [{"name": "body", "digest": "d" * 64}]
        elif kind == "text":
            items, byte_offset = [], 0
            for scalar_offset, character in enumerate(self.text.casefold()):
                raw = character.encode("utf-8")
                items.append({"offset": byte_offset, "scalar_offset": scalar_offset, "body_hex": raw.hex()})
                byte_offset += len(raw)
        elif kind == "short_grams":
            text = self.text.casefold()
            items = [{"gram": gram} for gram in sorted({text[start:start + width] for width in (1, 2)
                     for start in range(len(text) - width + 1)})]
        elif kind == "positions":
            text = self.text.casefold()
            items = [{"gram": gram, "position": position} for gram, position in sorted(
                     (text[start:start + 3], start) for start in range(len(text) - 2))]
        else:
            raise AssertionError("unexpected test export kind")
        if self.omit == kind:
            items = items[:-1]
        offset = 0 if after is None else after
        page = items[offset:offset + 1]
        end = offset + len(page)
        return {"items": page, "has_more": end < len(items), "next_after": end if end < len(items) else None}


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "verifier.sqlite"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, binding())

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def timeline(self):
        # Creation C1/C3 is deliberately earlier than selection C2/C4.
        add_source(self.verifier, 1, 1, "aba")
        add_source(self.verifier, 2, 3, "aca")
        add_source(self.verifier, 3, 5, "aba", current=True)
        for cut, revision in ((2, 1), (4, 2), (5, 3)):
            self.verifier.add_selection("evidence", "E", "", cut, revision)
        derive(self.verifier)

    def test_segment_timeline_resumes_across_physical_pages_and_deletions(self):
        from types import SimpleNamespace
        from research_core.native_store import POSTING_SEGMENT_FORMAT_ID

        self.db.rollback()
        self.db.execute("BEGIN")
        profile = "1" * 64
        descriptor = {"projection_profile_digest": profile}
        self.verifier = RetainedVerifier(self.db, {**binding(), "target_descriptor": descriptor})
        self.timeline()

        class MixedIndex(LiteralTemporalIndex):
            bridge = SimpleNamespace(format_id=POSTING_SEGMENT_FORMAT_ID, profile_digest=profile)

            def __init__(self):
                super().__init__(literal_intervals())
                self.descriptor = descriptor
                self.events = {}
                self.base = []
                self.empty_advances = 0
                for row in self.pages["fragments"]:
                    term, owner = row["term"], row["owner"][0]
                    if row["born"] == 2:
                        self.base.append(row)
                    else:
                        self.events[term, owner, row["born"]] = {**row, "page_id": 0}
                    if row["end"] is not None:
                        self.events.setdefault((term, owner, row["end"]), None)

            def audit_temporal(self, role, *, after=None, limit=128):
                if role != "fragments":
                    return super().audit_temporal(role, after=after, limit=limit)
                if after is None or after[0] != "posting_segments":
                    n = 0 if after is None else after[1] + 1
                    cursor = [11,n] if n+1<len(self.base) else ["posting_segments"]
                    return {"items": [self.base[n]], "has_more": True, "next_after": cursor}
                previous = tuple(after[1:])
                key = next(k for k in sorted(self.events) if k > previous)
                row = self.events[key]
                more = key != max(self.events)
                if more and row is None:
                    self.empty_advances += 1
                return {"items": [] if row is None else [row], "scanned_records": 1,
                        "has_more": more, "next_after": ["posting_segments", *key] if more else None}

        index = MixedIndex()
        while not self.verifier.progress()["timeline_done"]:
            self.verifier.observe_timeline_step(index, limit=1, max_units=16)
            self.db.commit()
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, {**binding(), "target_descriptor": descriptor})
        self.assertGreater(index.empty_advances, 0)
        self.assertEqual(self.verifier.progress()["actual_raw_intervals"], len(literal_intervals()))

        previous = ["posting_segments", 1, "E", 2]
        page = {"items": [], "next_after": ["posting_segments", 1, "E", 4], "has_more": True,
                "scanned_records": 1}
        for wrong in ({"scanned_records": 0}, {"scanned_records": 129}, {"next_after": previous},
                      {"next_after": ["posting_segments", 1, "D", 5]},
                      {"next_after": ["posting_segments", 1, "E", 6]}):
            with self.subTest(wrong=wrong), self.assertRaises(VerificationError):
                self.verifier._temporal_fragment_page(index, page | wrong, previous, 1)
        index.bridge = SimpleNamespace(format_id=POSTING_SEGMENT_FORMAT_ID, profile_digest="2" * 64)
        with self.assertRaises(VerificationError):
            self.verifier._temporal_fragment_page(index, page, previous, 1)

    def test_semantic_work_counters_commit_rollback_reopen_and_close_exact_totals(self):
        add_source(self.verifier, 1, 1, "aba")
        add_source(self.verifier, 2, 3, "aca")
        add_source(self.verifier, 3, 5, "aba", current=True)
        for cut, revision in ((2, 1), (4, 2), (5, 3)):
            self.verifier.add_selection("evidence", "E", "", cut, revision)
        self.verifier.finish_sources()

        def checkpoint():
            self.db.execute("COMMIT")
            self.db.close()
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, binding())

        def rollback_replay(step):
            before = self.verifier.progress()
            step()
            expected = self.verifier.progress()
            self.db.execute("ROLLBACK")
            self.db.execute("BEGIN")
            self.assertEqual(self.verifier.progress(), before)
            step()
            self.assertEqual(self.verifier.progress(), expected)
            checkpoint()
            self.assertEqual(self.verifier.progress(), expected)

        checkpoint()
        phases = set()
        for _ in range(1000):
            status = self.verifier.progress()
            if status["phase"] == "observe":
                break
            phases.add(status["phase"])
            self.verifier.derive_step(max_units=1, stop_requested=lambda: True)
            self.assertEqual(self.verifier.progress(), status)
            rollback_replay(lambda: self.verifier.derive_step(max_units=1))
        else:
            self.fail("literal derivation did not terminate")
        self.assertEqual(phases, {"derive_relation", "derive_selections", "derive_spans", "normalize_expected"})
        status = self.verifier.progress()
        self.assertEqual(status["relation_sources_complete"], status["sources"])
        self.assertEqual(status["relation_fact_visits_upper_bound"], 2 * status["facts"])
        self.assertGreater(status["relation_fact_visits"], 0)
        self.assertLessEqual(status["relation_fact_visits"], status["relation_fact_visits_upper_bound"])
        self.assertEqual(status["selections_complete"], status["selections"])
        self.assertEqual(status["spans_complete"], status["spans"])
        self.assertEqual(status["span_rows_upper_bound"], 30)
        self.assertEqual(status["span_rows"], status["span_rows_total"])
        self.assertEqual(status["span_rows_total"], 18)
        self.assertEqual(status["expected_normalized_rows"], status["span_rows"])
        self.assertEqual(status["expected_normalized_intervals"], len(literal_intervals()))
        index = LiteralTemporalIndex(literal_intervals())
        timeline_phases = set()
        for _ in range(1000):
            status = self.verifier.progress()
            if status["timeline_done"]:
                break
            timeline_phases.add(status["timeline_phase"])
            self.verifier.observe_timeline_step(index, limit=1, max_units=1, stop_requested=lambda: True)
            self.assertEqual(self.verifier.progress(), status)
            rollback_replay(lambda: self.verifier.observe_timeline_step(index, limit=1, max_units=1))
        else:
            self.fail("literal timeline did not terminate")
        self.assertEqual(timeline_phases, {"terms", "targets", "fragments", "normalize", "compare", "endpoint"})
        status = self.verifier.progress()
        self.assertEqual(status["timeline_terms"], len(index.pages["terms"]))
        self.assertEqual(status["timeline_targets"], len(index.pages["targets"]))
        self.assertEqual(status["actual_raw_intervals"], len(index.pages["fragments"]))
        self.assertEqual(status["actual_normalized_rows"], status["actual_raw_intervals"])
        self.assertEqual(status["actual_normalized_intervals"], status["expected_normalized_intervals"])
        self.assertEqual(status["compared_intervals"], status["expected_normalized_intervals"])
        self.assertEqual(status["endpoint_sources_complete"], status["sources"])

    def test_legacy_semantic_counters_stay_unknown_without_backfill_scan(self):
        add_source(self.verifier, 1, 0, "aba", current=True, kind="context")
        self.db.execute("DELETE FROM rv_cursor WHERE name='semantic_work'")
        self.verifier.finish_sources()
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=1)
        self.assertNotIn("relation_fact_visits", self.verifier.progress())
        self.assertNotIn("expected_normalized_rows", self.verifier.progress())
        self.assertIsNone(self.verifier._cursor("semantic_work"))
        self.assertEqual(self.verifier.progress()["spans"], 1)

    def test_relation_bound_tracks_current_only_header_union_without_double_count(self):
        value = metadata(1, 0)
        key = self.verifier.add_source(value, current=True, retained=False)
        self.verifier.add_source(value, current=True, retained=False)
        self.assertEqual(self.verifier.progress()["current_only_sources"], 1)
        self.verifier.add_source(value, retained=True)
        self.verifier.add_source(value, retained=True)
        self.assertEqual(self.verifier.progress()["current_only_sources"], 0)
        self.verifier.add_field_chunk(key, "body", offset=0, body=b"aba", final=True)
        self.verifier.finish_sources()
        self.assertEqual(self.verifier.progress()["relation_fact_visits_upper_bound"], 10)

    def test_literal_selection_and_lexical_gaps(self):
        self.timeline()
        actual = {(tuple(json.loads(term)), owner,
                   tuple(json.loads(value)) if json.loads(term)[0] == "head" else json.loads(value), born, end)
                  for term, owner, value, born, end in self.db.execute(
                      "SELECT t.key,o.value,v.value,i.born,i.end FROM rv_interval i "
                      "JOIN rv_term t ON t.id=i.term JOIN rv_owner o ON o.id=i.owner "
                      "JOIN rv_value v ON v.id=i.value WHERE i.side='expected'")}
        expected = {(tuple(term), owner, tuple(value) if term[0] == "head" else value, born, end)
                    for term, owner, value, born, end in literal_intervals()}
        self.assertEqual(actual, expected)

    def test_equal_physical_fragment_at_introduction_cut_is_not_new_selection(self):
        self.db.close()
        self.path = Path(self.directory.name) / "introduction.sqlite"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, {**binding(), "target_cut": 6})
        self.timeline()
        rows = []
        for term, owner, value, born, end in literal_intervals():
            rows.append((term, owner, value, born, end if end is not None else 6))
            if end is None:
                rows.append((term, owner, value, 6, None))
        class IntroducedIndex(LiteralTemporalIndex):
            def temporal_info(self):
                return {"enabled": True, "project_id": "project", "latest_cut": 6}
        index = IntroducedIndex(rows)
        while not self.verifier.progress()["timeline_done"]:
            self.verifier.observe_timeline_step(index, limit=1, max_units=1)

    def test_complete_literal_export_and_fragment_coalescence(self):
        self.timeline()
        rows = literal_intervals()
        # Same-value physical split at C3 is legal; scientific selection has
        # not changed, and no other interval's gap may disappear.
        a = next(row for row in rows if row[0][-1] == "a")
        rows.remove(a)
        rows.extend([(a[0], a[1], a[2], 2, 3), (a[0], a[1], a[2], 3, None)])
        index = LiteralTemporalIndex(rows)
        while not self.verifier.progress()["timeline_done"]:
            self.verifier.observe_timeline_step(index, limit=1, max_units=1)
        self.assertFalse(self.verifier.progress()["qualification_complete"])
        self.assertFalse(self.verifier.progress()["complete_graph"])

    def test_missing_middle_interval_is_not_hidden_by_equal_endpoint(self):
        self.timeline()
        rows = [row for row in literal_intervals() if not (row[0][-1] == "aca" and row[3] == 4)]
        index = LiteralTemporalIndex(rows)
        with self.assertRaisesRegex(VerificationError, "complete temporal relation"):
            while not self.verifier.progress()["timeline_done"]:
                self.verifier.observe_timeline_step(index, limit=1, max_units=1)

    def test_overlap_is_not_normalized_away(self):
        self.timeline()
        rows = literal_intervals()
        rows.append((["lexical", "project", "mission", "root", "evidence", "body", "a"], "E", PRESENT, 3, 4))
        index = LiteralTemporalIndex(rows)
        with self.assertRaisesRegex(VerificationError, "overlap"):
            while not self.verifier.progress()["timeline_done"]:
                self.verifier.observe_timeline_step(index, limit=1, max_units=1)

    def test_wrong_horizon_fails_even_with_identical_intervals(self):
        self.timeline()
        class WrongHorizon(LiteralTemporalIndex):
            def temporal_info(self):
                return {"enabled": True, "project_id": "project", "latest_cut": 4}
        with self.assertRaisesRegex(VerificationError, "horizon"):
            self.verifier.observe_timeline_step(WrongHorizon(literal_intervals()))

    def test_unsearchable_requires_positive_authentication(self):
        add_source(self.verifier, 1, 0, "aba")
        self.verifier.add_selection("evidence", "E", "", 0, 1)
        self.verifier.add_selection("evidence", "E", "", 3, 2)
        with self.assertRaisesRegex(VerificationError, "searchable revision is absent"):
            derive(self.verifier)

    def test_retained_headless_source_does_not_become_genesis_selection(self):
        key = self.verifier.add_source(metadata(1, 0, kind="strategy"), current=False)
        self.verifier.add_field_chunk(key, "body", offset=0, body=b"retained only", final=True)
        derive(self.verifier)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_interval").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_expected WHERE role='occurrences'").fetchone()[0], 1)

    def test_explicit_unsearchable_successor_closes_prior(self):
        add_source(self.verifier, 1, 0, "aba")
        self.verifier.add_selection("evidence", "E", "", 0, 1)
        self.verifier.add_selection("evidence", "E", "", 3, 2, unsearchable=True)
        derive(self.verifier)
        self.assertEqual({(row[0], row[1]) for row in self.db.execute(
            "SELECT born,end FROM rv_interval WHERE side='expected'")}, {(0, 3)})

    def test_scope_change_closes_only_original_scope(self):
        add_source(self.verifier, 1, 0, "a", kind="context", mission="one")
        add_source(self.verifier, 2, 3, "a", kind="context", mission="two", current=True)
        derive(self.verifier)
        rows = [(json.loads(term)[2], born, end) for term, born, end in self.db.execute(
            "SELECT t.key,i.born,i.end FROM rv_interval i JOIN rv_term t ON t.id=i.term WHERE i.side='expected'")]
        self.assertEqual(set(rows), {("one", 0, 3), ("two", 3, None)})

    def test_retirement_names_previously_selected_revision(self):
        add_source(self.verifier, 2, 0, "a", kind="context")
        self.verifier.add_selection("context", "E", "", 3, None, retired_revision=1)
        with self.assertRaisesRegex(VerificationError, "previously selected"):
            derive(self.verifier)

    def test_scientific_revision_is_not_sqlite_integer(self):
        revisions = [2, 10, 2**63 + 17, 2**100]
        for cut, revision in enumerate(revisions):
            add_source(self.verifier, revision, cut, "a", kind="context", identity="E\0𐀀", current=cut == 3)
        derive(self.verifier)
        ordered = [json.loads(row[0])[-1] for row in self.db.execute("SELECT key_json FROM rv_source ORDER BY key")]
        self.assertEqual(ordered, revisions)
        with self.assertRaises(VerificationError):
            _key([True])

    def test_utf8_casefold_cross_chunk_continuation_and_nul_width(self):
        key = self.verifier.add_source(metadata(1, 0, kind="context"), current=True)
        raw = "Aß\0𐀀Z".encode()
        offset = 0
        for length in (2, 1, 2, 1, 1, 1, 1):
            chunk = raw[offset:offset + length]
            if not chunk:
                break
            self.verifier.add_field_chunk(key, "body", offset=offset, body=chunk, final=offset + len(chunk) == len(raw))
            offset += len(chunk)
        folded = "ass\0𐀀z"
        expected = {(folded[i:i + width], width) for width in (1, 2, 3)
                    for i in range(len(folded) - width + 1)}
        actual = set(self.db.execute("SELECT gram,width FROM rv_fact"))
        self.assertEqual(actual, expected)
        self.assertEqual(set(self.db.execute("SELECT gram,position FROM rv_position")),
                         {(folded[i:i + 3], i) for i in range(len(folded) - 2)})

    def test_rollback_and_reopen_resume_only_committed_work(self):
        key = self.verifier.add_source(metadata(1, 0, kind="context"), current=True)
        self.verifier.add_field_chunk(key, "body", offset=0, body=b"ab", final=False)
        self.db.execute("COMMIT")
        self.db.execute("BEGIN")
        self.verifier.add_field_chunk(key, "body", offset=2, body=b"a", final=True)
        self.db.execute("ROLLBACK")
        self.db.close()
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("BEGIN")
        self.verifier = RetainedVerifier(self.db, binding())
        self.verifier.add_field_chunk(key, "body", offset=2, body=b"a", final=True)
        self.assertEqual(self.verifier.progress()["field_bytes"], 3)
        self.verifier.finish_sources()
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=1)
            self.db.execute("COMMIT")
            self.db.close()
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, binding())
        self.assertEqual(set(self.db.execute("SELECT gram,position FROM rv_position")), {("aba", 0)})

    def test_incompatible_resume_never_resets_workspace(self):
        add_source(self.verifier, 1, 0, "a", kind="context")
        other = {**binding(), "request_sha256": "c" * 64}
        with self.assertRaisesRegex(VerificationError, "another request"):
            RetainedVerifier(self.db, other)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_source").fetchone()[0], 1)

    def test_requires_caller_transaction(self):
        self.db.execute("COMMIT")
        with self.assertRaisesRegex(VerificationError, "transaction"):
            self.verifier.add_source(metadata(1, 0))

    def content(self):
        value = metadata(1, 0, kind="context")
        # Big metadata plus astral/NUL values ensures byte streaming really
        # crosses UTF-8 boundaries, without using the builder's block codec.
        value["inventory_metadata"] = {"fixture": "𐀀\0" * 100}
        key = self.verifier.add_source(value, current=True)
        text = "Aß\0𐀀Z"
        self.verifier.add_field_chunk(key, "body", offset=0, body=text.encode(), final=True)
        ordinary = [(["directory", "project"], ["E", 1], {"fixture": "𐀀\0" * 100})]
        for scope in ("current", "retained"):
            for directory, posting, posting_value in ordinary:
                self.verifier.add_ordinary(directory, posting, posting_value, source_key=key, scope=scope)
        self.verifier.finish_sources(include_timeline=False)
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=1)
        # This fixture isolates content export; relation comparison has its
        # own fixture below. It does not claim complete target qualification.
        self.db.execute("INSERT INTO rv_content(source,digest) VALUES(?,?)", (self.verifier._source_id(key), "c" * 64))
        state = self.verifier._state()
        state["relation_done"] = True
        self.verifier._save(state)
        return ContentIndex(value, text, ordinary)

    def test_streamed_metadata_ordinary_values_unicode_and_reopen(self):
        index = self.content()
        while not self.verifier.progress()["content_done"]:
            self.verifier.observe_content_step(index, limit_bytes=7)
            self.db.execute("COMMIT")
            self.db.close()
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, binding())
        self.assertFalse(self.verifier.progress()["complete_graph"])

    def test_content_dense_id_order_reopens_across_reverse_scientific_source_transition(self):
        literal_sources = {}
        source_keys = []
        for identity, digest, fields in (
                ("Z", "e" * 64, {"body": "Z\u00df\0body", "title": "Z title"}),
                ("A", "f" * 64, {"abstract": "A\U00010000 abstract", "notes": "A notes\0"})):
            value = metadata(1, 0, kind="context", identity=identity)
            value["inventory_metadata"] = {"fixture_owner": identity}
            key = self.verifier.add_source(value, current=True)
            for name, text in fields.items():
                self.verifier.add_field_chunk(key, name, offset=0, body=text.encode(), final=True)
            ordinary = [(["directory", "project"], [identity, 1], {"owner": identity, "field_names": sorted(fields)})]
            for scope in ("current", "retained"):
                for directory, posting, posting_value in ordinary:
                    self.verifier.add_ordinary(directory, posting, posting_value, source_key=key, scope=scope)
            literal_sources[digest] = value, fields, ordinary
            source_keys.append((key, digest))
        self.verifier.finish_sources(include_timeline=False)
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=7)
        # Isolate content as in content(): admit occurrences in scientific
        # key order A,Z, opposite their dense-ID allocation/traversal Z,A.
        for key, digest in sorted(source_keys, key=lambda item: _key(item[0])):
            self.db.execute("INSERT INTO rv_content(source,digest) VALUES(?,?)",
                            (self.verifier._source_id(key), digest))
        self.assertEqual([json.loads(row[0])[4] for row in self.db.execute(
            "SELECT key_json FROM rv_source ORDER BY key")], ["A", "Z"])
        self.assertEqual([row[0] for row in self.db.execute(
            "SELECT digest FROM rv_content ORDER BY source")], ["e" * 64, "f" * 64])
        state = self.verifier._state()
        state["relation_done"] = True
        self.verifier._save(state)

        class TwoSourceIndex:
            descriptor = DESCRIPTOR

            def __init__(self):
                self.metadata_starts = []

            def audit_content(self, *, source, kind, field, after, limit_bytes):
                value, fields, ordinary = literal_sources[source]
                if kind == "metadata" and after is None:
                    self.metadata_starts.append(source)
                if kind == "fields":
                    names = sorted(fields)
                    offset = 0 if after is None else after
                    items = [{"name": name, "digest": hashlib.sha256(name.encode()).hexdigest()}
                             for name in names[offset:offset + 1]]
                    end = offset + len(items)
                    more = end < len(names)
                    return {"items": items, "has_more": more, "next_after": end if more else None}
                text = fields[field] if kind in {"text", "short_grams", "positions"} else ""
                return ContentIndex(value, text, ordinary).audit_content(
                    source=source, kind=kind, field=field, after=after, limit_bytes=limit_bytes)

        index = TwoSourceIndex()
        transitions = []
        for _ in range(4096):
            if self.verifier.progress()["content_done"]:
                break
            previous = self.verifier._cursor("content")
            self.verifier.observe_content_step(index, limit_bytes=13)
            current = self.verifier._cursor("content")
            if previous is not None and current["source"] != previous["source"]:
                transitions.append((previous["source"], current["source"]))
            committed = self.verifier.progress()
            self.db.execute("COMMIT")
            self.db.close()
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, binding())
            self.assertEqual(self.verifier.progress(), committed)
            self.assertEqual(self.verifier._cursor("content"), current)
        else:
            self.fail("bounded two-source content traversal did not terminate")
        self.assertEqual(index.metadata_starts, ["e" * 64, "f" * 64])
        self.assertEqual(transitions, [(1, 2), (2, None)])
        self.assertEqual(self.db.execute("SELECT source,checked FROM rv_content ORDER BY source").fetchall(),
                         [(1, 1), (2, 1)])
        self.assertEqual(self.db.execute("SELECT source,name FROM rv_native_field ORDER BY source,name").fetchall(),
                         [(1, "body"), (1, "title"), (2, "abstract"), (2, "notes")])
        self.assertTrue(self.verifier.progress()["content_done"])
        self.assertFalse(self.verifier.progress()["qualification_complete"])

    def test_content_export_cannot_omit_last_position(self):
        index = self.content()
        index.omit = "positions"
        with self.assertRaisesRegex(VerificationError, "omitted a trigram"):
            while not self.verifier.progress()["content_done"]:
                self.verifier.observe_content_step(index, limit_bytes=65536)

    def test_content_export_cannot_truncate_ordinary_value(self):
        index = self.content()
        index.omit = "ordinary_current"
        with self.assertRaisesRegex(VerificationError, "ordinary value stream ended early"):
            while not self.verifier.progress()["content_done"]:
                self.verifier.observe_content_step(index, limit_bytes=7)

    def test_tiny_content_budget_rejected_before_export(self):
        index = self.content()
        with self.assertRaisesRegex(VerificationError, "4..65536"):
            self.verifier.observe_content_step(index, limit_bytes=3)

    def test_relation_rejects_extra_key_and_wrong_selection_type(self):
        add_source(self.verifier, 1, 0, "", kind="context", current=True)
        self.verifier.finish_sources(include_timeline=False)
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=1)
        class WrongRelation:
            descriptor = DESCRIPTOR
            def audit_rows(self, role, *, after, limit):
                return {"items": [{"key": ["project", "mission", "root", "context", "E", 1],
                                   "value": {"source": "d" * 64, "current": 1, "retained": True}}],
                        "has_more": False, "next_after": None}
        with self.assertRaisesRegex(VerificationError, "qualification"):
            self.verifier.observe_relation_step(WrongRelation(), limit=1)

    def descriptor_index(self, *, corrupt=False, truncate=False):
        descriptor = {"large": "𐀀\0" * 15000}
        raw = canonical_json_bytes(descriptor)
        digest = hashlib.sha256(raw).hexdigest()
        reference = {"type": "json-value-v2", "utf8_bytes": len(raw), "sha256": digest,
                     "tree": {"fixture": "native authentication is tested separately"}}
        self.verifier.add_ordinary(["directory"], ["E", 1], {"metadata": {"capture_descriptor": descriptor}})
        self.verifier.finish_sources(include_timeline=False)
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=1)
        class DescriptorIndex:
            descriptor = DESCRIPTOR
            offsets = []
            def audit_rows(self, role, *, after, limit):
                items = ([{"key": ["directory", "E", 1],
                           "value": {"metadata": {"capture_descriptor": reference}}}]
                         if role == "ordinary" else [])
                return {"items": items, "has_more": False, "next_after": None}
            def audit_json_value(self, reference, *, offset, limit_bytes):
                self.offsets.append(offset)
                end = min(offset + limit_bytes, len(raw))
                body = raw[offset:end]
                if corrupt and end == len(raw):
                    body = body[:-1] + b"!"
                more = end < len(raw) and not truncate
                return {"offset": offset, "body_hex": body.hex(), "total_bytes": len(raw),
                        "sha256": digest, "has_more": more, "next_offset": end if more else None}
        return DescriptorIndex()

    def test_descriptor_bytes_resume_after_each_page(self):
        index = self.descriptor_index()
        while not self.verifier.progress()["relation_done"]:
            self.verifier.observe_relation_step(index, limit=1)
            self.db.execute("COMMIT")
            self.db.close()
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, binding())
        self.assertGreater(len(index.offsets), 1)
        self.assertEqual(index.offsets, list(range(0, index.offsets[-1] + 1, 65536)))

    def test_descriptor_matching_advertised_sha_cannot_hide_wrong_bytes(self):
        index = self.descriptor_index(corrupt=True)
        with self.assertRaisesRegex(VerificationError, "stream differs"):
            while not self.verifier.progress()["relation_done"]:
                self.verifier.observe_relation_step(index)

    def test_descriptor_cannot_truncate_after_valid_prefix(self):
        index = self.descriptor_index(truncate=True)
        with self.assertRaisesRegex(VerificationError, "ended early"):
            while not self.verifier.progress()["relation_done"]:
                self.verifier.observe_relation_step(index)

    def test_complete_relation_pages_reopen_and_reject_extra_key(self):
        key = add_source(self.verifier, 1, 0, "", kind="context", current=True)
        self.verifier.finish_sources(include_timeline=False)
        while self.verifier.progress()["phase"] != "observe":
            self.verifier.derive_step(max_units=1)
        class ExactRelation:
            descriptor = DESCRIPTOR
            def audit_rows(self, role, *, after, limit):
                rows = {"occurrences": [{"key": key, "value": {"source": "d" * 64, "current": True, "retained": True}}],
                        "heads": [{"key": key[:5], "value": {"revision": 1}}]}
                return {"items": rows.get(role, []), "has_more": False, "next_after": None}
        while not self.verifier.progress()["relation_done"]:
            self.verifier.observe_relation_step(ExactRelation(), limit=1)
            self.db.execute("COMMIT")
            self.db.close()
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.execute("BEGIN")
            self.verifier = RetainedVerifier(self.db, binding())
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rv_content").fetchone()[0], 1)
        self.assertFalse(self.verifier.progress()["content_done"])


if __name__ == "__main__":
    unittest.main()
