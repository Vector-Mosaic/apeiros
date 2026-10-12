"""Closed graph/transport contract tests; native runtime is not substituted.

These small tests guard the orchestration's physical namespaces and component
inventory. Loaded native construction, signal/reopen behavior and scientific
equivalence belong to the combined staging rehearsal using the real fixture.
No result here establishes corpus or lifecycle qualification.
"""
from __future__ import annotations

import copy
import unittest
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from research_core.retained_rebuild_construction import (
    COMPLETED_ROLES, ORDINARY_ROLES, ConstructionStage, _ORDINARY_INPUT, _scope,
    duplicate_policy, feedback_stream, _BatchFull,
)
from research_core.retained_rebuild_contract import (
    RebuildContractError, CONSTRUCTION_PHASES, CONSTRUCTION_FIELDS, validate_construction,
)
from research_core.retained_rebuild_native import NativeConstruction
from research_core.retained_rebuild_job import RetainedJob, RebuildUnitExceeded, StopControl, StopRequested
from research_core import retained_rebuild_job as job_module
from research_core.json_support import loads_strict_json_object
from test_retained_rebuild_job import request_fixture


class RetainedConstructionContractTests(unittest.TestCase):
    def test_all_twenty_manifest_roles_are_distinct_and_complete(self):
        expected = {
            "current", "events", "heads", "occurrences", "ordinary",
            "owner_by_digest", "owner_by_id", "owner_full",
            "target_by_digest", "target_by_id", "target_full",
            "term_by_canonical", "term_by_id",
            "owner_reduction", "target_reduction", "term_reduction",
            "temporal", "source_closure", "endpoint_closure", "reference_closure",
        }
        self.assertEqual(set(COMPLETED_ROLES), expected)
        self.assertEqual(len(COMPLETED_ROLES), 20)
        self.assertEqual(len(ORDINARY_ROLES), 13)
        self.assertEqual(set(_ORDINARY_INPUT), set(ORDINARY_ROLES))

    def test_dictionary_output_streams_include_exact_output_prefix(self):
        self.assertEqual(_ORDINARY_INPUT["owner_by_digest"],
                         ("dictionary_owner", b"out/dictionary/owner/by-digest/"))
        self.assertEqual(_ORDINARY_INPUT["target_full"],
                         ("dictionary_target", b"out/dictionary/target/full/"))
        self.assertEqual(_ORDINARY_INPUT["term_by_canonical"],
                         ("dictionary_term", b"out/dictionary/term/by-canonical/"))
        for role in ORDINARY_ROLES[5:]:
            self.assertEqual(duplicate_policy(_ORDINARY_INPUT[role][1]), "Reject")

    def test_feedback_preserves_native_binary_level_and_never_appends_twice(self):
        for prefix in (b"out", b"X", b"Y"):
            for level in (0, 1, 31, 255):
                self.assertEqual(feedback_stream(prefix + b"/ordinary/in/" + bytes([level])),
                                 prefix + b"/ordinary/out/" + bytes([level]))
        for stream in (b"P", b"T", b"Q", b"E\0", b"E\x20"):
            self.assertEqual(feedback_stream(stream), stream)
        # A terminal output is drained but cannot masquerade as a requested
        # input for an unneeded next level.
        for stream in (b"grams/", b"out/ordinary/out/\0", b"leaves/", b"input/", b"facts/", b"references/"):
            self.assertIsNone(feedback_stream(stream))
        with self.assertRaises(RebuildContractError):
            feedback_stream(b"foreign/ordinary/in/\0")
        with self.assertRaises(RebuildContractError):
            feedback_stream(b"out/ordinary/in/\0\1")

    def test_only_native_equivalent_streams_collapse_identical_records(self):
        for stream in (b"grams/", b"selections/", b"lifetimes/", b"temporal-candidates/",
                       b"retained-candidates/", b"union/", b"candidates/",
                       b"dictionary/owner/", b"dictionary/target/", b"dictionary/term/"):
            self.assertEqual(duplicate_policy(stream), "RequireIdentical")
        for stream in (b"facts/", b"role/ordinary/", b"role/current/", b"role/heads/",
                       b"role/occurrences/", b"role/events/", b"references/", b"E\0", b"P", b"T", b"Q"):
            self.assertEqual(duplicate_policy(stream), "Reject")

    def test_physical_scope_is_bound_deterministic_and_collision_separated(self):
        binding = bytes.fromhex("1" * 64)
        self.assertEqual(_scope(binding, "field", (17, 2)), _scope(binding, "field", (17, 2)))
        values = {
            _scope(binding, "field", (17, 2)),
            _scope(binding, "field", (17, 3)),
            _scope(binding, "field", (18, 2)),
            _scope(binding, "json", (17, 2)),
            _scope(bytes.fromhex("2" * 64), "field", (17, 2)),
        }
        self.assertEqual(len(values), 5)
        self.assertTrue(all(value.startswith(b"build/") and len(value) <= 128 for value in values))
        for ordinal in (-1, 1 << 64, True):
            with self.assertRaises(RebuildContractError):
                _scope(binding, "field", (ordinal,))

    def test_plain_success_mapping_cannot_impersonate_frozen_extraction(self):
        # Constructor admission fails before any fake native runtime, Store,
        # target cursor or published profile could be installed.
        with self.assertRaisesRegex(RebuildContractError, "issued frozen extraction"):
            ConstructionStage(None, None, {"complete": True}, None, casefold_digest="1" * 64,
                              merge_fan_in=2, max_cursor_bytes=1 << 20)

    def test_sorted_v2_rejects_occurrence_era_assembly_checkpoint(self):
        stage = object.__new__(ConstructionStage)
        stage.closure_sha256 = "f" * 64
        saved = stage._initial()
        self.assertEqual(saved["version"], 2)
        saved["version"] = 1
        with self.assertRaisesRegex(RebuildContractError, "checkpoint binding or shape"):
            stage._validate_state(saved)

    def test_field_grams_route_uses_frozen_source_without_occurrence_feedback(self):
        # Test the routing decision only. A real FrozenExtraction/RunPump owns
        # admission of the source mapping and native owns all record meaning.
        stage = object.__new__(ConstructionStage)
        stage.binding = bytes.fromhex("1" * 64)
        source = {"kind": "fixture-indexed-prepared-grams", "source_id": 17, "field": 2}
        lane = {"source": source, "stream": b"grams/".hex(), "merge": None, "feed": None}
        active = {"scope": b"fixture-field".hex(), "field": [17, 2], "inputs": {b"grams/".hex(): lane}}
        state = {"phase": "fields", "active": active, "read_bytes": 0, "written_bytes": 0, "work_units": 0}
        calls = []
        def merge(cursor, **kwargs):
            calls.append((cursor, kwargs))
            return SimpleNamespace(cursor={"done": False}, required_bytes=0, read_bytes=0, written_bytes=0, records=0)
        stage.pump = SimpleNamespace(merge_step=merge)
        bounds = {"max_bytes": 4096, "byte_limit": 8192, "max_rows": 500_000,
                  "max_millis": 800, "should_stop": lambda: False}
        stage._input(state, b"grams/", bounds)
        self.assertIs(calls[0][1]["source"], source)
        self.assertEqual(calls[0][1]["duplicate_policy"], "RequireIdentical")
        self.assertEqual(calls[0][1]["max_rows"], 500_000)
        self.assertEqual(active["readback_input"], b"grams/".hex())
        self.assertIsNone(feedback_stream(b"grams/"))

    def test_native_packed_output_is_drained_before_normalization_or_producer_resume(self):
        stage = object.__new__(ConstructionStage)
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute("CREATE TABLE rhx_bulk_packed_output(scope BLOB NOT NULL)")
        scope = b"fixture-packed"
        connection.execute("INSERT INTO rhx_bulk_packed_output VALUES(?)", (scope,))
        stage.connection = connection
        drains = []
        def drain(actual_scope, **kwargs):
            drains.append((actual_scope, kwargs))
            return {"required_bytes": 0, "records": 120_000, "bytes": 4096}
        stage.pump = SimpleNamespace(drain=drain)
        state = {"active": {"scope": scope.hex()}, "work_units": 0, "written_bytes": 0}
        bounds = {"max_bytes": 8192, "byte_limit": 8192, "max_rows": 500_000}
        with patch.object(stage, "_normalize", side_effect=AssertionError("strict output must not be normalized")):
            self.assertFalse(stage._drive(state, bounds))
        self.assertEqual(drains, [(scope, {"max_bytes": 8192, "max_rows": 500_000})])
        self.assertEqual((state["work_units"], state["written_bytes"]), (120_000, 4096))

    def _context_readback(self, active, *, phase="fields", normalization=None, collection=None,
                          ordinary_index=0, fields_done=7, target_cut=18):
        """Exercise counter selection only; do not substitute a native builder."""
        snapshots = []
        stage = object.__new__(ConstructionStage)
        stage.job = SimpleNamespace(observe=lambda work, *, stage, construction:
                                    snapshots.append((stage, work, construction)))
        stage.source_count = 10
        # Deliberately not 4*physical_sources: readback uses the owned count,
        # not a guessed product. No fake source is admitted to the builder.
        stage.field_count = 37
        stage.horizon, stage.target_cut = 17, target_cut
        stage._observe({"active": active, "phase": phase, "normalization": normalization,
                        "collect": collection, "work_units": 900, "read_bytes": 100, "written_bytes": 200,
                        "ordinary_index": ordinary_index, "fields_done": fields_done})
        return snapshots[-1]

    def _readback(self, active, **values):
        return self._context_readback(active, **values)[:2]

    def test_merge_and_feed_report_their_actual_work_not_finished_producer(self):
        key = b"grams/".hex()
        active = {"readback_input": key, "progress": {"rows": 999}, "inputs": {key: {
            "merge": {"done": False, "level": 2, "group": 1, "input_groups": 17, "groups_total": 3,
                "current": {"total_records": 100,
                "progress": {"input_consumed": [23, 11, 8, 0]}}}, "feed": None}}}
        stage, work = self._readback(active)
        self.assertEqual((stage, work["completed_units"], work["total_units"], work["pending_units"]),
                         ("run_merge", 42, 100, 58))
        active["inputs"][key] = {"merge": {"done": True, "result_records": 75},
                                  "feed": {"completed_records": 40}}
        stage, work = self._readback(active)
        self.assertEqual((stage, work["completed_units"], work["total_units"]), ("run_feed", 40, 75))

    def test_nested_selection_work_does_not_claim_finished_at_input_eof(self):
        progress = {"phase": "selection_intervals", "subphase": "Resolve", "rows": 8,
                    "sources_resolved": 210, "memberships_processed": 170, "old_memberships_remaining": 30,
                    "new_memberships": 12, "catalog_finished": False,
                    "horizon": 17, "last_cut": 10, "pending_cut": 12}
        active = {"progress": progress, "inputs": {b"input/".hex(): {"merge": {"result_records": 8}}}}
        stage, work = self._readback(active, phase="selection_lifetimes")
        self.assertEqual(stage, "selection_lifetimes")
        self.assertEqual((work["unit"], work["completed_units"]), ("source_rows", 210))
        self.assertIsNone(work["total_units"])
        _, _, context = self._context_readback(active, phase="selection_lifetimes")
        self.assertEqual(context["input_rows"], {"completed": 8, "total": 8})
        self.assertEqual(context["selection"]["memberships_processed"], 170)
        self.assertNotIn("source_frontier", context["selection"])
        progress["subphase"] = "Finalize"
        _, work = self._readback(active, phase="selection_lifetimes")
        self.assertEqual((work["unit"], work["total_units"], work["pending_units"]), ("processed_memberships", 200, 30))
        active = {"progress": {"facts": 8, "joined_lifetimes": 380},
                  "inputs": {b"input/".hex(): {"merge": {"result_records": 9}}}}
        _, work, context = self._context_readback(active, phase="facts")
        self.assertEqual((work["unit"], work["completed_units"], work["total_units"]), ("joined_lifetimes", 380, None))
        self.assertEqual(context["input_rows"], {"completed": 8, "total": 9})
        self.assertEqual(context["joined_lifetimes"], 380)

    def test_gram_progress_uses_native_merged_count_after_identical_collapse(self):
        active = {"progress": {"kind": "field", "field": {"phase": "Grams",
                    "grams_emitted": 500, "grams_consumed": 73}},
                  "inputs": {b"grams/".hex(): {"merge": {"result_records": 73}}}}
        stage, work = self._readback(active)
        self.assertEqual((stage, work["completed_units"], work["total_units"], work["pending_units"]),
                         ("field_grams", 73, 73, 0))

    def test_temporal_directory_and_current_height_have_separate_denominators(self):
        progress = {"kind": "temporal", "phase": "Directory", "events": 200, "height": 1, "cut": 17,
                    "directory": {"complete": False, "level_rows": 11, "level_expected": 50},
                    "roots": None, "pages": 51, "rows": 172, "sealing": False, "event_input_exhausted": True,
                    "closing": {"physical_rows": 91, "live_rows": 8}, "window": {"live_rows": 13},
                    "repair_epochs_checked": 42, "expanded_epochs": 9}
        active = {"progress": progress, "inputs": {
            b"E\0".hex(): {"merge": {"result_records": 180}},
            b"E\1".hex(): {"merge": {"result_records": 70}}}}
        stage, work = self._readback(active, phase="temporal_pages")
        self.assertEqual((stage, work["completed_units"], work["total_units"]),
                         ("temporal_directory", 11, 50))
        progress.update(phase="Events", directory=None)
        stage, work = self._readback(active, phase="temporal_pages")
        self.assertEqual((stage, work["completed_units"], work["total_units"]),
                         ("temporal_events", 20, 70))
        progress["phase"] = "Close"
        _, work = self._readback(active, phase="temporal_pages")
        self.assertEqual((work["unit"], work["completed_units"], work["total_units"]),
                         ("temporal_records", 172, None))
        _, _, context = self._context_readback(active, phase="temporal_pages")
        self.assertEqual(context["temporal"]["closing"], {"physical_rows": 91, "live_rows": 8})
        self.assertEqual(context["temporal"]["rows_processed"], 172)
        self.assertEqual(context["temporal"]["window"], {"live_rows": 13})
        for phase, counter in (("Repair", 42), ("Expand", 9)):
            progress["phase"] = phase
            _, work, context = self._context_readback(active, phase="temporal_pages")
            self.assertEqual((work["unit"], work["completed_units"], work["total_units"]), ("temporal_epochs", counter, None))
            self.assertEqual(context["temporal"]["phase"], phase)
        progress.update(phase="Repair", repair_epochs_checked=None)
        _, work, context = self._context_readback(active, phase="temporal_pages")
        self.assertEqual(work["unit"], "unknown")
        self.assertIsNone(context["temporal"]["repair_epochs_checked"])

    def test_temporal_pack_uses_native_carry_extent_and_rejects_missing_counters(self):
        progress = {"kind": "temporal", "phase": "Pack", "events": 200, "height": 1, "cut": 17,
                    "directory": None, "roots": None, "pages": 51,
                    "packing": {"consumed": 23, "total": 120, "groups_completed": 1, "groups_total": 4}}
        stage, work = self._readback({"progress": progress}, phase="temporal_pages")
        self.assertEqual((stage, work["unit"], work["completed_units"], work["total_units"], work["pending_units"]),
                         ("temporal_pages", "temporal_records", 23, 120, 97))
        progress["packing"]["consumed"] = 24
        _, advanced = self._readback({"progress": progress}, phase="temporal_pages")
        self.assertEqual((advanced["completed_units"], advanced["pending_units"]), (24, 96))
        for packing in (None, {}, {"consumed": 121, "total": 120, "groups_completed": 1, "groups_total": 4},
                        {"consumed": True, "total": 120, "groups_completed": 1, "groups_total": 4},
                        {"consumed": 24, "total": 120, "groups_completed": 5, "groups_total": 4}):
            progress["packing"] = packing
            with self.subTest(packing=packing), self.assertRaisesRegex(RebuildContractError, "packing progress"):
                self._readback({"progress": progress}, phase="temporal_pages")

    def test_construction_context_keeps_exact_phase_role_and_owned_field_counts(self):
        from research_core.owner_content_projection import SEARCH_FIELDS
        self.assertEqual(CONSTRUCTION_FIELDS, SEARCH_FIELDS)
        self.assertEqual(len(CONSTRUCTION_PHASES), 26)
        for phase in CONSTRUCTION_PHASES:
            _, _, context = self._context_readback(None, phase=phase)
            self.assertEqual(context["phase"], phase)
            self.assertEqual((context["fields_completed"], context["fields_total"]), (7, 37))
            self.assertIsNone(context["current_field"])
            self.assertIsNone(context["ordinary_role"])
        for number, field in enumerate(SEARCH_FIELDS):
            _, _, context = self._context_readback({"field": [193, number]})
            self.assertEqual(context["current_field"], field)
            self.assertNotIn("193", str(context))
        key = b"input/".hex()
        active = {"readback_input": key, "inputs": {key: {"merge": {
            "done": False, "level": 3, "group": 2, "input_groups": 25, "groups_total": 4,
            "current": {"total_records": 40, "progress": {"input_consumed": [9, 3, 2]}}}}}}
        for index, role in enumerate(ORDINARY_ROLES):
            stage, work, context = self._context_readback(active, phase="ordinary_pages", ordinary_index=index)
            self.assertEqual((stage, work["completed_units"], work["total_units"]), ("run_merge", 14, 40))
            self.assertEqual((context["phase"], context["ordinary_role"]), ("ordinary_pages", role))
            self.assertEqual((context["merge_pass"], context["completed_groups"], context["groups_total"]), (3, 2, 4))
        _, _, normalized = self._context_readback(active, phase="ordinary_pages",
            normalization={"progress": {"rows_removed": 2, "rows_total": 5}})
        self.assertEqual(normalized["ordinary_role"], "current")
        self.assertIsNone(normalized["merge_pass"])

    def test_construction_context_distinguishes_source_target_and_unknown_history(self):
        progress = {"phase": "selection_intervals", "subphase": "Resolve", "sources_resolved": 3,
            "memberships_processed": 4, "old_memberships_remaining": 0,
            "new_memberships": 2, "catalog_finished": False,
            "horizon": 17, "last_cut": 9, "pending_cut": 12}
        _, _, context = self._context_readback({"progress": progress}, phase="selection_lifetimes")
        self.assertEqual((context["history_cut"], context["history_horizon"]), (12, 17))
        progress["pending_cut"] = None
        _, _, context = self._context_readback({"progress": progress}, phase="selection_lifetimes")
        self.assertEqual(context["history_cut"], 9)
        progress = {"phase": "interval_union", "horizon": (1 << 63) - 1, "rows": 13}
        _, _, context = self._context_readback({"progress": progress}, phase="retained_union")
        self.assertIsNone(context["history_horizon"])
        self.assertIsNone(context["history_cut"])
        progress["horizon"] = 17
        _, _, context = self._context_readback({"progress": progress}, phase="temporal_union")
        self.assertEqual(context["history_horizon"], 17)
        self.assertIsNone(context["history_cut"])
        progress = {"kind": "temporal", "phase": "Pack", "cut": 17, "height": 2,
            "pages": 28, "packing": {"consumed": 13, "total": 80, "groups_completed": 1, "groups_total": 4}}
        stage, work, context = self._context_readback({"progress": progress}, phase="temporal_pages")
        self.assertEqual((stage, work["unit"], work["completed_units"], work["total_units"]),
                         ("temporal_pages", "temporal_records", 13, 80))
        self.assertEqual((context["temporal_height"], context["history_cut"], context["history_horizon"]), (2, 17, 18))
        # Completed native construction need not contain an event at B+1.
        progress.update(phase="Done", complete=True, packing=None)
        _, _, context = self._context_readback({"progress": progress}, phase="temporal_pages")
        self.assertEqual(context["history_cut"], 17)
        _, _, context = self._context_readback(None, phase="complete", fields_done=37)
        self.assertIsNone(context["history_cut"])
        self.assertIsNone(context["history_horizon"])

    def test_construction_context_rejects_inconsistent_or_content_bearing_fields(self):
        _, _, context = self._context_readback(None)
        invalid = (
            {"phase": "not_an_assembly_phase"}, {"source_id": 1}, {"current_field": "private"},
            {"fields_completed": 38}, {"ordinary_role": "current"},
            {"merge_pass": 0}, {"merge_pass": 0, "completed_groups": 3, "groups_total": 2},
            {"temporal_height": 1}, {"history_cut": 17}, {"history_horizon": (1 << 63) - 1},
            {"phase": "temporal_pages", "history_cut": 19, "history_horizon": 18},
            {"input_rows": {"completed": 2, "total": 1}}, {"joined_lifetimes": 4},
            {"phase": "facts", "input_rows": {"completed": True, "total": 4}},
            {"phase": "facts", "input_rows": {"completed": 2, "total": 1}},
            {"phase": "facts", "input_rows": {"completed": 2, "total": 4, "source_id": 99}},
        )
        for difference in invalid:
            with self.subTest(difference=difference), self.assertRaises(RebuildContractError):
                validate_construction({**context, **difference})

    def test_loaded_manifest_rejects_missing_graph_after_connection_reopen(self):
        """Real native ABI, not a mock profile or self-certified construction."""
        from research_core.native_store import attach
        from research_core.native_store_profile import declared_schema
        from research_core.workspace_schema import _connect_workspace

        scope, binding = list(b"construction-contract-test"), [17] * 32
        with tempfile.TemporaryDirectory(prefix="rh-native-closure-contract-") as temporary:
            database = Path(temporary) / "workspace.sqlite3"
            connection = _connect_workspace(database)
            try:
                attach(connection)  # Missing/mismatched staging artifact fails.
                native = NativeConstruction(connection)
                connection.execute("BEGIN IMMEDIATE")
                for statement in declared_schema()["main"]:
                    connection.execute(statement)
                native.construct({"action": "prepare", "first_page": 1})
                result = native.manifest({"action": "initialize", "scope": scope, "binding": binding,
                                          "project_id": "project.literal-contract", "cut": 1})
                self.assertEqual(result["components_required"], 20)
                self.assertFalse(result["construction_complete"])
                connection.execute("COMMIT")
            finally:
                connection.close()
            connection = _connect_workspace(database)
            try:
                attach(connection)
                native = NativeConstruction(connection)
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.DatabaseError):
                    native.manifest({"action": "seal", "scope": scope, "binding": binding})
                connection.execute("ROLLBACK")
                connection.execute("BEGIN")
                result = native.manifest({"action": "inspect", "scope": scope, "binding": binding})
                self.assertEqual(result["components_registered"], 0)
                self.assertFalse(result["sealed"])
                self.assertFalse(result["published"])
                self.assertFalse(result["construction_complete"])
                self.assertIsNone(connection.execute("SELECT 1 FROM rhx_index_meta").fetchone())
                connection.execute("COMMIT")
            finally:
                connection.close()
            # This empty protocol database contains no computed research build
            # or expensive reconstruction; TemporaryDirectory owns its cleanup.

    def test_loaded_temporal_progress_rollback_and_reopen(self):
        """Finite real dictionaries/intervals, not a rewritten native cursor."""
        import hashlib
        import json
        from research_core.native_store import attach
        from research_core.native_store_profile import declared_schema
        from research_core.owner_content_index import _tuple_sort_key
        from research_core.workspace_schema import _connect_workspace

        binding = [23] * 32
        budget = {"max_units": 1, "max_millis": 1000, "max_output_bytes": 16 << 20}
        with tempfile.TemporaryDirectory(prefix="rh-temporal-progress-") as temporary:
            database = Path(temporary) / "workspace.sqlite3"
            connection = _connect_workspace(database)
            try:
                attach(connection)
                native = NativeConstruction(connection)
                connection.execute("BEGIN IMMEDIATE")
                for statement in declared_schema()["main"]:
                    connection.execute(statement)
                native.construct({"action": "prepare", "first_page": 1})

                def ordinary(name, entries):
                    # These five small input maps are the actual dictionary
                    # bindings; native writes/authenticates their page roots.
                    scope = name.encode("ascii")
                    for key, value in sorted(entries):
                        connection.execute("INSERT INTO rhx_bulk_work VALUES(?,?,?)", (scope, b"input/" + key,
                            json.dumps([list(key), list(value)], separators=(",", ":")).encode()))
                    connection.execute("INSERT INTO rhx_bulk_streams(scope,stream,input_closed) VALUES(?,?,1)",
                                       (scope, b"input/"))
                    native.construct({"action": "initialize", "scope": list(scope), "binding": binding,
                        "initialization": {"kind": "ordinary", "input_prefix": list(b"input/"),
                                           "output_prefix": list(b"out")}})
                    for _ in range(100):
                        result = native.construct({"action": "step", "scope": list(scope),
                            "binding": binding, "budget": budget})["state"]
                        # Every dictionary fits one leaf; no branch input or
                        # invented root is needed. Discard only its terminal
                        # summary transport after retaining the native root.
                        self.assertEqual(result["level"], 0)
                        connection.execute("DELETE FROM rhx_bulk_output WHERE scope=?", (scope,))
                        if result["complete"]:
                            self.assertEqual(result["root"]["count"], len(entries))
                            return result["root"]
                    self.fail("finite dictionary did not finish")

                # Native temporal one_owner encodes the owner identifier;
                # project/mission/variant/kind are carried by the term.
                owners = [_tuple_sort_key((f"context.{number:02}",)) for number in range(1, 17)]
                digests = [hashlib.sha256(b"rhx.temporal.owner-key.v1\0" + owner).digest() for owner in owners]
                ids = [number.to_bytes(8, "big") for number in range(1, 17)]
                term = _tuple_sort_key(("lexical", "project.literal", "mission.literal", "root", "context", "content", "x"))
                term_id = (1).to_bytes(8, "big")
                context = {"compact": {"profile": "rhx-temporal-compact-v2",
                    "owners": {"by_digest": ordinary("owner-digest", list(zip(digests, ids))),
                               "by_id": ordinary("owner-id", list(zip(ids, digests))), "next_id": 17},
                    "targets": {"by_digest": None, "by_id": None, "next_id": 2},
                    "terms_by_id": ordinary("term-id", [(term_id, term)])},
                    "owner_keys": ordinary("owner-full", list(zip(digests, owners))),
                    "terms": ordinary("term-key", [(term, term_id)]), "targets": None}
                scope = b"temporal-progress"
                control = {"scope": list(scope), "binding": binding}
                native.construct({**control, "action": "initialize", "initialization": {
                    "kind": "temporal", "context": context, "config": {"leaf_q": 2, "branch_q": 2}, "latest_cut": 1}})
                native.construct({**control, "action": "intervals", "finished": True,
                    "max_output_bytes": budget["max_output_bytes"], "rows": [
                        {"key": {"term": 1, "owner": number}, "born": 0,
                         "end": 1 if number <= 8 else (1 << 64) - 1, "value": 1}
                        for number in range(1, 17)]})
                # Only the actual native-produced, closed E0 stream is fed
                # back. SQLite orders these finite physical keys; Python does
                # not derive events, alter epochs, or infer EOF from absence.
                events = connection.execute("SELECT key,value FROM rhx_bulk_output WHERE scope=? AND stream=? ORDER BY key",
                                            (scope, b"E\0")).fetchall()
                self.assertEqual(len(events), 24)
                self.assertEqual(connection.execute("SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?",
                                                    (scope, b"E\0")).fetchone()[0], 1)
                connection.executemany("INSERT INTO rhx_bulk_work VALUES(?,?,?)",
                                       [(scope, b"E\0" + key, value) for key, value in events])
                connection.execute("UPDATE rhx_bulk_streams SET input_closed=1 WHERE scope=? AND stream=?", (scope, b"E\0"))
                connection.execute("DELETE FROM rhx_bulk_output WHERE scope=? AND stream=?", (scope, b"E\0"))
                connection.execute("COMMIT")

                checked, closed_without_page = set(), False
                for _ in range(500):
                    connection.execute("BEGIN IMMEDIATE")
                    before = native.construct({**control, "action": "inspect"})
                    after = native.construct({**control, "action": "step", "budget": budget})["state"]
                    advanced = {name for name in ("repair_epochs_checked", "expanded_epochs")
                                if after[name] > before[name] and name not in checked}
                    if advanced:
                        # Roll back real page/work/cursor mutations, then cold
                        # reopen and repeat exactly the single admitted unit.
                        connection.execute("ROLLBACK")
                        connection.close()
                        connection = _connect_workspace(database)
                        attach(connection)
                        native = NativeConstruction(connection)
                        connection.execute("BEGIN IMMEDIATE")
                        self.assertEqual(native.construct({**control, "action": "inspect"}), before)
                        self.assertEqual(native.construct({**control, "action": "step", "budget": budget})["state"], after)
                        checked.update(advanced)
                    if before["phase"] == "Close" and after["rows"] > before["rows"]:
                        self.assertEqual(after["rows"], before["rows"] + 1)
                        self.assertEqual(after["pages"], before["pages"])
                        self.assertIsNotNone(before["closing"])
                        self.assertGreaterEqual(before["closing"]["physical_rows"], before["closing"]["live_rows"])
                        closed_without_page = True
                    connection.execute("COMMIT")
                    if advanced:
                        connection.close()
                        connection = _connect_workspace(database)
                        attach(connection)
                        native = NativeConstruction(connection)
                        connection.execute("BEGIN")
                        self.assertEqual(native.construct({**control, "action": "inspect"}), after)
                        connection.execute("COMMIT")
                    # Exercise the real returned scalars through the existing
                    # Core selector/closed contract; this is not a whole-job
                    # readback or scale/recovery-duration qualification.
                    _, _, observed = self._context_readback({"progress": after}, phase="temporal_pages", target_cut=1)
                    self.assertEqual(validate_construction(observed)["temporal"]["rows_processed"], after["rows"])
                    if len(checked) == 2 and closed_without_page and after["rows"] > 16:
                        break
                else:
                    self.fail("finite intervals did not exercise repair, expansion and both closes")
                self.assertFalse(after["complete"])
                self.assertEqual(after["height"], 0)
                self.assertEqual(after["cut"], 1)
            finally:
                connection.close()
            # Tiny synthetic protocol state only: no retained research target
            # or costly computed build is disposed by this fixture.


