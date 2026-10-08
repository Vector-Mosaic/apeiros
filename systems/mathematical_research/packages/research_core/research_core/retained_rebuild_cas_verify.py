"""Independent, retained CAS/fence qualification of a sealed rebuild target.

The caller supplies the already authenticated original BackupManifest, a pinned
completion binding, an immutable target, and a separate writable verifier DB.
Copy receipts are not evidence here. Only the CAS subtree and deletion fence are
covered; scientific rows, native graph closure and target sealing have other
owners. All checkpoint updates belong to the caller's transaction.

Directory enumeration is an explicitly qualified Linux capability, not a scandir prefix
replay. Opaque filesystem cookies are retained with a replay anchor and unchanged
inode metadata. Unsupported filesystems and non-replayable cookies fail closed.
The actual filesystem's stop/reopen behavior must be qualified before a large
run: a bounded syscall buffer does not promise bounded kernel latency.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sqlite3
import stat
import struct
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Mapping

from .evidence_store import DeletionDirective, EvidenceTombstone, cas_relative_path
from .json_support import canonical_json_bytes


class CasVerificationError(ValueError):
    """A safe diagnostic, without source contents or private filenames."""


class CasReadOnlyCustodyError(CasVerificationError):
    """The held object has neither mode nor kernel read-only protection."""

    rebuild_reason = "target_not_readonly"
    rebuild_operation = "cas_custody"


_HEX = re.compile(r"[0-9a-f]{64}\Z")
_PREFIX = re.compile(r"[0-9a-f]{2}\Z")
_LEAF = re.compile(r"[0-9a-f]{62}\Z")
_PAGE = 4096
_MIN_BUDGET = 2 * _PAGE
_VERSION = 1
_CAPABILITY_FIELDS = {"schema", "backend", "fs_type", "fsid_hex", "kernel_release", "source_sha256",
                      "fixture_version", "result", "entries", "pages", "reopen_checks", "result_sha256"}
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS rcv_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL, binding BLOB NOT NULL, state BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rcv_blocked(digest TEXT PRIMARY KEY) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rcv_expected(path TEXT PRIMARY KEY, digest TEXT NOT NULL, length INTEGER NOT NULL, seen INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rcv_expected_seen ON rcv_expected(seen,path)",
    "CREATE TABLE IF NOT EXISTS rcv_directory(path TEXT PRIMARY KEY, pin BLOB NOT NULL, cursor BLOB NOT NULL, done INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rcv_directory_pending ON rcv_directory(done,path)",
    "CREATE TABLE IF NOT EXISTS rcv_file(path TEXT PRIMARY KEY, pin BLOB NOT NULL, digest TEXT NOT NULL, length INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0, hash_state BLOB, done INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rcv_file_pending ON rcv_file(done,path)",
)


def _decode(raw: bytes) -> Any:
    return json.loads(bytes(raw))


def _pin(info: os.stat_result) -> list[int]:
    # JSON preserves unsigned filesystem inode values without SQLite int64 loss.
    return [info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _plain(info: os.stat_result, *, directory: bool, fd: int) -> None:
    right_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not right_type or (not directory and info.st_nlink != 1):
        raise CasVerificationError("target custody is not a sealed plain object")
    if info.st_mode & 0o222:
        # A read-only bind mount does not clear backing inode write bits. Prove
        # effective protection on this exact held object, not its pathname or
        # an ancestor: a nested writable mount must not inherit root approval.
        # This is namespace custody, not durable at-rest sealing against an
        # external writer; coordinator exclusion and all pins still apply.
        probe = getattr(os, "fstatvfs", None)
        readonly = getattr(os, "ST_RDONLY", None)
        if not callable(probe) or type(readonly) is not int or readonly <= 0:
            raise CasReadOnlyCustodyError("target custody has no read-only descriptor proof")
        try:
            flags = probe(fd).f_flag
        except OSError as exc:
            raise CasReadOnlyCustodyError("target custody read-only descriptor proof failed") from exc
        if type(flags) is not int or not flags & readonly:
            raise CasReadOnlyCustodyError("target custody is not read-only")


def validate_filesystem_capability(capability: Mapping[str, Any], expected_sha256: str) -> None:
    """Check a controller-admitted artifact; this does not admit its provenance.

    The privileged controller executes the fixed fixture on its job filesystem,
    authenticates and stores canonical bytes in its immutable capability file,
    and binds that exact file SHA in request.software. Callers must authenticate
    that custody before entering this API. A worker-supplied self-digest alone is
    never an authorization or a filesystem qualification.
    """
    if not isinstance(capability, Mapping) or set(capability) != _CAPABILITY_FIELDS or (
        capability["schema"] != "rh.cas_directory_capability.v1"
        or capability["backend"] != "linux_getdents64_seek_v1"
        or capability["fixture_version"] != 1 or type(capability["fixture_version"]) is not int
        or capability["result"] != "passed" or capability["entries"] != 1024
        or type(capability["entries"]) is not int or type(capability["fs_type"]) is not int
        or type(capability["pages"]) is not int or capability["pages"] < 2
        or type(capability["reopen_checks"]) is not int or capability["reopen_checks"] < 2
        or not isinstance(capability["fsid_hex"], str)
        or re.fullmatch(r"[0-9a-f]{16}", capability["fsid_hex"]) is None
        or not isinstance(capability["kernel_release"], str)
        or re.fullmatch(r"[A-Za-z0-9._+~-]{1,256}", capability["kernel_release"]) is None
        or any(not isinstance(capability[key], str) or not _HEX.fullmatch(capability[key])
               for key in ("source_sha256", "result_sha256"))
    ):
        raise CasVerificationError("CAS namespace has no closed qualified filesystem capability")
    body = {key: value for key, value in capability.items() if key != "result_sha256"}
    if hashlib.sha256(canonical_json_bytes(body)).hexdigest() != capability["result_sha256"] or (
        hashlib.sha256(canonical_json_bytes(capability)).hexdigest() != expected_sha256
    ):
        raise CasVerificationError("filesystem capability differs from its admitted byte binding")


class _LinuxDirectoryPages:
    """Bounded Linux dirent64 transport on the explicitly admitted filesystem.

    Linux by itself does not establish durable cookie semantics: for example,
    OverlayFS per-open caches can change them. The owning staging qualification
    must admit this exact backend/filesystem identity and immutable-tree use.
    Hash cookies are opaque, not monotonically ordered byte offsets.
    A collision that cannot replay the saved anchor is rejected, never skipped.
    """

    def __init__(self, capability: Mapping[str, Any] | None) -> None:
        if sys.platform != "linux" or ctypes.sizeof(ctypes.c_long) != 8:
            raise CasVerificationError("CAS directory continuation requires qualified Linux 64-bit filesystem support")
        self.capability = None if capability is None else dict(capability)
        self.libc = ctypes.CDLL(None, use_errno=True)
        try:
            self.getdents = self.libc.getdents64
        except AttributeError as exc:
            raise CasVerificationError("getdents64 continuation capability is unavailable") from exc
        self.getdents.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
        self.getdents.restype = ctypes.c_ssize_t
        self.libc.fstatfs.argtypes = [ctypes.c_int, ctypes.c_void_p]
        self.libc.fstatfs.restype = ctypes.c_int

    def identity(self, fd: int) -> dict[str, Any]:
        storage = ctypes.create_string_buffer(256)
        if self.libc.fstatfs(fd, storage) != 0:
            raise CasVerificationError("target filesystem identity is unavailable")
        return {"fs_type": ctypes.c_long.from_buffer(storage).value,
                "fsid_hex": storage.raw[56:64].hex()}

    def check(self, fd: int) -> None:
        identity = self.identity(fd)
        if self.capability is None or any(identity[key] != self.capability[key] for key in identity) or (
            os.uname().release != self.capability["kernel_release"]
        ):
            raise CasVerificationError("target filesystem differs from qualified directory capability")

    def read(self, fd: int, cookie: int) -> list[tuple[int, int, bytes]]:
        if os.lseek(fd, cookie, os.SEEK_SET) != cookie:
            raise CasVerificationError("directory continuation cookie cannot be restored")
        buffer = ctypes.create_string_buffer(_PAGE)
        count = self.getdents(fd, buffer, _PAGE)
        if count < 0:
            raise CasVerificationError("directory continuation read failed")
        body, offset, result = buffer.raw[:count], 0, []
        while offset < count:
            if count - offset < 20:
                raise CasVerificationError("invalid directory record extent")
            inode, after, length, _kind = struct.unpack_from("=QqHB", body, offset)
            if length < 20 or offset + length > count or after < 0:
                raise CasVerificationError("invalid directory record framing")
            name, separator, _padding = body[offset + 19:offset + length].partition(b"\0")
            if not separator or not name or b"/" in name:
                raise CasVerificationError("invalid directory record name")
            result.append((inode, after, name))
            offset += length
        return result


def qualify_directory_continuation(fixture_root: str | Path, *, source_sha256: str) -> dict[str, Any]:
    """Exercise fixed literal entries on a supplied empty task-owned directory.

    This bounded controller fixture never reads a protected corpus, traverses a
    preexisting tree, removes files, or admits its own output. It leaves its
    1024 tiny files in ``cookie-fixture-v1`` as owned evidence. The controller
    validates/stores the returned canonical artifact in its root-owned lane.
    It must renew admission after relevant filesystem/kernel/mount changes.
    Passing demonstrates this reopen/coverage case, not large-directory latency
    or workload-scale feasibility. ``source_sha256`` is this module's byte hash.
    """
    if not isinstance(source_sha256, str) or not _HEX.fullmatch(source_sha256) or (
        hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != source_sha256
    ):
        raise CasVerificationError("directory fixture source binding differs")
    pages = _LinuxDirectoryPages(None)
    root = Path(os.path.abspath(fixture_root))
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open(root.anchor, flags)
    try:
        for component in root.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        empty_cookie = 0
        for _ in range(4):
            initial = pages.read(fd, empty_cookie)
            if any(name not in (b".", b"..") for _, _, name in initial):
                raise CasVerificationError("directory fixture requires an empty supplied directory")
            if not initial:
                break
            if initial[-1][1] == empty_cookie:
                raise CasVerificationError("directory fixture cannot establish empty directory")
            empty_cookie = initial[-1][1]
        else:
            raise CasVerificationError("directory fixture cannot establish bounded emptiness")
        identity = pages.identity(fd)
        os.mkdir("cookie-fixture-v1", mode=0o700, dir_fd=fd)
        child = os.open("cookie-fixture-v1", flags, dir_fd=fd)
        try:
            # Long canonical-style names ensure multiple getdents pages.
            names = {f"{number:062x}".encode("ascii") for number in range(1024)}
            for name in sorted(names):
                output = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 0o400, dir_fd=child)
                try:
                    os.write(output, b"rh-cas-directory-fixture-v1\n")
                    os.fsync(output)
                finally:
                    os.close(output)
            os.fsync(child)
            os.fchmod(child, 0o500)
            pin = _pin(os.fstat(child))
        finally:
            os.close(child)
        page_count = reopen_count = 0
        for interrupted in (False, True):
            seen: set[bytes] = set()
            cookie, anchor = 0, None
            for _ in range(2048):  # Fixed fixture, finite failure bound.
                child = os.open("cookie-fixture-v1", flags, dir_fd=fd)
                try:
                    if _pin(os.fstat(child)) != pin or pages.identity(child) != identity:
                        raise CasVerificationError("directory fixture custody changed")
                    if anchor is not None:
                        replay = pages.read(child, anchor[0])
                        if not replay or replay[0] != anchor[1]:
                            raise CasVerificationError("directory fixture anchor replay failed")
                        reopen_count += 1
                    entries = pages.read(child, cookie)
                    page_count += 1
                    if not entries:
                        break
                    # Intentionally leave kernel-buffered entries unread before
                    # close/reopen. A later read must seek the saved d_off.
                    selected = entries[:3] if interrupted else entries
                    before = cookie
                    for inode, after, name in selected:
                        if name not in (b".", b".."):
                            if name not in names or name in seen:
                                raise CasVerificationError("directory fixture coverage differs")
                            seen.add(name)
                        anchor = (before, (inode, after, name))
                        before = after
                    if before == cookie:
                        raise CasVerificationError("directory fixture cookie made no progress")
                    cookie = before
                finally:
                    os.close(child)
            else:
                raise CasVerificationError("directory fixture exceeded its fixed traversal bound")
            if seen != names:
                raise CasVerificationError("directory fixture omitted literal entries")
        body = {"schema": "rh.cas_directory_capability.v1", "backend": "linux_getdents64_seek_v1",
                **identity, "kernel_release": os.uname().release,
                "source_sha256": source_sha256, "fixture_version": 1,
                "result": "passed", "entries": 1024, "pages": page_count, "reopen_checks": reopen_count}
        return body | {"result_sha256": hashlib.sha256(canonical_json_bytes(body)).hexdigest()}
    finally:
        os.close(fd)


def _fence_view(value: Any) -> Any:
    # Constant-size views of canonical recovery records: do not materialize an
    # entire directive digest list or fence just to compare its next byte chunk.
    if isinstance(value, DeletionDirective):
        return {name: getattr(value, name) for name in (
            "directive_id", "authorization_sha256", "reason", "blob_sha256s",
            "evidence_references", "lifecycle")}
    if isinstance(value, EvidenceTombstone):
        return {name: getattr(value, name) for name in (
            "tombstone_id", "evidence_id", "evidence_revision", "directive_id", "reason_sha256")}
    return value


def _json_chunk(root: Any, stack: list[dict[str, Any]], limit: int) -> bytes:
    """Resume canonical JSON from logical paths, including inside long strings."""
    parts, size, actions = [], 0, 0
    while stack and size < limit and actions < 512:
        actions += 1
        frame = stack[-1]
        value = root
        for part in frame["path"]:
            value = _fence_view(value)[part]
        value = _fence_view(value)
        stage = frame.get("stage", 0)
        token = b""
        if isinstance(value, Mapping) or isinstance(value, (tuple, list)):
            mapping = isinstance(value, Mapping)
            keys = sorted(value) if mapping else None
            length = len(keys) if mapping else len(value)
            if stage == 0:
                token = b"{" if mapping else b"["
                frame.update(stage=1, index=0)
            elif frame["index"] == length:
                token = b"}" if mapping else b"]"
                stack.pop()
            elif stage == 1:
                if frame["index"]:
                    token = b","
                frame["stage"] = 2
            elif stage == 2 and mapping:
                token = canonical_json_bytes(keys[frame["index"]]) + b":"
                if len(token) > limit - size:
                    break  # All mapping keys here are fixed, short schema keys.
                frame["stage"] = 3
            else:
                key = keys[frame["index"]] if mapping else frame["index"]
                frame["index"] += 1
                frame["stage"] = 1
                stack.append({"path": frame["path"] + [key]})
        elif isinstance(value, str):
            if stage == 0:
                token = b'"'
                frame.update(stage=1, offset=0)
            elif frame["offset"] == len(value):
                token = b'"'
                stack.pop()
            else:
                chars = min((limit - size) // 6, 512)
                if not chars:
                    break
                start = frame["offset"]
                piece = value[start:start + chars]
                token = canonical_json_bytes(piece)[1:-1]
                frame["offset"] += len(piece)
        else:
            encoded = canonical_json_bytes(value)
            start = frame.get("offset", 0)
            token = encoded[start:start + limit - size]
            frame["offset"] = start + len(token)
            if frame["offset"] == len(encoded):
                stack.pop()
        parts.append(token)
        size += len(token)
    return b"".join(parts)


class CasCoverageVerifier:
    """One transaction-resumable verification of one immutable target.

    ``hash_step(db, state192_or_None, bytes, final)`` returns the canonical
    portable SHA-256 state and optional 32-byte digest. No private hash format
    or source-copy receipt is used. The manifest must already have earned the
    source owner's exact authentication; its construction is not repeated here.
    The caller has already authenticated ``target_root_identity`` against the
    scientific target; this component binds that identity to the exact absolute
    path and sealed filesystem objects, without opening the scientific database.
    The capability payload must come from the controller-admitted immutable file
    whose exact canonical byte SHA is bound by the request, not worker assertions.
    ``initialize`` and ``step`` require a caller-open DB transaction; neither
    commits, installs signal handlers, seals, mutates nor deletes target data.
    Roll back that transaction after a raised verification error.
    """

    def __init__(self, db: sqlite3.Connection, *, binding: Mapping[str, Any],
                 manifest: Any, target_root: str | Path, hash_step: Callable):
        self.db, self.manifest, self.hash_step = db, manifest, hash_step
        self.root = Path(os.path.abspath(target_root))
        required = {"request_sha256", "completion_sha256", "manifest_sha256", "target_root_identity"}
        if set(binding) != required | {"filesystem_capability", "filesystem_capability_sha256"} or any(
            not isinstance(binding[key], str) or not _HEX.fullmatch(binding[key])
            for key in ("request_sha256", "completion_sha256", "manifest_sha256")
        ) or not isinstance(binding["target_root_identity"], str) or not binding["target_root_identity"]:
            raise CasVerificationError("CAS verification identity is incomplete")
        if binding["manifest_sha256"] != manifest.manifest_sha256:
            raise CasVerificationError("original manifest binding differs")
        self.binding = canonical_json_bytes({"claim": dict(binding), "target_path": str(self.root)})
        self.fence = {"automatic_byte_deletion": False, "canonical_effect": "none",
                      "deletion_directives": manifest.deletion_directives,
                      "effect": "retrieval_fence_only", "tombstones": manifest.tombstones}
        validate_filesystem_capability(binding.get("filesystem_capability"), binding.get("filesystem_capability_sha256"))
        if binding["filesystem_capability"]["source_sha256"] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
            raise CasVerificationError("filesystem capability was qualified with different verifier source")
        self.pages = _LinuxDirectoryPages(binding.get("filesystem_capability"))

    def _transaction(self) -> None:
        if not self.db.in_transaction:
            raise CasVerificationError("CAS verification requires the caller transaction")

    @contextmanager
    def _open(self, relative: str = "", *, directory: bool = True):
        # Every component is descriptor-relative and no-follow, including the
        # absolute root's ancestors. The target itself is never opened writable.
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
        fd = os.open(self.root.anchor, flags | os.O_DIRECTORY)
        try:
            pieces = self.root.parts[1:] + tuple(relative.split("/")) if relative else self.root.parts[1:]
            for index, piece in enumerate(pieces):
                is_dir = index < len(pieces) - 1 or directory
                next_fd = os.open(piece, flags | (os.O_DIRECTORY if is_dir else os.O_NONBLOCK), dir_fd=fd)
                os.close(fd)
                fd = next_fd
                if index >= len(self.root.parts) - 2:
                    _plain(os.fstat(fd), directory=is_dir, fd=fd)
            info = os.fstat(fd)
            _plain(info, directory=directory, fd=fd)
            yield fd, _pin(info)
        except OSError as exc:
            raise CasVerificationError("target object cannot be opened under sealed custody") from exc
        finally:
            os.close(fd)

    def initialize(self) -> dict[str, Any]:
        self._transaction()
        # A verifier DB within the target violates the immutable-target model.
        for row in self.db.execute("PRAGMA database_list"):
            if row[2]:
                db_path = Path(row[2])
                if Path(os.path.realpath(db_path)).is_relative_to(self.root) or (
                    not stat.S_ISREG(db_path.lstat().st_mode) or db_path.lstat().st_nlink != 1
                ):
                    raise CasVerificationError("verifier database must be separate and unaliased outside target custody")
        with self._open() as (fd, pin):
            self.pages.check(fd)
        for statement in _SCHEMA:
            self.db.execute(statement)
        row = self.db.execute("SELECT version,binding,state FROM rcv_state WHERE singleton=1").fetchone()
        if row:
            if row[0] != _VERSION or bytes(row[1]) != self.binding:
                raise CasVerificationError("incompatible CAS verification continuation")
            if _decode(row[2])["root_pin"] != pin:
                raise CasVerificationError("target root changed before CAS continuation")
            return self.progress()
        state = {"phase": "directives", "directive": 0, "digest": 0, "inventory": 0,
                 "root_pin": pin, "expected_files": 0, "expected_bytes": 0,
                 "observed_files": 0, "hashed_files": 0, "hashed_bytes": 0,
                 "directories": 0, "directories_done": 0, "units": 0,
                 "fence_offset": 0, "fence_stack": [{"path": []}],
                 "closure_kind": "directory", "closure_path": "", "closure_checked": 0}
        self.db.execute("INSERT INTO rcv_state VALUES(1,?,?,?)", (_VERSION, self.binding, canonical_json_bytes(state)))
        return self.progress()

    def _state(self) -> dict[str, Any]:
        row = self.db.execute("SELECT version,binding,state FROM rcv_state WHERE singleton=1").fetchone()
        if not row or row[0] != _VERSION or bytes(row[1]) != self.binding:
            raise CasVerificationError("CAS verification has no compatible initialization")
        return _decode(row[2])

    def _save(self, state: dict[str, Any]) -> None:
        self.db.execute("UPDATE rcv_state SET state=? WHERE singleton=1", (canonical_json_bytes(state),))

    def progress(self) -> dict[str, Any]:
        state = self._state()
        return {key: state[key] for key in (
            "phase", "expected_files", "expected_bytes", "observed_files", "hashed_files",
            "hashed_bytes", "directories", "directories_done", "units", "fence_offset", "closure_checked")} | {
                "inventory_records_total": len(self.manifest.evidence_inventory),
                "inventory_records_consumed": state["inventory"],
                "directives_total": len(self.manifest.deletion_directives),
                "directives_consumed": state["directive"],
                "current_directive_digests_consumed": state["digest"],
                "current_directive_digests_total": len(self.manifest.deletion_directives[state["directive"]].blob_sha256s)
                if state["directive"] < len(self.manifest.deletion_directives) else 0,
                "fence_observed_bytes_total": state.get("fence_pin", [0] * 5)[4],
                "closure_objects_total": state["directories"] + state["observed_files"],
                "complete_cas": state["phase"] == "complete",
                "namespace_complete": state["phase"] == "complete",
                "canonical_effect": "none"}

    def step(self, budget: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self._transaction()
        budget = {} if budget is None else budget
        max_units, max_bytes = budget.get("max_units", 1), budget.get("max_bytes", 1 << 20)
        if type(max_units) is not int or max_units < 1 or type(max_bytes) is not int or max_bytes < _MIN_BUDGET:
            raise CasVerificationError("CAS budget requires positive units and at least 8192 bytes")
        state, spent = self._state(), 0
        with self._open() as (_, pin):
            if pin != state["root_pin"]:
                raise CasVerificationError("target root changed during CAS qualification")
        for _ in range(max_units):
            stopped = budget.get("stop_requested")
            deadline = budget.get("deadline_monotonic")
            if (stopped is not None and stopped()) or (deadline is not None and time.monotonic() >= deadline):
                break
            if state["phase"] == "complete" or max_bytes - spent < _MIN_BUDGET:
                break
            spent += self._unit(state, min(65536, max_bytes - spent))
            state["units"] += 1
            self._save(state)
        return self.progress() | {"step_bytes": spent}

    def _unit(self, state: dict[str, Any], limit: int) -> int:
        phase = state["phase"]
        if phase == "directives":
            if state["directive"] == len(self.manifest.deletion_directives):
                state["phase"] = "expectations"
            else:
                directive = self.manifest.deletion_directives[state["directive"]]
                if directive.lifecycle == "active" and state["digest"] < len(directive.blob_sha256s):
                    self.db.execute("INSERT OR IGNORE INTO rcv_blocked VALUES(?)", (directive.blob_sha256s[state["digest"]],))
                    state["digest"] += 1
                else:
                    state["directive"] += 1
                    state["digest"] = 0
        elif phase == "expectations":
            if state["inventory"] == len(self.manifest.evidence_inventory):
                state["phase"] = "fence"
            else:
                record = self.manifest.evidence_inventory[state["inventory"]]
                if record.logical_path != cas_relative_path(record.sha256):
                    raise CasVerificationError("manifest CAS path is not canonical")
                if not self.db.execute("SELECT 1 FROM rcv_blocked WHERE digest=?", (record.sha256,)).fetchone():
                    self.db.execute("INSERT INTO rcv_expected(path,digest,length) VALUES(?,?,?)",
                                    (record.logical_path, record.sha256, record.length))
                    state["expected_files"] += 1
                    state["expected_bytes"] += record.length
                state["inventory"] += 1
        elif phase == "fence":
            return self._fence_step(state, limit)
        elif phase == "inventory":
            return self._inventory_step(state)
        elif phase == "hash":
            return self._hash_step(state, limit)
        elif phase == "closure":
            self._closure_step(state)
        else:
            raise CasVerificationError("unknown CAS verification phase")
        return 0

    def _fence_step(self, state: dict[str, Any], limit: int) -> int:
        with self._open("deletion_fence.json", directory=False) as (fd, pin):
            if "fence_pin" not in state:
                state["fence_pin"] = pin
            if pin != state["fence_pin"]:
                raise CasVerificationError("deletion fence changed during verification")
            expected = _json_chunk(self.fence, state["fence_stack"], limit)
            actual = os.pread(fd, len(expected), state["fence_offset"])
            if actual != expected or _pin(os.fstat(fd)) != pin:
                raise CasVerificationError("deletion fence bytes differ from original manifest")
            state["fence_offset"] += len(expected)
            if not state["fence_stack"]:
                if pin[4] != state["fence_offset"]:
                    raise CasVerificationError("deletion fence has an unexpected extent")
                try:
                    with self._open("cas") as (cas_fd, cas_pin):
                        self.pages.check(cas_fd)
                    self._add_directory("cas", cas_pin, state)
                except CasVerificationError as exc:
                    # Empty CAS may have no directory at all. Only ENOENT for
                    # this exact child is allowed, never a broken link/type.
                    with self._open() as (root_fd, _):
                        try:
                            os.stat("cas", dir_fd=root_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            if state["expected_files"]:
                                raise CasVerificationError("expected CAS directory is missing") from exc
                        else:
                            raise exc
                state["phase"] = "inventory"
            return len(expected)

    def _add_directory(self, path: str, pin: list[int], state: dict[str, Any]) -> None:
        try:
            self.db.execute("INSERT INTO rcv_directory(path,pin,cursor) VALUES(?,?,?)",
                            (path, canonical_json_bytes(pin), canonical_json_bytes({"cookie": 0, "anchor": None})))
        except sqlite3.IntegrityError as exc:
            raise CasVerificationError("CAS directory enumeration repeated an entry") from exc
        state["directories"] += 1

    def _inventory_step(self, state: dict[str, Any]) -> int:
        row = self.db.execute("SELECT path,pin,cursor FROM rcv_directory WHERE done=0 ORDER BY path LIMIT 1").fetchone()
        if not row:
            if state["observed_files"] != state["expected_files"] or self.db.execute(
                "SELECT 1 FROM rcv_expected WHERE seen=0 LIMIT 1"
            ).fetchone():
                raise CasVerificationError("CAS inventory is missing expected objects")
            state["phase"] = "hash"
            return 0
        path, saved_pin, cursor = row[0], _decode(row[1]), _decode(row[2])
        with self._open(path) as (fd, pin):
            if pin != saved_pin:
                raise CasVerificationError("CAS directory changed during enumeration")
            self.pages.check(fd)
            anchor = cursor["anchor"]
            if anchor is not None:
                replay = self.pages.read(fd, anchor["before"])
                expected = (anchor["inode"], anchor["after"], bytes.fromhex(anchor["name"]))
                if not replay or replay[0] != expected:
                    raise CasVerificationError("CAS directory cookie cannot replay its exact anchor")
            # read() explicitly seeks again: anchor replay must not discard an
            # unread kernel batch and advance past unseen unexpected objects.
            entries = self.pages.read(fd, cursor["cookie"])
            before = cursor["cookie"]
            for inode, after, raw_name in entries:
                if raw_name not in (b".", b".."):
                    try:
                        name = raw_name.decode("ascii")
                    except UnicodeDecodeError as exc:
                        raise CasVerificationError("unexpected CAS namespace entry") from exc
                    relative = path + "/" + name
                    directory = (path == "cas" and name == "sha256") or (
                        path == "cas/sha256" and _PREFIX.fullmatch(name) is not None)
                    file = len(path.split("/")) == 3 and _LEAF.fullmatch(name) is not None
                    if not directory and not file:
                        raise CasVerificationError("unexpected CAS namespace entry")
                    with self._open(relative, directory=directory) as (_, child_pin):
                        if child_pin[1] != inode or child_pin[0] != pin[0]:
                            raise CasVerificationError("CAS entry is aliased or crossed filesystem custody")
                    if directory:
                        if path == "cas/sha256" and not self.db.execute(
                            "SELECT 1 FROM rcv_expected WHERE path>=? AND path<? LIMIT 1",
                            (relative + "/", relative + "0"),
                        ).fetchone():
                            raise CasVerificationError("CAS contains an unneeded prefix directory")
                        self._add_directory(relative, child_pin, state)
                    else:
                        expected = self.db.execute("SELECT digest,length,seen FROM rcv_expected WHERE path=?", (relative,)).fetchone()
                        if not expected or expected[2]:
                            raise CasVerificationError("CAS contains an extra, blocked or repeated object")
                        if child_pin[4] != expected[1]:
                            raise CasVerificationError("CAS object length differs from original manifest")
                        self.db.execute("INSERT INTO rcv_file(path,pin,digest,length) VALUES(?,?,?,?)",
                                        (relative, canonical_json_bytes(child_pin), expected[0], expected[1]))
                        self.db.execute("UPDATE rcv_expected SET seen=1 WHERE path=?", (relative,))
                        state["observed_files"] += 1
                cursor["anchor"] = {"before": before, "inode": inode, "after": after, "name": raw_name.hex()}
                cursor["cookie"] = after
                before = after
            if _pin(os.fstat(fd)) != pin:
                raise CasVerificationError("CAS directory changed within enumeration page")
            if entries and cursor["cookie"] == _decode(row[2])["cookie"]:
                raise CasVerificationError("CAS directory cookie made no durable progress")
        done = not entries
        self.db.execute("UPDATE rcv_directory SET cursor=?,done=? WHERE path=?",
                        (canonical_json_bytes(cursor), int(done), path))
        state["directories_done"] += int(done)
        return 2 * _PAGE if anchor is not None else _PAGE

    def _hash_step(self, state: dict[str, Any], limit: int) -> int:
        row = self.db.execute("SELECT path,pin,digest,length,offset,hash_state FROM rcv_file WHERE done=0 ORDER BY path LIMIT 1").fetchone()
        if not row:
            state["phase"] = "closure"
            return 0
        path, saved_pin, digest, length, offset, hash_state = row
        with self._open(path, directory=False) as (fd, pin):
            if pin != _decode(saved_pin):
                raise CasVerificationError("CAS object changed before resumed hashing")
            chunk = os.pread(fd, min(limit, length - offset), offset)
            if len(chunk) != min(limit, length - offset) or _pin(os.fstat(fd)) != pin:
                raise CasVerificationError("CAS object changed within hash chunk")
        final = offset + len(chunk) == length
        next_state, result = self.hash_step(self.db, hash_state, chunk, final)
        if not isinstance(next_state, bytes) or len(next_state) != 192 or (
            final and (not isinstance(result, bytes) or result.hex() != digest)
        ) or (not final and result is not None):
            raise CasVerificationError("CAS content hash differs or hash continuation is invalid")
        self.db.execute("UPDATE rcv_file SET offset=?,hash_state=?,done=? WHERE path=?",
                        (offset + len(chunk), next_state, int(final), path))
        state["hashed_files"] += int(final)
        state["hashed_bytes"] += len(chunk)
        return len(chunk)

    def _closure_step(self, state: dict[str, Any]) -> None:
        # Seek, do not COUNT or rescan all earlier rows on every checkpoint.
        table = "rcv_directory" if state["closure_kind"] == "directory" else "rcv_file"
        row = self.db.execute(f"SELECT path,pin FROM {table} WHERE path>? ORDER BY path LIMIT 1",
                              (state["closure_path"],)).fetchone()
        if row:
            with self._open(row[0], directory=state["closure_kind"] == "directory") as (_, pin):
                if pin != _decode(row[1]):
                    raise CasVerificationError("CAS custody changed after content or inventory verification")
            state["closure_path"] = row[0]
            state["closure_checked"] += 1
            return
        if state["closure_kind"] == "directory":
            state.update(closure_kind="file", closure_path="")
            return
        with self._open("deletion_fence.json", directory=False) as (_, pin):
            if pin != state["fence_pin"]:
                raise CasVerificationError("deletion fence changed after comparison")
        if state["hashed_files"] != state["expected_files"] or state["hashed_bytes"] != state["expected_bytes"]:
            raise CasVerificationError("CAS content qualification is incomplete")
        state["phase"] = "complete"
