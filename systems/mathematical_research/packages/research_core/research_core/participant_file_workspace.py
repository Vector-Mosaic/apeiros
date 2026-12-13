"""File I/O inside the absolute participant workspace selected by the Host on Linux."""

import ctypes
import errno
import hashlib
import os
import re
import secrets
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path


_STAGE_PREFIX = ".participant-file-stage-"
_PROTECTED = {".agents", ".codex", ".git"}
_CHUNK = 1024 * 1024


def validate_relative_path(value: str) -> str:
    if not isinstance(value, str) or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("expected a relative POSIX path")
    value.encode("utf-8", errors="strict")
    if any(part in {"", ".", ".."} or part in _PROTECTED or part.startswith(_STAGE_PREFIX)
           for part in value.split("/")):
        raise ValueError("invalid or protected participant workspace path")
    return value


def validate_file_paths(paths) -> list[str]:
    if not isinstance(paths, (tuple, list)):
        raise ValueError("expected a list of file paths")
    names = [validate_relative_path(path) for path in paths]
    unique = set(names)
    if len(unique) != len(names) or any(str(p) in unique for name in names for p in Path(name).parents):
        raise ValueError("duplicate file path or file/directory collision")
    return names


def _mount(fd):
    # st_dev alone cannot distinguish bind mounts of a directory on the same filesystem.
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise OSError("cannot identify participant workspace mount")


def _on_mount(fd, mount):
    if mount is not None and _mount(fd) != mount:
        raise ValueError("path crosses the participant workspace mount")


@contextmanager
def _directory(parent, parts, mount=None, *, created=None):
    fd = os.dup(parent)
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    try:
        for i, part in enumerate(parts):
            relative = tuple(parts[:i + 1])
            if created is not None and relative not in created:
                os.mkdir(part, 0o700, dir_fd=fd)
                created[relative] = os.stat(part, dir_fd=fd, follow_symlinks=False)
                os.fsync(fd)
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            _on_mount(fd, mount)
            if created is not None and not os.path.samestat(os.fstat(fd), created[relative]):
                raise ValueError("temporary workspace directory changed during publication")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _workspace(workspace_root):
    root = Path(workspace_root)
    if root.anchor != "/" or len(root.parts) < 2 or ".." in root.parts:
        raise ValueError("expected the Host-bound absolute participant workspace")
    first = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        with _directory(first, root.parts[1:]) as workspace:
            yield workspace, _mount(workspace)
    finally:
        os.close(first)


def _copy_file(parent, name, mount, output=None, *, check_prefix=None):
    # First obtain an identity without opening a special device or a FIFO for I/O.
    pin = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        before = os.fstat(pin)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError("expected a single-link regular workspace file")
        _on_mount(pin, mount)
        size = 0
        digest = hashlib.sha256()
        prefix = bytearray()
        with open(f"/proc/self/fd/{pin}", "rb") as handle:
            while chunk := handle.read(min(_CHUNK, before.st_size + 1 - size)):
                size += len(chunk)
                digest.update(chunk)
                if check_prefix is not None and len(prefix) < 4096:
                    prefix.extend(chunk[:4096 - len(prefix)])
                if output is not None:
                    output.write(chunk)
        after = os.fstat(pin)
        if (size != before.st_size or after.st_nlink != 1 or before.st_ctime_ns != after.st_ctime_ns or
                not os.path.samestat(before, os.stat(name, dir_fd=parent, follow_symlinks=False))):
            raise ValueError("workspace file changed during read")
        if check_prefix is not None:
            check_prefix(bytes(prefix))
        return size, digest.hexdigest()
    finally:
        os.close(pin)


@contextmanager
def seal_workspace_files(workspace_root, paths, *, check_prefix=None):
    """Offer the Capture writer immutable temporary inputs without loading a bundle into RAM."""
    names = validate_file_paths(paths)
    result = []
    with tempfile.TemporaryDirectory(prefix="participant-file-capture-") as temporary, _workspace(workspace_root) as (root, mount):
        for index, name in enumerate(names):
            *parents, leaf = name.split("/")
            sealed = Path(temporary, str(index))
            try:
                with _directory(root, parents, mount) as directory, sealed.open("xb") as stream:
                    length, digest = _copy_file(directory, leaf, mount, stream,
                        check_prefix=None if check_prefix is None else lambda prefix: check_prefix(name, prefix))
                    os.fchmod(stream.fileno(), 0o400)
            except FileNotFoundError as exc:
                raise FileNotFoundError(errno.ENOENT, "file missing from participant workspace", name) from exc
            result.append((name, sealed, length, digest))
        yield result


