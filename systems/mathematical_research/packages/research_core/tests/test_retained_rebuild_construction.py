"""Closed graph/transport contract tests; native runtime is not substituted.

These small tests guard the orchestration's physical namespaces and component
inventory. Loaded native construction, signal/reopen behavior and scientific
equivalence belong to the combined staging rehearsal using the real fixture.
No result here establishes corpus or lifecycle qualification.
"""
from __future__ import annotations

import unittest
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace

from research_core.retained_rebuild_construction import (
    COMPLETED_ROLES, ORDINARY_ROLES, ConstructionStage, _ORDINARY_INPUT, _scope,
    duplicate_policy, feedback_stream,
)
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_native import NativeConstruction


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
        for stream in (b"grams/", b"P", b"T", b"Q", b"E\0", b"E\x20"):
            self.assertEqual(feedback_stream(stream), stream)
        # A terminal output is drained but cannot masquerade as a requested
        # input for an unneeded next level.
        for stream in (b"out/ordinary/out/\0", b"leaves/", b"input/", b"facts/", b"references/"):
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
            ConstructionStage(None, None, {"complete": True}, None, casefold_digest="1" * 64)

    def _readback(self, active, *, phase="fields", normalization=None, collection=None):
        """Exercise counter selection only; do not substitute a native builder."""
        snapshots = []
        stage = object.__new__(ConstructionStage)
        stage.job = SimpleNamespace(observe=lambda work, *, stage: snapshots.append((stage, work)))
        stage.source_count = 10
        stage._observe({"active": active, "phase": phase, "normalization": normalization,
                        "collect": collection, "work_units": 900, "read_bytes": 100, "written_bytes": 200})
        return snapshots[-1]

    def test_merge_and_feed_report_their_actual_work_not_finished_producer(self):
        key = b"grams/".hex()
        active = {"readback_input": key, "progress": {"rows": 999}, "inputs": {key: {
            "merge": {"done": False, "current": {"total_records": 100,
                "progress": {"left_consumed": 23, "right_consumed": 19}}}, "feed": None}}}
        stage, work = self._readback(active)
        self.assertEqual((stage, work["completed_units"], work["total_units"], work["pending_units"]),
                         ("run_merge", 42, 100, 58))
        active["inputs"][key] = {"merge": {"done": True, "result_records": 75},
                                  "feed": {"completed_records": 40}}
        stage, work = self._readback(active)
        self.assertEqual((stage, work["completed_units"], work["total_units"]), ("run_feed", 40, 75))

    def test_nested_selection_work_does_not_claim_finished_at_input_eof(self):
        progress = {"phase": "selection_intervals", "subphase": "Resolve", "rows": 8,
                    "sources_resolved": 210, "memberships_processed": 170, "old_memberships_remaining": 30}
        active = {"progress": progress, "inputs": {b"input/".hex(): {"merge": {"result_records": 8}}}}
        stage, work = self._readback(active, phase="selection_lifetimes")
        self.assertEqual(stage, "selection_lifetimes")
        self.assertEqual(work["completed_units"], 380)
        self.assertIsNone(work["total_units"])
        progress["subphase"] = "Finalize"
        _, work = self._readback(active, phase="selection_lifetimes")
        self.assertEqual((work["total_units"], work["pending_units"]), (410, 30))

    def test_gram_progress_uses_native_merged_count_after_identical_collapse(self):
        active = {"progress": {"kind": "field", "field": {"phase": "Grams",
                    "grams_emitted": 500, "grams_consumed": 73}},
                  "inputs": {b"grams/".hex(): {"merge": {"result_records": 73}}}}
        stage, work = self._readback(active)
        self.assertEqual((stage, work["completed_units"], work["total_units"], work["pending_units"]),
                         ("field_grams", 73, 73, 0))

    def test_temporal_directory_and_current_height_have_separate_denominators(self):
        progress = {"kind": "temporal", "phase": "Directory", "events": 200, "height": 1,
                    "directory": {"complete": False, "level_rows": 11, "level_expected": 50},
                    "roots": None, "pages": 51}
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
                         ("ordinary_pages", 51, None))

    def test_temporal_pack_uses_native_carry_extent_and_rejects_missing_counters(self):
        progress = {"kind": "temporal", "phase": "Pack", "events": 200, "height": 1,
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


if __name__ == "__main__":
    unittest.main()
