"""Select a qualified native runtime from its immutable installed release.

The release publisher owns qualification and includes this bounded descriptor
and the sealed library in the existing authenticated built product. This owner
does not infer compatibility or issue a reader/writer grant. It gives genuine
Core CLI children the same explicit library binding even when their caller
correctly clears the process environment.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat

from .json_support import canonical_json_bytes, loads_strict_json_object
from . import native_store


SCHEMA = "research_core.release_native_runtime.v1"
BINDING_NAME = ".vector-mosaic-rh-native-runtime.json"
LIBRARY_NAME = "native/librh_index_engine_prototype.so"
_FIELDS = {"schema", "release_sha", "library", "library_sha256", "qualification_sha256"}
_LIBRARY_ENV = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256")
_ADMISSION_ENV = (
    "RH_NATIVE_INDEX_READER_ADMISSION", "RH_NATIVE_INDEX_READER_ADMISSION_SHA256",
    "RH_NATIVE_INDEX_WRITER_ADMISSION", "RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256",
)


def _identity(value):
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _read_binding(root: Path):
    path = root / BINDING_NAME
    if not os.path.lexists(path):
        return None
    if (not root.is_absolute() or root != root.resolve(strict=True)
            or re.fullmatch(r"[0-9a-f]{40}", root.name) is None):
        raise ValueError("native runtime release path differs from its immutable source identity")
    native_store._admission_custody(path, kind="release runtime")
    for directory in (root, root / "native"):
        entry = directory.lstat()
        if not stat.S_ISDIR(entry.st_mode) or entry.st_mode & 0o222:
            raise ValueError("native runtime release directory is not sealed")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_mode & 0o222 or not 0 < before.st_size <= 4096):
            raise ValueError("native runtime release binding is not a sealed bounded ordinary file")
        raw = bytearray()
        while len(raw) <= 4096:
            part = os.read(descriptor, 4097 - len(raw))
            if not part:
                break
            raw.extend(part)
        if (len(raw) > 4096 or _identity(before) != _identity(os.fstat(descriptor))
                or _identity(before) != _identity(path.lstat())):
            raise ValueError("native runtime release binding changed during admission")
    finally:
        os.close(descriptor)
    value = loads_strict_json_object(bytes(raw))
    if (canonical_json_bytes(value) != bytes(raw) or set(value) != _FIELDS
            or value["schema"] != SCHEMA or value["release_sha"] != root.name
            or value["library"] != LIBRARY_NAME
            or any(type(value[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
                   for key in ("library_sha256", "qualification_sha256"))):
        raise ValueError("native runtime release binding identity or closed shape differs")
    library = root / LIBRARY_NAME
    native_store._admission_custody(library, kind="release runtime")
    native_store.admitted_library(binding=(str(library), value["library_sha256"]))
    return str(library), value["library_sha256"]


@contextmanager
def release_native_environment(root: Path):
    """Bind only this CLI dispatch; retain explicit uninstalled staging callers.

    Installed equal-producer operation must not inherit staging's target-bound
    derivative grants. A different future runtime needs its own qualified
    release contract, not an ambient override of this sealed selection.
    """
    selected = _read_binding(Path(root))
    explicit = tuple(os.environ.get(key) for key in _LIBRARY_ENV)
    if selected is None:
        if any(item is not None for item in explicit):
            native_store.admitted_library(binding=explicit)
        elif any(key in os.environ for key in _ADMISSION_ENV):
            raise ValueError("native compatibility admission has no explicit runtime")
        yield
        return
    if any(key in os.environ for key in _ADMISSION_ENV):
        raise ValueError("installed native runtime cannot inherit a staging compatibility admission")
    if any(item is not None for item in explicit) and explicit != selected:
        raise ValueError("explicit native runtime conflicts with the immutable release binding")
    try:
        for key, value in zip(_LIBRARY_ENV, selected):
            os.environ[key] = value
        yield
    finally:
        for key, value in zip(_LIBRARY_ENV, explicit):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