def _rename_new(parent, old_name, new_name):
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(old_name), parent, os.fsencode(new_name), 1) != 0:  # RENAME_NOREPLACE
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), new_name)


class _CaptureOutput:
    """Check the supplied Capture digest before making any received path visible."""
    def __init__(self, stream, length):
        self.stream = stream
        self.digest = hashlib.sha256()
        self.remaining = length

    def write(self, data):
        if len(data) > self.remaining:
            raise ValueError("Capture exceeds its declared file length")
        size = self.stream.write(data)
        self.digest.update(memoryview(data)[:size])
        self.remaining -= size
        return size


def _verify_tree(root, manifest, mount):
    children = {(): set()}
    for name, length, digest, _ in manifest:
        *parents, leaf = name.split("/")
        with _directory(root, parents, mount) as directory:
            if _copy_file(directory, leaf, mount) != (length, digest):
                raise ValueError(f"destination has different contents: {name}")
        parts = (*parents, leaf)
        for i, part in enumerate(parts):
            children.setdefault(parts[:i], set()).add(part)
    for parts, expected in children.items():
        with _directory(root, parts, mount) as directory:
            if set(os.listdir(directory)) != expected:
                raise ValueError("destination has different contents")


def _discard_created(stage, created, mount):
    # A participant may write concurrently. Never recursively delete unknown files
    # or follow a substituted directory while handling a publication failure.
    for path, original in reversed(created.items()):
        try:
            with _directory(stage, path[:-1], mount) as parent:
                if (path[:-1] and not os.path.samestat(os.fstat(parent), created[path[:-1]])):
                    continue
                if os.path.samestat(original, os.stat(path[-1], dir_fd=parent, follow_symlinks=False)):
                    remove = os.rmdir if stat.S_ISDIR(original.st_mode) else os.unlink
                    remove(path[-1], dir_fd=parent)
        except OSError as exc:
            if exc.errno not in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENOTEMPTY}:
                raise


def publish_workspace_files(workspace_root, destination, files) -> None:
    """Publish the complete byte bundle under an existing parent; exact retries succeed."""
    *parents, leaf = validate_relative_path(destination).split("/")
    manifest = list(files)
    validate_file_paths([name for name, _, _, _ in manifest])
    for _, length, digest, copy_to in manifest:
        if (type(length) is not int or length < 0 or not isinstance(digest, str)
                or not re.fullmatch("[0-9a-f]{64}", digest) or not callable(copy_to)):
            raise ValueError("expected an exact file size, SHA256 and content copier")

    with _workspace(workspace_root) as (root, mount), _directory(root, parents, mount) as parent:
        def verify_existing():
            with _directory(parent, [leaf], mount) as existing:
                _verify_tree(existing, manifest, mount)
                if not os.path.samestat(os.fstat(existing), os.stat(leaf, dir_fd=parent, follow_symlinks=False)):
                    raise ValueError("destination changed during verification")
                os.fsync(parent)

        try:
            os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            verify_existing()
            return

        temporary = _STAGE_PREFIX + secrets.token_hex(16)
        os.mkdir(temporary, mode=0o700, dir_fd=parent)
        with _directory(parent, [temporary], mount) as stage:
            created = {}
            published = False
            try:
                for name, length, digest, copy_to in manifest:
                    *dirs, file = name.split("/")
                    with _directory(stage, dirs, mount, created=created) as directory:
                        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                     0o600, dir_fd=directory)
                        with os.fdopen(fd, "wb") as stream:
                            created[(*dirs, file)] = os.fstat(stream.fileno())
                            output = _CaptureOutput(stream, length)
                            copy_to(output)
                            stream.flush()
                            if output.remaining or output.digest.hexdigest() != digest:
                                raise ValueError(f"source has different contents: {name}")
                            os.fsync(stream.fileno())
                        os.fsync(directory)
                os.fsync(stage)
                if not os.path.samestat(os.fstat(stage), os.stat(temporary, dir_fd=parent, follow_symlinks=False)):
                    raise ValueError("temporary workspace directory changed before publication")
                try:
                    _rename_new(parent, temporary, leaf)
                except FileExistsError:
                    verify_existing()
                else:
                    published = True
                    verify_existing()
            finally:
                if not published:
                    _discard_created(stage, created, mount)
                    if not os.listdir(stage):
                        try:
                            if os.path.samestat(os.fstat(stage), os.stat(temporary, dir_fd=parent, follow_symlinks=False)):
                                os.rmdir(temporary, dir_fd=parent)
                        except FileNotFoundError:
                            pass
