"""Private Linux Host-owned processes; each request runs in a fresh process.

The parent can pin the admitted v4 code and its anonymous run hints alongside
immutable declarations. It never registers a SQLite extension, opens a workspace,
executes an owner request, or holds a transaction. Request/response files retain
the existing CLI custody protocol. The optional WAL lifetime process is a
separate Host child with no requests, descendants or shared database handles.
"""
from __future__ import annotations

from contextvars import Context, ContextVar
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import sys
import threading

MAX_FRAME = 256 * 1024
TAIL_CHARACTERS = 32768
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_LIBC = None
_RELEASE_ROOT = Path(__file__).resolve().parents[5]
_CHILD_CONTROL = ContextVar("bridge_child_control", default=None)
_PACK_GATE = ContextVar("bridge_pack_gate", default=None)
_DISCOVERY_CONTROL = ContextVar("bridge_discovery_control", default=None)


def discovery_pause_probe():
    """Only an installed child has a Host binding. This hint cannot authorize any effect."""
    return _DISCOVERY_CONTROL.get()


def _pause_state(runtime, mission, workspace):
    """True for held, False for open, None if the Host hint is unavailable."""
    try:
        folder = os.open(runtime / "participant-control", os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            owner = os.fstat(folder)
            if owner.st_uid != os.geteuid() or owner.st_mode & 0o022:
                return None
            fd = os.open("state.json", os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_mode & 0o022 or not 0 < meta.st_size <= MAX_FRAME):
                return None
            state = json.loads(stream.read(MAX_FRAME + 1))
        if (isinstance(state, dict) and type(state.get("schema_version")) is int
                and state["schema_version"] == 1 and state.get("mission_id") == mission
                and state.get("workspace_root") == workspace and type(state.get("revision")) is int
                and state["revision"] > 0 and isinstance(state.get("pauses"), list)
                and all(
                    isinstance(pause, dict) and pause.get("reason") in ("quota", "operator", "maintenance")
                    and isinstance(pause.get("operation_id"), str) and bool(pause["operation_id"])
                    for pause in state["pauses"])):
            return bool(state["pauses"])
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _discovery_parked(runtime, mission, workspace):
    # Unknown does not cancel an existing interactive search. By contrast,
    # the optional background inventory reader requires affirmative availability.
    return _pause_state(runtime, mission, workspace) is True


class _PackInterrupted(BaseException):
    """Unwind private sealed files before preserving the actual terminal signal."""


def pack_admission_gate():
    """Only the designated fork child can ask once for its own pack admission."""
    return _PACK_GATE.get()


def checkpoint_response_notifier():
    """A private capability present only in a freshly forked request child."""
    sender = _CHILD_CONTROL.get()
    return None if sender is None else lambda: sender({"type": "response"})


def checkpoint_progress_notifier():
    sender = _CHILD_CONTROL.get()
    return None if sender is None else lambda phase, completed, total: sender({
        "type": "progress", "phase": phase, "completed": completed, "total": total,
    })


def _parent_death(expected_parent, signum=signal.SIGTERM):
    global _LIBC
    if _LIBC is None:
        # Ordinary one-shot CLI imports also run on Windows. Only the Linux
        # supervisor path admits this process-local libc handle.
        _LIBC = ctypes.CDLL(None, use_errno=True)
    if _LIBC.prctl(1, int(signum), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "cannot bind bridge parent lifetime")
    if os.getppid() != expected_parent:
        raise RuntimeError("bridge parent changed during lifetime binding")


def _require_single_thread():
    if threading.active_count() != 1 or len(os.listdir("/proc/self/task")) != 1:
        raise RuntimeError("bridge preloader must have exactly one OS thread")


def run_wal_lifetime(*, workspace_root, project_id, mission_id, parent_pid):
    """Keep SQLite's WAL index attached between request processes, until EOF."""
    from contextlib import ExitStack, closing
    from .release_native_runtime import release_native_environment
    from .workspace_paths import WorkspacePaths
    from .workspace_schema import open_snapshot_connection, verify_connection_profile

    if not sys.platform.startswith("linux") or parent_pid <= 1:
        return 1
    _parent_death(parent_pid, signal.SIGKILL)
    for fd in (0, 1):
        mode = os.fstat(fd).st_mode
        if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
            return 1
    with selectors.DefaultSelector() as selector, ExitStack() as resources:
        selector.register(0, selectors.EVENT_READ)
        if selector.select(0):  # Already held or shutting down during import.
            return 0 if not os.read(0, 1) else 1
        with release_native_environment(_RELEASE_ROOT):
            paths = WorkspacePaths.from_root(workspace_root)
            paths.revalidate_physical(require_root=True, require_database=True)
            connection = resources.enter_context(closing(open_snapshot_connection(paths.database)))
            verify_connection_profile(connection)
            # Physical attachment only. No Store, caller, grants, authorizing
            # snapshot or scientific results are requested or made available.
            # Autocommit alone would not rule out a cursor still on a row.
            with closing(connection.cursor()) as cursor:
                cursor.execute(
                    "SELECT 1 FROM workspace_metadata WHERE singleton = 1 "
                    "AND project_id = ? AND root_identity = ? AND operating_mode = 'mission_runtime' "
                    "AND lifecycle = 'active' AND current_writer_epoch IS NOT NULL "
                    "AND EXISTS (SELECT 1 FROM mission_head WHERE object_id = ?)",
                    (project_id, paths.root_identity, mission_id),
                )
                if len(cursor.fetchall()) != 1:
                    return 1
            if connection.in_transaction:
                return 1
        # No SQL, polling, command protocol or new work after readiness.
        os.write(1, b"R")
        return 0 if not os.read(0, 1) else 1


def _warm_immutable_setup():
    from importlib import import_module
    from .native_store import casefold_configuration
    from .native_store_profile import expected_schema_objects
    from .workspace_schema import load_migrations, registered_schema_contract

    # The Host CLI already owns these imports. Do not initialize principal,
    # writer or recovery issuers in a bare supervisor just to preload code.
    # The verifier implementations do no admission or database work at import.
    owners = ("workspace_paths", "workspace_store", "workspace_recovery")
    if all(sys.modules.get(f"{__package__}.{name}") is not None for name in owners):
        for name in ("native_schema13_introduction", "schema13_index_transition",
                     "schema13_journal_origin", "owner_content_pages"):
            import_module("." + name, __package__)

    load_migrations()
    casefold_configuration()
    # Match the explicit version keys used by physical-contract verification.
    # The no-argument default is a different lru_cache entry, and schema13
    # otherwise rebuilds both immutable :memory: schemas in every child.
    for schema_version in (12, 13):
        expected_schema_objects(schema_version)
        # Native introductions also authenticate the original, pre-native
        # generation. Only the registered migration digests survive the fork.
        registered_schema_contract(schema_version)
    # All schema builder :memory: connections have closed before any fork.


def _prepare_run_hints():
    """Pin optional v4 acceleration without carrying a request into a fork."""
    from . import native_store
    from .release_native_runtime import release_native_environment

    try:
        with release_native_environment(_RELEASE_ROOT):
            installed = native_store._INSTALLED_RUNTIME_COMPATIBILITY.get()
            if installed is None:
                # An explicit staging library/hash alone cannot select v4.
                digest = os.environ.get("RH_NATIVE_INDEX_SHA256")
                writer = native_store.admitted_writer(writer_native_sha256=digest)
                if (writer is None or writer["format_id"] != native_store.POSTING_SEGMENT_FORMAT_ID
                        or native_store.admitted_reader(reader_native_sha256=digest) is not None):
                    return None
            elif type(installed) is not native_store.InstalledPostingSegmentUpgrade:
                return None
            library = Path(os.environ["RH_NATIVE_INDEX_LIBRARY"])
            native_store._admission_custody(library, kind="run hints")
            # Load by inode without teaching the loader the child's canonical
            # pathname. A later replacement there must not resolve to old code.
            with library.open("rb") as stream:
                native_store.admitted_library()
                if not os.path.samestat(os.fstat(stream.fileno()), library.lstat()):
                    return None
                handle = ctypes.CDLL(f"/proc/self/fd/{stream.fileno()}")
            # Only a sealed installed v4 release selects a warm inventory.
            # The file and native library descriptor are closed before fork.
            # Missing or older hooks must not disable the independent run hints.
            if installed is not None and "RHX_FROZEN_ORDINARY_OWNER_SET_PATH" in os.environ:
                try:
                    parse = handle.rhx_prepare_ordinary_inventory
                    parse.argtypes = ()
                    parse.restype = ctypes.c_int
                    parse()
                except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
                    pass
        # No descriptor or request-local admission survives into the hints hook.
        prepare = handle.rhx_prepare_run_hints
        prepare.argtypes = ()
        prepare.restype = ctypes.c_int
        return handle if prepare() == 1 else None
    except (AttributeError, OSError, TypeError, ValueError, RecursionError):
        # A miss changes only acceleration. Every child still authenticates
        # the release, its bytes, the actual Store and its own authority.
        return None


def _write_frame(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False,
                     separators=(",", ":")).encode("utf-8") + b"\n"
    if len(raw) > MAX_FRAME:
        raise ValueError("bridge completion exceeds private frame bound")
    view = memoryview(raw)
    while view:
        written = os.write(1, view)
        view = view[written:]


def _decode_frame(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate bridge control key")
            value[key] = item
        return value
    value = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite control value")))
    if not isinstance(value, dict):
        raise ValueError("bridge control frame must be an object")
    return value


def _request_paths(value, runtime, parent_pid):
    fields = {"type", "id", "ordinal", "requestPath", "responsePath"}
    if value.get("deferPack") is True:
        fields.add("deferPack")
    if set(value) != fields:
        raise ValueError("invalid bridge invoke shape")
    identity = value["id"]
    if not isinstance(identity, str) or _ID.fullmatch(identity) is None:
        raise ValueError("invalid bridge invocation identity")
    request = runtime / f"mission-bridge-request.{parent_pid}.{identity}.json"
    response = runtime / f"mission-bridge-response.{parent_pid}.{identity}.json"
    if value["requestPath"] != str(request) or value["responsePath"] != str(response):
        raise ValueError("bridge invocation paths differ from their owner")
    entry = request.lstat()
    if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
            or entry.st_mode & 0o077 or entry.st_uid != os.geteuid()):
        raise ValueError("bridge request is not a private ordinary owner file")
    if os.path.lexists(response) or os.path.lexists(str(response) + ".finalizer"):
        raise ValueError("bridge response already exists")
    return identity, request, response


def _child(dispatch, argv, stderr_write, control_write, parent_pid, pack_read, pause_probe):
    # Do not retain a sibling's stderr writer or the Host control channel.
    signal.set_wakeup_fd(-1)
    for signum in (signal.SIGCHLD, signal.SIGTERM, signal.SIGINT, signal.SIGUSR2):
        signal.signal(signum, signal.SIG_DFL)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    os.dup2(stderr_write, 2)
    for name in os.listdir("/proc/self/fd"):
        descriptor = int(name)
        if descriptor > 2 and descriptor not in (control_write, pack_read):
            try:
                os.close(descriptor)
            except OSError as exc:
                if exc.errno != errno.EBADF:
                    raise
    _parent_death(parent_pid, signal.SIGUSR2)
    def invoke():
        def send(value):
            raw = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
            if len(raw) > 4096:
                raise ValueError("invalid private child control size")
            view = memoryview(raw)
            while view:
                view = view[os.write(control_write, view):]
        requested = False
        child_pid = os.getpid()
        def cancel_preparation(signum, _frame):
            raise _PackInterrupted(signum)
        if pack_read is not None:
            for signum in (signal.SIGTERM, signal.SIGUSR2):
                signal.signal(signum, cancel_preparation)
        def await_admission():
            nonlocal requested
            if requested or os.getpid() != child_pid:
                raise RuntimeError("file pack admission is single use and request-local")
            requested = True
            send({"type": "pack_ready"})
            # This pipe has one writer in the supervisor. EOF, including
            # supervisor loss, can never authorize a commit.
            decision = os.read(pack_read, 1)
            if decision not in (b"0", b"1"):
                raise RuntimeError("file pack admission channel lost")
            if decision == b"1":
                # Publication has the ordinary writer's interruption contract.
                for signum in (signal.SIGTERM, signal.SIGUSR2):
                    signal.signal(signum, signal.SIG_DFL)
            return decision == b"1"
        pause_token = _DISCOVERY_CONTROL.set(pause_probe)
        token = _CHILD_CONTROL.set(send)
        gate_token = _PACK_GATE.set(await_admission if pack_read is not None else None)
        try:
            return dispatch(argv)
        finally:
            _PACK_GATE.reset(gate_token)
            _CHILD_CONTROL.reset(token)
            _DISCOVERY_CONTROL.reset(pause_token)
    try:
        code = Context().run(invoke)
        sys.stderr.flush()
        os._exit(code if type(code) is int and 0 <= code <= 255 else 1)
    except _PackInterrupted as stopped:
        signum = stopped.args[0]
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
        os._exit(1)
    except BaseException:
        # Never serialize an unknown exception or scientific payload in control.
        os.write(2, b"bridge request child failed before a closed result\n")
        os._exit(1)


def run_worker(dispatch, *, workspace_root, project_id, mission_id,
               runtime_dir, parent_pid, warm=True):
    """Run the private framed supervisor, returning only after child reaping."""
    if sys.platform != "linux" or not hasattr(os, "fork"):
        raise RuntimeError("prewarmed bridge requires Linux fork ownership")
    _require_single_thread()
    runtime = Path(runtime_dir)
    if (not runtime.is_absolute() or runtime != runtime.resolve(strict=True)
            or not runtime.is_dir() or runtime.is_symlink()):
        raise ValueError("bridge runtime directory must be one physical absolute directory")
    entry = runtime.stat()
    if entry.st_uid != os.geteuid() or entry.st_mode & 0o077:
        raise ValueError("bridge runtime directory is not private to its owner")
    if type(parent_pid) is not int or parent_pid <= 1 or parent_pid != os.getppid():
        raise ValueError("bridge preloader parent binding differs")
    _parent_death(parent_pid)
    from .mission_inventory_audit import InventoryAudit
    from .mission_inventory_restart import RestartInventory
    _run_hints = None
    if warm:
        _warm_immutable_setup()
        _run_hints = _prepare_run_hints()  # Pin the handle through the last fork.
    _require_single_thread()

    restart = RestartInventory(_run_hints, workspace_root, project_id, mission_id, runtime, _RELEASE_ROOT)
    restart.restore()
    audit = InventoryAudit(_run_hints, workspace_root, project_id, mission_id, runtime, _RELEASE_ROOT)
    selector = selectors.DefaultSelector()
    wake_read, wake_write = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    previous_wakeup = signal.set_wakeup_fd(wake_write)
    previous_handlers = {}
    closing = [False]
    def wake(signum, _frame):
        if signum != signal.SIGCHLD:
            closing[0] = True
    for signum in (signal.SIGCHLD, signal.SIGTERM, signal.SIGINT):
        previous_handlers[signum] = signal.signal(signum, wake)
    selector.register(0, selectors.EVENT_READ, "control")
    selector.register(wake_read, selectors.EVENT_READ, "wake")
    children = {}
    last_ordinal = 0
    buffer = bytearray()
    failed = False
    admission_closed = False

    def close_pack_pipe(item):
        if item["pack_write"] is not None:
            os.close(item["pack_write"])
            item["pack_write"] = None

    def stop_admission():
        nonlocal admission_closed
        closing[0] = True
        if not admission_closed:
            admission_closed = True
            audit.stop()
            try:
                selector.unregister(0)
            except KeyError:
                pass
            for item in children.values():
                if item["status"] is None:
                    try:
                        os.kill(item["pid"], signal.SIGUSR2)
                    except ProcessLookupError:
                        pass
                close_pack_pipe(item)

    def complete_ready():
        for identity, item in list(children.items()):
            if item["status"] is None:
                waited, status = os.waitpid(item["pid"], os.WNOHANG)
                if waited:
                    item["status"] = status
            if item["status"] is None or not item["stderr_closed"] or not item["control_closed"]:
                continue
            close_pack_pipe(item)
            status = item["status"]
            code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else None
            signame = signal.Signals(os.WTERMSIG(status)).name if os.WIFSIGNALED(status) else None
            # Each child's diagnostics are bounded and never shared with another.
            text = bytes(item["stderr"]).decode("utf-8", errors="replace")
            truncated = item["truncated"] or len(text) > TAIL_CHARACTERS
            _write_frame({"type": "complete", "id": identity, "ordinal": item["ordinal"], "code": code,
                          "signal": signame, "stdout": "", "stderr": text[-TAIL_CHARACTERS:],
                          "stderrTruncated": truncated})
            del children[identity]

    try:
        _write_frame({"type": "ready"})
        while not closing[0] or children:
            if closing[0]:
                stop_admission()
            for key, _events in selector.select(0.1 if closing[0] else None):
                if key.data == "wake":
                    while True:
                        try:
                            if not os.read(wake_read, 4096):
                                break
                        except BlockingIOError:
                            break
                    continue
                if key.data != "control":
                    identity, stream = key.data
                    item = children[identity]
                    part = os.read(key.fd, 16384)
                    if part and stream == "stderr":
                        item["stderr"].extend(part)
                        if len(item["stderr"]) > TAIL_CHARACTERS * 4:
                            del item["stderr"][:-TAIL_CHARACTERS * 4]
                            item["truncated"] = True
                    elif part:
                        item["control"].extend(part)
                        while b"\n" in item["control"]:
                            line, _, remainder = item["control"].partition(b"\n")
                            item["control"][:] = remainder
                            if len(line) > 4096:
                                raise ValueError("oversize child milestone")
                            frame = _decode_frame(line)
                            if frame == {"type": "pack_ready"} and item["pack_ready"] is False:
                                item["pack_ready"] = True
                            elif (frame == {"type": "response"} and item["pack_ready"] is None
                                  and not item["responded"]):
                                item["responded"] = True
                            elif (set(frame) == {"type", "phase", "completed", "total"}
                                  and frame["type"] == "progress"
                                  and item["responded"]
                                  and frame["phase"] in {"copy", "readback"}
                                  and type(frame["completed"]) is int and type(frame["total"]) is int
                                  and 0 <= frame["completed"] <= frame["total"] < 2**53):
                                pass
                            else:
                                raise ValueError("invalid or repeated child milestone")
                            _write_frame(dict(frame, id=identity, ordinal=item["ordinal"]))
                        if len(item["control"]) > 4096:
                            raise ValueError("oversize partial child milestone")
                    else:
                        selector.unregister(key.fd)
                        os.close(key.fd)
                        item[stream + "_closed"] = True
                        if stream == "control" and item["control"]:
                            raise ValueError("truncated child milestone")
                    continue
                part = os.read(0, 65536)
                if not part:
                    failed = bool(buffer) or failed
                    stop_admission()
                    continue
                buffer.extend(part)
                while b"\n" in buffer and not closing[0]:
                    line, _, remainder = buffer.partition(b"\n")
                    buffer[:] = remainder
                    if len(line) + 1 > MAX_FRAME:
                        raise ValueError("bridge frame exceeds private bound")
                    value = _decode_frame(line)
                    kind = value.get("type")
                    if kind == "close":
                        if set(value) != {"type"}:
                            raise ValueError("invalid bridge close shape")
                        stop_admission()
                    elif kind == "pack_decision":
                        if (set(value) != {"type", "id", "ordinal", "allowed"}
                                or type(value["allowed"]) is not bool
                                or not isinstance(value["id"], str) or _ID.fullmatch(value["id"]) is None
                                or type(value["ordinal"]) is not int
                                or not 0 < value["ordinal"] <= last_ordinal):
                            raise ValueError("invalid file pack decision")
                        item = children.get(value["id"])
                        # A cancellation or child exit can cross a decision.
                        # Never deliver it to a reused ID or a sibling.
                        if item is None or item["status"] is not None:
                            continue
                        if (item["ordinal"] != value["ordinal"] or item["pack_ready"] is not True
                                or item["pack_write"] is None):
                            raise ValueError("file pack decision does not name a waiting child")
                        try:
                            os.write(item["pack_write"], b"1" if value["allowed"] else b"0")
                        except BrokenPipeError:
                            pass  # The exact child terminal still determines the outcome.
                        finally:
                            close_pack_pipe(item)
                    elif kind == "signal":
                        if (set(value) != {"type", "id", "ordinal", "signal"}
                                or value["signal"] not in {"SIGTERM", "SIGUSR2"}
                                or not isinstance(value["id"], str)
                                or type(value["ordinal"]) is not int
                                or not 0 < value["ordinal"] <= last_ordinal):
                            raise ValueError("signal does not name an admitted invocation")
                        item = children.get(value["id"])
                        # An already-sent cancellation may cross a terminal frame.
                        # Never signal a reaped PID. Ordinals cannot be replayed.
                        if item is None:
                            continue
                        if item["ordinal"] != value["ordinal"]:
                            raise ValueError("signal differs from its invocation ordinal")
                        if item["status"] is not None:
                            continue
                        try:
                            os.kill(item["pid"], getattr(signal, value["signal"]))
                        except ProcessLookupError:
                            pass
                        close_pack_pipe(item)
                    elif kind == "invoke":
                        identity, request, response = _request_paths(value, runtime, parent_pid)
                        ordinal = value["ordinal"]
                        if (type(ordinal) is not int or not last_ordinal < ordinal < 2**53
                                or identity in children):
                            raise ValueError("duplicate or stale bridge invocation")
                        last_ordinal = ordinal
                        stderr_read, stderr_write = os.pipe2(os.O_CLOEXEC)
                        try:
                            control_read, control_write = os.pipe2(os.O_CLOEXEC)
                        except BaseException:
                            os.close(stderr_read)
                            os.close(stderr_write)
                            raise
                        sys.stdout.flush()
                        sys.stderr.flush()
                        owner_pid = os.getpid()
                        pack_read = pack_write = None
                        try:
                            if value.get("deferPack"):
                                pack_read, pack_write = os.pipe2(os.O_CLOEXEC)
                            _require_single_thread()
                            pid = os.fork()
                        except BaseException:
                            for fd in (stderr_read, stderr_write, control_read, control_write, pack_read, pack_write):
                                if fd is not None:
                                    os.close(fd)
                            raise
                        if pid == 0:
                            argv = ["host-bridge", "--workspace-root", str(workspace_root),
                                    "--project-id", str(project_id), "--mission-id", str(mission_id),
                                    "--request", str(request), "--response", str(response),
                                    "--format", "json"]
                            try:
                                _child(dispatch, argv, stderr_write, control_write, owner_pid, pack_read,
                                       lambda: _discovery_parked(runtime, str(mission_id), str(workspace_root)))
                            except BaseException:
                                # A child setup failure must never unwind through
                                # the parent's inherited sibling-cancellation code.
                                os._exit(1)
                            os._exit(1)
                        os.close(stderr_write)
                        os.close(control_write)
                        if pack_read is not None:
                            os.close(pack_read)
                        os.set_blocking(stderr_read, False)
                        os.set_blocking(control_read, False)
                        children[identity] = {
                            "pid": pid, "ordinal": ordinal, "status": None, "stderr": bytearray(),
                            "stderr_closed": False, "truncated": False,
                            "control": bytearray(), "control_closed": False, "responded": False,
                            "pack_write": pack_write, "pack_ready": False if pack_write is not None else None,
                        }
                        selector.register(stderr_read, selectors.EVENT_READ, (identity, "stderr"))
                        selector.register(control_read, selectors.EVENT_READ, (identity, "control"))
                    else:
                        raise ValueError("unknown bridge control frame")
                if len(buffer) >= MAX_FRAME:
                    raise ValueError("partial bridge frame exceeds private bound")
            had_work = bool(children)
            complete_ready()
            audit.poll(work=had_work and not closing[0])
        return 1 if failed else 0
    except BaseException:
        failed = True
        stop_admission()
        return 1
    finally:
        # Transport loss is not permission to replay or abandon an owned child.
        # Explicit owner force cancellation retains formal/source cleanup semantics;
        # no generic timer bypasses those owners with a process-group SIGKILL.
        stop_admission()
        # Keep the child diagnostic/control readers open while owner cancellation
        # executes, so a late progress write cannot abort cleanup with BrokenPipe.
        while children:
            for key, _events in selector.select(0.1):
                if key.data == "wake":
                    try:
                        os.read(wake_read, 4096)
                    except BlockingIOError:
                        pass
                elif isinstance(key.data, tuple):
                    identity, stream = key.data
                    try:
                        part = os.read(key.fd, 16384)
                    except BlockingIOError:
                        continue
                    if not part:
                        selector.unregister(key.fd)
                        os.close(key.fd)
                        children[identity][stream + "_closed"] = True
            for identity, item in list(children.items()):
                if item["status"] is None:
                    waited, status = os.waitpid(item["pid"], os.WNOHANG)
                    if waited:
                        item["status"] = status
                if (item["status"] is not None
                        and item["stderr_closed"] and item["control_closed"]):
                    del children[identity]
        audit.close()
        if not failed:
            restart.save()
        selector.close()
        for descriptor in (wake_read, wake_write):
            os.close(descriptor)
        signal.set_wakeup_fd(previous_wakeup)
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
