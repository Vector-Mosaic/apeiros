"""Durable immutable segment/queue boundaries; staging-owned execution."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_runs import RUN_DDL, RunFiles, drain_native_output


class RetainedRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="rh-retained-runs-")
        self.addCleanup(self.directory.cleanup)
        self.files = RunFiles(Path(self.directory.name) / "runs", max_segment_bytes=4096)
        self.connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.connection.close)
        self.connection.execute(RUN_DDL)
        self.connection.execute(
            "CREATE TABLE rhx_bulk_output(seq INTEGER PRIMARY KEY AUTOINCREMENT,scope BLOB,stream BLOB,key BLOB,value BLOB)"
        )

    def test_lost_drain_commit_retains_queue_and_reuses_durable_segment(self) -> None:
        self.connection.executemany("INSERT INTO rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)",
                                    [(b"scope", b"E0", b"b", b"second"), (b"scope", b"E0", b"a", b"first")])
        self.connection.execute("BEGIN")
        first = drain_native_output(self.connection, self.files, max_bytes=4096)
        self.assertEqual(first["records"], 2)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_bulk_output").fetchone()[0], 0)
        self.connection.execute("ROLLBACK")
        existing = tuple(self.files.root.iterdir())
        self.assertEqual(len(existing), 1)  # Durable file is not failure cleanup.
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_bulk_output").fetchone()[0], 2)
        self.connection.execute("BEGIN")
        repeated = drain_native_output(self.connection, self.files, max_bytes=4096)
        self.connection.execute("COMMIT")
        self.assertEqual(repeated, first)
        self.assertEqual(tuple(self.files.root.iterdir()), existing)
        row = self.connection.execute("SELECT run_id,byte_length FROM rhx_rebuild_runs").fetchone()
        records = list(self.files.records(dict(zip(("run_id", "byte_length"), row))))
        self.assertEqual([(key, value) for key, value, _ in records], [(b"a", b"first"), (b"b", b"second")])

    def test_run_stream_cursor_is_explicit_and_corrupt_segment_is_rejected(self) -> None:
        reference = self.files.publish(((b"a", b"one"), (b"b", b"two")))
        first, = tuple(self.files.records(reference, max_bytes=20))
        second, = tuple(self.files.records(reference, offset=first[2], max_bytes=20))
        self.assertEqual(second[:2], (b"b", b"two"))
        path = self.files.path(reference["run_id"])
        os.chmod(path, 0o600)
        with path.open("r+b") as target:
            target.seek(-1, os.SEEK_END)
            target.write(b"x")
        os.chmod(path, 0o400)
        with self.assertRaises(RebuildContractError):
            tuple(self.files.records(reference))

    def test_budget_rejection_keeps_whole_record_and_does_not_signal_eof(self) -> None:
        self.connection.execute("INSERT INTO rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)",
                                (b"scope", b"stream", b"key", b"body"))
        self.connection.execute("BEGIN")
        result = drain_native_output(self.connection, self.files, max_bytes=1)
        self.connection.execute("COMMIT")
        self.assertEqual(result["records"], 0)
        self.assertEqual(result["required_bytes"], 23)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_bulk_output").fetchone()[0], 1)
        self.assertEqual(tuple(self.files.root.iterdir()), ())

    def test_early_reader_close_still_checks_postuse_identity(self) -> None:
        reference = self.files.publish(((b"a", b"one"), (b"b", b"two")))
        records = self.files.records(reference)
        self.assertEqual(next(records)[:2], (b"a", b"one"))
        path = self.files.path(reference["run_id"])
        os.chmod(path, 0o600)
        try:
            with self.assertRaises(RebuildContractError):
                records.close()
        finally:
            os.chmod(path, 0o400)

    @unittest.skipUnless(os.name == "posix", "POSIX no-replace link publication window")
    def test_link_publication_crash_is_recovered_by_exact_pending_name(self) -> None:
        real_unlink = Path.unlink
        failed = False

        def interrupted(path, *args, **kwargs):
            nonlocal failed
            if path.name.startswith(".publish-") and not failed:
                failed = True
                raise OSError("simulated process loss after link")
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupted), self.assertRaises(OSError):
            self.files.publish(((b"a", b"retained"),))
        pending, = self.files.root.glob(".publish-*")
        final, = self.files.root.glob("*.run")
        self.assertEqual(final.stat().st_nlink, 2)
        self.assertEqual(final.stat().st_mode & 0o222, 0)
        with patch("research_core.retained_rebuild_runs._sync_directory") as synced:
            reference = self.files.publish(((b"a", b"retained"),))
            self.assertGreaterEqual(synced.call_count, 1)
        self.assertFalse(pending.exists())
        self.assertEqual(final.stat().st_nlink, 1)
        self.assertEqual(list(self.files.records(reference))[0][:2], (b"a", b"retained"))


if __name__ == "__main__":
    unittest.main()
