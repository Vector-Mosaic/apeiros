"""Linux comparison on disposable SQLite WAL files, never a research Store.

Real bridge CLI lifetime, real request process exits. Only the synthetic writer
disables autocheckpointing and asks for PASSIVE checkpoints to control overlap.
Timings and /proc rchar are reported, without assuming a particular disk speed.
"""
from __future__ import annotations

from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE.parents[3] / "scripts/tools/rh_mission.py"
TIMEOUT = 30


def _rchar():
    return int(Path("/proc/self/io").read_text().splitlines()[0].split()[1])


def _request(database, action):
    """One process, one independent opener. No inherited credential or connection."""
    reading = action == "probe"
    start = time.monotonic_ns()
    before = _rchar()
    with closing(sqlite3.connect(database.as_uri() + ("?mode=ro" if reading else "?mode=rw"),
                                 uri=True, isolation_level=None, timeout=0)) as db:
        if not reading:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA wal_autocheckpoint=0")
        if action in {"append", "small", "interrupt"}:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO payload(body) VALUES(zeroblob(?))",
                       (8 if action == "small" else 2 * 1024 * 1024,))
            if action == "interrupt":
                os._exit(73)  # Abandon an uncommitted transaction in this fixture only.
            db.commit()
        checkpoint = None
        if action == "checkpoint":
            checkpoint = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        count = db.execute("SELECT coalesce(max(id), 0) FROM payload").fetchone()[0]
        read_chars = _rchar() - before
        served = time.monotonic_ns()
        # Only sample between writes. Use the existing SQLite descriptor:
        # closing an additional fd for this inode could drop POSIX locks.
        index = next(fd for fd in Path("/proc/self/fd").iterdir()
                     if fd.is_file() and fd.readlink() == Path(str(database) + "-shm"))
        header = os.pread(int(index.name), 100, 0)
        if header[:48] != header[48:96]:
            raise AssertionError("WAL-index header copies disagree")
        frames = struct.unpack_from("=I", header, 16)[0]
        backfill = struct.unpack_from("=I", header, 96)[0]
        wal_bytes = os.stat(str(database) + "-wal").st_size
        closing_at = time.monotonic_ns()
    close_ns = time.monotonic_ns() - closing_at
    print(json.dumps(dict(action=action, count=count, checkpoint=checkpoint,
                          frames=frames, backfill=backfill, salt=header[32:40].hex(),
                          wal_bytes=wal_bytes, rchar=read_chars,
                          service_us=(served - start + close_ns) // 1000, close_us=close_ns // 1000)))


@unittest.skipUnless(sys.platform == "linux", "Linux Mission Host")
class MissionWalLifetimeTests(unittest.TestCase):
    def setUp(self):
        if str(PACKAGE) not in sys.path:
            sys.path.insert(0, str(PACKAGE))
        self._fresh_fixture()

    def _fresh_fixture(self):
        from research_core.workspace_paths import WorkspacePaths

        directory = tempfile.TemporaryDirectory(prefix="rh-bridge-wal-")
        self.addCleanup(directory.cleanup)
        self.paths = WorkspacePaths.from_root(directory.name)
        self.db = self.paths.database
        with closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("PRAGMA page_size=4096")
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.executescript("""
                CREATE TABLE workspace_metadata(singleton INTEGER PRIMARY KEY, project_id TEXT,
                    root_identity TEXT, operating_mode TEXT, lifecycle TEXT, current_writer_epoch INTEGER);
                CREATE TABLE mission_head(object_id TEXT PRIMARY KEY);
                INSERT INTO mission_head VALUES('mission.fixture');
                CREATE TABLE payload(id INTEGER PRIMARY KEY, body BLOB);
            """)
            db.execute("INSERT INTO workspace_metadata VALUES(1, 'project.fixture', ?, 'mission_runtime', 'active', 1)",
                       (self.paths.root_identity,))

    def _command(self, mission="mission.fixture"):
        return [sys.executable, "-B", str(SCRIPT), "host-wal-lifetime",
                "--workspace-root", str(self.paths.root), "--project-id", "project.fixture",
                "--mission-id", mission, "--format", "json", "--parent-pid"]

    def _spawn(self, command):
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, bufsize=0)
        def cleanup():
            process.stdin.close()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=TIMEOUT)
            process.stdout.close()
        self.addCleanup(cleanup)
        return process

    def _ready(self, process):
        self.assertTrue(select.select([process.stdout], [], [], TIMEOUT)[0])
        self.assertEqual(process.stdout.read(1), b"R")

    def _attach(self):
        holder = self._spawn([*self._command(), str(os.getpid())])
        self._ready(holder)
        directory = Path(f"/proc/{holder.pid}/fd")
        database_fds = [fd for fd in directory.iterdir() if fd.readlink() == self.db]
        self.assertEqual(len(database_fds), 1)
        flags = (directory.parent / "fdinfo" / database_fds[0].name).read_text().split("flags:")[1].split()[0]
        self.assertEqual(int(flags, 8) & os.O_ACCMODE, os.O_RDONLY)
        return holder

    def _step(self, action):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                                 "--request", str(self.db), action], capture_output=True,
                                timeout=TIMEOUT, check=False)
        self.assertEqual(result.returncode, 73 if action == "interrupt" else 0, result.stderr)
        if action != "interrupt":
            return json.loads(result.stdout)

    def _overlap(self):
        # Reader opens first and closes last among ordinary requests. Its old
        # end mark must remain effective through the following commit.
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True,
                                     isolation_level=None, timeout=0)) as reader:
            reader.execute("SELECT 1 FROM workspace_metadata").fetchall()
            first = self._step("append")
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT max(id) FROM payload").fetchone()[0], first["count"])
            second = self._step("append")
            self.assertGreater(second["frames"], first["frames"])
            partial = self._step("checkpoint")
            self.assertEqual(partial["checkpoint"], [0, second["frames"], first["frames"]])
            self.assertEqual(reader.execute("SELECT max(id) FROM payload").fetchone()[0], first["count"])
            reader.rollback()
        probes = [self._step("probe"), self._step("probe")]
        for probe in probes:
            self.assertEqual(probe["count"], second["count"])
            self.assertEqual(probe["frames"], second["frames"])
        return [first, second, partial, *probes]

    def test_reopen_after_readonly_last_close_and_no_snapshot_during_idle(self):
        # Matched fresh inputs. Finish each stream with the same small save.
        cold = self._overlap()
        cold_save = self._step("small")
        self.assertEqual(cold_save["count"], 3)
        self.assertFalse(Path(str(self.db) + "-wal").exists())
        self._fresh_fixture()
        start = time.monotonic_ns()
        holder = self._attach()
        opening_us = (time.monotonic_ns() - start) // 1000
        warm = self._overlap()
        warm_save = self._step("small")
        self.assertEqual(warm_save["count"], cold_save["count"])
        self.assertGreater(cold_save["rchar"], warm_save["rchar"])
        for baseline, current in zip(cold[-2:], warm[-2:]):
            self.assertEqual(baseline["backfill"], 0)
            self.assertGreaterEqual(baseline["rchar"], baseline["wal_bytes"] * 0.9)
            self.assertEqual(current["backfill"], warm[0]["frames"])
            self.assertLess(current["rchar"], current["wal_bytes"] // 4)
        complete = self._step("checkpoint")
        self.assertEqual(complete["checkpoint"], [0, warm_save["frames"], warm_save["frames"]])
        renewed = self._step("small")
        self.assertLess(renewed["frames"], complete["frames"])
        self.assertNotEqual(renewed["salt"], complete["salt"])
        self.assertEqual(renewed["backfill"], 0)
        self.assertEqual(renewed["count"], 4)
        start = time.monotonic_ns()
        holder.stdin.close()
        self.assertEqual(holder.wait(timeout=TIMEOUT), 0)
        retirement_us = (time.monotonic_ns() - start) // 1000
        reopened = self._step("probe")
        self.assertEqual(reopened["count"], 4)
        self._step("small")
        self.assertFalse(Path(str(self.db) + "-wal").exists())
        print(json.dumps({"wal_lifetime": {"opening_us": opening_us, "retirement_us": retirement_us,
              "ordinary": [*cold, cold_save], "attached": [*warm, warm_save], "complete": complete, "renewed": renewed,
              "stopped_reopen": reopened}}, sort_keys=True))

    def test_interrupted_writer_and_lost_attachment_do_not_change_recovery(self):
        holder = self._attach()
        self._step("append")
        self._step("interrupt")
        self.assertEqual(self._step("probe")["count"], 1)
        holder.kill()
        self.assertEqual(holder.wait(timeout=TIMEOUT), -signal.SIGKILL)
        self.assertEqual(self._step("probe")["count"], 1)
        self.assertEqual(self._step("small")["count"], 2)
        self.assertFalse(Path(str(self.db) + "-wal").exists())
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])

    def test_binding_refusal_and_no_request_channel(self):
        for mission, parent in (("mission.other", os.getpid()), ("mission.fixture", os.getppid())):
            wrong = self._spawn([*self._command(mission), str(parent)])
            self.assertNotEqual(wrong.wait(timeout=TIMEOUT), 0)
            self.assertEqual(wrong.stdout.read(), b"")
        holder = self._attach()
        holder.stdin.write(b"x")
        self.assertNotEqual(holder.wait(timeout=TIMEOUT), 0)
        self.assertEqual(holder.stdout.read(), b"")
        self.assertEqual(self._step("small")["count"], 1)

    def test_host_crash_reaps_even_with_input_pipe_still_open(self):
        # Scope Linux subreaping to this test so it can collect its exact
        # grandchild without relying on PID 1. Keep stdin open throughout.
        libc = ctypes.CDLL(None, use_errno=True)
        previous = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(libc.prctl, 36, previous.value, 0, 0, 0)
        owner = self._spawn([sys.executable, "-c", """
import os, signal, subprocess, sys
child = subprocess.Popen([*sys.argv[1:], str(os.getpid())], stdout=subprocess.PIPE)
print(child.pid, flush=True)
os.write(1, child.stdout.read(1))
signal.pause()
""", *self._command()])
        self.assertTrue(select.select([owner.stdout], [], [], TIMEOUT)[0])
        pid = int(owner.stdout.readline())
        try:
            self._ready(owner)
            owner.kill()
            self.assertEqual(owner.wait(timeout=TIMEOUT), -signal.SIGKILL)
            descriptor = os.pidfd_open(pid)
            try:
                self.assertTrue(select.select([descriptor], [], [], TIMEOUT)[0])
            finally:
                os.close(descriptor)
            waited, status = os.waitpid(pid, 0)
            pid = None
            self.assertGreater(waited, 1)
            self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
        finally:
            if pid is not None:
                owner.kill()
                owner.wait(timeout=TIMEOUT)
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)
        self.assertEqual(self._step("small")["count"], 1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--request"]:
        _request(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
