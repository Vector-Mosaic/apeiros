"""Durable immutable segment/queue boundaries; staging-owned execution."""

from __future__ import annotations

import os
import hashlib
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
        existing = tuple(self.files.sharded_root.rglob("*.run"))
        self.assertEqual(len(existing), 1)  # Durable file is not failure cleanup.
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_bulk_output").fetchone()[0], 2)
        self.connection.execute("BEGIN")
        repeated = drain_native_output(self.connection, self.files, max_bytes=4096)
        self.connection.execute("COMMIT")
        self.assertEqual(repeated, first)
        self.assertEqual(tuple(self.files.sharded_root.rglob("*.run")), existing)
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

    def test_packed_publication_keeps_exact_native_authored_framing(self):
        import struct
        body = struct.pack("<QQ", 1, 3) + b"aone" + struct.pack("<QQ", 1, 3) + b"btwo"
        reference = dict(run_id=hashlib.sha256(body).hexdigest(), byte_length=len(body),
                         record_count=2, first_key=b"a", last_key=b"b")
        with patch.object(self.files, "publish", side_effect=AssertionError("no record rewriting")):
            self.assertEqual(self.files.publish_packed(body, reference=reference), reference)
            self.files.publish_packed(memoryview(b"prefix" + body)[6:], reference=reference)
        self.assertEqual(self.files.path(reference["run_id"]).read_bytes(), body)
        metrics = self.files.measurement_snapshot()
        self.assertEqual(metrics["run_bytes_produced"], 2 * len(body))
        self.assertEqual(metrics["run_files_published_new"], 1)
        self.assertEqual(metrics["run_files_reused"], 1)
        with self.assertRaises(RebuildContractError):
            self.files.publish_packed(body + b"x", reference=reference)
        for mutable in (bytearray(body), memoryview(bytearray(body)).toreadonly()):
            with self.assertRaises(RebuildContractError):
                self.files.publish_packed(mutable, reference=reference)

    def test_residency_authenticates_once_but_checks_identity_every_borrow(self):
        reference = self.files.publish(((b"a", b"one"),))
        self.files.bind_residency(self.connection, "attempt-one", 8192)
        self.addCleanup(self.files.close)
        before = self.files.measurement_snapshot()["run_auth_bytes"]
        with self.files.resident(reference, connection=self.connection) as first:
            expected = first.body
        with patch("research_core.retained_rebuild_runs.hashlib.sha256", side_effect=AssertionError("cached bytes rehashed")):
            with self.files.resident(reference, connection=self.connection) as second:
                self.assertIs(second.body, expected)
        self.assertEqual(self.files.measurement_snapshot()["run_auth_bytes"] - before, reference["byte_length"])
        path = self.files.path(reference["run_id"])
        os.chmod(path, 0o600)
        with self.assertRaises(RebuildContractError):
            with self.files.resident(reference, connection=self.connection):
                pass
        self.assertEqual(self.files.measurement_snapshot()["run_resident_entries"], 0)

    def test_invalidation_rebind_close_cannot_resurrect_an_active_borrow(self):
        reference = self.files.publish(((b"a", b"one"),))
        for invalidate in (self.files.invalidate_residency, self.files.close,
                           lambda: self.files.bind_residency(self.connection, "replacement", 8192)):
            self.files.bind_residency(self.connection, "attempt", 8192)
            with self.assertRaises(RebuildContractError):
                with self.files.resident(reference, connection=self.connection):
                    invalidate()
            self.assertEqual(self.files.measurement_snapshot()["run_resident_entries"], 0)

    def test_descriptor_binding_and_cache_share_are_not_inferred_from_file_hash(self):
        reference = self.files.publish(((b"a", b"one"),))
        self.files.bind_residency(self.connection, "attempt", 1)
        with self.files.resident(reference, connection=self.connection) as resident:
            with self.assertRaises(RebuildContractError):
                self.files.inspect_resident({**reference, "record_count": 2}, resident,
                    lambda *_: self.fail("descriptor mismatch must fail before inspection"))
        self.assertEqual(self.files.measurement_snapshot()["run_resident_entries"], 0)
        with self.assertRaises(RebuildContractError):
            with self.files.resident({**reference, "byte_length": reference["byte_length"] + 1}, connection=self.connection):
                pass

    def test_resident_exit_failure_invalidates_without_masking_primary(self):
        reference = self.files.publish(((b"a", b"one"),))
        self.files.bind_residency(self.connection, "attempt", 8192)
        path = self.files.path(reference["run_id"])
        with self.assertRaisesRegex(RebuildContractError, "changed during use"):
            with self.files.resident(reference, connection=self.connection):
                os.chmod(path, 0o600)
        self.assertEqual(self.files.measurement_snapshot()["run_resident_entries"], 0)
        os.chmod(path, 0o400)
        primary = sqlite3.IntegrityError("consumer failed")
        with self.assertRaises(sqlite3.IntegrityError) as found:
            with self.files.resident(reference, connection=self.connection):
                os.chmod(path, 0o600)
                raise primary
        self.assertIs(found.exception, primary)
        self.assertEqual(self.files.measurement_snapshot()["run_resident_entries"], 0)

    def test_resident_lru_obeys_assigned_share_and_rebind_starts_cold(self):
        first = self.files.publish(((b"a", b"one"),))
        second = self.files.publish(((b"b", b"two"),))
        self.files.bind_residency(self.connection, "attempt", 5000)
        for reference in (first, second):
            with self.files.resident(reference, connection=self.connection):
                pass
        snapshot = self.files.measurement_snapshot()
        self.assertEqual(snapshot["run_resident_entries"], 1)
        self.assertLessEqual(snapshot["run_resident_bytes"], 5000)
        before = snapshot["run_cache_misses"]
        self.files.bind_residency(self.connection, "another-attempt", 5000)
        with self.files.resident(second, connection=self.connection):
            pass
        self.assertEqual(self.files.measurement_snapshot()["run_cache_misses"], before + 1)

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
        pending, = self.files.sharded_root.rglob(".publish-*")
        final, = self.files.sharded_root.rglob("*.run")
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
