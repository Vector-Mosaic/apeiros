"""Reconstruct missing ordinary posting inventory in a disposable read-only child.

This runs only for the selected installed v4 writer. No request can start a
native audit or supply the result. The writer itself checks every inherited
bit against its exact transaction. A diagnostic never participates in use.
"""
from __future__ import annotations

from contextvars import Context
import ctypes
import json
import os
from pathlib import Path
import signal
import stat
import tempfile
import time


_OP = "audit_ordinary_identity_lineage"
_HELD, _RETRY, _UNAVAILABLE = 10, 11, 12


def _snapshot(watch, read, permitted):
    """Keep one authenticated transaction through publication or discard."""
    if not permitted():
        return _HELD
    result = read({"op": _OP, "action": "begin"})
    while True:
        watch(result)
        if result["status"] == "stale":
            return _RETRY
        if result["status"] == "unavailable":
            return _UNAVAILABLE
        if result["status"] == "already_covered":
            return 0
        if not permitted():
            return _HELD
        if result["status"] == "ready" and result["done"] is True:
            result = read({"op": _OP, "action": "publish"})
            watch(result)
            return 0 if result.get("published") is True and result["status"] == "published" else _RETRY
        if result["status"] != "scanning" or result["done"] is not False:
            raise ValueError("invalid inventory reader progress")
        result = read({"op": _OP, "action": "step", "limit": 262144})


