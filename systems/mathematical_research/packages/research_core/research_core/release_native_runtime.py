"""Select a qualified native runtime from its immutable installed release.

The release publisher owns qualification and includes this bounded descriptor
and the sealed library in the existing authenticated built product. This owner
does not infer compatibility or issue a Store/Mission writer grant. A v2 release
can explicitly declare qualified format-compatible execution while preserving
the database's original producer. V3 explicitly declares a qualified legacy
reader/current writer pair. V4 qualifies historical v2/v3 reads and creation
of v4 postings following an explicit v3 adoption. The release gives genuine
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
COMPATIBLE_SCHEMA = "research_core.release_native_runtime.v2"
PROFILE_UPGRADE_SCHEMA = "research_core.release_native_runtime.v3"
POSTING_SEGMENT_SCHEMA = "research_core.release_native_runtime.v4"
BINDING_NAME = ".vector-mosaic-rh-native-runtime.json"
LIBRARY_NAME = "native/librh_index_engine_prototype.so"
FROZEN_OWNER_SET_NAME = "native/frozen-ordinary-owner-set.json"
_OWNER_PIN = "frozen_ordinary_owner_set_sha256"
_OWNER_ENV = ("RHX_FROZEN_ORDINARY_OWNER_SET_PATH", "RHX_FROZEN_ORDINARY_OWNER_SET_SHA256")
_STAGING_EXPERIMENT_ENV = ("RHX_ORDINARY_IDENTITY_MODE",)
_FIELDS = {"schema", "release_sha", "library", "library_sha256", "qualification_sha256"}
_LIBRARY_ENV = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256")
_ADMISSION_ENV = (
    "RH_NATIVE_INDEX_READER_ADMISSION", "RH_NATIVE_INDEX_READER_ADMISSION_SHA256",
    "RH_NATIVE_INDEX_WRITER_ADMISSION", "RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256",
)


def _identity(value):
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _read_release(root: Path):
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
    capabilities = {COMPATIBLE_SCHEMA: native_store.InstalledRuntimeCompatibility,
        PROFILE_UPGRADE_SCHEMA: native_store.InstalledRuntimeProfileUpgrade,
        POSTING_SEGMENT_SCHEMA: native_store.InstalledPostingSegmentUpgrade}
    schema = value.get("schema")
    compatible = isinstance(schema, str) and schema in capabilities
    fields = _FIELDS | {"compatibility"} if compatible else _FIELDS
    if schema == POSTING_SEGMENT_SCHEMA and _OWNER_PIN in value:
        fields = fields | {_OWNER_PIN}
    if (canonical_json_bytes(value) != bytes(raw)
            or set(value) != fields
            or (not compatible and schema != SCHEMA)
            or value["release_sha"] != root.name
            or value["library"] != LIBRARY_NAME
            or any(type(value[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
                   for key in ("library_sha256", "qualification_sha256"))):
        raise ValueError("native runtime release binding identity or closed shape differs")
    library = root / LIBRARY_NAME
    native_store._admission_custody(library, kind="release runtime")
    native_store.admitted_library(binding=(str(library), value["library_sha256"]))
    compatibility = (native_store.validate_installed_compatibility(value["compatibility"],
        runtime_native_sha256=value["library_sha256"]) if compatible else None)
    if compatible and type(compatibility) is not capabilities[schema]:
        raise ValueError("native runtime release schema and compatibility mode differ")
    if schema == POSTING_SEGMENT_SCHEMA and compatibility.qualification_sha256 != value["qualification_sha256"]:
        raise ValueError("native posting segment runtime and compatibility qualification differ")
    pin = value.get(_OWNER_PIN)
    owner_set = ((str(root / FROZEN_OWNER_SET_NAME), pin)
                 if isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin) else (None, None))
    return (str(library), value["library_sha256"]), compatibility, owner_set


def _read_binding(root: Path):
    selected = _read_release(root)
    return selected[:2] if selected is not None else None


@contextmanager
def _environment_binding(keys, selected):
    def apply(values):
        for key, value in zip(keys, values):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    previous = tuple(os.environ.get(key) for key in keys)
    try:
        apply(selected)
        yield
    finally:
        apply(previous)


@contextmanager
def release_native_environment(root: Path):
    """Fresh byte admission for this dispatch, reused only by its connections."""
    with native_store._request_native_library_admission():
        with _release_native_environment(root):
            yield


@contextmanager
def _release_native_environment(root: Path):
    """Bind only this CLI dispatch; retain explicit uninstalled staging callers.

    No installed version inherits staging's target-bound derivative grants.
    V2 declares legacy format-compatible execution; v3 explicitly qualifies a
    legacy reader and successor writer. Neither adopts a Store. The release owner
    authenticates that declaration, not an ambient process override.
    """
    selected = _read_release(Path(root))
    explicit = tuple(os.environ.get(key) for key in _LIBRARY_ENV)
    if selected is None:
        if any(item is not None for item in explicit):
            native_store.admitted_library(binding=explicit)
        elif any(key in os.environ for key in _ADMISSION_ENV):
            raise ValueError("native compatibility admission has no explicit runtime")
        # An uninstalled dispatch must not inherit a surrounding installed
        # compatibility declaration; its existing explicit staging lane stands.
        # A separately admitted engineering runtime checks root custody and the
        # content pin itself. Installed dispatches select exclusively below.
        with native_store._installed_compatibility_scope(None):
            yield
        return
    selected, compatibility, owner_set = selected
    if any(key in os.environ for key in _ADMISSION_ENV):
        raise ValueError("installed native runtime cannot inherit a staging compatibility admission")
    if any(item is not None for item in explicit) and explicit != selected:
        raise ValueError("explicit native runtime conflicts with the immutable release binding")
    # Comparative replay may opt in explicitly inside a staging dispatch.
    # Never let the caller's environment alter an installed writer's behavior.
    with (_environment_binding(_LIBRARY_ENV, selected), _environment_binding(_OWNER_ENV, owner_set),
          _environment_binding(_STAGING_EXPERIMENT_ENV, (None,)),
          native_store._installed_compatibility_scope(compatibility)):
        yield