class RetainedConstructionBatchTests(unittest.TestCase):
    """Real job transactions around scalar substep doubles, not native proof."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-construction-batch-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "target.sqlite"
        self.request = request_fixture()
        self.request["resources"]["unit_target_ms"] = 1000
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.addCleanup(lambda: self.connection.close())
        self.connection.execute("BEGIN IMMEDIATE")
        RetainedJob.initialize(self.connection, self.request)
        self.connection.execute("CREATE TABLE ordered_output (ordinal INTEGER PRIMARY KEY)")
        self.connection.execute("COMMIT")
        self.stop = StopControl()
        self.job = RetainedJob(self.connection, self.request, job_root=self.root,
            attempt_id="a" * 32, action="build", stop=self.stop)
        self.stage = object.__new__(ConstructionStage)
        self.stage.job, self.stage.connection = self.job, self.connection
        self.stage.closure_sha256 = "f" * 64
        self.invalidations = []
        self.stage.files = SimpleNamespace(max_segment_bytes=1024,
            invalidate_residency=lambda: self.invalidations.append("files"))
        self.stage.native = SimpleNamespace(control=lambda request: self.invalidations.append(request))
        self.stage.field_count, self.stage.source_count = 4, 1
        self.stage.horizon, self.stage.target_cut = 17, 18
        self.stage.frozen = SimpleNamespace(validate_open=lambda: None)
        self.stage.layout = SimpleNamespace(require_disk_headroom=lambda _request: None)
        state = self.stage._initial()
        state["phase"] = "fields"
        self.job.run_unit(lambda _connection, _budget: {**self.job.state,
            "components": {"assembly": state}, "phase": "ordinary_build", "unit": "closure_rows"})
        self.sequence = self.job.state["sequence"]
        # Select a small count ceiling for most boundary guards independently
        # of the production job's high safety ceiling; retain its real BEGIN,
        # checkpoint, COMMIT and post-commit observer.
        self.unit_max_units = 256
        run_unit = self.job.run_unit
        self.job.run_unit = lambda operation, **options: run_unit(
            lambda connection, budget: operation(connection, {**budget, "max_units": self.unit_max_units}),
            **options)

    def _append(self, state, *, rows=1, size=1):
        ordinal = self.connection.execute("SELECT count(*) FROM ordered_output").fetchone()[0] + 1
        self.connection.execute("INSERT INTO ordered_output VALUES(?)", (ordinal,))
        state["work_units"] += rows
        state["written_bytes"] += size

    def _expire_sql_unit(self, clock, bounds):
        """Trigger the real owning SQLite handler, not a synthetic retry signal."""
        clock[0] = bounds["deadline_monotonic"] + 1.0
        self.connection.execute(
            "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<100000) "
            "SELECT sum(x) FROM n"
        ).fetchone()
        self.fail("the selected SQLite execution deadline did not interrupt")

    def test_owned_deadline_retries_one_fresh_action_without_reducing_later_throughput(self):
        clock, budgets = [0.0], []

        def advance(state, bounds):
            budgets.append(dict(bounds))
            if len(budgets) == 1:
                self._append(state, rows=17, size=31)
                state["normalization_sequence"] = 7
                self._expire_sql_unit(clock, bounds)
            self.assertEqual((state["work_units"], state["written_bytes"],
                              state["normalization_sequence"]), (0, 0, 0))
            self.assertEqual(self.connection.execute("SELECT count(*) FROM ordered_output").fetchone()[0], 0)
            self.assertEqual(self.invalidations, ["files", {"action": "discard_assembly"}])
            self.assertEqual(bounds["max_rows"], 1)
            self.assertEqual(self.stage._budget(bounds),
                             {"max_units": 1, "max_millis": 1, "max_output_bytes": 1024})
            self._append(state)

        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.assertFalse(self.stage.step())
        self.assertEqual(len(budgets), 2)
        self.assertEqual(budgets[0]["max_rows"], 256)
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)
        self.assertEqual(self.connection.execute("SELECT ordinal FROM ordered_output").fetchall(), [(1,)])
        measured = self.job.measurement_snapshot()["transactions"]["target"]
        self.assertEqual((measured["rolled_back"], measured["unknown"]), (1, 0))

        def next_healthy(state, bounds):
            self.assertEqual(bounds["max_rows"], 256)
            self.assertGreater(self.stage._budget(bounds)["max_millis"], 1)
            self._append(state)
            state["phase"] = "json"

        with patch.object(self.stage, "_advance", side_effect=next_healthy), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.stage.step()
        self.assertEqual(self.connection.execute("SELECT ordinal FROM ordered_output ORDER BY ordinal").fetchall(),
                         [(1,), (2,)])

    def test_reduced_deadline_failure_has_no_third_attempt(self):
        clock, budgets = [0.0], []

        def advance(state, bounds):
            budgets.append(dict(bounds))
            self._append(state)
            self._expire_sql_unit(clock, bounds)

        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(RebuildUnitExceeded) as caught:
                self.stage.step()
        self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        self.assertEqual([item["max_rows"] for item in budgets], [256, 1])
        self.assertEqual(self.job.state["sequence"], self.sequence)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM ordered_output").fetchone()[0], 0)
        self.assertEqual(self.invalidations, ["files", {"action": "discard_assembly"}] * 2)
        measured = self.job.measurement_snapshot()["transactions"]["target"]
        self.assertEqual((measured["rolled_back"], measured["unknown"]), (2, 0))

    def test_reduced_noop_and_diagnostic_only_change_do_not_enable_unbounded_retry(self):
        for diagnostic_only in (False, True):
            with self.subTest(diagnostic_only=diagnostic_only):
                clock, calls = [0.0], []
                before = self.job.state["sequence"]

                def advance(state, bounds):
                    calls.append(1)
                    if len(calls) == 1:
                        self._append(state)
                        self._expire_sql_unit(clock, bounds)
                    if diagnostic_only:
                        # Only displayed transport selection changes; native
                        # work, cursors and construction state have not advanced.
                        state["active"] = {"readback_input": None}

                if diagnostic_only:
                    state = copy.deepcopy(self.job.state)
                    state["components"]["assembly"]["active"] = {"readback_input": "prepared"}
                    self.job.run_unit(lambda _connection, _budget: state)
                    before = self.job.state["sequence"]
                with patch.object(self.stage, "_advance", side_effect=advance), \
                        patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
                    with self.assertRaises(RebuildUnitExceeded):
                        self.stage.step()
                self.assertEqual(len(calls), 2)
                # The bounded no-op transaction can commit a sequence; it
                # cannot be presented as useful recovery or retried endlessly.
                self.assertEqual(self.job.state["sequence"], before + 1)
                self.assertEqual(self.connection.execute("SELECT count(*) FROM ordered_output").fetchone()[0], 0)

    def test_reduced_zero_row_phase_transition_is_useful_progress(self):
        clock, calls = [0.0], []

        def advance(state, bounds):
            calls.append(1)
            if len(calls) == 1:
                self._expire_sql_unit(clock, bounds)
            state["phase"] = "json"

        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.assertFalse(self.stage.step())
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.job.state["components"]["assembly"]["phase"], "json")
        self.assertEqual(self.job.state["completed_units"], 0)

    def test_each_failed_residency_invalidation_prevents_deadline_retry(self):
        for failed in ("files", "native"):
            with self.subTest(failed=failed):
                clock, calls = [0.0], []
                invalidations = []

                def invalidate(name):
                    invalidations.append(name)
                    if name == failed:
                        raise RuntimeError("fixture invalidation unavailable")

                def advance(state, bounds):
                    calls.append(1)
                    self._append(state)
                    self._expire_sql_unit(clock, bounds)

                with patch.object(self.stage.files, "invalidate_residency", side_effect=lambda: invalidate("files")), \
                        patch.object(self.stage.native, "control", side_effect=lambda _request: invalidate("native")), \
                        patch.object(self.stage, "_advance", side_effect=advance), \
                        patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
                    with self.assertRaises(RebuildUnitExceeded) as caught:
                        self.stage.step()
                self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
                self.assertEqual(calls, [1])
                self.assertEqual(invalidations, ["files", "native"])
                self.assertEqual(self.job.state["sequence"], self.sequence)
                self.assertFalse(self.job.diagnostics_complete)

    def test_full_recovered_state_mismatch_prevents_retry_despite_equal_counters(self):
        clock, calls = [0.0], []
        load = self.job._load

        def changed_load():
            state = load()
            state["components"]["assembly"]["normalization_sequence"] += 1
            return state

        def advance(state, bounds):
            calls.append(1)
            self._append(state)
            self._expire_sql_unit(clock, bounds)

        with patch.object(self.job, "_load", side_effect=changed_load), \
                patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(RebuildUnitExceeded):
                self.stage.step()
        self.assertEqual(calls, [1])
        self.assertEqual(self.job.state["sequence"], self.sequence)
        self.assertEqual(self.job.state["completed_units"], 0)
        self.assertTrue(self.job.checkpoint_verified)

    def test_failed_recovery_is_not_promoted_to_deadline_retry(self):
        clock, calls = [0.0], []

        def advance(state, bounds):
            calls.append(1)
            self._append(state)
            self._expire_sql_unit(clock, bounds)

        with patch.object(self.job, "_load", side_effect=sqlite3.DatabaseError("fixture reload unavailable")), \
                patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(sqlite3.OperationalError):
                self.stage.step()
        self.assertEqual(calls, [1])
        self.assertFalse(self.job.checkpoint_verified)

    def test_error_after_operation_return_is_not_a_retryable_work_deadline(self):
        original = RebuildUnitExceeded("fixture unknown transaction outcome")
        calls = []

        def owner(operation, **_options):
            calls.append(1)
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                operation(self.connection, {"max_units": 1, "max_bytes": 1024,
                    "unit_target_ms": 1000, "deadline_monotonic": 1.0})
            finally:
                self.connection.execute("ROLLBACK")
            # Full recovered state and counters happen to match, but the
            # component already returned. Its checkpoint/COMMIT owner failed.
            raise original

        with patch.object(self.job, "run_unit", side_effect=owner), \
                patch.object(self.stage, "_advance", side_effect=lambda state, _bounds: self._append(state)), \
                patch("research_core.retained_rebuild_job.time.monotonic", return_value=0.0):
            with self.assertRaises(RebuildUnitExceeded) as caught:
                self.stage.step()
        self.assertIs(caught.exception, original)
        self.assertEqual(calls, [1])
        self.assertEqual(self.job.state["sequence"], self.sequence)

    def test_stop_during_reduced_noop_keeps_clean_stop_semantics(self):
        clock, calls = [0.0], []

        def advance(state, bounds):
            calls.append(1)
            if len(calls) == 1:
                self._expire_sql_unit(clock, bounds)
            self.stop.request()

        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(StopRequested):
                self.stage.step()
        self.assertEqual(calls, [1, 1])
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)
        self.assertFalse(self.connection.in_transaction)

    def test_owned_stop_interrupt_is_never_retried_as_deadline_recovery(self):
        clock, calls = [0.0], []

        def advance(state, bounds):
            calls.append(1)
            self._append(state)
            self.stop.request()
            self._expire_sql_unit(clock, bounds)

        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(StopRequested) as caught:
                self.stage.step()
        self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        self.assertEqual(calls, [1])
        self.assertEqual(self.job.state["sequence"], self.sequence)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM ordered_output").fetchone()[0], 0)

    def test_active_transaction_excludes_synthetic_deadline_recovery(self):
        original = RebuildUnitExceeded("fixture owner did not resolve transaction")
        calls = []

        def unresolved_owner(_operation, **_options):
            calls.append(1)
            self.connection.execute("BEGIN IMMEDIATE")
            raise original

        try:
            with patch.object(self.job, "run_unit", side_effect=unresolved_owner):
                with self.assertRaises(RebuildUnitExceeded) as caught:
                    self.stage.step()
            self.assertIs(caught.exception, original)
            self.assertEqual(calls, [1])
            self.assertTrue(self.connection.in_transaction)
        finally:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")

    def test_native_budget_is_refreshed_after_drive_prelude_and_expiry_yields(self):
        clock, dispatched = [0.0], []
        bounds = {"max_bytes": 1024, "byte_limit": 1024, "max_rows": 256,
                  "max_millis": 450, "deadline_monotonic": 0.9,
                  "should_stop": lambda: clock[0] >= 0.9}
        state = {"active": {"scope": b"fixture".hex(), "complete": False,
            "needed": None, "kind": "construct", "leaf_complete": True}, "work_units": 0}
        self.stage.binding = bytes(32)

        def native(request):
            dispatched.append(request["budget"])
            return {"input_needed": None, "state": {}, "step": {"completed": False, "units": 1}}

        def prelude(_state, _scope, _bounds):
            clock[0] = 0.8
            return False

        with patch.object(self.stage, "_drain_packed", side_effect=prelude), \
                patch.object(self.stage, "_normalize", return_value=False), \
                patch.object(self.stage.native, "construct", side_effect=native, create=True), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.stage._drive(state, bounds)
        self.assertEqual(len(dispatched), 1)
        self.assertGreater(dispatched[0]["max_millis"], 0)
        self.assertLessEqual(dispatched[0]["max_millis"], 100)
        self.assertEqual(dispatched[0]["max_output_bytes"], 1024)

        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                clock[0] = 0.9 if not stopped else 0.0
                candidate = {**bounds, "should_stop": lambda: stopped or clock[0] >= 0.9}
                with patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
                    with self.assertRaises(_BatchFull):
                        self.stage._budget(candidate)

    def test_batch_shares_deadline_and_aggregate_rows_then_commits_once(self):
        clock, budgets = [0.0], []
        def advance(state, bounds):
            budgets.append(dict(bounds))
            self.assertTrue(self.connection.in_transaction)
            self._append(state, rows=64, size=64)
            state["normalization"] = {"progress": {"rows_removed": len(budgets), "rows_total": 4}}
            clock[0] += 0.01
        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.stage.step()
        self.assertEqual([item["max_rows"] for item in budgets], [256, 192, 128, 64])
        self.assertEqual([item["max_bytes"] for item in budgets], [1024, 960, 896, 832])
        self.assertEqual([item["byte_limit"] for item in budgets], [1024] * 4)
        self.assertTrue(all(left["max_millis"] > right["max_millis"] for left, right in zip(budgets, budgets[1:])))
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)
        self.assertEqual(self.job.state["completed_units"], 256)
        self.assertEqual(self.connection.execute("SELECT ordinal FROM ordered_output ORDER BY ordinal").fetchall(), [(1,), (2,), (3,), (4,)])
        self.assertFalse(self.connection.in_transaction)
        # The transaction is attributed to its entry stage; the retained work
        # observation is the actual final substage after this same COMMIT.
        measured = self.job.measurement_snapshot()["stages"]
        self.assertEqual(measured["field_build"]["calls"], 1)
        self.assertEqual(measured["run_normalization"]["calls"], 0)
        progress = loads_strict_json_object((self.root / "progress.json").read_bytes())
        self.assertEqual((progress["stage"], progress["work"]["completed_units"]), ("run_normalization", 4))

    def test_elapsed_target_and_stop_after_substep_preserve_valid_committed_prefix(self):
        clock, calls = [0.0], []
        def advance(state, _bounds):
            calls.append(1)
            self._append(state)
            clock[0] = 2.0
            self.stop.request()
        validate = job_module._state
        def checkpoint(value):
            # Scheduling/stop SQL handlers must be cleared before this final
            # scalar boundary, not merely before the following COMMIT.
            self.connection.execute("WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<2000) SELECT sum(x) FROM n").fetchone()
            return validate(value)
        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch.object(job_module, "_state", side_effect=checkpoint), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.stage.step()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)
        progress = loads_strict_json_object((self.root / "progress.json").read_bytes())
        self.assertEqual((progress["status"], progress["checkpoint"]["completed_units"]), ("stopping", 1))

    def test_collection_forwards_deadline_and_commits_stopped_prefix(self):
        from research_core.retained_rebuild_run_pump import PumpStep

        clock, calls = [0.0], []
        cursor = {"next_source": 3, "next_destination": 3, "total_segments": 8, "done": False}
        def collect(previous, *, should_stop, max_rows, **_):
            self.assertIsNone(previous)
            self.assertEqual(max_rows, 256)
            self.assertFalse(should_stop())
            self.assertTrue(self.connection.in_transaction)
            self.connection.executemany("INSERT INTO ordered_output VALUES(?)", [(1,), (2,), (3,)])
            clock[0] = 0.95  # Past admission deadline, before the outer SQL deadline.
            self.assertTrue(should_stop())
            clock[0] = 0.0
            self.stop.request()
            self.assertTrue(should_stop())  # The same callback also carries cancellation.
            calls.append(1)
            return PumpStep(dict(cursor), True, False, records=3)
        self.stage.pump = SimpleNamespace(collect_step=collect)
        def advance(state, bounds):
            self.assertFalse(self.stage._collect(state, b"source", (b"records/",), b"destination", bounds))
        with patch.object(self.stage, "_advance", side_effect=advance), \
                patch("research_core.retained_rebuild_job.time.monotonic", side_effect=lambda: clock[0]):
            self.stage.step()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)
        self.assertEqual(self.job.state["completed_units"], 3)
        self.assertEqual(self.job.state["components"]["assembly"]["collect"], {"index": 0, "cursor": cursor})
        self.assertEqual(self.connection.execute("SELECT ordinal FROM ordered_output ORDER BY ordinal").fetchall(),
                         [(1,), (2,), (3,)])
        self.assertFalse(self.connection.in_transaction)
        progress = loads_strict_json_object((self.root / "progress.json").read_bytes())
        self.assertEqual((progress["status"], progress["stage"], progress["work"]["completed_units"]),
                         ("stopping", "run_feed", 3))

    def test_large_selected_count_is_not_replaced_by_a_tiny_row_quantum(self):
        self.unit_max_units = 1_000_001
        budgets = []
        def advance(state, bounds):
            budgets.append(dict(bounds))
            self.assertEqual(self.stage._budget(bounds)["max_units"], bounds["max_rows"])
            self._append(state, rows=100_001, size=512)
        with patch.object(self.stage, "_advance", side_effect=advance):
            self.stage.step()
        self.assertEqual([item["max_rows"] for item in budgets], [1_000_001, 900_000])
        self.assertEqual([item["max_bytes"] for item in budgets], [1024, 512])
        self.assertEqual(self.job.state["completed_units"], 200_002)
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)

    def test_byte_remainder_yields_legal_record_and_preserves_native_envelope(self):
        def advance(state, bounds):
            size = 900 if state["work_units"] == 0 else 200
            self.assertEqual(self.stage._budget(bounds)["max_output_bytes"], 1024)
            if size > bounds["max_bytes"]:
                self.stage._account(state, SimpleNamespace(required_bytes=size), bounds)
            self._append(state, size=size)
            if state["work_units"] == 2:
                state["phase"] = "json"
        with patch.object(self.stage, "_advance", side_effect=advance):
            self.stage.step()
            self.assertEqual((self.job.state["completed_units"], self.job.state["completed_bytes"]), (1, 900))
            self.stage.step()
        self.assertEqual((self.job.state["completed_units"], self.job.state["completed_bytes"]), (2, 1100))
        self.assertEqual(self.job.state["components"]["assembly"]["phase"], "json")
        with self.assertRaisesRegex(RebuildContractError, "requires 1025 bytes"):
            self.stage._account({}, SimpleNamespace(required_bytes=1025), {"max_bytes": 124, "byte_limit": 1024})

    def test_failure_rolls_back_entire_batch_and_actual_reopen_replays_prefix(self):
        original = RuntimeError("fixture original failure")
        def failed(state, _bounds):
            self._append(state)
            if state["work_units"] == 2:
                raise original
        with patch.object(self.stage, "_advance", side_effect=failed):
            with self.assertRaises(RuntimeError) as caught:
                self.stage.step()
        self.assertIs(caught.exception, original)
        self.assertEqual(self.invalidations, ["files", {"action": "discard_assembly"}])
        self.assertEqual(self.job.state["sequence"], self.sequence)
        self.connection.close()
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.job = RetainedJob(self.connection, self.request, job_root=self.root,
            attempt_id="b" * 32, action="resume", stop=self.stop)
        self.stage.job, self.stage.connection = self.job, self.connection
        self.assertEqual(self.connection.execute("SELECT count(*) FROM ordered_output").fetchone()[0], 0)
        def succeeds(state, _bounds):
            self._append(state)
            if state["work_units"] == 2:
                state["phase"] = "json"
        with patch.object(self.stage, "_advance", side_effect=succeeds):
            self.stage.step()
        self.assertEqual(self.connection.execute("SELECT ordinal FROM ordered_output ORDER BY ordinal").fetchall(), [(1,), (2,)])
        self.assertEqual(self.job.state["sequence"], self.sequence + 1)

    def test_residency_cleanup_failure_cannot_replace_primary_transaction_failure(self):
        original = RuntimeError("fixture original failure")
        def invalidate():
            self.invalidations.append("files")
            raise RuntimeError("fixture residency cleanup failure")
        self.stage.files.invalidate_residency = invalidate
        with patch.object(self.stage, "_advance", side_effect=original):
            with self.assertRaises(RuntimeError) as caught:
                self.stage.step()
        self.assertIs(caught.exception, original)
        self.assertEqual(self.invalidations, ["files", {"action": "discard_assembly"}])
        self.assertFalse(self.job.diagnostics_complete)
        self.assertEqual(self.job.state["sequence"], self.sequence)

    def test_zero_row_transitions_and_outer_phase_boundary_remain_bounded(self):
        self.unit_max_units = 1_000_001
        with patch.object(self.stage, "_advance") as advance, \
                patch("research_core.retained_rebuild_job.time.monotonic", return_value=0.0):
            self.stage.step()
        self.assertEqual(advance.call_count, 256)
        self.assertEqual(self.job.state["completed_units"], 0)
        def transition(state, _bounds):
            state["phase"] = "json"
        with patch.object(self.stage, "_advance", side_effect=transition) as advance:
            self.stage.step()
        self.assertEqual(advance.call_count, 1)


if __name__ == "__main__":
    unittest.main()
