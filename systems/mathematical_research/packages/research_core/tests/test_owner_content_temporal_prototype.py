"""Loaded-extension temporal guards, not Store/corpus/performance qualification.

The existing admitted-library adapter owns exact staging build/source closure.
This selector deliberately executes the compiled guard; cargo build alone does
not execute Rust unit tests. No compiler or alternate-host fallback is provided.
"""
from __future__ import annotations

import json
import sqlite3
import unittest

from rust_index_engine_adapter import RustIndexConnection


class TemporalIndexPrototypeTests(unittest.TestCase):
    def test_loaded_temporal_core_semantics_and_structure(self):
        connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(connection.close)
        # Enforces the existing immutable staging artifact and selected closure.
        RustIndexConnection(connection)
        request = json.dumps({"case": "temporal_core_v1"}, separators=(",", ":"))
        result = json.loads(connection.execute(
            "SELECT rhx_temporal_guard(?)", (request,)).fetchone()[0])
        self.assertIs(result["passed"], True)
        self.assertEqual(result["case"], "temporal_core_v1")
        self.assertGreater(result["assertions"], 1000)
        self.assertEqual(result["final_cut"], 24)
        self.assertLessEqual(result["negative_temporal_page_loads"], 8)
        self.assertLessEqual(result["empty_cycle_temporal_pages"], 20)
        self.assertLessEqual(result["maximum_pending_directory_entries"], 256)
        self.assertEqual(result["genesis_rows"], 48)
        self.assertEqual(result["eventless_horizon"], 7)
        self.assertIs(result["point_and_inclusive_exclusive_seek"], True)
        self.assertIs(result["includes_store_integration"], False)
        self.assertIs(result["includes_disk_recovery"], False)
        self.assertIs(result["performance_claim"], False)
        # The loaded guard has no mutable protocol or arbitrary action surface.
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("SELECT rhx_temporal_guard(?)", ('{"case":"unknown"}',))
