"""Legacy-preserving sharded run custody; execute on the admitted RH staging host.

These bounded fixtures exercise the directory-layout change, not an ext4 limit
reproduction or a full retained-corpus performance/completion claim.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_native import NativeConstruction
from research_core.retained_rebuild_run_pump import RunPump
from research_core.retained_rebuild_runs import RunFiles
from research_core.workspace_paths import WorkspacePathError
import research_core.retained_rebuild_runs as runs
import test_retained_rebuild_run_pump as pump_tests


def framed(records):
    body = b"".join(struct.pack("<QQ", len(key), len(value)) + key + value
                    for key, value in records)
    return body, {"run_id": hashlib.sha256(body).hexdigest(), "byte_length": len(body),
                  "record_count": len(records), "first_key": records[0][0],
                  "last_key": records[-1][0]}


def write_legacy(files, records):
    """An old-layout fixture, deliberately not made by the new publisher."""
    body, reference = framed(records)
    path = files.root / (reference["run_id"] + ".run")
    path.write_bytes(body)
    os.chmod(path, 0o400)
    return path, body, reference


def shard_path(files, run_id):
    return files.root.with_name(files.root.name + "-sharded-v1") / run_id[:2] / run_id[2:4] / (run_id + ".run")


def protected_identity(path):
    value = path.lstat()
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
            value.st_ctime_ns, value.st_mode, value.st_nlink)


@contextmanager
def no_directory_enumeration():
    with patch.object(Path, "iterdir", side_effect=AssertionError("directory enumeration")), \
            patch.object(Path, "glob", side_effect=AssertionError("directory enumeration")), \
            patch.object(Path, "rglob", side_effect=AssertionError("directory enumeration")), \
            patch("os.scandir", side_effect=AssertionError("directory enumeration")):
        yield


class ShardedRunLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-run-layout-")
        self.root = Path(self.temporary.name).resolve()
        self.addCleanup(self.cleanup)
        self.files = RunFiles(self.root / "runs", max_segment_bytes=4096)
        self.addCleanup(self.files.close)

    def cleanup(self):
        # Exact bounded fixture only, never retained research results.
        for path in self.root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                os.chmod(path, 0o600)
        self.temporary.cleanup()

    def test_lookup_is_read_only_and_has_two_byte_deterministic_address(self):
        run_id = "12ab" + "0" * 60
        expected = self.root / "runs-sharded-v1" / "12" / "ab" / (run_id + ".run")
        with no_directory_enumeration():
            self.assertEqual(self.files.root, self.root / "runs")
            self.assertEqual(self.files.path(run_id), expected)
            self.assertFalse(self.files.sharded_root.exists())
            with self.assertRaises(FileNotFoundError):
                self.files.verify(run_id, 20)
        self.assertFalse(self.files.sharded_root.exists())
        self.assertEqual(tuple(self.files.root.iterdir()), ())

    def test_mixed_reads_and_publications_never_modify_legacy_directory(self):
        legacy, old_body, old_reference = write_legacy(self.files, [(b"a", b"old")])
        old_identity, directory_identity = protected_identity(legacy), protected_identity(self.files.root)
        new_body, new_reference = framed([(b"b", b"packed")])
        with no_directory_enumeration():
            self.assertEqual(self.files.publish_packed(old_body, old_reference), old_reference)
            self.assertEqual(self.files.publish([(b"a", b"old")]), old_reference)
            self.files.publish_packed(new_body, new_reference)
            iterable_reference = self.files.publish([(b"c", b"iterable")])
            cold = RunFiles(self.files.root, max_segment_bytes=4096)
            self.addCleanup(cold.close)
            for reference, expected in ((old_reference, (b"a", b"old")),
                                        (new_reference, (b"b", b"packed")),
                                        (iterable_reference, (b"c", b"iterable"))):
                self.assertEqual(tuple(cold.records(reference))[0][:2], expected)
            self.assertEqual(cold.path(old_reference["run_id"]), legacy)
            self.assertEqual(cold.path(new_reference["run_id"]), shard_path(cold, new_reference["run_id"]))
        self.assertEqual(protected_identity(legacy), old_identity)
        self.assertEqual(protected_identity(self.files.root), directory_identity)
        self.assertEqual(tuple(self.files.root.iterdir()), (legacy,))
        self.assertEqual(legacy.read_bytes(), old_body)

    def test_legacy_pending_and_two_link_window_fail_closed_without_cleanup(self):
        body, reference = framed([(b"a", b"old pending")])
        pending = self.files.root / (".publish-" + reference["run_id"])
        pending.write_bytes(body)
        os.chmod(pending, 0o400)
        before = protected_identity(pending)
        with self.assertRaises(RebuildContractError):
            self.files.publish_packed(body, reference)
        self.assertEqual(protected_identity(pending), before)
        self.assertFalse(self.files.sharded_root.exists())
        if os.name == "posix":
            final = self.files.root / (reference["run_id"] + ".run")
            os.link(pending, final)
            identities = (protected_identity(pending), protected_identity(final))
            with self.assertRaises(RebuildContractError):
                tuple(self.files.records(reference))
            with self.assertRaises(RebuildContractError):
                self.files.publish([(b"a", b"old pending")])
            self.assertEqual((protected_identity(pending), protected_identity(final)), identities)
            self.assertEqual(final.read_bytes(), body)

    def test_duplicate_flat_and_sharded_final_is_not_silently_preferred(self):
        legacy, body, reference = write_legacy(self.files, [(b"a", b"same")])
        sharded = shard_path(self.files, reference["run_id"])
        sharded.parent.mkdir(parents=True)
        sharded.write_bytes(body)
        os.chmod(sharded, 0o400)
        before = (protected_identity(legacy), protected_identity(sharded))
        for operation in (lambda: self.files.path(reference["run_id"]),
                          lambda: self.files.publish_packed(body, reference),
                          lambda: tuple(self.files.records(reference))):
            with self.assertRaises(RebuildContractError):
                operation()
        self.assertEqual((protected_identity(legacy), protected_identity(sharded)), before)

    def test_corrupt_final_is_rejected_not_overwritten(self):
        body, reference = framed([(b"a", b"good")])
        destination = shard_path(self.files, reference["run_id"])
        destination.parent.mkdir(parents=True)
        damaged = body[:-1] + b"x"
        destination.write_bytes(damaged)
        os.chmod(destination, 0o400)
        before = protected_identity(destination)
        with self.assertRaises(RebuildContractError):
            self.files.publish_packed(body, reference)
        with self.assertRaises(RebuildContractError):
            tuple(self.files.records(reference))
        self.assertEqual(destination.read_bytes(), damaged)
        self.assertEqual(protected_identity(destination), before)

    def test_disappeared_durable_shard_is_not_silently_recreated(self):
        body, reference = framed([(b"a", b"retained")])
        self.files.publish_packed(body, reference)
        final = shard_path(self.files, reference["run_id"])
        preserved = self.root / "preserved-test-shard"
        final.parent.rename(preserved)
        with self.assertRaises(RebuildContractError):
            self.files.publish_packed(body, reference)
        self.assertFalse(final.parent.exists())
        self.assertEqual((preserved / final.name).read_bytes(), body)

    def test_new_layout_conflict_during_borrow_rejects_reader_success(self):
        for reader_kind in ("records", "resident"):
            with self.subTest(reader=reader_kind):
                files = RunFiles(self.root / ("runs-" + reader_kind), max_segment_bytes=4096)
                self.addCleanup(files.close)
                records = [(b"a", b"retained")]
                reference = files.publish(records)
                final = shard_path(files, reference["run_id"])
                if reader_kind == "records":
                    reader = files.records(reference)
                    self.assertEqual(next(reader)[:2], records[0])
                    write_legacy(files, records)
                    with self.assertRaises(RebuildContractError):
                        reader.close()
                else:
                    connection = sqlite3.connect(":memory:")
                    self.addCleanup(connection.close)
                    files.bind_residency(connection, "conflict-during-borrow", 8192)
                    with self.assertRaises(RebuildContractError):
                        with files.resident(reference, connection=connection):
                            write_legacy(files, records)
                    self.assertEqual(files.measurement_snapshot()["run_resident_entries"], 0)
                self.assertEqual(final.read_bytes(), framed(records)[0])

    @unittest.skipUnless(os.name == "posix", "staging POSIX symlink protection")
    def test_shard_parent_and_final_symlinks_are_rejected(self):
        body, reference = framed([(b"a", b"protected")])
        for level in (0, 1, 2, 3):
            with self.subTest(level=level):
                files = RunFiles(self.root / ("runs" + str(level)), max_segment_bytes=4096)
                self.addCleanup(files.close)
                final = shard_path(files, reference["run_id"])
                victim = (files.sharded_root, final.parent.parent, final.parent, final)[level]
                outside = self.root / ("outside" + str(level))
                if level == 3:
                    outside.write_bytes(body)
                    os.chmod(outside, 0o400)
                else:
                    outside.mkdir()
                victim.parent.mkdir(parents=True, exist_ok=True)
                victim.symlink_to(outside, target_is_directory=level != 3)
                before = protected_identity(outside)
                with self.assertRaises((WorkspacePathError, RebuildContractError)):
                    files.publish_packed(body, reference)
                with self.assertRaises((WorkspacePathError, RebuildContractError)):
                    files.path(reference["run_id"])
                self.assertEqual(protected_identity(outside), before)

    @unittest.skipUnless(os.name == "posix", "staging POSIX hardlink protection")
    def test_unrecognized_final_hardlink_is_rejected(self):
        reference = self.files.publish([(b"a", b"protected")])
        final = self.files.path(reference["run_id"])
        extra = self.root / "unexpected-link"
        os.link(final, extra)
        before = protected_identity(final)
        with self.assertRaises(RebuildContractError):
            tuple(self.files.records(reference))
        with self.assertRaises(RebuildContractError):
            self.files.publish([(b"a", b"protected")])
        self.assertEqual(protected_identity(final), before)
        self.assertTrue(extra.exists())

    def test_sharded_pending_recovery_is_exact_without_scan(self):
        body, reference = framed([(b"a", b"pending")])
        final = shard_path(self.files, reference["run_id"])
        final.parent.mkdir(parents=True)
        pending = final.parent / (".publish-" + reference["run_id"])
        pending.write_bytes(body)
        os.chmod(pending, 0o400)
        inode = pending.stat().st_ino
        unrelated = final.parent / ".publish-unrelated"
        unrelated.write_bytes(b"retained unknown evidence")
        with no_directory_enumeration():
            cold = RunFiles(self.files.root, max_segment_bytes=4096)
            self.addCleanup(cold.close)
            self.assertEqual(cold.publish_packed(body, reference), reference)
        self.assertFalse(pending.exists())
        self.assertEqual(final.stat().st_ino, inode)
        self.assertEqual(final.read_bytes(), body)
        self.assertEqual(unrelated.read_bytes(), b"retained unknown evidence")

    @unittest.skipUnless(os.name == "posix", "POSIX no-replace publication window")
    def test_packed_two_link_crash_reopens_and_preserves_final_inode(self):
        body, reference = framed([(b"a", b"linked")])
        final = shard_path(self.files, reference["run_id"])
        pending = final.parent / (".publish-" + reference["run_id"])
        real_unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path == pending:
                raise OSError("test crash after final link")
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaisesRegex(OSError, "test crash"):
            self.files.publish_packed(body, reference)
        self.assertEqual(final.stat().st_nlink, 2)
        inode = final.stat().st_ino
        cold = RunFiles(self.files.root, max_segment_bytes=4096)
        self.addCleanup(cold.close)
        with no_directory_enumeration():
            cold.publish_packed(body, reference)
        self.assertEqual(final.stat().st_ino, inode)
        self.assertEqual(final.stat().st_nlink, 1)
        self.assertFalse(pending.exists())
        self.assertEqual(tuple(cold.records(reference))[0][:2], (b"a", b"linked"))

    def test_directory_sync_failure_cannot_report_success_and_retry_syncs_chain(self):
        body, reference = framed([(b"a", b"durable")])
        final = shard_path(self.files, reference["run_id"])
        pending = final.parent / (".publish-" + reference["run_id"])
        real_sync = runs._sync_directory
        failed = False

        def sync(path):
            nonlocal failed
            if path == final.parent and pending.exists() and not failed:
                failed = True
                raise OSError("test directory fsync failure")
            return real_sync(path)

        with patch.object(runs, "_sync_directory", side_effect=sync), \
                self.assertRaisesRegex(OSError, "test directory fsync"):
            self.files.publish_packed(body, reference)
        self.assertTrue(failed)
        self.assertTrue(pending.exists())
        cold = RunFiles(self.files.root, max_segment_bytes=4096)
        self.addCleanup(cold.close)
        with patch.object(runs, "_sync_directory", wraps=real_sync) as synced:
            cold.publish_packed(body, reference)
            observed = {call.args[0] for call in synced.call_args_list}
        self.assertTrue({final.parent, final.parent.parent, cold.sharded_root, cold.sharded_root.parent} <= observed)
        self.assertEqual(final.read_bytes(), body)
        self.assertFalse(pending.exists())

    def test_crowded_fixture_shard_uses_exact_lookup_and_retains_all_other_entries(self):
        body, reference = framed([(b"target", b"bounded occupancy")])
        final = shard_path(self.files, reference["run_id"])
        final.parent.mkdir(parents=True)
        # 1,024 tiny entries are a bounded real directory occupancy observation;
        # they are not fake valid descriptors or a million-file stress test.
        for ordinal in range(1024):
            (final.parent / ("unrelated-%04d" % ordinal)).write_bytes(b"x")
        with no_directory_enumeration():
            self.files.publish_packed(body, reference)
            cold = RunFiles(self.files.root, max_segment_bytes=4096)
            self.addCleanup(cold.close)
            cold.publish_packed(body, reference)
            self.assertEqual(tuple(cold.records(reference))[0][:2], (b"target", b"bounded occupancy"))
        self.assertEqual(len(tuple(final.parent.iterdir())), 1025)
        self.assertEqual(tuple(self.files.root.iterdir()), ())

    def test_first_and_second_digest_bytes_both_distribute_addresses_without_mkdir(self):
        # Boundary and interior second-byte addresses for every first-byte value.
        # No random distribution assertion and no thousands-of-directory setup.
        first_levels = set()
        with no_directory_enumeration():
            for first in range(256):
                second_levels = set()
                for second in (0, 1, 127, 128, 254, 255):
                    run_id = f"{first:02x}{second:02x}" + "0" * 60
                    path = self.files.path(run_id)
                    first_levels.add(path.parent.parent.name)
                    second_levels.add(path.parent.name)
                    self.assertEqual(path, shard_path(self.files, run_id))
                self.assertEqual(len(second_levels), 6)
        self.assertEqual(len(first_levels), 256)
        self.assertFalse(self.files.sharded_root.exists())


class ShardedNativeRunPumpTests(pump_tests._PumpFixture):
    read_result = pump_tests.NativeRunPumpMergeTests.read_result

    def reopen(self):
        from research_core.native_store import NativeConnection
        database = self.root / "mixed-layout.sqlite3"
        if not database.exists():
            saved = sqlite3.connect(database, isolation_level=None)
            try:
                self.connection.backup(saved)
            finally:
                saved.close()
        self.files.close()
        self.connection.close()
        self.connection = sqlite3.connect(database, isolation_level=None)
        self.addCleanup(self.connection.close)
        NativeConnection(self.connection)
        self.native = NativeConstruction(self.connection)
        self.native.control({"action": "configure_assembly", "memory_bytes": 512 * 1024 * 1024,
            "cache_bytes": 64 * 1024 * 1024, "packed_target_bytes": 4 * 1024 * 1024,
            "max_batch_bytes": 16 * 1024 * 1024})
        self.files = RunFiles(self.root / "runs", max_segment_bytes=16 * 1024 * 1024)
        self.addCleanup(self.files.close)
        self.files.bind_residency(self.connection, "mixed-cold-reopen", 8 * 1024 * 1024)
        self.pump = RunPump(self.connection, self.files, self.native,
                            merge_fan_in=4, max_cursor_bytes=96 * 1024 * 1024)

    def test_native_merge_reads_both_layouts_and_resumes_after_stop_and_rollback(self):
        legacy, body, reference = write_legacy(self.files, [(b"c", b"3"), (b"f", b"6")])
        self.unit(lambda: self.pump._append(b"producer", b"records/", reference))
        self.emit([(b"a", b"1"), (b"e", b"5")])
        self.emit([(b"b", b"2"), (b"d", b"4")])
        self.close()
        original = protected_identity(legacy)
        self.reopen()
        options = dict(source=self.pump.native_source(b"producer", b"records/"),
            binding=b"m" * 32, pump_id=b"mixed-layout", duplicate_policy="Reject",
            max_bytes=4096, max_rows=1, max_millis=50,
            max_output_bytes=self.files.max_segment_bytes)
        stopped = self.unit(lambda: self.pump.merge_step(None, **options, should_stop=lambda: True))
        self.assertFalse(stopped.progressed)
        self.assertFalse(stopped.complete)
        initial = self.saved()
        self.unit(lambda: self.pump.merge_step(initial, **options, should_stop=lambda: False), rollback=True)
        self.reopen()
        self.assertEqual(self.saved(), initial)
        reopened_progress = False
        with no_directory_enumeration():
            for step in range(300):
                result = self.unit(lambda: self.pump.merge_step(self.saved(), **options, should_stop=lambda: False))
                if step == 5 and not result.complete:
                    durable = self.saved()
                    self.reopen()
                    self.assertEqual(self.saved(), durable)
                    reopened_progress = True
                if result.complete:
                    break
            else:
                self.fail("bounded mixed-layout native merge did not finish")
            self.assertEqual(self.read_result(result.cursor["result"]),
                [(bytes([97 + index]), str(index + 1).encode()) for index in range(6)])
        self.assertTrue(reopened_progress)
        self.assertEqual(result.cursor["result_records"], 6)
        self.assertEqual(protected_identity(legacy), original)
        self.assertEqual(legacy.read_bytes(), body)
        self.assertGreater(len(tuple(self.files.sharded_root.rglob("*.run"))), 2)

    def test_failed_packed_publication_rolls_back_queue_and_cold_resume_reuses_work(self):
        self.emit([(b"a", b"body"), (b"b", b"other")])
        self.close()
        self.feed()
        for _ in range(100):
            self.unit(lambda: self.native.construct({"action": "step", "scope": list(b"consumer"),
                "binding": list(b"c" * 32), "budget": {"max_units": 1, "max_millis": 50,
                "max_output_bytes": self.files.max_segment_bytes}}))
            queued = self.connection.execute(
                "SELECT sha256,byte_count,body FROM rhx_bulk_packed_output WHERE scope=?", (b"consumer",)).fetchone()
            if queued:
                break
        else:
            self.fail("bounded native fixture produced no packed output")
        self.reopen()
        original_cursor = self.saved()
        final = shard_path(self.files, queued[0])
        pending = final.parent / (".publish-" + queued[0])
        self.assertFalse(final.exists(), "fixture must exercise new packed publication, not reuse")
        real_sync = runs._sync_directory

        def fail_after_pending(path):
            if path == final.parent and pending.exists():
                raise OSError("test packed publication failure")
            return real_sync(path)

        with patch.object(runs, "_sync_directory", side_effect=fail_after_pending), \
                self.assertRaisesRegex(OSError, "test packed publication"):
            self.unit(lambda: self.pump.drain(b"consumer", max_bytes=4096, max_rows=1))
        self.reopen()
        self.assertEqual(self.saved(), original_cursor)
        self.assertEqual(self.connection.execute(
            "SELECT sha256,byte_count,body FROM rhx_bulk_packed_output WHERE scope=?", (b"consumer",)).fetchone(), queued)
        self.assertIsNone(self.connection.execute(
            "SELECT 1 FROM rhx_rebuild_pump_segments WHERE scope=?", (b"consumer",)).fetchone())
        with no_directory_enumeration():
            completed = self.unit(lambda: self.pump.drain(b"consumer", max_bytes=4096, max_rows=1))
        self.assertEqual(completed["segments"], 1)
        self.assertIsNone(self.connection.execute(
            "SELECT 1 FROM rhx_bulk_packed_output WHERE scope=?", (b"consumer",)).fetchone())
        self.assertEqual(final.read_bytes(), queued[2])
        self.assertFalse(pending.exists())
        self.assertEqual(tuple(self.files.root.iterdir()), ())


if __name__ == "__main__":
    unittest.main()
