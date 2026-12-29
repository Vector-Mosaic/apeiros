"""Keep optional, narrowly scoped writer hints across orderly supervisor exits.

The Host's private control directory is the custody boundary. No path, bytes,
decision or proof can be supplied by a scientific request. The digest detects
damage, it does not grant access or certify any identity. Native consumers
bind each candidate to an authenticated role state before taking a shortcut.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat

_NAME = "ordinary-inventory-slots.v1"
# Two roles, two candidate cuts, 16,384 words for members, 7 for coverage,
# 9 for checked descent through a concurrent audit and 4 for the checksum.
_BYTES = 2 * 2 * (16384 + 7 + 9 + 4) * 8
_TAG = b"apeiros.ordinary-candidates.v1\x00"
_MISS = (OSError, AttributeError, TypeError, ValueError, RuntimeError, ctypes.ArgumentError)


def _private(info, mode, kind):
    return (info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == mode
            and stat.S_IFMT(info.st_mode) == kind and (kind == stat.S_IFDIR or info.st_nlink == 1))


@contextmanager
def _directory(runtime):
    if not runtime.is_absolute() or runtime.resolve(strict=True) != runtime:
        raise ValueError("nonphysical control directory")
    fd = os.open(runtime, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not _private(info, 0o700, stat.S_IFDIR) or not os.path.samestat(runtime.lstat(), info):
            raise ValueError("unprotected control directory")
        yield fd
    finally:
        os.close(fd)


def _read(fd, size):
    before = os.stat(_NAME, dir_fd=fd, follow_symlinks=False)
    if not _private(before, 0o600, stat.S_IFREG) or before.st_size != size:
        return None
    handle = os.open(_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        opened = os.fstat(handle)
        if not os.path.samestat(before, opened) or not _private(opened, 0o600, stat.S_IFREG):
            return None
        data = stream.read(size + 1)
        after = os.fstat(handle)
        if (len(data) == size and _private(after, 0o600, stat.S_IFREG)
                and before.st_ctime_ns == opened.st_ctime_ns == after.st_ctime_ns
                and os.path.samestat(os.stat(_NAME, dir_fd=fd, follow_symlinks=False), after)):
            return data


def _put(fd, data):
    try:
        previous = os.stat(_NAME, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        if not _private(previous, 0o600, stat.S_IFREG):
            return False
    tmp = f".{_NAME}-{os.urandom(16).hex()}"
    descriptor = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(descriptor, "wb") as out:
            info = os.fstat(descriptor)
            if not _private(info, 0o600, stat.S_IFREG) or out.write(data) != len(data):
                return False
        if not os.path.samestat(info, os.stat(tmp, dir_fd=fd, follow_symlinks=False)):
            return False
        # This cache may disappear on a crash. The scientific WAL is separate.
        os.replace(tmp, _NAME, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        return True
    finally:
        if tmp is not None:
            os.unlink(tmp, dir_fd=fd)


def _scope(workspace, project, mission, release):
    from .native_store import InstalledPostingSegmentUpgrade
    from .release_native_runtime import _read_release

    selection = _read_release(release)
    if selection is None or type(selection[1]) is not InstalledPostingSegmentUpgrade or not selection[2][1]:
        return None
    if not workspace.is_absolute() or workspace.resolve(strict=True) != workspace:
        return None
    info = workspace.lstat()
    if not stat.S_ISDIR(info.st_mode):
        return None
    binding = (str(workspace), info.st_dev, info.st_ino, project, mission, selection[0][1], selection[2][1])
    return _TAG + hashlib.sha256(json.dumps(binding, separators=(",", ":")).encode("ascii")).digest()


class RestartInventory:
    def __init__(self, handle, workspace, project, mission, runtime, release):
        self._handle, self._pid = handle, os.getpid()
        self._binding = (Path(workspace), project, mission, Path(release))
        self._runtime = Path(runtime)
        self._prefix = None
        self._opened = False

    def _transfer(self, operation, buffer):
        operation.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        operation.restype = ctypes.c_int
        return operation(buffer, _BYTES) == 1

    def restore(self):
        if self._opened or self._handle is None or self._pid != os.getpid():
            return False
        self._opened = True
        try:
            prefix = self._prefix = _scope(*self._binding)
            if prefix is None:
                return False
            with _directory(self._runtime) as fd:
                record = _read(fd, len(prefix) + _BYTES + 32)
            if (record is None or not record.startswith(prefix)
                    or hashlib.sha256(record[:-32]).digest() != record[-32:]):
                return False
            image = ctypes.create_string_buffer(record[len(prefix):-32], _BYTES)
            return self._transfer(self._handle.rhx_adopt_ordinary_slots, image)
        except _MISS:
            return False

    def save(self):
        # Only after the last request child and background audit have exited.
        if self._prefix is None or self._pid != os.getpid():
            return False
        prefix, self._prefix = self._prefix, None
        try:
            if prefix != _scope(*self._binding):
                return False
            image = ctypes.create_string_buffer(_BYTES)
            if not self._transfer(self._handle.rhx_copy_ordinary_slots, image):
                return False
            data = prefix + image.raw
            with _directory(self._runtime) as fd:
                return _put(fd, data + hashlib.sha256(data).digest())
        except _MISS:
            return False
