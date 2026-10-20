"""Linux connection-lifecycle regression tests; run on RH staging only.

All processes and databases belong to temporary test directories. The natural
WAL-recovery reproducer uses one 64 MiB WAL per arm, eight independent processes,
and one burst only. Failure to observe real SQLITE_BUSY_RECOVERY in the control
is explicitly INCONCLUSIVE, not evidence that recovery contention was repaired.
No production database, retained staging fixture, retry policy, or SQLite lock
byte/header manipulation is involved.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import workspace_schema as schema  # noqa: E402
from research_core.workspace_operation_lease import DirectoryKernelMutex  # noqa: E402


_CONTEXT = multiprocessing.get_context("spawn")
_WAIT_SECONDS = 20
_WAL_PAYLOAD_BYTES = 64 * 1024 * 1024
_WAL_ROWS = 256


def _worker_entry(channel, target, arguments):
    try:
        target(channel, *arguments)
    except BaseException as exc:
        channel.send({"kind": "unexpected_error", "type": type(exc).__name__, "text": str(exc)})
        raise
    finally:
        channel.close()


def _open_worker(channel, database, immutable=False):
    channel.send({"kind": "opening"})
    connection = schema._connect_workspace(
        Path(database), read_only=True, immutable=immutable
    )
    try:
        value = connection.execute("SELECT value FROM sample ORDER BY value").fetchall()
        channel.send({"kind": "opened", "values": [row[0] for row in value]})
    finally:
        connection.close()


def _close_worker(channel, database):
    connection = schema._connect_workspace(Path(database))
    cursor = connection.execute("SELECT value FROM sample ORDER BY value")
    first = cursor.fetchone()[0]
    channel.send({"kind": "ready", "first": first})
    if channel.recv() != "close":
        raise AssertionError("fixture close command differs")
    channel.send({"kind": "closing"})
    connection.close()
    # Keep the partially consumed cursor alive here. sqlite3_close_v2 alone
    # defers physical close until that statement is finalized.
    try:
        cursor.fetchone()
    except sqlite3.ProgrammingError:
        cursor_closed = True
    else:
        cursor_closed = False
    channel.send(
        {
            "kind": "closed",
            "cursor_closed": cursor_closed,
            "sidecars": [
                suffix for suffix in ("-wal", "-shm")
                if Path(database + suffix).exists()
            ],
        }
    )


def _mutex_worker(channel, directory):
    mutex = DirectoryKernelMutex(Path(directory))
    try:
        with mutex.hold():
            channel.send({"kind": "held"})
            if channel.recv() != "release":
                raise AssertionError("fixture mutex command differs")
    finally:
        mutex.close()


def _transaction_worker(channel, database):
    connection = schema._connect_workspace(Path(database))
    try:
        channel.send({"kind": "ready"})
        if channel.recv() != "write":
            raise AssertionError("fixture transaction command differs")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO sample(value) VALUES (4)")
        connection.execute("COMMIT")
        channel.send({"kind": "committed"})
    finally:
        connection.close()


def _crash_wal_writer(channel, database):
    # Deliberately exit without connection.close(), so SQLite, not the test,
    # leaves a committed WAL requiring first-open recovery.
    connection = sqlite3.connect(database, isolation_level=None, timeout=0)
    connection.execute("PRAGMA page_size=4096")
    if connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
        raise AssertionError("fixture did not enter WAL mode")
    connection.execute("PRAGMA synchronous=FULL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("CREATE TABLE payload(id INTEGER PRIMARY KEY, body BLOB NOT NULL)")
    connection.execute("BEGIN IMMEDIATE")
    connection.executemany(
        "INSERT INTO payload(body) VALUES (zeroblob(?))",
        [(_WAL_PAYLOAD_BYTES // _WAL_ROWS,)] * _WAL_ROWS,
    )
    connection.execute("COMMIT")
    channel.send({"kind": "committed_wal", "bytes": Path(database + "-wal").stat().st_size})
    os._exit(0)


def _first_open_reader(channel, database, start, candidate):
    # Both arms finish imports before announcing readiness.
    from research_core.native_store_profile import requires_runtime

    channel.send({"kind": "ready"})
    if not start.wait(_WAIT_SECONDS):
        raise AssertionError("first-open barrier was not released")
    connection = None
    stage = "open"
    started = time.monotonic()
    try:
        if candidate:
            connection = schema.open_snapshot_connection(Path(database))
        else:
            # The previous central read-only profile, without a lifecycle gate.
            connection = sqlite3.connect(
                Path(database).resolve().as_uri() + "?mode=ro",
                uri=True, timeout=0, isolation_level=None,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=0")
            connection.execute("PRAGMA trusted_schema=OFF")
            if requires_runtime(connection):
                raise AssertionError("tiny fixture unexpectedly requires native runtime")
        stage = "read"
        row = connection.execute("SELECT count(*), sum(length(body)) FROM payload").fetchone()
        result = {
            "kind": "result", "code": 0, "name": "SQLITE_OK",
            "rows": list(row), "busy_timeout": connection.execute("PRAGMA busy_timeout").fetchone()[0],
        }
    except sqlite3.Error as exc:
        result = {
            "kind": "result", "code": getattr(exc, "sqlite_errorcode", None),
            "name": getattr(exc, "sqlite_errorname", None), "stage": stage,
        }
    finally:
        if connection is not None:
            connection.close()
    result["elapsed_seconds"] = time.monotonic() - started
    channel.send(result)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux directory-flock lifecycle")
class WorkspaceConnectionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-connection-lifecycle-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.database = self.root / "workspace.sqlite"
        connection = sqlite3.connect(self.database, isolation_level=None, timeout=0)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE sample(value INTEGER PRIMARY KEY)")
            connection.executemany("INSERT INTO sample VALUES (?)", [(1,), (2,), (3,)])
        finally:
            connection.close()

    def _start(self, target, *arguments):
        parent, child = _CONTEXT.Pipe()
        process = _CONTEXT.Process(target=_worker_entry, args=(child, target, arguments))
        process.start()
        child.close()

        def cleanup():
            if process.is_alive():
                process.kill()
            process.join(_WAIT_SECONDS)
            parent.close()
            if process.is_alive():
                raise AssertionError("owned fixture child survived kill/join")
            process.close()

        self.addCleanup(cleanup)
        return process, parent

    def _receive(self, channel, kind):
        self.assertTrue(channel.poll(_WAIT_SECONDS), f"fixture did not report {kind}")
        result = channel.recv()
        self.assertEqual(result.get("kind"), kind, result)
        return result

    def _finished(self, process):
        process.join(_WAIT_SECONDS)
        self.assertFalse(process.is_alive(), "owned fixture child did not terminate")
        self.assertEqual(process.exitcode, 0)

    def _assert_no_mutex_artifact(self):
        # A read-only SQLite owner may retain its own WAL sidecars; it must not
        # create an additional file to obtain the directory lifecycle gate.
        self.assertLessEqual(
            {path.name for path in self.root.iterdir()},
            {"workspace.sqlite", "workspace.sqlite-wal", "workspace.sqlite-shm"},
        )

    def test_first_open_waits_for_independent_process_directory_gate(self):
        holder, hold_channel = self._start(_mutex_worker, str(self.root))
        self._receive(hold_channel, "held")
        reader, read_channel = self._start(_open_worker, str(self.database))
        self._receive(read_channel, "opening")
        self.assertFalse(read_channel.poll(0.2), "connection bypassed held lifecycle gate")
        hold_channel.send("release")
        self.assertEqual(self._receive(read_channel, "opened")["values"], [1, 2, 3])
        self._finished(reader)
        self._finished(holder)
        self._assert_no_mutex_artifact()

    def test_partial_cursor_physical_close_remains_inside_directory_gate(self):
        closer, close_channel = self._start(_close_worker, str(self.database))
        self.assertEqual(self._receive(close_channel, "ready")["first"], 1)
        holder, hold_channel = self._start(_mutex_worker, str(self.root))
        self._receive(hold_channel, "held")
        close_channel.send("close")
        self._receive(close_channel, "closing")
        self.assertFalse(close_channel.poll(0.2), "physical close bypassed lifecycle gate")
        hold_channel.send("release")
        result = self._receive(close_channel, "closed")
        self.assertTrue(result["cursor_closed"], result)
        self.assertEqual(result["sidecars"], [], result)
        self._finished(closer)
        self._finished(holder)

    def test_custom_cursor_close_override_cannot_defer_physical_connection_teardown(self):
        custom_close_calls = []

        class RefusingCloseCursor(sqlite3.Cursor):
            def close(self):
                custom_close_calls.append(self)
                raise RuntimeError("fixture custom cursor refuses close")

        connection = schema._connect_workspace(self.database)
        cursors = []
        owner_closed = False
        try:
            for _ in range(3):
                cursor = connection.cursor(factory=RefusingCloseCursor)
                cursors.append(cursor)
                cursor.execute("SELECT value FROM sample ORDER BY value")
                self.assertEqual(cursor.fetchone()[0], 1)
            self.assertTrue(Path(str(self.database) + "-wal").exists())
            self.assertTrue(Path(str(self.database) + "-shm").exists())
            connection.close()
            owner_closed = True
            self.assertEqual(custom_close_calls, [])
            # Every partially consumed cursor remains referenced. The owner's
            # physical close must not wait for cursor GC or an optional override.
            for cursor in cursors:
                with self.assertRaises(sqlite3.ProgrammingError):
                    cursor.fetchone()
            self.assertFalse(Path(str(self.database) + "-wal").exists())
            self.assertFalse(Path(str(self.database) + "-shm").exists())
        finally:
            # Even a regression in owner close must not leave fixture statements
            # alive while TemporaryDirectory removes their database.
            if not owner_closed:
                for cursor in cursors:
                    try:
                        sqlite3.Cursor.close(cursor)
                    except sqlite3.ProgrammingError:
                        pass
                connection.close()

    def test_returned_connections_preserve_concurrent_read_and_write(self):
        reader = schema.open_snapshot_connection(self.database)
        try:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT count(*) FROM sample").fetchone()[0], 3)
            writer, channel = self._start(_transaction_worker, str(self.database))
            self._receive(channel, "ready")
            channel.send("write")
            self._receive(channel, "committed")
            self._finished(writer)
            self.assertEqual(reader.execute("SELECT count(*) FROM sample").fetchone()[0], 3)
            reader.execute("ROLLBACK")
            self.assertEqual(reader.execute("SELECT count(*) FROM sample").fetchone()[0], 4)
            self.assertEqual(reader.execute("PRAGMA busy_timeout").fetchone()[0], 0)
        finally:
            reader.close()

    def test_writer_contention_still_surfaces_without_timeout_or_operation_replay(self):
        first = schema._connect_workspace(self.database)
        second = schema._connect_workspace(self.database)
        try:
            first.execute("BEGIN IMMEDIATE")
            observed = []
            second.set_trace_callback(observed.append)
            started = time.monotonic()
            with self.assertRaises(sqlite3.OperationalError) as failure:
                second.execute("INSERT INTO sample(value) VALUES (9)")
            elapsed = time.monotonic() - started
            self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            self.assertLess(elapsed, 1.0, "SQLite busy deadline was unexpectedly introduced")
            self.assertEqual(observed, ["INSERT INTO sample(value) VALUES (9)"])
            self.assertEqual(second.execute("PRAGMA busy_timeout").fetchone()[0], 0)
            first.execute("ROLLBACK")
            self.assertEqual(second.execute("SELECT count(*) FROM sample WHERE value=9").fetchone()[0], 0)
        finally:
            if first.in_transaction:
                first.execute("ROLLBACK")
            first.close()
            second.close()

    def test_killed_fixture_holder_releases_kernel_gate_without_lock_artifact(self):
        holder, channel = self._start(_mutex_worker, str(self.root))
        self._receive(channel, "held")
        holder.kill()
        holder.join(_WAIT_SECONDS)
        self.assertFalse(holder.is_alive())
        reader, read_channel = self._start(_open_worker, str(self.database))
        self._receive(read_channel, "opening")
        self.assertEqual(self._receive(read_channel, "opened")["values"], [1, 2, 3])
        self._finished(reader)
        self._assert_no_mutex_artifact()

    def test_early_and_late_setup_failures_close_connection_and_release_gate(self):
        original_connect = sqlite3.connect
        original_class = schema._WorkspaceConnection

        class EarlyFailureConnection(original_class):
            def execute(self, sql, *arguments):
                if sql == "PRAGMA trusted_schema = OFF":
                    raise RuntimeError("fixture early setup failure")
                return super().execute(sql, *arguments)

        for early in (True, False):
            with self.subTest(phase="early" if early else "late"):
                opened = []

                def capture(*arguments, **keywords):
                    connection = original_connect(*arguments, **keywords)
                    opened.append(connection)
                    return connection

                with patch.object(schema.sqlite3, "connect", side_effect=capture):
                    if early:
                        with patch.object(schema, "_WorkspaceConnection", EarlyFailureConnection):
                            with self.assertRaisesRegex(RuntimeError, "fixture early setup failure"):
                                schema._connect_workspace(self.database)
                    else:
                        with patch(
                            "research_core.native_store_profile.requires_runtime",
                            side_effect=RuntimeError("fixture late setup failure"),
                        ):
                            with self.assertRaisesRegex(RuntimeError, "fixture late setup failure"):
                                schema._connect_workspace(self.database)
                self.assertEqual(len(opened), 1)
                with self.assertRaises(sqlite3.ProgrammingError):
                    opened[0].execute("SELECT 1")
                reader, channel = self._start(_open_worker, str(self.database))
                self._receive(channel, "opening")
                self._receive(channel, "opened")
                self._finished(reader)
                self._assert_no_mutex_artifact()

    def test_immutable_snapshot_stays_sidecar_free(self):
        # Seal this tiny fixture with SQLite itself before immutable opening.
        connection = sqlite3.connect(self.database, isolation_level=None, timeout=0)
        try:
            self.assertEqual(connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        finally:
            connection.close()
        before = {path.name for path in self.root.iterdir()}
        reader, channel = self._start(_open_worker, str(self.database), True)
        self._receive(channel, "opening")
        self.assertEqual(self._receive(channel, "opened")["values"], [1, 2, 3])
        self._finished(reader)
        self.assertEqual({path.name for path in self.root.iterdir()}, before)

    def test_real_wal_recovery_261_control_then_profiled_first_open_burst(self):
        reports = {}
        for candidate in (False, True):
            arm = "candidate" if candidate else "ungated_control"
            with tempfile.TemporaryDirectory(prefix=arm + "-", dir=self.root) as directory:
                database = str(Path(directory) / "recovery.sqlite")
                owned = []
                try:
                    seed, seed_channel = self._start(_crash_wal_writer, database)
                    owned.append(seed)
                    wal = self._receive(seed_channel, "committed_wal")
                    self._finished(seed)
                    self.assertGreaterEqual(wal["bytes"], _WAL_PAYLOAD_BYTES)
                    self.assertLess(wal["bytes"], 72 * 1024 * 1024)
                    start = _CONTEXT.Event()
                    workers = []
                    for _ in range(8):
                        process, channel = self._start(
                            _first_open_reader, database, start, candidate
                        )
                        owned.append(process)
                        workers.append((process, channel))
                    for _process, channel in workers:
                        self._receive(channel, "ready")
                    start.set()
                    results = [self._receive(channel, "result") for _process, channel in workers]
                    for process, _channel in workers:
                        self._finished(process)
                    reports[arm] = {
                        "sqlite_version": sqlite3.sqlite_version,
                        "wal_bytes": wal["bytes"], "results": results,
                    }
                    print("WAL_RECOVERY_BURST " + json.dumps({arm: reports[arm]}, sort_keys=True), flush=True)
                finally:
                    # Finish exact fixture children before deleting their files,
                    # including a failed readiness barrier or lost child result.
                    for process in owned:
                        if process.is_alive():
                            process.kill()
                    for process in owned:
                        process.join(_WAIT_SECONDS)
                        if process.is_alive():
                            raise AssertionError("fixture child survived cleanup")
            self.assertFalse(Path(directory).exists(), "ephemeral WAL fixture was not removed")

        candidate = reports["candidate"]["results"]
        self.assertEqual([result["code"] for result in candidate], [0] * 8, reports)
        for result in candidate:
            self.assertEqual(result["rows"], [_WAL_ROWS, _WAL_PAYLOAD_BYTES])
            self.assertEqual(result["busy_timeout"], 0)
        control_codes = [result["code"] for result in reports["ungated_control"]["results"]]
        self.assertIn(
            sqlite3.SQLITE_BUSY_RECOVERY, control_codes,
            "INCONCLUSIVE: bounded natural control did not produce actual SQLITE_BUSY_RECOVERY "
            "261; candidate success alone does not prove recovery-race repair. "
            + json.dumps(reports, sort_keys=True),
        )


if __name__ == "__main__":
    unittest.main()
