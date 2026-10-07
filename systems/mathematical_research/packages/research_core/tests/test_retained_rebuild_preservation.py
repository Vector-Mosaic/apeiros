"""Sensitivity tests for byte/type/rowid preservation and durable unit boundaries.

The small SQLite fixtures exercise the comparison engine, not native profile
authentication. No experimental Store profile, global patch or native stand-in is
installed. Full schema/publication admission belongs to the composed staging test.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.retained_rebuild_preservation import (  # noqa: E402
    PreservationError, ScientificPreservationVerifier, _connection_guard, _table,
)


class ScientificPreservationUnitTests(unittest.TestCase):
    def setUp(self):
        self.source = sqlite3.connect(":memory:", isolation_level=None)
        self.target = sqlite3.connect(":memory:", isolation_level=None)
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        for connection in (self.source, self.target, self.db):
            self.addCleanup(connection.close)

    def seed(self, ddl, rows=()):
        for connection in (self.source, self.target):
            connection.executescript(ddl)
            for sql, args in rows:
                connection.execute(sql, args)

    def engine(self, names, *, extras=None, replacements=None, resume=False):
        """Test only the real low-level scanner, not public profile admission."""
        if not resume:
            for connection in (self.source, self.target):
                connection.execute("PRAGMA query_only=ON")
                connection.execute("BEGIN")
            self.db.execute("BEGIN")
        verifier = ScientificPreservationVerifier(self.source, self.target, self.db,
            binding={}, introduction={})
        verifier.tables = tuple(_table(self.source, name) for name in names)
        verifier.identity = "unit-fixture-binding"
        verifier.extras = extras or {}
        verifier.replacements = replacements or {}
        verifier._initialize_state()
        self.db.commit()
        return verifier

    def unit(self, verifier, **kwargs):
        self.db.execute("BEGIN")
        try:
            result = verifier.step(**kwargs)
        except BaseException:
            self.db.rollback()
            raise
        self.db.commit()
        return result

    def finish(self, verifier, **kwargs):
        for _ in range(10000):
            result = self.unit(verifier, **kwargs)
            if result["done"]:
                return result
        self.fail("fixture failed to finish within its deterministic operation bound")

    def test_exact_negative_zero_rowids_nul_unicode_invalid_utf8_and_blob(self):
        self.seed("CREATE TABLE science(key TEXT PRIMARY KEY, body TEXT, payload BLOB, scalar);", [
            ("INSERT INTO science(rowid,key,body,payload,scalar) VALUES(?,?,?,?,?)",
             (-5, "a", "α\x00🙂" * 15, bytes(range(256)) * 2, 7)),
            ("INSERT INTO science(rowid,key,body,payload,scalar) VALUES(?,?,?,?,?)",
             (0, "b", "", b"", 7.0)),
            ("INSERT INTO science(rowid,key,body,payload,scalar) VALUES(?,?,?,?,?)",
             (12, None, None, None, None)),
            ("INSERT INTO science(rowid,key,body) VALUES(20,'invalid-utf8',CAST(X'FF00FE' AS TEXT))", ()),
        ])
        verifier = self.engine(["science"])
        result = self.finish(verifier, max_bytes=13, max_cells=3)
        self.assertEqual(result["source_rows"], 4)
        self.assertEqual(result["target_rows"], 4)
        self.assertGreater(result["bytes"], 500)
        self.assertEqual(self.db.execute("SELECT source_rows,target_rows FROM rr_preservation_table_result").fetchone(), (4, 4))

    def test_equal_row_counts_do_not_mask_changed_bytes(self):
        self.seed("CREATE TABLE science(body TEXT)", [("INSERT INTO science VALUES(?)", ("a" * 40 + "secret-text",))])
        self.target.execute("UPDATE science SET body=?", ("a" * 40 + "changed-xyz",))
        verifier = self.engine(["science"])
        with self.assertRaises(PreservationError) as caught:
            self.finish(verifier, max_bytes=7, max_cells=2)
        self.assertNotIn("secret-text", str(caught.exception))
        self.assertNotIn("changed-xyz", str(caught.exception))
        self.assertIn("exact byte", str(caught.exception))

    def test_same_numeric_value_different_sqlite_storage_type_is_rejected(self):
        self.seed("CREATE TABLE science(value)", [("INSERT INTO science VALUES(?)", (1,))])
        self.target.execute("UPDATE science SET value=1.0")
        verifier = self.engine(["science"])
        with self.assertRaisesRegex(PreservationError, "storage type"):
            self.finish(verifier)

    def test_same_text_different_rowid_is_rejected(self):
        self.seed("CREATE TABLE science(id TEXT PRIMARY KEY, body TEXT)",
            [("INSERT INTO science(rowid,id,body) VALUES(0,'same','bytes')", ())])
        self.target.execute("UPDATE science SET rowid=1")
        verifier = self.engine(["science"])
        with self.assertRaisesRegex(PreservationError, "rowid is missing"):
            self.finish(verifier)

    def test_extra_original_table_row_is_rejected(self):
        self.seed("CREATE TABLE science(body TEXT)", [("INSERT INTO science VALUES('original')", ())])
        self.target.execute("INSERT INTO science VALUES('extra')")
        verifier = self.engine(["science"])
        with self.assertRaisesRegex(PreservationError, "extra target row"):
            self.finish(verifier)

    def test_temp_shadow_cannot_hide_changed_main_rows(self):
        self.seed("CREATE TABLE science(body TEXT); INSERT INTO science VALUES('source');")
        self.target.execute("UPDATE main.science SET body='broken'")
        for connection in (self.source, self.target):
            connection.executescript("CREATE TEMP TABLE science(body TEXT); INSERT INTO temp.science VALUES('same');")
        verifier = self.engine(["science"])
        with self.assertRaisesRegex(PreservationError, "exact byte"):
            self.finish(verifier)

    def test_exact_extra_is_checked_columnwise_and_required(self):
        self.seed("CREATE TABLE science(id INTEGER PRIMARY KEY, body TEXT)",
            [("INSERT INTO science VALUES(1,'original')", ())])
        self.target.execute("INSERT INTO science VALUES(2,'new-boundary')")
        verifier = self.engine(["science"], extras={"science": ("id", 2, {"id": 2, "body": "new-boundary"})})
        result = self.finish(verifier, max_bytes=2, max_cells=1)
        self.assertEqual((result["source_rows"], result["target_rows"]), (1, 2))

    def test_expected_extra_cannot_rewrite_an_original_row(self):
        self.seed("CREATE TABLE science(id INTEGER PRIMARY KEY, body TEXT)",
            [("INSERT INTO science VALUES(1,'original')", ())])
        self.target.execute("UPDATE science SET body='new-boundary'")
        verifier = self.engine(["science"], extras={"science": ("id", 1, {"id": 1, "body": "new-boundary"})})
        with self.assertRaises(PreservationError):
            self.finish(verifier)

    def test_missing_required_extra_is_not_accepted(self):
        self.seed("CREATE TABLE science(id INTEGER PRIMARY KEY)", [("INSERT INTO science VALUES(1)", ())])
        verifier = self.engine(["science"], extras={"science": ("id", 2, {"id": 2})})
        with self.assertRaisesRegex(PreservationError, "extra-row coverage"):
            self.finish(verifier)

    def test_target_only_witness_checks_exact_bytes_not_stored_digest(self):
        self.seed("CREATE TABLE science(id INTEGER PRIMARY KEY)")
        self.target.execute("CREATE TABLE witness(singleton INTEGER PRIMARY KEY, body TEXT, digest TEXT)")
        self.target.execute("INSERT INTO witness VALUES(1,'tampered','same-digest')")
        verifier = self.engine(["science"])
        verifier.tables += (_table(self.target, "witness"),)
        verifier.target_only = frozenset({"witness"})
        verifier.extras["witness"] = ("singleton", 1,
            {"singleton": 1, "body": "original", "digest": "same-digest"})
        with self.assertRaisesRegex(PreservationError, "exact byte"):
            self.finish(verifier, max_bytes=2, max_cells=1)

    def test_replacements_allow_only_named_row_and_column(self):
        self.seed("CREATE TABLE metadata(id INTEGER PRIMARY KEY, cut INTEGER, body TEXT)",
            [("INSERT INTO metadata VALUES(1,7,'preserved')", ())])
        self.target.execute("UPDATE metadata SET cut=8,body='tampered!'")
        verifier = self.engine(["metadata"], replacements={"metadata": {1: {"cut": 8}}})
        with self.assertRaisesRegex(PreservationError, "exact byte"):
            self.finish(verifier)

    def test_fk_checks_any_null_parent_affinity_and_parent_collation(self):
        self.seed("""
            CREATE TABLE parent(a TEXT COLLATE NOCASE, b INTEGER, UNIQUE(a,b));
            CREATE TABLE child(a TEXT COLLATE BINARY, b TEXT,
                FOREIGN KEY(a,b) REFERENCES parent(a,b));
            INSERT INTO parent VALUES('UPPER',4);
            INSERT INTO child VALUES('upper','004');
            INSERT INTO child VALUES(NULL,'missing');
            INSERT INTO child VALUES('missing',NULL);
        """)
        verifier = self.engine(["parent", "child"])
        result = self.finish(verifier, max_cells=1, max_bytes=3)
        self.assertEqual(result["foreign_keys"], 3)

    def test_child_affinity_cannot_coerce_text_parent_into_false_match(self):
        self.seed("""
            CREATE TABLE parent(id TEXT PRIMARY KEY);
            CREATE TABLE child(id INTEGER REFERENCES parent(id));
            INSERT INTO parent VALUES('01');
            INSERT INTO child VALUES(1);
        """)
        verifier = self.engine(["parent", "child"])
        with self.assertRaisesRegex(PreservationError, "foreign-key closure"):
            self.finish(verifier)

    def test_each_composite_constraint_is_separate_and_missing_parent_fails(self):
        self.seed("""
            CREATE TABLE parent(a TEXT, b INTEGER, UNIQUE(a,b));
            CREATE TABLE other(id INTEGER PRIMARY KEY);
            CREATE TABLE child(a TEXT,b INTEGER,other_id INTEGER,
                FOREIGN KEY(a,b) REFERENCES parent(a,b), FOREIGN KEY(other_id) REFERENCES other(id));
            INSERT INTO parent VALUES('yes',1);
            INSERT INTO child VALUES('yes',1,77);
        """)
        verifier = self.engine(["parent", "other", "child"])
        with self.assertRaisesRegex(PreservationError, "foreign-key closure"):
            self.finish(verifier)

    def test_resume_mid_field_reuses_committed_offset_and_rollback_repeats_unit(self):
        self.seed("CREATE TABLE science(body TEXT)", [("INSERT INTO science VALUES(?)", ("🙂" * 100,))])
        verifier = self.engine(["science"])
        result = self.unit(verifier, max_cells=2, max_bytes=17)
        self.assertEqual(result["cursor"]["byte_offset"], 17)
        saved = self.db.execute("SELECT state_json FROM rr_preservation_checkpoint").fetchone()[0]
        self.db.execute("BEGIN")
        advanced = verifier.step(max_cells=2, max_bytes=17)
        self.assertEqual(advanced["cursor"]["byte_offset"], 34)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT state_json FROM rr_preservation_checkpoint").fetchone()[0], saved)
        self.db.execute("BEGIN")
        resumed = self.engine(["science"], resume=True)
        result = self.unit(resumed, max_cells=2, max_bytes=17)
        self.assertEqual(result["cursor"]["byte_offset"], 34)
        self.assertEqual(self.finish(resumed, max_bytes=17)["bytes"], 400)

    def test_table_evidence_and_cursor_rollback_together(self):
        self.seed("CREATE TABLE first(value); CREATE TABLE second(value);")
        verifier = self.engine(["first", "second"])
        self.db.execute("BEGIN")
        result = verifier.step(max_cells=2)
        self.assertEqual(result["tables_complete"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rr_preservation_table_result").fetchone()[0], 1)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM rr_preservation_table_result").fetchone()[0], 0)
        self.assertEqual(self.finish(verifier)["tables_complete"], 2)

    def test_file_checkpoint_reopens_after_all_connections_close(self):
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("original.sqlite", "target.sqlite", "verifier.sqlite")]
            for connection in (self.source, self.target, self.db):
                connection.close()
            self.source, self.target, self.db = [sqlite3.connect(path, isolation_level=None) for path in paths]
            try:
                self.seed("CREATE TABLE science(body TEXT)", [("INSERT INTO science VALUES(?)", ("λ" * 100,))])
                verifier = self.engine(["science"])
                result = self.unit(verifier, max_cells=2, max_bytes=11)
                self.assertEqual(result["cursor"]["byte_offset"], 11)
            finally:
                for connection in (self.source, self.target, self.db):
                    connection.close()
            self.source, self.target = [sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
                for path in paths[:2]]
            self.db = sqlite3.connect(paths[2], isolation_level=None)
            try:
                verifier = self.engine(["science"])
                result = self.unit(verifier, max_cells=1, max_bytes=11)
                self.assertEqual(result["cursor"]["byte_offset"], 22)
                self.assertEqual(self.finish(verifier, max_bytes=11)["bytes"], 200)
            finally:
                for connection in (self.source, self.target, self.db):
                    connection.close()

    def test_changed_binding_and_invalid_cursor_are_rejected_without_reset(self):
        self.seed("CREATE TABLE science(value)")
        verifier = self.engine(["science"])
        verifier.identity = "other-binding"
        with self.assertRaisesRegex(PreservationError, "identity differs"):
            self.unit(verifier)
        verifier.identity = "unit-fixture-binding"
        state = json.loads(self.db.execute("SELECT state_json FROM rr_preservation_checkpoint").fetchone()[0])
        state["byte_offset"] = 1
        self.db.execute("UPDATE rr_preservation_checkpoint SET state_json=?", (json.dumps(state),))
        with self.assertRaisesRegex(PreservationError, "cursor is inconsistent"):
            self.unit(verifier)

    def test_stop_and_budgets_are_respected_without_finishing_opaque_work(self):
        self.seed("CREATE TABLE science(value TEXT)", [("INSERT INTO science VALUES(?)", ("x" * 1000,))])
        verifier = self.engine(["science"])
        result = self.unit(verifier, stop_requested=lambda: True, max_cells=1, max_bytes=3)
        self.assertEqual((result["unit_bytes"], result["unit_operations"]), (0, 0))
        for _ in range(20):
            result = self.unit(verifier, max_cells=1, max_bytes=3)
            self.assertLessEqual(result["unit_operations"], 1)
            self.assertLessEqual(result["unit_bytes"], 3)
        self.assertFalse(result["done"])

    def test_unsupported_rowid_topologies_fail_closed(self):
        for ddl in ("CREATE TABLE science(id TEXT PRIMARY KEY) WITHOUT ROWID",
                    "CREATE TABLE science(rowid TEXT)",
                    "CREATE TABLE science(a INTEGER,b INTEGER GENERATED ALWAYS AS (a+1))"):
            with self.subTest(ddl=ddl):
                connection = sqlite3.connect(":memory:")
                try:
                    connection.execute(ddl)
                    with self.assertRaises(PreservationError):
                        _table(connection, "science")
                finally:
                    connection.close()

    def test_guard_rejects_unheld_or_writable_source_and_same_connection(self):
        with self.assertRaisesRegex(PreservationError, "caller-held"):
            _connection_guard(self.source, self.target, self.db)
        for connection in (self.source, self.target, self.db):
            connection.execute("BEGIN")
        with self.assertRaisesRegex(PreservationError, "read-only"):
            _connection_guard(self.source, self.target, self.db)
        with self.assertRaisesRegex(PreservationError, "distinct"):
            _connection_guard(self.source, self.source, self.db)


if __name__ == "__main__":
    unittest.main()