class _Readback:
    """One replaceable, content-free status sample. No per-page logs."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.start = time.monotonic()
        self.last = None
        self.counts = {}

    def __call__(self, report):
        status = report["status"]
        if status not in ("scanning", "ready", "published", "already_covered", "unavailable",
                          "stale", "interrupted", "failed", "limited"):
            return
        now = time.monotonic()
        if status == "scanning" and self.last is not None and now - self.last < 5:
            return
        self.last = now
        for k in ("current", "events"):
            if k in report:
                self.counts[k] = {name: report[k][name] for name in
                                  ("scanned_rows", "covered_rows", "total_rows", "remaining_rows", "pages")
                                  if type(report[k].get(name)) is int}
        if type(report.get("snapshot_cut")) is int:
            self.counts["snapshot_cut"] = report["snapshot_cut"]
        value = dict(self.counts, state=status, pid=os.getpid(), parent_pid=os.getppid(),
                     elapsed_ms=round((now - self.start) * 1000), observed_at_ms=time.time_ns() // 1000000)
        # Like other private runtime diagnostics, this is neither a receipt
        # nor a reason to change the outcome of the work being measured.
        dest = self.runtime / "ordinary-inventory-audit.json"
        temp = None
        try:
            if os.path.lexists(dest):
                meta = dest.lstat()
                if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                        or meta.st_mode & 0o077 or meta.st_nlink != 1):
                    return
            with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=self.runtime,
                                             prefix=".ordinary-audit-", delete=False) as f:
                temp = f.name
                json.dump(value, f, separators=(",", ":"))
            os.replace(temp, dest)
            temp = None
        except OSError:
            pass
        finally:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass


def _read(workspace, project, mission, runtime, release, active):
    from . import native_store
    from .mission_interface import MissionInterface
    from .parallel_ordinary_owner_census import _open_reader
    from .release_native_runtime import release_native_environment

    if not active():
        return _HELD
    watch = _Readback(runtime)
    try:
        with release_native_environment(release):
            if (type(native_store._INSTALLED_RUNTIME_COMPATIBILITY.get())
                    is not native_store.InstalledPostingSegmentUpgrade
                    or "RHX_FROZEN_ORDINARY_OWNER_SET_PATH" not in os.environ):
                return _UNAVAILABLE
            store = MissionInterface.open(workspace, project, mission, canonical_repo_root=release)._store
            paths = store.paths
            with _open_reader(store, project) as (_, read):
                def permitted():
                    if not active():
                        return False
                    paths.revalidate_physical(require_root=True, require_database=True)
                    return True
                code = _snapshot(watch, read, permitted)
            if code == _HELD:
                watch({"status": "interrupted"})
            return code
    except Exception:
        watch({"status": "failed"})
        return _RETRY


def _child(parent, pipe, prepare, workspace, project, mission, runtime, release):
    from .mission_bridge_worker import _parent_death, _pause_state
    signal.set_wakeup_fd(-1)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGCHLD, signal.SIGUSR2):
        signal.signal(sig, signal.SIG_DFL)
    # A stop can arrive as soon as fork returns to the parent. Deliver it
    # with our handler, never the supervisor's inherited shutdown flag.
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    _parent_death(parent, signal.SIGKILL)
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 2 and fd != pipe:
            try:
                os.close(fd)
            except OSError:
                if os.path.exists(f"/proc/self/fd/{fd}"):
                    raise
    with os.fdopen(pipe, "rb", buffering=0) as reader:
        if reader.read(1) != b"1" or prepare() != 1:
            return _UNAVAILABLE

    def active():
        return os.getppid() == parent and _pause_state(runtime, mission, workspace) is False

    return Context().run(_read, workspace, project, mission, runtime, release, active)


class InventoryAudit:
    """The Host bridge parent alone authorizes, cancels and reaps this child."""

    def __init__(self, handle, workspace, project, mission, runtime, release):
        self.binding = (str(workspace), str(project), str(mission), runtime, release)
        self.pid = None
        self.eligible_at = 0.0
        self.active = False
        self.published = False
        self.failures = 0
        if handle is None:
            return
        try:
            self.authorize = handle.rhx_authorize_lineage_audit
            self.prepare = handle.rhx_prepare_lineage_audit
            self.status = handle.rhx_lineage_audit_status
            for call in (self.prepare, self.status, self.authorize):
                call.restype = ctypes.c_int
                call.argtypes = (ctypes.c_int,) if call is self.authorize else ()
            self.active = True
        except (AttributeError, OSError, TypeError, ValueError):
            pass

    def _backoff(self):
        # A failed optional read must never generate a fork per user request.
        self.failures = min(self.failures + 1, 6)
        self.eligible_at = time.monotonic() + (2 ** self.failures)

    def _launch(self):
        from .mission_bridge_worker import _require_single_thread
        reader, writer = os.pipe2(os.O_CLOEXEC)
        try:
            _require_single_thread()
            parent = os.getpid()
            previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
            try:
                pid = os.fork()
                if pid == 0:
                    try:
                        os._exit(_child(parent, reader, self.prepare, *self.binding))
                    except BaseException:
                        os._exit(_RETRY)
                self.pid = pid
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous)
            if self.authorize(pid) != 1:
                self.active = False
                return
            os.write(writer, b"1")
        finally:
            os.close(reader)
            os.close(writer)

    def _reap(self, *, wait=False):
        if self.pid is None:
            return
        pid, status = os.waitpid(self.pid, 0 if wait else os.WNOHANG)
        if not pid:
            return
        self.pid = None
        if self.authorize(0) != 1:
            self.active = False
        code = os.waitstatus_to_exitcode(status)
        if code == 0:
            self.failures = 0
            self.published = True
        elif code == _UNAVAILABLE:
            self.active = False
        elif code == _HELD:
            self.eligible_at = time.monotonic() + 1
        else:
            self._backoff()

    def poll(self, *, work):
        try:
            self._reap()
            if (not work or not self.active or self.pid is not None
                    or time.monotonic() < self.eligible_at):
                return
            if self.published:
                if self.status() != 3:
                    return
                self.published = False
                self._backoff()
                return
            # Holds are tested again in the child, including between
            # bounded native calls. No workspace opens in the parent.
            from .mission_bridge_worker import _pause_state
            workspace, _, mission, runtime, _ = self.binding
            if _pause_state(runtime, mission, workspace) is not False:
                self.eligible_at = time.monotonic() + 1
                return
            self._launch()
        except (OSError, ValueError, ctypes.ArgumentError):
            self._backoff()

    def stop(self):
        self.active = False
        if self.pid is not None:
            # No concurrent reaper. Only this exact unreaped read-only child
            # can own this PID. It never owns request files or write effects.
            try:
                os.kill(self.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def close(self):
        self.stop()
        self._reap(wait=True)
