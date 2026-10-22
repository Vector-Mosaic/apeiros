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
from research_core.native_store import FORMAT_ID, LEGACY_FORMAT_ID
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

    def input_step(self, extractor, budget, *, prefix_completion=None):
        if prefix_completion is not None:
            prefix_completion()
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
        self.graph_reader = None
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
    @staticmethod
    def _completion_owner(*, format_id=FORMAT_ID, selected_profile="a" * 64,
                          runtime_profile="a" * 64):
        digest = lambda value: hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        descriptor = {"contract_version": 1, "prototype": "rhx-index-v1",
                      "projection_profile_digest": selected_profile, "generation": 1, "root_digest": "b" * 64}
        owner = RetainedQualification.__new__(RetainedQualification)
        owner.target = object()
        owner.index = SimpleNamespace(profile_digest=selected_profile,
            bridge=SimpleNamespace(profile_digest=runtime_profile, library_sha256="c" * 64))
        owner.source_binding = {"manifest_sha256": "d" * 64, "database_sha256": "e" * 64,
                                "project_commit": 17, "project_id": "fixture-project"}
        owner.binding = {"request_sha256": "f" * 64, "target_descriptor": descriptor,
                         "source_cut": 17, "target_cut": 18, "project_id": "fixture-project"}
        owner.completion = {"request_sha256": "f" * 64,
            "source_manifest_sha256": "d" * 64, "source_database_sha256": "e" * 64,
            "source_commit": 17, "target_commit": 18, "index_descriptor_sha256": digest(descriptor),
            "index_root_digest": "b" * 64, "projection_digest": projection_profile_digest(),
            "native_sha256": "c" * 64, "format_id": format_id}
        owner.binding["completion_sha256"] = digest(owner.completion)
        return owner

    def test_completion_binds_semantic_projection_and_native_profile_separately(self):
        # Exercise the production completion admission directly. This is not a
        # substitute for native artifact/graph/content qualification.
        digest = lambda value: hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        owner = self._completion_owner()
        descriptor = owner.binding["target_descriptor"]
        self.assertNotEqual(owner.completion["projection_digest"], owner.index.bridge.profile_digest)
        with patch("research_core.retained_rebuild_native.configured_profile_digest", return_value="a" * 64) as configured:
            owner._bind_completion()
            configured.assert_called_once_with(owner.target, FORMAT_ID)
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

    def test_completion_format_selects_its_own_profile_not_runtime_current_profile(self):
        profiles = {LEGACY_FORMAT_ID: "a" * 64, FORMAT_ID: "1" * 64}
        for format_id, selected in profiles.items():
            with self.subTest(format_id=format_id):
                owner = self._completion_owner(format_id=format_id, selected_profile=selected,
                                               runtime_profile=profiles[FORMAT_ID])
                with patch("research_core.retained_rebuild_native.configured_profile_digest",
                           side_effect=lambda connection, requested: profiles[requested]) as configured:
                    owner._bind_completion()
                configured.assert_called_once_with(owner.target, format_id)
                self.assertEqual(owner.binding["target_descriptor"]["projection_profile_digest"], selected)
                self.assertEqual(owner.completion["format_id"], format_id)

    def test_completion_rejects_cross_format_and_selected_profile_mismatch(self):
        profiles = {LEGACY_FORMAT_ID: "a" * 64, FORMAT_ID: "1" * 64}
        for format_id, selected in profiles.items():
            other = next(value for value in profiles.values() if value != selected)
            with self.subTest(format_id=format_id, mismatch="descriptor"):
                owner = self._completion_owner(format_id=format_id, selected_profile=other)
                with patch("research_core.retained_rebuild_native.configured_profile_digest", return_value=selected), \
                        self.assertRaises(QualificationError):
                    owner._bind_completion()
            with self.subTest(format_id=format_id, mismatch="reader"):
                owner = self._completion_owner(format_id=format_id, selected_profile=selected)
                owner.index.profile_digest = other
                with patch("research_core.retained_rebuild_native.configured_profile_digest", return_value=selected), \
                        self.assertRaises(QualificationError):
                    owner._bind_completion()

    def test_completion_rejects_unknown_format_without_relabeling_it(self):
        owner = self._completion_owner(format_id="unrecognized-format")
        before = deepcopy(owner.completion)
        with patch("research_core.retained_rebuild_native.configured_profile_digest",
                   side_effect=ValueError("unsupported fixture format")), \
                self.assertRaisesRegex(QualificationError, "native format is not admitted"):
            owner._bind_completion()
        self.assertEqual(owner.completion, before)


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
        @contextmanager
        def input_completion():
            self.assertEqual(self.owner.status()["phase"], "input")
            entered.append("input")
            completing[0] = True
            try:
                yield
            finally:
                completing[0] = False
        for current, following in zip(PHASES, PHASES[1:]):
            self.assertEqual(self.owner.status()["phase"], current)
            save = self.owner._save
            def checkpoint(state):
                self.assertEqual(completing[0], current in {"graph", "input"})
                save(state)
            with patch.object(self.owner, "_save", side_effect=checkpoint):
                result = self.owner.step({"max_units": 1, "max_bytes": 65536},
                    graph_completion=graph_completion, input_completion=input_completion)
            self.assertFalse(completing[0])
            self.assertEqual(result["phase"], following)
            self.assertEqual(result["qualification_complete"], following == "complete")
            self.reopen()
        result = self.owner.status()
        self.assertEqual(set(result["components"]), set(PHASES[:-1]))
        self.assertEqual(len(result["qualification_sha256"]), 64)
        self.assertEqual(self.step(), result)
        self.assertEqual(entered, ["input", "graph"])

    def test_separate_graph_reader_routes_only_graph_and_binds_qualification_digest(self):
        from test_retained_rebuild_graph_reader import graph_fixture
        from research_core.retained_rebuild_contract import evaluation_binding_digest
        _request, _descriptor, _completion, binding, _receipt = graph_fixture()
        original_index = self.owner.index
        graph_reader = object()  # Composition-only double; admission has its own guards.
        self.owner.graph_reader, self.owner.evaluation = graph_reader, binding
        with patch.object(self.owner.graph, "step", wraps=self.owner.graph.step) as graph, \
                patch.object(self.owner.semantic, "observe_relation_step", wraps=self.owner.semantic.observe_relation_step) as relation, \
                patch.object(self.owner.semantic, "observe_content_step", wraps=self.owner.semantic.observe_content_step) as content, \
                patch.object(self.owner.semantic, "observe_timeline_step", wraps=self.owner.semantic.observe_timeline_step) as timeline:
            while not self.owner.status()["qualification_complete"]:
                self.step()
        self.assertIs(graph.call_args.args[0], graph_reader)
        for call in (relation, content, timeline):
            self.assertIs(call.call_args.args[0], original_index)
        state = self.owner._state()
        expected = {"contract": "research_core.retained_qualification.v1", "binding": self.owner.binding,
            "source_authenticated_sha256": state["source_authenticated_sha256"],
            "introduction_sha256": hashlib.sha256(canonical_json_bytes(self.owner.introduction)).hexdigest(),
            "components": state["components"], "evaluation_binding_sha256": evaluation_binding_digest(binding)}
        self.assertEqual(state["qualification_sha256"], hashlib.sha256(canonical_json_bytes(expected)).hexdigest())
        del expected["evaluation_binding_sha256"]
        self.assertNotEqual(state["qualification_sha256"], hashlib.sha256(canonical_json_bytes(expected)).hexdigest())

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
                result = self.owner.step({"max_units": 1, "max_bytes": 65536, **options},
                    graph_completion=completion, input_completion=completion)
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
        # Exercise every source-defined work variant through the real command,
        # job and closed file reader. These literal component snapshots test
        # diagnostic compatibility, not the underlying scientific operations.
        from research_core.retained_rebuild import _qualification_observation
        from research_core.retained_rebuild_job import RetainedJob, StopControl
        from research_core.retained_rebuild_contract import RebuildContractError, safe_failure, validate_progress, project_qualification
        from research_core.json_support import loads_strict_json_object
        from test_retained_rebuild_job import request_fixture

        cases = [
            ("input", {"sources": 3}, "consumed_source_projections"),
            ("input", {"source_progress": {"phase": "journals", "authenticated_journal_prefix": 3, "journal_total": 4}}, "authenticated_journal_rows"),
            ("input", {"source_progress": {"phase": "source_authentication", "authentication_units": 3,
                                          "source_authentication": {"phase": "rows"}}}, "authenticated_source_units"),
            ("input", {"capture_units_completed": 3, "source_progress": {"phase": "captures", "capture_replay": {"phase": "rows"}}}, "replayed_capture_units"),
            ("input", {"sources": 3, "source_progress": {"phase": "final_fields"}}, "consumed_source_projections"),
            ("derive", {"spans": 3}, "unknown"),
            ("derive", {"phase": "derive_relation", "sources": 4, "relation_sources_complete": 2,
                        "relation_fact_visits": 3, "relation_fact_visits_upper_bound": 8}, "derived_source_facts"),
            ("derive", {"phase": "derive_selections", "selections": 4, "selections_complete": 3}, "derived_selections"),
            ("derive", {"phase": "derive_spans", "spans": 2, "spans_complete": 1,
                        "span_rows": 3, "span_rows_upper_bound": 8}, "derived_interval_rows"),
            ("derive", {"phase": "derive_spans", "spans": 2, "spans_complete": 1,
                        "span_rows": 3, "span_rows_total": 4, "span_rows_upper_bound": 8}, "derived_interval_rows"),
            ("derive", {"phase": "normalize_expected", "span_rows": 4, "span_rows_upper_bound": 8,
                        "expected_normalized_rows": 3, "expected_normalized_intervals": 2}, "normalized_interval_rows"),
            ("relation", {"observed_relation_rows": 3}, "compared_relation_rows"),
            ("content", {"observed_content_items": 3}, "compared_content_items"),
            *[("timeline", {"timeline_phase": part, "observed_timeline_rows": 3}, "observed_timeline_rows")
              for part in ("terms", "targets", "fragments")],
            ("timeline", {"timeline_phase": "compare", "compared_intervals": 3}, "compared_intervals"),
            ("timeline", {"timeline_phase": "normalize", "actual_raw_intervals": 4,
                          "actual_normalized_rows": 3, "actual_normalized_intervals": 2}, "normalized_interval_rows"),
            ("timeline", {"timeline_phase": "compare", "compared_intervals": 3,
                          "expected_normalized_intervals": 4}, "compared_intervals"),
            ("timeline", {"timeline_phase": "endpoint", "endpoint_sources_complete": 3,
                          "sources": 4}, "checked_endpoint_sources"),
            ("timeline", {}, "unknown"),
            ("graph", {"phase": "walk", "objects_checked": 3}, "checked_graph_objects"),
            ("graph", {"phase": "walk", "objects": 5, "objects_checked": 3,
                       "map_rows_checked": 21, "map_rows_total": 100, "temporal_pages_checked": 1, "temporal_pages_total": 2,
                       "last_object": {"kind": "blob", "checked_rows": 3, "total_rows": 4, "body_bytes": 512}}, "checked_graph_objects"),
            ("graph", {"phase": "coverage", "edges_checked": 3, "incoming_edges": 4}, "checked_temporal_edges"),
            ("graph", {"phase": "coverage", "edges_checked": 3, "incoming_edges": 4, "coverage_epochs_checked": 9,
                       "temporal": {"latest_cut": 17}, "coverage": {"id": 123456,
                       "edge": {"serial": 789, "born": 2, "at": 12, "end": (1 << 64) - 1}}}, "checked_temporal_edges"),
            *[("graph", {"phase": "inventory", "table": table, "inventory_" + table: 3, "pages": 4, "blobs": 4},
               "checked_inventory_" + table) for table in ("pages", "blobs", "blob_refs")],
            *[("graph", {"phase": phase}, "unknown") for phase in ("roots", "domains", "heads", "events", "root_intervals", "targets")],
            *[("graph", {"phase": phase, counter: 3, "domains_total": 4,
                         "domain_totals": {"heads": 4, "events": 4, "temporal_roots": 4, "targets": 4}}, "checked_graph_rows")
              for phase, counter in (("domains", "domains_checked"), ("heads", "heads_checked"), ("events", "events_checked"),
                                     ("root_intervals", "root_records_checked"), ("targets", "targets_checked"))],
            ("preservation", {"phase": "source", "cells": 3}, "compared_scientific_cells"),
            ("preservation", {"phase": "source", "cells": 3, "bytes": 17, "source_rows": 8, "target_rows": 6,
                "tables_complete": 2, "tables_total": 10, "foreign_keys": 9,
                "cursor": {"active_rowid": 123456, "last_rowid": 789, "column_index": 2,
                           "byte_offset": 17, "cell_bytes": 30, "fk_index": 1}}, "compared_scientific_cells"),
            ("preservation", {"phase": "target", "cells": 3}, "compared_scientific_cells"),
            ("cas", {"phase": "hash", "hashed_files": 3, "expected_files": 4}, "hashed_cas_files"),
            ("cas", {"phase": "hash", "hashed_files": 3, "expected_files": 4, "hashed_bytes": 17, "expected_bytes": 30,
                     "observed_files": 4, "directories": 3, "directories_done": 3, "closure_objects_total": 7}, "hashed_cas_files"),
            ("cas", {"phase": "fence", "fence_offset": 3, "fence_observed_bytes_total": 4}, "compared_fence_bytes"),
            ("cas", {"phase": "inventory", "observed_files": 3, "expected_files": 4}, "observed_cas_files"),
            ("cas", {"phase": "closure", "closure_checked": 3, "closure_objects_total": 4}, "rechecked_cas_objects"),
            ("cas", {"phase": "expectations", "inventory_records_consumed": 3, "inventory_records_total": 4}, "consumed_cas_inventory_records"),
            ("cas", {"phase": "directives", "directives_consumed": 2,
                     "current_directive_digests_consumed": 3, "current_directive_digests_total": 4}, "consumed_fence_digests"),
            ("cas", {}, "unknown"),
            ("complete", {}, "qualified_artifacts"),
        ]
        root = Path(self.temporary.name)
        target = sqlite3.connect(root / "diagnostic-target.sqlite3", isolation_level=None)
        try:
            request = request_fixture()
            target.execute("BEGIN")
            RetainedJob.initialize(target, request)
            target.execute("COMMIT")
            job = RetainedJob(target, request, job_root=root, attempt_id="a" * 32, action="qualify", stop=StopControl())
            for sequence, (phase, component, expected_unit) in enumerate(cases, 2):
                with self.subTest(phase=phase, component=component):
                    state = self.owner._state()
                    state.update(phase=phase, units=sequence, components={phase: component})
                    self.owner._save(state)
                    status = self.owner.status()
                    self.db.execute("COMMIT")
                    _qualification_observation(job, status)
                    job.emit("active", force=True)
                    observed = validate_progress(loads_strict_json_object((root / "progress.json").read_bytes()))
                    self.assertTrue(observed["diagnostics_complete"])
                    self.assertEqual(observed["work"]["unit"], expected_unit)
                    self.assertEqual(observed["work"], status["work"])
                    if phase == "derive":
                        self.assertEqual(observed["stage"], "verify_derive")
                        self.assertEqual(observed["qualification"]["phase"], component.get("phase"))
                    if (phase == "derive" and component.get("phase") in {"derive_relation", "derive_spans"}
                            and "span_rows_total" not in component):
                        self.assertIsNone(observed["work"]["total_units"])
                    if phase == "derive" and component.get("phase") == "derive_spans" and "span_rows_total" in component:
                        self.assertEqual((observed["work"]["completed_units"], observed["work"]["total_units"]), (3, 4))
                    if phase == "timeline" and component.get("timeline_phase") in {"normalize", "endpoint"}:
                        self.assertEqual(observed["stage"], "verify_timeline")
                        self.assertEqual(observed["qualification"]["phase"], component["timeline_phase"])
                        self.assertEqual((observed["work"]["completed_units"], observed["work"]["total_units"]), (3, 4))
                    self.assertEqual(observed["qualification"], project_qualification(phase, component))
                    if phase == "graph" and "coverage" in component:
                        self.assertEqual(observed["qualification"]["coverage"],
                                         {"start_cut": 2, "checked_until_cut": 12, "end_cut": 18})
                    self.assertNotIn("123456", str(observed["qualification"]))
                    self.assertNotIn("789", str(observed["qualification"]))
                    self.assertEqual(observed["checkpoint"]["owner"], "verification")
                    self.assertEqual(observed["checkpoint"]["sequence"], sequence)
                    self.assertTrue(observed["checkpoint"]["verified"])
                    if expected_unit == "checked_inventory_blob_refs":
                        self.assertEqual(observed["stage"], "verify_graph_blob_refs")
                        self.assertEqual((observed["work"]["completed_units"], observed["work"]["total_units"]), (3, 4))
                    self.db.execute("BEGIN")
            # A malformed diagnostic projection cannot replace a committed
            # qualifier checkpoint or leak its raw private source state.
            damaged = {"phase": "walk", "objects_checked": 3, "objects": "private-source-identity"}
            work = self.owner._work("graph", damaged)[1]
            _qualification_observation(job, {"phase": "graph", "subphase": "walk", "work": work,
                "checkpoint_sequence": 998, "qualification_complete": False, "components": {"graph": damaged}})
            job.emit("active", force=True)
            observed = validate_progress(loads_strict_json_object((root / "progress.json").read_bytes()))
            self.assertEqual(observed["checkpoint"]["sequence"], 998)
            self.assertTrue(observed["checkpoint"]["verified"])
            self.assertFalse(observed["diagnostics_complete"])
            self.assertIsNone(observed["qualification"])
            self.assertEqual(observed["work"], work)
            self.assertNotIn("private-source-identity", str(observed))
            before = job.checkpoint()
            with self.assertRaises(RebuildContractError) as caught:
                job.component_checkpoint(owner="verification", sequence=999, phase="qualification",
                                         completed_units=1, completed_bytes=None, unit="checked_inventory_private")
            self.assertEqual(job.checkpoint(), before)
            failure = safe_failure(caught.exception)
            self.assertEqual((failure["causes"][0]["reason"], failure["causes"][0]["operation"]),
                             ("invalid_format", "retained_checkpoint"))
            self.assertNotIn("checked_inventory_private", str(failure))
        finally:
            target.close()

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
