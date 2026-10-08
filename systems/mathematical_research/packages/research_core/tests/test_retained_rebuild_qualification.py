"""Composition mechanism fixtures, not native/full-profile qualification.

Real component source, graph, preservation and CAS fixtures exercise their own
scientific assertions. These deliberately small doubles only establish that
the composition cannot skip a pending component or commit a failed unit. Run
on RH staging; no native runtime, profile or source-auth success is inferred.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import hashlib
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest
from research_core.retained_rebuild_qualification import RetainedQualification, QualificationError, PHASES


class _Component:
    def __init__(self, owner, name):
        self.owner, self.name = owner, name

    def progress(self):
        rows = dict(self.owner.db.execute("SELECT name,done FROM fixture_component"))
        return {"phase": "observe" if rows.get("derive") else "input",
                "relation_done": bool(rows.get("relation")), "content_done": bool(rows.get("content")),
                "semantic_complete": all(rows.get(key) for key in ("derive", "relation", "content", "timeline")),
                "complete_graph": bool(rows.get("graph"))}

    def _advance(self, name):
        if self.owner.pending == name:
            self.owner.db.execute("INSERT OR REPLACE INTO fixture_component VALUES(?,0)", (name,))
            return self.progress()
        self.owner.db.execute("INSERT OR REPLACE INTO fixture_component VALUES(?,1)", (name,))
        if self.owner.fail == name:
            raise QualificationError("injected component failure")
        return self.progress()

    def input_step(self, extractor, budget):
        return {**self._advance("input"), "phase": "derive"}

    def derive_step(self, **kwargs):
        return self._advance("derive")

    def observe_relation_step(self, index, **kwargs):
        return self._advance("relation")

    def observe_content_step(self, index, **kwargs):
        return self._advance("content")

    def observe_timeline_step(self, index, **kwargs):
        return self._advance("timeline")

    def step(self, *args, **kwargs):
        result = self._advance(self.name)
        return {**result, "done": self.name == "preservation" and self.owner.pending != self.name,
                "complete_cas": self.name == "cas" and self.owner.pending != self.name}


class _CompositionHarness(RetainedQualification):
    """Test only the real step/savepoint code, not production admission."""
    def __init__(self, db):
        self.db, self.fail, self.invalid_artifact = db, None, False
        self.pending = None
        self.binding = {"request_sha256": "a" * 64, "completion_sha256": "b" * 64}
        self.introduction, self.index, self.extractor = {"fixture": True}, object(), object()
        self.semantic = _Component(self, "semantic")
        self.graph = _Component(self, "graph")
        self.preservation = _Component(self, "preservation")
        self.cas = _Component(self, "cas")

    def _guard(self):
        if not self.db.in_transaction or self.invalid_artifact:
            raise QualificationError("fixture artifact/transaction guard")

    def _source_closed(self, state):
        state["source_authenticated_sha256"] = "c" * 64
        state["introduction_authenticated"] = True

    def _preservation(self, state):
        return None

    def _cas(self):
        return None


class QualificationBindingTests(unittest.TestCase):
    def test_completion_binds_semantic_projection_and_native_profile_separately(self):
        # Exercise the production completion admission directly. This is not a
        # substitute for native artifact/graph/content qualification.
        digest = lambda value: hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        descriptor = {"contract_version": 1, "prototype": "rhx-index-v1",
                      "projection_profile_digest": "a" * 64, "generation": 1, "root_digest": "b" * 64}
        owner = RetainedQualification.__new__(RetainedQualification)
        owner.index = SimpleNamespace(bridge=SimpleNamespace(profile_digest="a" * 64, library_sha256="c" * 64))
        owner.source_binding = {"manifest_sha256": "d" * 64, "database_sha256": "e" * 64,
                                "project_commit": 17, "project_id": "fixture-project"}
        owner.binding = {"request_sha256": "f" * 64, "target_descriptor": descriptor,
                         "source_cut": 17, "target_cut": 18, "project_id": "fixture-project"}
        owner.completion = {"request_sha256": "f" * 64,
            "source_manifest_sha256": "d" * 64, "source_database_sha256": "e" * 64,
            "source_commit": 17, "target_commit": 18, "index_descriptor_sha256": digest(descriptor),
            "index_root_digest": "b" * 64, "projection_digest": projection_profile_digest(),
            "native_sha256": "c" * 64}
        owner.binding["completion_sha256"] = digest(owner.completion)
        self.assertNotEqual(owner.completion["projection_digest"], owner.index.bridge.profile_digest)
        owner._bind_completion()
        original = deepcopy(owner.completion)
        # Recompute the enclosing identity so each rejection actually exercises
        # semantic/physical/artifact admission, not just stale completion hashing.
        for field, value in (("projection_digest", owner.index.bridge.profile_digest),
                             ("projection_digest", "0" * 64), ("native_sha256", "0" * 64)):
            owner.completion = {**original, field: value}
            owner.binding["completion_sha256"] = digest(owner.completion)
            with self.subTest(field=field, value=value), self.assertRaises(QualificationError):
                owner._bind_completion()
        owner.binding["target_descriptor"] = {**descriptor, "projection_profile_digest": projection_profile_digest()}
        owner.completion = {**original, "index_descriptor_sha256": digest(owner.binding["target_descriptor"])}
        owner.binding["completion_sha256"] = digest(owner.completion)
        with self.assertRaises(QualificationError):
            owner._bind_completion()


class QualificationCompositionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "verifier.sqlite3"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("BEGIN")
        self.db.execute("CREATE TABLE fixture_component(name TEXT PRIMARY KEY,done INTEGER)")
        self.db.execute("CREATE TABLE rq_state(singleton INTEGER PRIMARY KEY,identity BLOB,state BLOB)")
        state = {"phase": "input", "units": 0, "components": {}, "source_authenticated_sha256": None,
                 "introduction_authenticated": False, "qualification_sha256": None}
        self.db.execute("INSERT INTO rq_state VALUES(1,?,?)", (b"{}", canonical_json_bytes(state)))
        self.owner = _CompositionHarness(self.db)

    def tearDown(self):
        self.db.close()
        self.temporary.cleanup()

    def reopen(self):
        self.db.execute("COMMIT")
        self.db.close()
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("BEGIN")
        self.owner = _CompositionHarness(self.db)

    def step(self):
        return self.owner.step({"max_units": 1, "max_bytes": 65536})

    def test_every_component_must_complete_and_reopen_does_not_restart(self):
        completing = [False]
        entered = []
        @contextmanager
        def graph_completion():
            self.assertEqual(self.owner.status()["phase"], "graph")
            entered.append("graph")
            completing[0] = True
            try:
                yield
            finally:
                completing[0] = False
        for current, following in zip(PHASES, PHASES[1:]):
            self.assertEqual(self.owner.status()["phase"], current)
            save = self.owner._save
            def checkpoint(state):
                self.assertEqual(completing[0], current == "graph")
                save(state)
            with patch.object(self.owner, "_save", side_effect=checkpoint):
                result = self.owner.step({"max_units": 1, "max_bytes": 65536}, graph_completion=graph_completion)
            self.assertFalse(completing[0])
            self.assertEqual(result["phase"], following)
            self.assertEqual(result["qualification_complete"], following == "complete")
            self.reopen()
        result = self.owner.status()
        self.assertEqual(set(result["components"]), set(PHASES[:-1]))
        self.assertEqual(len(result["qualification_sha256"]), 64)
        self.assertEqual(self.step(), result)
        self.assertEqual(entered, ["graph"])

    def test_failed_unit_rolls_back_component_output_and_composite_cursor(self):
        while self.owner.status()["phase"] != "graph":
            self.step()
        before = self.owner.status()
        self.owner.fail = "graph"
        completing = [False]
        @contextmanager
        def graph_completion():
            completing[0] = True
            try:
                yield
            finally:
                completing[0] = False
        with self.assertRaisesRegex(QualificationError, "injected"):
            self.owner.step({"max_units": 1, "max_bytes": 65536}, graph_completion=graph_completion)
        self.assertFalse(completing[0])
        self.assertEqual(self.owner.status(), before)
        self.assertIsNone(self.db.execute("SELECT 1 FROM fixture_component WHERE name='graph'").fetchone())
        self.reopen()
        self.assertEqual(self.step()["phase"], "preservation")

    def test_stop_and_deadline_do_not_advance_any_component(self):
        for phase in ("input", "graph"):
            while self.owner.status()["phase"] != phase:
                self.step()
            before = self.owner.status()
            rows = list(self.db.execute("SELECT name,done FROM fixture_component ORDER BY name"))
            for options in ({"stop_requested": lambda: True}, {"deadline_monotonic": 1}):
                completion = Mock(side_effect=AssertionError("unadmitted graph completion"))
                result = self.owner.step({"max_units": 1, "max_bytes": 65536, **options}, graph_completion=completion)
                self.assertTrue(result["stopped"])
                self.assertEqual(result["checkpoint_sequence"], before["checkpoint_sequence"])
                self.assertEqual(list(self.db.execute("SELECT name,done FROM fixture_component ORDER BY name")), rows)
                completion.assert_not_called()

    def test_artifact_guard_is_required_even_after_completion(self):
        while not self.owner.status()["qualification_complete"]:
            self.step()
        self.owner.invalid_artifact = True
        with self.assertRaisesRegex(QualificationError, "guard"):
            self.owner.status()
        with self.assertRaisesRegex(QualificationError, "guard"):
            self.step()

    def test_unknown_budget_or_boolean_limits_are_rejected(self):
        for budget in ({"max_units": True, "max_bytes": 4}, {"max_units": 1, "max_bytes": 4, "skip_cas": True}):
            with self.assertRaises(QualificationError):
                self.owner.step(budget)
        self.assertEqual(self.owner.status()["checkpoint_sequence"], 0)

    def test_call_sequence_is_not_reported_as_completed_scientific_work(self):
        self.step()
        self.assertEqual(self.owner.status()["checkpoint_sequence"], 1)
        self.assertEqual(self.owner.status()["work"]["completed_units"], 0)
        self.assertIsNone(self.owner.status()["work"]["total_units"])
        self.assertEqual(set(self.owner.status()["work"]), {
            "unit", "completed_units", "total_units", "pending_units", "read_bytes", "written_bytes"})

    def test_pending_preservation_is_not_skipped_after_reopen(self):
        while self.owner.status()["phase"] != "preservation":
            self.step()
        self.owner.pending = "preservation"
        result = self.step()
        self.assertEqual(result["phase"], "preservation")
        self.assertFalse(result["qualification_complete"])
        self.reopen()
        self.assertEqual(self.owner.status()["phase"], "preservation")
        self.assertEqual(self.step()["phase"], "cas")

    def test_final_closure_rejects_prior_false_component(self):
        while self.owner.status()["phase"] != "cas":
            self.step()
        state = self.owner._state()
        state["components"]["preservation"]["done"] = False
        self.owner._save(state)
        with self.assertRaisesRegex(QualificationError, "not all independently complete"):
            self.step()
        self.assertFalse(self.owner.status()["qualification_complete"])

    def test_small_cas_budget_reports_pending_without_advancing_checkpoint(self):
        while self.owner.status()["phase"] != "cas":
            self.step()
        before = self.owner.status()
        result = self.owner.step({"max_units": 1, "max_bytes": 4})
        self.assertEqual(result["required_bytes"], 8192)
        self.assertEqual(result["checkpoint_sequence"], before["checkpoint_sequence"])

    def test_successful_component_outer_rollback_replays_same_handle(self):
        self.db.execute("COMMIT")
        self.db.execute("BEGIN")
        result = self.step()
        self.assertEqual(result["phase"], "derive")
        self.db.execute("ROLLBACK")
        self.db.execute("BEGIN")
        self.assertEqual(self.owner.status()["phase"], "input")
        self.assertEqual(self.step(), result)


if __name__ == "__main__":
    unittest.main()
