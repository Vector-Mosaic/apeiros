"""Independent source-history guards and real disposable Store temporal checks.

All execution belongs to staging. Pure fixture checks do not establish native
correctness; the loaded Store check uses the admitted extension and real writes.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import owner_content_access as access
from research_core import workspace_store as store_module
from rust_store_temporal_source import (
    PRESENT, SQLITE_MAX_INTEGER, TemporalSourceHistory, _export, _key, audit_temporal_history,
    audit_native_temporal_source_relation,
)
from rust_store_profile import ExperimentalStoreProfile
from test_owner_content_rust_engine_prototype import _source, _capture
import test_workspace_store_successor_writes as writer_fixture


def _journal(cut, *, advances=(), retired=()):
    return SimpleNamespace(row={"project_commit_no": cut,
        "command_kind": store_module._ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND if retired else "fixture",
        "authorization_json": json.dumps({"retired_heads": list(retired)})},
        evidence_head_advances=advances)


def _advance(source):
    return {"evidence_id": source.identity, "target_revision": source.revision,
        "target_payload_digest": source.payload_digest}


class TemporalSourceHistoryTests(unittest.TestCase):
    def _history(self, cut=9):
        db = sqlite3.connect("")
        self.addCleanup(db.close)
        return TemporalSourceHistory(db, project_id="project", cut=cut)

    def test_complete_source_timeline_and_scoped_withdrawals(self):
        history = self._history()
        first = _source("scoped", 1, "old qualification", origin=0)
        second = replace(_source("scoped", 2, "new qualification", origin=2), mission_id="mission.next",
            fields={"root": dict(first.fields["root"])})
        retired = _source("retired", 1, "retired later", origin=0)
        created = replace(_source("evidence", 1, "not selected until four", origin=1),
            kind="evidence", selected_at_commit=4)
        excluded = replace(created, revision=2, origin_commit=6, selected_at_commit=6)
        old_capture, new_capture = _capture(5, "pending"), _capture(7, "preserved")
        for source in (first, second, retired, created, old_capture, new_capture):
            history.add_source(source)
        history.add_source(second, current=True)
        history.add_source(new_capture, current=True)
        with patch.object(access, "read_authenticated_source", side_effect=access._NotSearchableSource):
            history.add_journals(object(), (
                _journal(3, retired=({"kind": "context", "object_id": retired.identity, "revision": 1},)),
                _journal(4, advances=(_advance(created),)),
                _journal(6, advances=(_advance(excluded),)),
            ))
        history.build()
        events = list(history.events())
        def selections(kind, identity, variant="root", mission="mission"):
            owner = ["project", mission, variant, kind, identity]
            return [(event["cut"], event["revision"]) for event in events if event["owner"] == owner]
        self.assertEqual(selections("context", "scoped"), [(0, 1), (2, None)])
        self.assertEqual(selections("context", "scoped", "delegated"), [(0, 1), (2, None)])
        self.assertEqual(selections("context", "scoped", mission="mission.next"), [(2, 2)])
        self.assertEqual(selections("context", "retired"), [(0, 1), (3, None)])
        self.assertEqual(selections("evidence", "evidence"), [(4, 1), (6, None)])
        self.assertEqual(selections("capture", "answer"), [(5, 5), (7, 7)])
        self.assertNotIn((1, 1), selections("evidence", "evidence"))
        intervals = list(history.expected_intervals())
        self.assertIn((("head", "project", "mission", "root", "evidence"), "evidence",
            ("project", "mission", "root", "evidence", "evidence", 1), 4, 6), intervals)
        # Same lexical fields in a new scoped owner cannot keep the old scope live.
        self.assertTrue(all(end == 2 for term, owner, _value, _born, end in intervals
            if owner == "scoped" and term[2] == "mission"))

    def test_unselected_evidence_is_not_invented_at_genesis(self):
        source = replace(_source("evidence", 1, "created but not selected", origin=0),
            kind="evidence", selected_at_commit=None)
        history = self._history()
        history.add_source(source)
        history.build()
        self.assertEqual(list(history.events()), [])
        inconsistent = self._history()
        inconsistent.add_source(source, current=True)
        with self.assertRaisesRegex(AssertionError, "authenticated current heads"):
            inconsistent.build()
        # An omitted searchable selected revision cannot become a withdrawal.
        missing = self._history()
        with patch.object(access, "read_authenticated_source", return_value=source):
            with self.assertRaisesRegex(AssertionError, "omitted"):
                missing.add_journals(object(), (_journal(2, advances=(_advance(source),)),))
        largest = self._history(cut=SQLITE_MAX_INTEGER)
        largest.add_source(replace(source, kind="context", revision=SQLITE_MAX_INTEGER,
            origin_commit=SQLITE_MAX_INTEGER), current=True)
        largest.build()
        self.assertEqual([event["revision"] for event in largest.events()], [SQLITE_MAX_INTEGER] * 2)
        for invalid in (SQLITE_MAX_INTEGER + 1, 1.5, True):
            with self.assertRaisesRegex(ValueError, "SQLite INTEGER domain"):
                self._history(cut=invalid)
        with self.assertRaisesRegex(ValueError, "SQLite INTEGER domain"):
            self._history().add_source(replace(source, revision=SQLITE_MAX_INTEGER + 1))

    def test_interval_audit_rejects_missing_middle_history_and_coalesces_splits(self):
        def prepared():
            history = self._history(cut=5)
            first = _source("a", 1, "first", origin=0)
            second = _source("a", 2, "second", origin=2)
            third = _source("a", 3, "third", origin=4)
            for source in (first, second, third):
                history.add_source(source, current=source is third)
            history.build()
            # A fake exporter here only tests exhaustive audit sensitivity; the
            # independent real-engine comparison is the separate Store test.
            intervals = list(history.expected_intervals())
            terms = {term: ordinal + 1 for ordinal, term in enumerate(sorted({row[0] for row in intervals}))}
            targets = {hashlib.sha256(_key(value)).hexdigest(): list(value)
                for term, _owner, value, _born, _end in intervals if term[0] == "head"}
            fragments = []
            for term, owner, value, born, end in intervals:
                encoded = hashlib.sha256(_key(value)).hexdigest() if term[0] == "head" else PRESENT
                boundaries = [(born, end)]
                if born == 0 and (end is None or end > 1):
                    boundaries = [(0, 1), (1, end)]
                fragments.extend({"page_id": len(fragments) + ordinal + 1, "term": terms[term],
                    "owner": [owner], "born": start, "end": stop, "value": encoded}
                    for ordinal, (start, stop) in enumerate(boundaries))
            class Exporter:
                def temporal_info(self):
                    return {"enabled": True, "project_id": "project", "latest_cut": 5}
                def audit_temporal(self, role, *, after, limit):
                    rows = {"terms": [{"key": list(term), "value": value} for term, value in terms.items()],
                        "targets": [{"key": [digest], "value": value} for digest, value in targets.items()],
                        "fragments": fragments}[role]
                    start = 0 if after is None else after[0]
                    end = min(start + min(limit, 7), len(rows))
                    return {"items": rows[start:end], "has_more": end < len(rows),
                        "next_after": ([end, 0] if role == "fragments" else [end]) if end < len(rows) else None}
            return history, Exporter(), fragments, terms
        history, index, fragments, terms = prepared()
        result = audit_temporal_history(history, index)
        self.assertTrue(result["complete_source_timeline_checked"])
        self.assertGreater(result["fragments"], result["logical_intervals"])
        history, index, fragments, terms = prepared()
        head = terms[("head", "project", "mission", "root", "context")]
        fragments[:] = [row for row in fragments if not (row["term"] == head and row["born"] == 2)]
        with self.assertRaisesRegex(AssertionError, "scientific source intervals"):
            audit_temporal_history(history, index)
        history, index, fragments, _ = prepared()
        fragments.append(dict(fragments[0]))
        with self.assertRaisesRegex(AssertionError, "overlap or repeat"):
            audit_temporal_history(history, index)
        class RegressingExporter:
            def audit_temporal(self, role, *, after, limit):
                return {"items": [{"fixture": True}], "has_more": True,
                    "next_after": [9, 0] if after is None else [8, 0]}
        with self.assertRaisesRegex(AssertionError, "failed to advance"):
            list(_export(RegressingExporter(), "fragments"))


class TemporalStoreIntegrationTests(unittest.TestCase):
    def test_real_store_history_has_complete_source_audit(self):
        fixture = writer_fixture.SuccessorWorkspaceWriterTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        first = fixture._commit_context(context_id="context.temporal-source",
            payload={"purpose": "first qualified argument"}, command_id="temporal.first",
            expected_revision=None, expected_digest=None)
        first_source = fixture.store.read_context_revision("context.temporal-source")
        second = fixture._commit_context(context_id="context.temporal-source",
            payload={"purpose": "second qualified argument"}, command_id="temporal.second",
            expected_revision=first_source["revision"], expected_digest=first_source["payload_digest"])
        second_source = fixture.store.read_context_revision("context.temporal-source")
        profile = ExperimentalStoreProfile(fixture.store.paths.database)
        with profile:
            profile.introduce(fixture.store, lease=fixture.lease, command_id="temporal.introduction",
                created_at="2026-10-04T00:00:00+00:00")
            third = fixture._commit_context(context_id="context.temporal-source",
                payload={"purpose": "third qualified argument"}, command_id="temporal.third",
                expected_revision=second_source["revision"], expected_digest=second_source["payload_digest"])
            # A retained stream failure proves the old-cut path is genuinely
            # temporal, not incumbent filtering concealed by plausible answers.
            from rust_index_engine_adapter import RustOwnerContentIndex
            original_postings = RustOwnerContentIndex.postings
            original_search = RustOwnerContentIndex.search_field
            def postings(index, directory, **kwargs):
                if directory[3] == "retained_history":
                    raise AssertionError("temporal candidates scanned retained history")
                return original_postings(index, directory, **kwargs)
            def search(index, **kwargs):
                if kwargs["directory_prefix"][3] == "retained_history":
                    raise AssertionError("temporal candidates searched retained history")
                return original_search(index, **kwargs)
            with patch.object(RustOwnerContentIndex, "postings", postings), patch.object(RustOwnerContentIndex, "search_field", search):
                for cut, phrase, revision in ((first.project_commit, "first", 1),
                        (second.project_commit, "second", 2), (third.project_commit, "third", 3)):
                    for variant in ("root", "delegated"):
                        with fixture.store.direct_recovery_read_scope():
                            page = fixture.store.read_owner_content_search_page(mission_id=fixture.mission_id,
                                projection_variant=variant, kinds=("context",), fields=("content",),
                                query=phrase + " qualified argument", source_project_commit=cut,
                                revision_scope="current_at_cut")
                        self.assertEqual([item["reference"]["revision"] for item in page["items"]], [revision])
            audit = audit_native_temporal_source_relation(fixture.store, profile,
                scratch_file=Path(fixture.temporary.name) / "temporal-audit.sqlite")
            self.assertTrue(audit["complete_source_timeline_checked"])
            self.assertEqual(audit["store_cut"], third.project_commit)
            self.assertGreater(audit["logical_intervals"], 0)


if __name__ == "__main__":
    unittest.main()
