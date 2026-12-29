"""Native derived-index connection and ordinary Store dispatch.

The Store owns science, authentication, the writer transaction and commit. This
module loads only an explicitly admitted sealed library, never a test profile or
a compiler. Loading a library is not qualification of its algorithms or limits.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

from .owner_content_index import Posting
from .operation_timing import merge_native_work_counters, operation_timing_stage
from .research_model import deep_thaw

LEGACY_FORMAT_ID = "rhx-temporal-compact-v2"
PREDECESSOR_FORMAT_ID = "rhx-temporal-frontcoded-v3"
# The existing extraction and recovery contracts name this exact v3 encoding.
FORMAT_ID = PREDECESSOR_FORMAT_ID
POSTING_SEGMENT_FORMAT_ID = "rhx-authenticated-posting-segments-v4"
DESCRIPTOR_TAG = "rhx-index-v1"
READER_ADMISSION_SCHEMA = "research_core.native_reader_admission.v1"
PROFILE_READER_ADMISSION_SCHEMA = "research_core.native_reader_admission.v2"
SEGMENT_READER_ADMISSION_SCHEMA = "research_core.native_reader_admission.v3"
_READER_ADMISSION_FIELDS = frozenset({
    "schema", "mode", "producer_native_sha256", "reader_native_sha256", "format_id",
    "projection_digest", "projection_profile_digest", "qualification_sha256",
})
WRITER_ADMISSION_SCHEMA = "research_core.native_writer_admission.v1"
PROFILE_WRITER_ADMISSION_SCHEMA = "research_core.native_writer_admission.v2"
SEGMENT_WRITER_ADMISSION_SCHEMA = "research_core.native_writer_admission.v3"
_WRITER_ADMISSION_FIELDS = frozenset({
    "schema", "mode", "producer_native_sha256", "writer_native_sha256", "format_id",
    "projection_digest", "projection_profile_digest", "qualification_sha256", "target",
})
_WRITER_TARGET_FIELDS = frozenset({
    "workspace_root", "workspace_identity", "database_path", "database_identity",
    "project_id", "root_identity",
})
INSTALLED_COMPATIBILITY_MODE = "format_compatible_read_write"
INSTALLED_PROFILE_UPGRADE_MODE = "profile_upgrade_read_write"
INSTALLED_SEGMENT_UPGRADE_MODE = "posting_segment_upgrade_read_write"
INSTALLED_SEGMENT_COMPATIBLE_MODE = "posting_segment_compatible_read_write"
_INSTALLED_COMPATIBILITY_FIELDS = frozenset({
    "mode", "producer_native_sha256", "format_id", "projection_digest",
    "projection_profile_digest", "qualification_sha256",
})
_PROFILE_UPGRADE_FIELDS = frozenset({"legacy_format_id", "legacy_projection_profile_digest"})
_PREDECESSOR_FIELDS = frozenset({"predecessor_format_id", "predecessor_projection_profile_digest"})
_SEGMENT_ADMISSION_FIELDS = _PROFILE_UPGRADE_FIELDS | _PREDECESSOR_FIELDS | {"predecessor_native_sha256"}


@dataclass(frozen=True, slots=True)
class InstalledRuntimeCompatibility:
    """Authenticated release capability, not a Store or Mission write grant."""

    runtime_native_sha256: str
    producer_native_sha256: str
    format_id: str
    projection_digest: str
    projection_profile_digest: str
    qualification_sha256: str


@dataclass(frozen=True, slots=True)
class InstalledRuntimeProfileUpgrade(InstalledRuntimeCompatibility):
    """Qualified legacy reader/current writer, not an automatic adoption grant."""

    legacy_format_id: str
    legacy_projection_profile_digest: str


@dataclass(frozen=True, slots=True)
class InstalledPostingSegmentUpgrade(InstalledRuntimeProfileUpgrade):
    predecessor_format_id: str
    predecessor_projection_profile_digest: str
    predecessor_native_sha256: str
    v4_genesis_producer_sha256s: tuple[str, ...] = ()


_INSTALLED_DECLARATIONS = {
    INSTALLED_COMPATIBILITY_MODE: (LEGACY_FORMAT_ID, frozenset(), InstalledRuntimeCompatibility),
    INSTALLED_PROFILE_UPGRADE_MODE: (PREDECESSOR_FORMAT_ID, _PROFILE_UPGRADE_FIELDS, InstalledRuntimeProfileUpgrade),
    INSTALLED_SEGMENT_UPGRADE_MODE: (POSTING_SEGMENT_FORMAT_ID, _SEGMENT_ADMISSION_FIELDS, InstalledPostingSegmentUpgrade),
    INSTALLED_SEGMENT_COMPATIBLE_MODE: (POSTING_SEGMENT_FORMAT_ID,
        _SEGMENT_ADMISSION_FIELDS | {"v4_genesis_producer_sha256s"}, InstalledPostingSegmentUpgrade),
}
_WRITER_DECLARATIONS = {
    WRITER_ADMISSION_SCHEMA: ("derivative_read_write", LEGACY_FORMAT_ID, frozenset()),
    PROFILE_WRITER_ADMISSION_SCHEMA: ("profile_upgrade_derivative_read_write", PREDECESSOR_FORMAT_ID, _PROFILE_UPGRADE_FIELDS),
    SEGMENT_WRITER_ADMISSION_SCHEMA: ("posting_segment_derivative_read_write", POSTING_SEGMENT_FORMAT_ID, _SEGMENT_ADMISSION_FIELDS),
}
_READER_DECLARATIONS = {
    READER_ADMISSION_SCHEMA: ("read_only", LEGACY_FORMAT_ID, frozenset()),
    PROFILE_READER_ADMISSION_SCHEMA: ("profile_upgrade_read_only", PREDECESSOR_FORMAT_ID, _PROFILE_UPGRADE_FIELDS),
    SEGMENT_READER_ADMISSION_SCHEMA: ("posting_segment_read_only", POSTING_SEGMENT_FORMAT_ID, _SEGMENT_ADMISSION_FIELDS),
}

_INSTALLED_RUNTIME_COMPATIBILITY = ContextVar("installed_native_runtime_compatibility", default=None)


def validate_installed_compatibility(value, *, runtime_native_sha256):
    """Validate the closed release declaration; its owner authenticates custody.

    Unlike the staging derivative grant, this is format compatibility across
    ordinary live, snapshot and recovery owners. It grants no target authority.
    The original producer and its construction history remain unchanged.
    """
    from .owner_content_projection import projection_profile_digest as semantic_projection
    mode = value.get("mode") if isinstance(value, Mapping) else None
    if not isinstance(mode, str) or mode not in _INSTALLED_DECLARATIONS:
        raise ValueError("installed native compatibility mode differs")
    required_format, additional, binding_type = _INSTALLED_DECLARATIONS[mode]
    fields = _INSTALLED_COMPATIBILITY_FIELDS | additional
    if (not isinstance(value, Mapping)
            or set(value) != fields or value["format_id"] != required_format
            or type(runtime_native_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", runtime_native_sha256) is None
            or any(type(value[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
                   for key in ("producer_native_sha256", "projection_digest",
                               "projection_profile_digest", "qualification_sha256"))
            or value["projection_digest"] != semantic_projection()):
        raise ValueError("installed native compatibility identity, format or projection differs")
    if additional:
        _validate_profile_upgrade(value)
    if binding_type is InstalledPostingSegmentUpgrade:
        _validate_segment_predecessor(value, successor_native_sha256=runtime_native_sha256)
    arguments = {key: value[key] for key in fields - {"mode"}}
    if mode == INSTALLED_SEGMENT_COMPATIBLE_MODE:
        origins = value["v4_genesis_producer_sha256s"]
        already_bound = {runtime_native_sha256, value["producer_native_sha256"], value["predecessor_native_sha256"]}
        if (not isinstance(origins, list) or not origins
                or any(type(item) is not str or re.fullmatch(r"[0-9a-f]{64}", item) is None for item in origins)
                or origins != sorted(set(origins)) or not already_bound.isdisjoint(origins)):
            raise ValueError("same-format native package requires distinct exact v4 genesis producers")
        arguments["v4_genesis_producer_sha256s"] = tuple(origins)
    return binding_type(runtime_native_sha256=runtime_native_sha256, **arguments)


@contextmanager
def _installed_compatibility_scope(binding):
    """Entered only after the immutable release owner authenticates its bytes."""
    if binding is not None and type(binding) not in (
            InstalledRuntimeCompatibility, InstalledRuntimeProfileUpgrade, InstalledPostingSegmentUpgrade):
        raise ValueError("installed native compatibility must be an immutable validated binding")
    token = _INSTALLED_RUNTIME_COMPATIBILITY.set(binding)
    try:
        yield
    finally:
        _INSTALLED_RUNTIME_COMPATIBILITY.reset(token)


def _validate_installed_connection(bridge, binding):
    from .owner_content_projection import projection_profile_digest as semantic_projection
    required_format = {InstalledRuntimeCompatibility: LEGACY_FORMAT_ID,
        InstalledRuntimeProfileUpgrade: PREDECESSOR_FORMAT_ID, InstalledPostingSegmentUpgrade: POSTING_SEGMENT_FORMAT_ID}
    if (type(binding) not in required_format
            or binding.runtime_native_sha256 != bridge.library_sha256
            or binding.format_id != required_format[type(binding)]
            or binding.format_id != bridge.format_id
            or binding.projection_digest != semantic_projection()
            or binding.projection_profile_digest != bridge.profile_digest
            or (isinstance(binding, InstalledRuntimeProfileUpgrade) and (binding.legacy_format_id != LEGACY_FORMAT_ID
                or binding.legacy_projection_profile_digest != bridge.legacy_profile_digest))
            or (type(binding) is InstalledPostingSegmentUpgrade
                and (binding.predecessor_format_id != PREDECESSOR_FORMAT_ID
                     or binding.predecessor_projection_profile_digest != bridge.predecessor_profile_digest))):
        raise ValueError("installed native runtime or loaded projection differs")


def _validate_profile_upgrade(value, *, legacy_projection_profile_digest=None):
    if (value.get("legacy_format_id") != LEGACY_FORMAT_ID
            or type(value.get("legacy_projection_profile_digest")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", value["legacy_projection_profile_digest"]) is None
            or value["legacy_projection_profile_digest"] == value["projection_profile_digest"]
            or (legacy_projection_profile_digest is not None
                and value["legacy_projection_profile_digest"] != legacy_projection_profile_digest)):
        raise ValueError("native profile upgrade legacy format or profile differs")


def _validate_segment_predecessor(value, *, successor_native_sha256=None, predecessor_projection_profile_digest=None):
    predecessor = value.get("predecessor_projection_profile_digest")
    if (value.get("predecessor_format_id") != PREDECESSOR_FORMAT_ID
            or type(predecessor) is not str or re.fullmatch(r"[0-9a-f]{64}", predecessor) is None
            or predecessor in (value["legacy_projection_profile_digest"], value["projection_profile_digest"])
            or (predecessor_projection_profile_digest is not None and predecessor != predecessor_projection_profile_digest)):
        raise ValueError("native posting segment predecessor format or profile differs")
    if successor_native_sha256 is not None:
        digest = value.get("predecessor_native_sha256")
        if type(digest) is not str or re.fullmatch(r"[0-9a-f]{64}", digest) is None or digest == successor_native_sha256:
            raise ValueError("native posting segment predecessor library differs")


def is_native_descriptor(value):
    return isinstance(value, Mapping) and value.get("prototype") == DESCRIPTOR_TAG


def validate_descriptor(value, projection_profile_digest=None):
    """Pure envelope validation; profile/cut admission is separately mandatory."""
    if (not isinstance(value, Mapping)
            or set(value) != {"contract_version", "prototype", "projection_profile_digest", "generation", "root_digest"}
            or type(value["contract_version"]) is not int or value["contract_version"] != 1
            or value["prototype"] != DESCRIPTOR_TAG
            or type(value["generation"]) is not int or not 1 <= value["generation"] < 2**64
            or any(type(value[name]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[name]) is None
                   for name in ("projection_profile_digest", "root_digest"))
            or (projection_profile_digest is not None
                and value["projection_profile_digest"] != projection_profile_digest)):
        raise ValueError("native descriptor shape or projection profile differs")
    return dict(value)


@lru_cache(maxsize=1)
def casefold_configuration():
    """Exact Python casefold table shared only within this process."""
    mappings = []
    for scalar in range(0x110000):
        if 0xD800 <= scalar <= 0xDFFF:
            continue
        character = chr(scalar)
        folded = character.casefold()
        if folded != character:
            mappings.append([scalar, folded])
    return {"unicode_version": unicodedata.unidata_version, "mappings": mappings}


_REQUEST_LIBRARY_ADMISSION = ContextVar("request_native_library_admission", default=None)


@contextmanager
def _request_native_library_admission():
    """Share authenticated immutable bytes only within one owner invocation.

    Every borrower still opens and checks the sealed physical file. No token
    survives the request, crosses a fork, admits another binding, or proves DB
    state, an Epoch, a writer grant, or compatibility by itself.
    """
    token = _REQUEST_LIBRARY_ADMISSION.set((os.getpid(), {}))
    try:
        yield
    finally:
        _REQUEST_LIBRARY_ADMISSION.reset(token)


def admitted_library(*, binding=None):
    """Verify explicit artifact bytes, not mutable source-tree provenance.

    The deployment owner retains and authorizes the immutable binary closure.
    There is no fallback to PATH, a test receipt, a local build or another hash.
    An explicit binding is for a separately admitted connection, not a process
    environment override. It undergoes the same sealed-file/hash checks.
    """
    name, expected = ((os.environ.get("RH_NATIVE_INDEX_LIBRARY"), os.environ.get("RH_NATIVE_INDEX_SHA256"))
                      if binding is None else binding)
    if not name or not expected or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise ValueError("native index requires an explicit library and SHA-256 binding")
    path = Path(name)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("native library is not an absolute ordinary file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_mode & 0o222):
            raise ValueError("native library must be a sealed single-link ordinary file")
        identity = lambda item: (
            item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns,
            item.st_mode, item.st_uid, item.st_gid, item.st_nlink,
        )
        scope = _REQUEST_LIBRARY_ADMISSION.get()
        cache = scope[1] if scope is not None and scope[0] == os.getpid() else None
        key = (str(path), expected)
        reused = cache is not None and cache.get(key) == identity(before)
        if not reused:
            digest = hashlib.sha256()
            while chunk := os.read(descriptor, 1024 * 1024):
                digest.update(chunk)
            if digest.hexdigest() != expected:
                raise ValueError("native library digest differs from its binding")
        after = os.fstat(descriptor)
        if identity(before) != identity(after) or identity(after) != identity(path.lstat()):
            raise ValueError("native library changed during admission")
        if cache is not None:
            cache[key] = identity(after)
    finally:
        os.close(descriptor)
    return path, expected


def _staging_profile_contract(value, *, writer):
    declarations = _WRITER_DECLARATIONS if writer else _READER_DECLARATIONS
    schema = value.get("schema") if isinstance(value, Mapping) else None
    if type(schema) is not str or schema not in declarations:
        raise ValueError("native admission schema differs")
    return declarations[schema]


def validate_reader_admission(value, *, reader_native_sha256, projection_profile_digest=None,
                              legacy_projection_profile_digest=None, predecessor_projection_profile_digest=None, format_id=None):
    """Validate an explicit qualified-reader binding, never infer compatibility.

    Qualification remains the issuing deployment owner's responsibility. Its
    digest names retained evidence; this parser does not manufacture that proof.
    The producer identity continues to belong to the original Store witness.
    """
    from .owner_content_projection import projection_profile_digest as semantic_projection
    mode, required_format, additional = _staging_profile_contract(value, writer=False)
    if (not isinstance(value, Mapping)
            or set(value) != _READER_ADMISSION_FIELDS | additional
            or value["mode"] != mode or value["format_id"] != required_format
            or (format_id is not None and value["format_id"] != format_id)
            or any(type(value[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
                   for key in ("producer_native_sha256", "reader_native_sha256", "projection_digest",
                               "projection_profile_digest", "qualification_sha256"))
            or value["reader_native_sha256"] != reader_native_sha256
            or value["projection_digest"] != semantic_projection()
            or (projection_profile_digest is not None
                and value["projection_profile_digest"] != projection_profile_digest)):
        raise ValueError("native reader admission identity, format, projection or read-only scope differs")
    if additional:
        _validate_profile_upgrade(value, legacy_projection_profile_digest=legacy_projection_profile_digest)
    if required_format == POSTING_SEGMENT_FORMAT_ID:
        _validate_segment_predecessor(value, successor_native_sha256=reader_native_sha256,
            predecessor_projection_profile_digest=predecessor_projection_profile_digest)
    return dict(value)


def admitted_reader(*, reader_native_sha256):
    """Read the optional custodian-issued compatibility record without writes.

    The existing library/hash environment still selects the actual runtime.
    This separate exact-byte binding permits only its qualified read-only use
    against one producer identity, not a new writer or a rewritten provenance.
    """
    name = os.environ.get("RH_NATIVE_INDEX_READER_ADMISSION")
    expected = os.environ.get("RH_NATIVE_INDEX_READER_ADMISSION_SHA256")
    if name is None and expected is None:
        return None
    return validate_reader_admission(_read_admission_record(name, expected, kind="reader"),
                                     reader_native_sha256=reader_native_sha256)


def _admission_custody(path, *, kind):
    """Issuer custody, separately testable from byte and target admission."""
    for current in (path, *path.parents):
        entry = current.lstat()
        if (stat.S_ISLNK(entry.st_mode)
                or getattr(entry, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                or (current != path and not stat.S_ISDIR(entry.st_mode))
                or (os.name == "posix" and (entry.st_uid != 0 or entry.st_mode & 0o022))):
            raise ValueError(f"native {kind} admission custody differs")


def _read_admission_record(name, expected, *, kind):
    from .json_support import canonical_json_bytes, loads_strict_json_object
    if not name or not expected or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise ValueError(f"native {kind} admission requires an explicit file and SHA-256 binding")
    path = Path(name)
    if not path.is_absolute() or path != path.resolve(strict=True):
        raise ValueError(f"native {kind} admission is not a canonical absolute ordinary file")
    _admission_custody(path, kind=kind)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_mode & 0o222
                or not 0 < before.st_size <= 16384):
            raise ValueError(f"native {kind} admission must be a sealed bounded single-link file")
        body = bytearray()
        while chunk := os.read(descriptor, 16385 - len(body)):
            body.extend(chunk)
            if len(body) > 16384:
                raise ValueError(f"native {kind} admission exceeds its size bound")
        after = os.fstat(descriptor)
        identity = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        if identity(before) != identity(after) or identity(after) != identity(path.lstat()):
            raise ValueError(f"native {kind} admission changed during read")
    finally:
        os.close(descriptor)
    _admission_custody(path, kind=kind)
    raw = bytes(body)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"native {kind} admission digest differs from its binding")
    value = loads_strict_json_object(raw)
    if canonical_json_bytes(value) != raw:
        raise ValueError(f"native {kind} admission is not canonical")
    return value


def validate_writer_admission(value, *, writer_native_sha256, projection_profile_digest=None,
                              legacy_projection_profile_digest=None, predecessor_projection_profile_digest=None, format_id=None):
    """An exact qualified runtime on one disposable derivative, not provenance.

    The issuing owner authenticates derivative preparation/history and retained
    recovery coverage before sealing this target binding. Ordinary Store writer
    custody and transactions still govern each operation. Qualification names
    evidence, not a permission to construct or rebind another database.
    """
    from .owner_content_projection import projection_profile_digest as semantic_projection
    mode, required_format, additional = _staging_profile_contract(value, writer=True)
    if (not isinstance(value, Mapping)
            or set(value) != _WRITER_ADMISSION_FIELDS | additional
            or value["mode"] != mode or value["format_id"] != required_format
            or (format_id is not None and value["format_id"] != format_id)
            or any(type(value[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
                   for key in ("producer_native_sha256", "writer_native_sha256", "projection_digest",
                               "projection_profile_digest", "qualification_sha256"))
            or value["writer_native_sha256"] != writer_native_sha256
            or value["projection_digest"] != semantic_projection()
            or (projection_profile_digest is not None
                and value["projection_profile_digest"] != projection_profile_digest)):
        raise ValueError("native writer admission identity, format, projection or derivative scope differs")
    if additional:
        _validate_profile_upgrade(value, legacy_projection_profile_digest=legacy_projection_profile_digest)
    if required_format == POSTING_SEGMENT_FORMAT_ID:
        _validate_segment_predecessor(value, successor_native_sha256=writer_native_sha256,
            predecessor_projection_profile_digest=predecessor_projection_profile_digest)
    target = value["target"]
    if (not isinstance(target, Mapping) or set(target) != _WRITER_TARGET_FIELDS
            or any(type(target[key]) is not str or not target[key] or len(target[key]) > 4096
                   for key in ("workspace_root", "database_path", "project_id", "root_identity"))
            or any(type(target[key]) is not list or len(target[key]) != 2
                   or any(type(number) is not int or number < 0 for number in target[key])
                   for key in ("workspace_identity", "database_identity"))
            or any(not Path(target[key]).is_absolute() for key in ("workspace_root", "database_path"))
            or Path(target["database_path"]) != Path(target["workspace_root"]) / "workspace.sqlite3"):
        raise ValueError("native writer admission requires one exact workspace/database target")
    return {**value, "target": dict(target)}


def admitted_writer(*, writer_native_sha256):
    name = os.environ.get("RH_NATIVE_INDEX_WRITER_ADMISSION")
    expected = os.environ.get("RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256")
    if name is None and expected is None:
        return None
    return validate_writer_admission(_read_admission_record(name, expected, kind="writer"),
                                     writer_native_sha256=writer_native_sha256)


def validate_writer_target(connection, admission):
    from .workspace_paths import WorkspacePaths
    from .workspace_schema import _WorkspaceConnection
    target = admission["target"]
    if not isinstance(connection, _WorkspaceConnection):
        raise ValueError("compatible native writer requires an ordinary Store connection")
    paths = WorkspacePaths.from_root(target["workspace_root"])
    paths.revalidate_physical(require_root=True, require_database=True)
    main = [str(row[2]) for row in connection.execute("PRAGMA database_list") if str(row[1]) == "main"]
    if (paths.root != Path(target["workspace_root"]) or paths.database != Path(target["database_path"])
            or main != [str(paths.database)] or paths.root_identity != target["root_identity"]):
        raise ValueError("native writer admission workspace or connection target differs")
    for path, key in ((paths.root, "workspace_identity"), (paths.database, "database_identity")):
        entry = path.lstat()
        if [entry.st_dev, entry.st_ino] != target[key]:
            raise ValueError("native writer admission target incarnation differs")
    metadata = connection.execute("SELECT project_id,root_identity FROM workspace_metadata WHERE singleton=1").fetchone()
    if metadata is None or tuple(metadata) != (target["project_id"], target["root_identity"]):
        raise ValueError("native writer admission project or root identity differs")


def validate_reader_for_producer(bridge, producer_native_sha256, *, genesis_format_id=None):
    """Keep original construction provenance distinct from current runtime."""
    if type(producer_native_sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", producer_native_sha256) is None:
        raise ValueError("native producer digest is invalid")
    admission = getattr(bridge, "reader_admission", None)
    writer = getattr(bridge, "writer_admission", None)
    installed = getattr(bridge, "installed_compatibility", None)
    if installed is not None:
        if admission is not None or writer is not None:
            raise ValueError("installed native compatibility and staging admissions are mutually exclusive")
        _validate_installed_connection(bridge, installed)
        if producer_native_sha256 in (bridge.library_sha256, installed.producer_native_sha256):
            return
        if (genesis_format_id == POSTING_SEGMENT_FORMAT_ID and type(installed) is InstalledPostingSegmentUpgrade
                and producer_native_sha256 in installed.v4_genesis_producer_sha256s):
            return
        raise ValueError("installed native compatibility producer differs")
    if writer is not None:
        if admission is not None:
            raise ValueError("native reader and writer admissions are mutually exclusive")
        value = validate_writer_admission(writer, writer_native_sha256=bridge.library_sha256,
            projection_profile_digest=bridge.profile_digest, format_id=bridge.format_id,
            legacy_projection_profile_digest=bridge.legacy_profile_digest,
            predecessor_projection_profile_digest=getattr(bridge, "predecessor_profile_digest", None))
        if producer_native_sha256 != value["producer_native_sha256"]:
            raise ValueError("native writer admission producer differs")
        validate_writer_target(bridge.connection, value)
        return
    if admission is None:
        if producer_native_sha256 != bridge.library_sha256:
            raise ValueError("native producer differs from the runtime without compatible-reader admission")
        return
    from .workspace_schema import _is_read_only_workspace_snapshot
    value = validate_reader_admission(admission, reader_native_sha256=bridge.library_sha256,
        projection_profile_digest=bridge.profile_digest, format_id=bridge.format_id,
        legacy_projection_profile_digest=bridge.legacy_profile_digest,
        predecessor_projection_profile_digest=getattr(bridge, "predecessor_profile_digest", None))
    if (producer_native_sha256 != value["producer_native_sha256"]
            or not _is_read_only_workspace_snapshot(bridge.connection)
            or bridge.connection.execute("PRAGMA query_only").fetchone()[0] != 1):
        raise ValueError("native reader admission producer or read-only connection differs")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


_ACTIVE_NATIVE_WORK = ContextVar("native_store_work", default=None)
_NATIVE_WORK_COUNTER_LIMIT = 256 + 2 * (5 + 11) + 2 + 6
_NATIVE_WORK_COUNTER_NAME = re.compile(r"[a-z][a-z0-9_]{0,99}")


def _writer_boundary(bridge, metadata):
    """Private continuity witness from the writer's existing authenticated reads."""
    if type(bridge) is not NativeConnection or metadata is None:
        return None
    try:
        return (bridge.library_sha256, bridge.format_id, bridge.profile_digest, bridge.installed_compatibility,
                bridge.writer_admission and bridge.writer_admission["producer_native_sha256"],
                metadata["project_id"], metadata["root_identity"], metadata["current_writer_epoch"],
                metadata["canonical_authority_digest"], metadata["current_project_commit"],
                metadata["current_root_digest"], metadata["transition_head_digest"])
    except (AttributeError, LookupError, TypeError):
        return None


class NativeStoreWork:
    """Invocation-local diagnostics. No observation authorizes or proves a commit.

    Each connection contributes its cumulative counters once, on actual close.
    A second writer must start at the preceding finalized Store boundary on
    the same producer. Overlap or a missing link invalidates the measurement.
    """
    def __init__(self):
        self.bridge = None
        self._closed = False
        self._successor = None
        # Closed local diagnostic for the staging comparison. Never include
        # exception content, raw labels or this classification on the wire.
        self.close_failure = None
        self.values = {"apply_calls": 0, "successful_finalizations": 0,
                       "stats_snapshots": 0, "observation_errors": 0, "counters": {}}

    def begin_apply(self, bridge, metadata=None):
        if self._closed:
            state = self.values
            if (bridge is self.bridge or state["observation_errors"]
                    or state["apply_calls"] != state["stats_snapshots"]
                    or state["apply_calls"] != state["successful_finalizations"]
                    or state["staged"] or state["connection_in_transaction"]
                    or self._successor is None or self._successor != _writer_boundary(bridge, metadata)):
                state["observation_errors"] += 1
                return
        elif self.bridge is not None and self.bridge is not bridge:
            self.values["observation_errors"] += 1
            return
        self.bridge = bridge
        self._closed = False
        self._successor = None
        self.values["apply_calls"] += 1
        bridge._work_observer = self

    def finalized(self, bridge, metadata=None):
        if self.bridge is bridge and not self._closed:
            self.values["successful_finalizations"] += 1
            self._successor = _writer_boundary(bridge, metadata)

    def closing_connection(self, bridge):
        if bridge is not self.bridge or self._closed:
            return
        self._closed = True
        self.values["stats_snapshots"] += 1
        step = "stats_read"
        try:
            value = bridge.call("rhx_stats")
            step = "stats_shape"
            if (type(value) is not dict or set(value) != {"counters", "staged"}
                    or type(value["staged"]) is not bool or type(value["counters"]) is not dict):
                raise ValueError("invalid native work envelope")
            counters = value["counters"]
            step = "counter_limit"
            if len(counters) > _NATIVE_WORK_COUNTER_LIMIT:
                raise ValueError("native work counter count exceeds limit")
            step = "counter_shape"
            if any(type(key) is not str or _NATIVE_WORK_COUNTER_NAME.fullmatch(key) is None
                   or type(number) is not int or not 0 <= number <= 2**64 - 1
                   for key, number in counters.items()):
                raise ValueError("invalid native work counter")
            step = "connection_state"
            active = int(bridge.connection.in_transaction)
            if self.values["stats_snapshots"] > 1:
                if (active or value["staged"] or self._successor is None
                        or self.values["apply_calls"] != self.values["stats_snapshots"]
                        or self.values["apply_calls"] != self.values["successful_finalizations"]):
                    raise ValueError("incomplete writer sequence")
                step = "counter_merge"
                counters = merge_native_work_counters(self.values["counters"], counters)
            self.values.update(counters=dict(counters), staged=int(value["staged"]),
                               connection_in_transaction=active, at_connection_close=1)
        except Exception:
            self.close_failure = step
            self.values["observation_errors"] += 1

    def snapshot(self):
        result = {key: dict(value) if isinstance(value, dict) else value
                  for key, value in self.values.items()}
        if result["stats_snapshots"] and not self._closed:
            result["observation_errors"] += 1
        if result["observation_errors"]:
            result["counters"] = {}
        return result


@contextmanager
def capture_native_work():
    """Observe the actual writer close after owner COMMIT/ROLLBACK handling."""
    work = NativeStoreWork()
    token = _ACTIVE_NATIVE_WORK.set(work)
    try:
        yield work
    finally:
        _ACTIVE_NATIVE_WORK.reset(token)


def _source(source):
    """Whole-source input for the explicit small import fixture, never save."""
    return {name: deep_thaw(getattr(source, name)) for name in (
        "project_id", "mission_id", "kind", "identity", "revision", "payload_digest",
        "origin_commit", "document", "fields", "source_origin_commit",
        "selected_at_commit", "retired_at_commit", "inventory_metadata")}


def _native_header(source):
    """Transport the authenticated source's scalar selectors, not its bodies.

    The native model owns closed-header validation. Root Capture descriptor
    bytes travel once as the existing root content field; native preparation
    authenticates them and supplies its own descriptor reference.
    """
    variants = sorted(source.fields)
    presence_names = {
        "candidate": ("obligations", "gaps", "objections", "circularity_risks"),
        "context": ("known_omissions",),
    }.get(source.kind, ())
    capture = None
    if source.kind == "capture" and variants == ["root"]:
        capture = {"id": "capture:" + source.identity,
                   "origin_epoch_id": source.document["executive_epoch_id"],
                   "capture_kind": source.document["capture_kind"], "descriptor": None}
    return {
        "qualification": {name: getattr(source, name) for name in (
            "project_id", "mission_id", "kind", "identity", "revision", "payload_digest",
            "origin_commit", "source_origin_commit", "selected_at_commit", "retired_at_commit")},
        "variants": variants,
        "presence": {name: bool(source.document.get(name)) for name in presence_names},
        "capture": capture,
    }


def _apply_delta_stream(call, previous, delta, *, store_cut):
    """Stream one save through the fixed native content protocol.

    ``call(previous, control, chunk)`` owns the SQL bridge. This transport does
    not grant Store authority, commit, finalize, or retry: the caller retains
    its transaction and must roll back and abort after any failure. A null cut
    is passed through only for the native owner's non-temporal fixture lane.
    """
    def send(action, *, chunk=b"", **parameters):
        result = call(previous, {"action": action, **parameters}, chunk)
        if (not isinstance(result, Mapping) or result.get("contract") != "rhx.save-content.v1"
                or type(result.get("done")) is not bool or type(result.get("phase")) is not str
                or (action != "apply_step" and result["done"])):
            raise ValueError("native save content response differs from its contract")
        return result

    def require_phase(result, phase):
        if result["phase"] != phase:
            raise ValueError("native save content phase differs")

    started = send("begin", store_cut=store_cut,
                   pending_capture_projection=delta.pending_capture_projection)
    require_phase(started, "input")
    limit = started.get("max_chunk_bytes")
    if type(limit) is not int or not 4 <= limit <= 65536:
        raise ValueError("native save content chunk limit differs")
    # A Python scalar uses at most four UTF-8 bytes. Slice before encoding so
    # neither a whole field nor a second whole-source JSON graph is allocated.
    characters = limit // 4
    actions = ("removed_current", "removed_retained", "added_current", "added_retained")
    ordinals = {}
    for action in actions:
        for source in getattr(delta, action):
            identity = id(source)
            if identity in ordinals:
                continue
            ordinal = len(ordinals)
            ordinals[identity] = ordinal
            header = _native_header(source)
            require_phase(send("source_begin", source=ordinal, native_header=header), "source")
            for variant in header["variants"]:
                for field, value in sorted(source.fields[variant].items()):
                    require_phase(send("field_begin", variant=variant, field=field), "field")
                    offset = 0
                    for start in range(0, max(len(value), 1), characters):
                        chunk = value[start:start + characters].encode("utf-8", errors="strict")
                        final = start + characters >= len(value)
                        received = send("field_chunk", chunk=chunk, offset=offset, final_chunk=final)
                        offset += len(chunk)
                        require_phase(received, "field_finalize" if final else "field")
                        if (type(received.get("raw_bytes_received")) is not int
                                or received["raw_bytes_received"] != offset
                                or received.get("field_ready") is not False):
                            raise ValueError("native save content byte cursor differs")
                    while True:
                        completed = send("field_step", budget=4096)
                        ready = completed.get("field_ready")
                        if type(ready) is not bool:
                            raise ValueError("native save field completion differs")
                        require_phase(completed, "source" if ready else "field_finalize")
                        if ready:
                            break
            completed = send("source_finish")
            require_phase(completed, "source_ready")
            if (completed.get("source_ready") is not True
                    or type(completed.get("source")) is not int or completed["source"] != ordinal):
                raise ValueError("native save source completion differs")
    # Revisit the existing delta tuples; only scalar object-id -> ordinal state
    # is retained here. Native TEMP owns prepared content and scope actions.
    count = 0
    for action in actions:
        for source in getattr(delta, action):
            accepted = send("scope_action", source=ordinals[id(source)], scope_action=action)
            count += 1
            require_phase(accepted, "actions")
            if type(accepted.get("actions")) is not int or accepted["actions"] != count:
                raise ValueError("native save action cursor differs")
    require_phase(send("finish"), "apply")
    while True:
        completed = send("apply_step", budget=4096)
        require_phase(completed, "complete" if completed["done"] else "apply")
        if completed["done"]:
            return completed["descriptor"]


# Main and TEMP both revisit pages during a streamed v4 save. The matched
# Store replay eliminated measured cache spills at 32 MiB per pager and
# showed no further benefit at 128/64. These are connection-local hints.
# SQLite allocates on demand and may still spill. Never set the persistent
# default_cache_size. None leaves a pager untouched in comparisons.
_SAVE_CACHE_MIB = (32, 32)


def _configure_save_cache(connection):
    if (not connection.in_transaction
            or getattr(connection, "_workspace_read_only_snapshot", False)
            or getattr(connection, "_workspace_authorizer_active", False)):
        return
    for schema, mib in zip(("main", "temp"), _SAVE_CACHE_MIB, strict=True):
        if mib is None:
            continue
        # Positive values count pages. Negative values count KiB. Respect
        # any larger setting already selected on this specific connection.
        target_kib = mib * 1024
        current = connection.execute(f"PRAGMA {schema}.cache_size").fetchone()[0]
        if current < 0:
            current_bytes = -current * 1024
        else:
            page_size = connection.execute(f"PRAGMA {schema}.page_size").fetchone()[0]
            current_bytes = current * page_size
        if current_bytes < target_kib * 1024:
            connection.execute(f"PRAGMA {schema}.cache_size = -{target_kib}")


def _posting(row):
    if row is None:
        return None
    value = row["value"]
    return Posting(tuple(row["key"]), value["reference"], value["payload_digest"],
                   value["origin_commit"], tuple(value["positions"]), value["field_length"],
                   value["source_origin_commit"], value["metadata"])


class NativeConnection:
    """One caller-owned SQLite connection, loaded before its transaction."""

    def __init__(self, connection, *, library_binding=None):
        if connection.in_transaction:
            raise ValueError("native extension must load before the Store transaction")
        self.connection = connection
        library, self.library_sha256 = (admitted_library() if library_binding is None
                                       else admitted_library(binding=library_binding))
        # A separately admitted graph-only connection has its own owner and
        # explicit library binding; it does not inherit ordinary Store admission.
        self.reader_admission = (admitted_reader(reader_native_sha256=self.library_sha256)
                                 if library_binding is None else None)
        self.writer_admission = (admitted_writer(writer_native_sha256=self.library_sha256)
                                 if library_binding is None else None)
        self.installed_compatibility = (_INSTALLED_RUNTIME_COMPATIBILITY.get()
                                       if library_binding is None else None)
        if self.installed_compatibility is not None and (
                self.reader_admission is not None or self.writer_admission is not None):
            raise ValueError("installed native compatibility and staging admissions are mutually exclusive")
        from .workspace_schema import _is_read_only_workspace_snapshot
        self._installed_read_only = (self.installed_compatibility is not None
                                     and _is_read_only_workspace_snapshot(connection))
        if self.installed_compatibility is not None:
            if self.installed_compatibility.runtime_native_sha256 != self.library_sha256:
                raise ValueError("installed native compatibility runtime differs")
            if self._installed_read_only:
                connection.execute("PRAGMA query_only=ON")
        if self.reader_admission is not None and self.writer_admission is not None:
            raise ValueError("native reader and writer admissions are mutually exclusive")
        if self.writer_admission is not None:
            validate_writer_target(connection, self.writer_admission)
        if self.reader_admission is not None:
            from .workspace_schema import _is_read_only_workspace_snapshot
            if not _is_read_only_workspace_snapshot(connection):
                raise ValueError("compatible native reader requires a genuine read-only Store connection")
            connection.execute("PRAGMA query_only=ON")
        connection.enable_load_extension(True)
        try:
            connection.load_extension(str(library))
        finally:
            connection.enable_load_extension(False)
        configured = self.call("rhx_configure", casefold_configuration())
        self.format_id = configured.get("format_id")
        if (configured.get("configured") is not True or configured.get("prototype") != DESCRIPTOR_TAG
                or self.format_id not in (LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID)):
            raise ValueError("native extension configuration differs")
        self.profile_digest = configured["projection_profile_digest"]
        if type(self.profile_digest) is not str or re.fullmatch(r"[0-9a-f]{64}", self.profile_digest) is None:
            raise ValueError("native extension profile digest is invalid")
        self.predecessor_profile_digest = None
        if self.format_id in (PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID):
            segmented = self.format_id == POSTING_SEGMENT_FORMAT_ID
            fields = {"prototype", "configured", "format_id", "projection_profile_digest",
                "legacy_format_id", "legacy_projection_profile_digest", "readable_format_ids", "writable_format_ids"}
            readable = [LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID]
            if segmented:
                fields.update(_PREDECESSOR_FIELDS)
                readable.append(POSTING_SEGMENT_FORMAT_ID)
            if (set(configured) != fields
                    or configured.get("legacy_format_id") != LEGACY_FORMAT_ID
                    or configured.get("readable_format_ids") != readable
                    or configured.get("writable_format_ids") != [self.format_id]):
                raise ValueError("native extension profile capabilities differ")
            self.legacy_profile_digest = configured.get("legacy_projection_profile_digest")
            _validate_profile_upgrade(configured)
            if segmented:
                _validate_segment_predecessor(configured)
                self.predecessor_profile_digest = configured["predecessor_projection_profile_digest"]
            else:
                self.predecessor_profile_digest = self.profile_digest
        else:
            self.legacy_profile_digest = self.profile_digest
        if self.reader_admission is not None:
            validate_reader_admission(self.reader_admission, reader_native_sha256=self.library_sha256,
                projection_profile_digest=self.profile_digest, format_id=self.format_id,
                legacy_projection_profile_digest=self.legacy_profile_digest,
                predecessor_projection_profile_digest=self.predecessor_profile_digest)
        if self.writer_admission is not None:
            validate_writer_admission(self.writer_admission, writer_native_sha256=self.library_sha256,
                projection_profile_digest=self.profile_digest, format_id=self.format_id,
                legacy_projection_profile_digest=self.legacy_profile_digest,
                predecessor_projection_profile_digest=self.predecessor_profile_digest)
        if self.installed_compatibility is not None:
            _validate_installed_connection(self, self.installed_compatibility)

    def call(self, name, *arguments):
        if (self.reader_admission is not None or self._installed_read_only) and name not in {"rhx_configure", "rhx_read", "rhx_stats", "rhx_temporal_guard"}:
            raise ValueError("compatible native reader does not admit native writes")
        arity = {"rhx_configure": 1, "rhx_apply_delta": 2, "rhx_read": 2,
                 "rhx_finalize": 2, "rhx_abort": 0, "rhx_stats": 0,
                 "rhx_temporal_guard": 1, "rhx_seed_normalize": 1, "rhx_profile_adopt": 1}
        if arity.get(name) != len(arguments):
            raise ValueError("unknown native Store operation")
        if name == "rhx_profile_adopt":
            if self.format_id == POSTING_SEGMENT_FORMAT_ID:
                binding = arguments[0]
                if not isinstance(binding, Mapping) or binding.get("operation") != "native_posting_segment_profile_adoption":
                    raise ValueError("native posting segment adoption operation differs")
                qualification = self.profile_adoption_qualification(source_format_id=binding.get("source_format_id"),
                    target_format_id=binding.get("target_format_id"))
                if (binding.get("source_profile_digest") != self.predecessor_profile_digest
                        or binding.get("target_profile_digest") != self.profile_digest):
                    raise ValueError("native posting segment adoption profile digest differs")
            else:
                qualification = self.profile_adoption_qualification()
            if (not isinstance(arguments[0], Mapping)
                    or arguments[0].get("qualification_sha256") != qualification):
                raise ValueError("native profile adoption qualification differs from its admission")
        elif name == "rhx_read":
            self.admitted_profile_digest(arguments[0])
        elif name == "rhx_apply_delta" and arguments[0] is not None:
            self.admitted_profile_digest(arguments[0], for_write=True)
        with operation_timing_stage("native_read") if name == "rhx_read" else nullcontext():
            values = tuple(_json(argument) for argument in arguments)
            row = self.connection.execute(f"SELECT {name}({','.join('?' for _ in values)})", values).fetchone()
            return json.loads(row[0])

    def save_content(self, previous, control, chunk=b""):
        """One closed SQL operation with raw bytes outside its JSON controls."""
        if self.reader_admission is not None or self._installed_read_only:
            raise ValueError("compatible native reader does not admit native writes")
        if previous is not None:
            self.admitted_profile_digest(previous, for_write=True)
        if type(chunk) is not bytes:
            raise ValueError("native save content requires a byte chunk")
        row = self.connection.execute("SELECT rhx_save_content(?,?,?)",
            (_json(previous), _json(control), chunk)).fetchone()
        result = json.loads(row[0])
        # Native begin has validated the predecessor, entered the caller's
        # transaction and opened TEMP. Read-only and malformed requests never
        # select this policy. All change handling stays with the Store owner.
        if (self.format_id == POSTING_SEGMENT_FORMAT_ID and previous is not None
                and type(control) is dict and control.get("action") == "begin"
                and control.get("store_cut") is not None
                and type(result) is dict and result.get("contract") == "rhx.save-content.v1"
                and result.get("phase") == "input" and result.get("done") is False):
            _configure_save_cache(self.connection)
        return result

    def profile_digest_for_format(self, format_id):
        """Exact configured format identity; this does not admit a Store cut."""
        if format_id == self.format_id:
            return self.profile_digest
        if format_id == LEGACY_FORMAT_ID and self.format_id in (PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID):
            self._profile_upgrade_capability()
            return self.legacy_profile_digest
        if format_id == PREDECESSOR_FORMAT_ID and self.format_id == POSTING_SEGMENT_FORMAT_ID:
            self._profile_upgrade_capability()
            return self.predecessor_profile_digest
        raise ValueError("native format is not admitted by the loaded runtime")

    def _profile_upgrade_capability(self):
        """Authenticate the specific runtime's historical profile capability."""
        if self.format_id not in (PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID):
            raise ValueError("native runtime has no profile upgrade capability")
        installed = self.installed_compatibility
        if installed is not None:
            if self.reader_admission is not None or self.writer_admission is not None:
                raise ValueError("installed native compatibility and staging admissions are mutually exclusive")
            expected_type = (InstalledPostingSegmentUpgrade if self.format_id == POSTING_SEGMENT_FORMAT_ID
                             else InstalledRuntimeProfileUpgrade)
            if type(installed) is not expected_type:
                raise ValueError("native profile upgrade requires an explicit qualified capability")
            _validate_installed_connection(self, installed)
            return installed.qualification_sha256
        reader, writer = self.reader_admission, self.writer_admission
        if reader is not None and writer is not None:
            raise ValueError("native reader and writer admissions are mutually exclusive")
        if writer is not None:
            value = validate_writer_admission(writer, writer_native_sha256=self.library_sha256,
                projection_profile_digest=self.profile_digest, format_id=self.format_id,
                legacy_projection_profile_digest=self.legacy_profile_digest,
                predecessor_projection_profile_digest=self.predecessor_profile_digest)
            if value["schema"] in (PROFILE_WRITER_ADMISSION_SCHEMA, SEGMENT_WRITER_ADMISSION_SCHEMA):
                return value["qualification_sha256"]
        elif reader is not None:
            value = validate_reader_admission(reader, reader_native_sha256=self.library_sha256,
                projection_profile_digest=self.profile_digest, format_id=self.format_id,
                legacy_projection_profile_digest=self.legacy_profile_digest,
                predecessor_projection_profile_digest=self.predecessor_profile_digest)
            if value["schema"] in (PROFILE_READER_ADMISSION_SCHEMA, SEGMENT_READER_ADMISSION_SCHEMA):
                return value["qualification_sha256"]
        raise ValueError("native profile upgrade requires an explicit qualified capability")

    def profile_adoption_qualification(self, *, source_format_id=None, target_format_id=None):
        """A prerequisite for the stopped Store owner's explicit adoption only."""
        if self.reader_admission is not None or self._installed_read_only:
            raise ValueError("compatible native reader does not admit native writes")
        if self.format_id == POSTING_SEGMENT_FORMAT_ID or source_format_id is not None or target_format_id is not None:
            expected_source = PREDECESSOR_FORMAT_ID if self.format_id == POSTING_SEGMENT_FORMAT_ID else LEGACY_FORMAT_ID
            if source_format_id != expected_source or target_format_id != self.format_id:
                raise ValueError("native adoption requires the exact predecessor and writable successor")
        qualification = self._profile_upgrade_capability()
        if self.writer_admission is not None:
            validate_writer_target(self.connection, self.writer_admission)
        return qualification

    def admitted_profile_digest(self, descriptor, *, for_write=False):
        descriptor = validate_descriptor(descriptor)
        selected = descriptor["projection_profile_digest"]
        if selected == self.profile_digest:
            return selected
        if not for_write and self.format_id in (PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID):
            if selected == self.legacy_profile_digest or (
                    self.format_id == POSTING_SEGMENT_FORMAT_ID and selected == self.predecessor_profile_digest):
                self._profile_upgrade_capability()
                return selected
        raise ValueError("native descriptor profile requires explicit adoption before writes"
                         if for_write else "native descriptor profile is not admitted")

    def _checkpoint_call(self, name, *arguments):
        """Closed typed FD transport; source remains read-only throughout.

        The checkpoint owner admits and exclusively retains both unpublished
        files. Reader compatibility is not a grant to create or publish them.
        No destination name, SQL, handle or transaction control crosses here.
        """
        arity = {"rhx_checkpoint_backup_begin": 6, "rhx_checkpoint_backup_step": 1,
                 "rhx_checkpoint_backup_finish": 0, "rhx_checkpoint_backup_abort": 0}
        if (arity.get(name) != len(arguments)
                or any(type(value) is not int or not 0 <= value < 2**63 for value in arguments)):
            raise ValueError("invalid native checkpoint operation or integer binding")
        cursor = self.connection.execute(
            f"SELECT {name}({','.join('?' for _ in arguments)})", arguments)
        try:
            row = cursor.fetchone()
            if row is None or type(row[0]) is not str:
                raise ValueError("native checkpoint did not return its state")
            value = json.loads(row[0])
            if type(value) is not dict:
                raise ValueError("native checkpoint returned an invalid state")
            return value
        finally:
            cursor.close()

    def checkpoint_backup_begin(self, fd, digest_fd, expected_device, expected_inode,
                                expected_digest_device, expected_digest_inode):
        """Begin from this connection's already-pinned explicit main READ txn.

        Both FDs must name distinct, empty, single-link, writable regular files.
        Native duplicates then validates them, without reopening either path.
        The caller must not write, roll back/re-BEGIN, or close the source while
        active, and must always finish/abort before releasing its connection.
        Witness scratch has no crash-resume or publication authority.
        """
        result = self._checkpoint_call("rhx_checkpoint_backup_begin", fd, digest_fd,
            expected_device, expected_inode, expected_digest_device, expected_digest_inode)
        if (set(result) != {"active", "done"} or result["active"] is not True
                or result["done"] is not False):
            raise ValueError("native checkpoint begin state differs")
        return result

    def checkpoint_backup_step(self, pages):
        """Copy a positive bounded page batch; this is not a wall-time bound."""
        if type(pages) is not int or not 1 <= pages <= 65536:
            raise ValueError("native checkpoint page batch must be between 1 and 65536")
        result = self._checkpoint_call("rhx_checkpoint_backup_step", pages)
        if (set(result) != {"done", "remaining", "pagecount"} or type(result["done"]) is not bool
                or any(type(result[key]) is not int or result[key] < 0 for key in ("remaining", "pagecount"))
                or result["remaining"] > result["pagecount"]
                or (result["done"] and result["remaining"] != 0)):
            raise ValueError("native checkpoint progress state differs")
        return result

    def checkpoint_backup_finish(self):
        """Require DONE, finish, normalize header through witnessed writes, sync.

        Release the source READ transaction immediately after this returns; the
        independent stage/witness scan and publication belong to the caller.
        Each 40-byte witness record is uint64 little-endian block_index+1 then
        SHA-256 of its 4096-byte block (zero padding only beyond final EOF).
        The caller's whole-file hash excludes that padding.
        """
        result = self._checkpoint_call("rhx_checkpoint_backup_finish")
        fields = {"completed", "done", "remaining", "pagecount", "bytes", "block_size",
                  "witness_record_bytes", "block_count", "witness_size", "xwrite_calls",
                  "xwrite_bytes", "stage_pwrite_calls", "digest_pwrite_calls", "digest_pwrite_bytes"}
        if (set(result) != fields or result["completed"] is not True or result["done"] is not True
                or any(type(result[key]) is not int or result[key] < 0
                       for key in fields - {"completed", "done"})
                or result["remaining"] != 0 or result["bytes"] < 100
                or result["block_size"] != 4096 or result["witness_record_bytes"] != 40
                or result["block_count"] != (result["bytes"] + 4095) // 4096
                or result["witness_size"] != result["block_count"] * 40):
            raise ValueError("native checkpoint completion state differs")
        return result

    def checkpoint_backup_abort(self):
        """Idempotently release native state; partial stage remains unpublished.

        Call in finally before closing the source, including on copy failure.
        This neither deletes files nor promises rollback of journal-OFF output.
        """
        result = self._checkpoint_call("rhx_checkpoint_backup_abort")
        if set(result) != {"aborted"} or result["aborted"] is not True:
            raise ValueError("native checkpoint abort state differs")
        return result


def attach(connection):
    """Attach once before BEGIN; lifetime ends with this SQLite connection."""
    bridge = getattr(connection, "_native_store_bridge", None)
    if bridge is None:
        bridge = NativeConnection(connection)
        connection._native_store_bridge = bridge
    return bridge


def bridge_for(connection):
    bridge = getattr(connection, "_native_store_bridge", None)
    if bridge is None or bridge.connection is not connection:
        raise ValueError("native Store connection was not admitted before its transaction")
    return bridge


class NativeIndex:
    supports_historical_current = True

    def __init__(self, bridge, descriptor, *, source_cut=None):
        self.bridge, self.connection = bridge, bridge.connection
        self.profile_digest = NativeConnection.admitted_profile_digest(bridge, descriptor)
        self.descriptor = validate_descriptor(descriptor, self.profile_digest)
        self.source_cut = source_cut
        self._previous = None
        self._store_cuts = None

    @property
    def node_reads(self):
        return self.bridge.call("rhx_stats")["counters"].get("page_loads", 0)

    @property
    def nodes_written(self):
        return self.bridge.call("rhx_stats")["counters"].get("page_writes_staged", 0)

    @contextmanager
    def operation(self):
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            if self._previous is not None and not self.connection.in_transaction:
                try:
                    self.bridge.call("rhx_abort")
                    self._previous = None
                except BaseException:
                    if not failed:
                        raise

    @operation_timing_stage("native_apply")
    def apply_delta(self, delta, *, update_lifetime=True):
        if update_lifetime or not self.connection.in_transaction or delta.pending_capture_projection:
            raise ValueError("native save requires the compound Store transaction and late finalization")
        work = _ACTIVE_NATIVE_WORK.get()
        metadata = self.connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        if work is not None:
            work.begin_apply(self.bridge, metadata)
        pending = self.connection.execute("SELECT * FROM project_commit ORDER BY commit_no DESC LIMIT 1").fetchone()
        if (metadata is None or pending is None or pending["project_id"] != metadata["project_id"]
                or pending["commit_no"] != metadata["current_project_commit"] + 1):
            raise ValueError("native save lacks its exact pending Store cut")
        self._store_cuts = (metadata["project_id"], metadata["current_project_commit"], pending["commit_no"])
        self._previous = self.descriptor
        self.descriptor = validate_descriptor(
            _apply_delta_stream(self.bridge.save_content, self._previous, delta,
                store_cut=dict(zip(("project_id", "previous", "target"), self._store_cuts))),
            self.profile_digest)
        return self.descriptor

    @operation_timing_stage("native_finalize")
    def retire_previous_root(self, previous):
        if self._previous != previous or self._store_cuts is None:
            raise ValueError("native finalization requires the exact operation predecessor")
        project, source, target = self._store_cuts
        metadata = self.connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        journal = self.connection.execute("SELECT owner_content_index_json FROM transition_journal WHERE project_commit_no=?", (target,)).fetchone()
        from .workspace_store import canonical_payload
        if (metadata is None or metadata["project_id"] != project or metadata["current_project_commit"] != target
                or target != source + 1 or journal is None
                or journal[0] != canonical_payload(self.descriptor).text):
            raise ValueError("native finalization preceded exact Store journal/head publication")
        self.bridge.call("rhx_finalize", previous, self.descriptor)
        self._previous = None
        work = getattr(self.bridge, "_work_observer", None)
        if work is not None:
            work.finalized(self.bridge, metadata)

    def _pages(self, request, *, fetch_limit=None):
        while True:
            if fetch_limit is not None:
                demand = fetch_limit()
                if type(demand) is not int or demand < 1:
                    raise ValueError("native fetch demand must be a positive integer")
                request = {**request, "limit": min(128, demand)}
            page = self.bridge.call("rhx_read", self.descriptor, request)
            yield from (self._posting(row) for row in page["items"])
            if not page["has_more"]:
                return
            if not page["items"] or page["next_after"] is None or page["next_after"] == request.get("after"):
                raise ValueError("native continuation failed to advance")
            request = {**request, "after": page["next_after"]}

    def _posting(self, row):
        """Resolve only the native continuations owned by the public Posting.

        Field/source storage is never reassembled here. The public contract
        already returns the complete matched position tuple and Capture selector;
        bounded native pages hydrate those values without exposing physical refs.
        """
        if row is None:
            return None
        value = dict(row["value"])
        value["metadata"] = dict(value["metadata"])
        reference = value["metadata"].get("capture_descriptor")
        if reference is not None:
            if (not isinstance(reference, dict) or reference.get("type") != "json-value-v2"
                    or type(reference.get("utf8_bytes")) is not int or reference["utf8_bytes"] < 1
                    or type(reference.get("sha256")) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", reference["sha256"]) is None):
                raise ValueError("native Capture descriptor reference differs")
            body, offset, digest = bytearray(), 0, hashlib.sha256()
            while True:
                page = self.bridge.call("rhx_read", self.descriptor,
                    {"op": "json_value", "reference": reference, "offset": offset, "limit_bytes": 65536})
                raw = bytes.fromhex(page["body_hex"])
                if (page["offset"] != offset or page["total_bytes"] != reference["utf8_bytes"]
                        or page["sha256"] != reference["sha256"] or not 1 <= len(raw) <= 65536
                        or offset + len(raw) > reference["utf8_bytes"]):
                    raise ValueError("native Capture descriptor page differs")
                body.extend(raw)
                digest.update(raw)
                offset += len(raw)
                more = offset < reference["utf8_bytes"]
                if page["has_more"] is not more or page["next_offset"] != (offset if more else None):
                    raise ValueError("native Capture descriptor cursor differs")
                if not more:
                    break
            if digest.hexdigest() != reference["sha256"]:
                raise ValueError("native Capture descriptor commitment differs")
            from .json_support import loads_strict_json_object
            value["metadata"]["capture_descriptor"] = loads_strict_json_object(body.decode("utf-8", errors="strict"))
        return self._finish_posting(row, value)

    def _finish_posting(self, row, value):
        continuation = row.get("native_positions")
        if continuation is not None:
            if (not isinstance(continuation, dict) or set(continuation) != {"source", "field", "query", "after"}
                    or type(continuation["source"]) is not str or re.fullmatch(r"[0-9a-f]{64}", continuation["source"]) is None
                    or type(continuation["field"]) is not str or not continuation["field"]
                    or type(continuation["query"]) is not str or not continuation["query"]
                    or (continuation["after"] is not None
                        and (type(continuation["after"]) is not int or continuation["after"] < 0))):
                raise ValueError("native positional continuation differs")
            positions = list(value["positions"])
            request = {**continuation, "op": "field_positions"}
            while True:
                page = self.bridge.call("rhx_read", self.descriptor, request)
                prior = positions[-1] if positions else -1
                for position in page["positions"]:
                    if type(position) is not int or not prior < position < value["field_length"]:
                        raise ValueError("native positional page did not advance")
                    positions.append(position)
                    prior = position
                if page["has_more"] is False:
                    break
                after = page["next_after"]
                if (page["has_more"] is not True or type(after) is not int
                        or after < prior or (request["after"] is not None and after <= request["after"])):
                    raise ValueError("native positional cursor did not advance")
                request = {**request, "after": after}
            value["positions"] = positions
        return _posting({"key": row["key"], "value": value})

    def _json_values(self, references):
        """Hydrate a bounded request batch, retaining only one partial value."""
        if not 1 <= len(references) <= 128:
            raise ValueError("native JSON value batch size differs")
        for reference in references:
            if (not isinstance(reference, dict) or reference.get("type") != "json-value-v2"
                    or type(reference.get("utf8_bytes")) is not int or reference["utf8_bytes"] < 1
                    or type(reference.get("sha256")) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", reference["sha256"]) is None):
                raise ValueError("native Capture descriptor reference differs")
        first, offset = 0, 0
        body, digest = bytearray(), hashlib.sha256()
        while first < len(references):
            requests = [{"reference": reference, "offset": offset if number == 0 else 0}
                for number, reference in enumerate(references[first:])]
            page = self.bridge.call("rhx_read", self.descriptor,
                {"op": "json_values", "requests": requests, "max_output_bytes": 1048576})
            if (not isinstance(page, dict) or set(page) != {"items", "next"}
                    or not isinstance(page["items"], list)
                    or not 1 <= len(page["items"]) <= len(requests)):
                raise ValueError("native JSON value batch response differs")
            if len(_json(page).encode("utf-8")) > 1048576:
                raise ValueError("native JSON value batch exceeds its byte budget")
            fragments = []
            expected_next = None
            for number, item in enumerate(page["items"]):
                request = requests[number]
                reference = request["reference"]
                if (not isinstance(item, dict) or set(item) != {
                        "request_index", "offset", "body_hex", "total_bytes", "sha256", "has_more", "next_offset"}
                        or type(item["request_index"]) is not int or item["request_index"] != number
                        or type(item["offset"]) is not int or item["offset"] != request["offset"]
                        or type(item["total_bytes"]) is not int or item["total_bytes"] != reference["utf8_bytes"]
                        or item["sha256"] != reference["sha256"]
                        or type(item["body_hex"]) is not str
                        or not 2 <= len(item["body_hex"]) <= 131072
                        or re.fullmatch(r"(?:[0-9a-f]{2})+", item["body_hex"]) is None):
                    raise ValueError("native JSON value batch item differs")
                raw = bytes.fromhex(item["body_hex"])
                following = item["offset"] + len(raw)
                more = following < reference["utf8_bytes"]
                if (following > reference["utf8_bytes"] or item["has_more"] is not more
                        or (more and (type(item["next_offset"]) is not int or item["next_offset"] != following))
                        or (not more and item["next_offset"] is not None)
                        or (more and number != len(page["items"]) - 1)):
                    raise ValueError("native JSON value batch item cursor differs")
                fragments.append(raw)
                if more:
                    expected_next = {"request_index": number, "offset": following}
                elif number + 1 < len(requests):
                    expected_next = {"request_index": number + 1, "offset": requests[number + 1]["offset"]}
                else:
                    expected_next = None
            cursor = page["next"]
            if (cursor is not None and (not isinstance(cursor, dict)
                    or set(cursor) != {"request_index", "offset"}
                    or type(cursor["request_index"]) is not int or type(cursor["offset"]) is not int)):
                raise ValueError("native JSON value batch cursor differs")
            if cursor != expected_next:
                raise ValueError("native JSON value batch cursor differs")
            for item, raw in zip(page["items"], fragments):
                body.extend(raw)
                digest.update(raw)
                offset += len(raw)
                if item["has_more"]:
                    continue
                if digest.hexdigest() != references[first]["sha256"]:
                    raise ValueError("native Capture descriptor commitment differs")
                from .json_support import loads_strict_json_object
                value = loads_strict_json_object(body.decode("utf-8", errors="strict"))
                first += 1
                offset = 0
                body, digest = bytearray(), hashlib.sha256()
                yield value

    def capture_descriptor_postings(self, directory, *, after=None, fetch_limit=None):
        """Batch only selected Capture descriptors inside one bounded index page."""
        request = {"op": "postings", "directory": list(directory), "after": after, "reverse": False, "limit": 128}
        if self.source_cut is not None and directory[0] == "owner_inventory" and directory[3] == "current_at_cut":
            request = {"op": "inventory_at_cut", "directory": list(directory), "cut": self.source_cut,
                "after": after, "limit": 128}
        while True:
            if fetch_limit is not None:
                demand = fetch_limit()
                if type(demand) is not int or demand < 1:
                    raise ValueError("native fetch demand must be a positive integer")
                request = {**request, "limit": min(128, demand)}
            page = self.bridge.call("rhx_read", self.descriptor, request)
            if (not isinstance(page["items"], list) or len(page["items"]) > request["limit"]
                    or type(page["has_more"]) is not bool):
                raise ValueError("native Capture descriptor page differs")
            references = [row["value"]["metadata"]["capture_descriptor"] for row in page["items"]
                if row["value"]["metadata"].get("capture_descriptor") is not None]
            values = self._json_values(references) if references else iter(())
            for row in page["items"]:
                value = dict(row["value"])
                value["metadata"] = dict(value["metadata"])
                if value["metadata"].get("capture_descriptor") is not None:
                    value["metadata"]["capture_descriptor"] = next(values)
                yield self._finish_posting(row, value)
            if not page["has_more"]:
                return
            if not page["items"] or page["next_after"] is None or page["next_after"] == request.get("after"):
                raise ValueError("native continuation failed to advance")
            request = {**request, "after": page["next_after"]}

    def postings(self, directory, *, after=None, reverse=False):
        request = {"op": "postings", "directory": list(directory), "after": after, "reverse": reverse, "limit": 128}
        if self.source_cut is not None and directory[0] == "owner_inventory" and directory[3] == "current_at_cut":
            if reverse:
                raise ValueError("temporal candidate iteration is forward-only")
            request = {"op": "inventory_at_cut", "directory": list(directory), "cut": self.source_cut, "after": after, "limit": 128}
        return self._pages(request)

    def posting(self, directory, key):
        if self.source_cut is not None and directory[0] == "owner_inventory" and directory[3] == "current_at_cut":
            directory = (*directory[:3], "retained_history", *directory[4:])
        return self._posting(self.bridge.call("rhx_read", self.descriptor, {"op": "posting", "directory": list(directory), "key": list(key)})["item"])

    def posting_at_or_before(self, directory, key):
        return self._posting(self.bridge.call("rhx_read", self.descriptor, {"op": "posting_at_or_before", "directory": list(directory), "key": list(key)})["item"])

    def search_field(self, *, directory_prefix, query, after=None, origin_commit_at_most=None,
                     fetch_limit=None):
        if origin_commit_at_most is None:
            raise ValueError("native lexical read requires an exact Store cut")
        temporal = self.source_cut is not None and directory_prefix[3] == "current_at_cut"
        if temporal and self.source_cut != origin_commit_at_most:
            raise ValueError("native temporal query changed its source cut")
        return self._pages({"op": "search_field_at_cut" if temporal else "search_field",
            "directory_prefix": list(directory_prefix), "query": query, "after": after,
            "origin_commit_at_most": origin_commit_at_most, "limit": 128}, fetch_limit=fetch_limit)

    def audit_sources(self, sources):
        from .retained_rebuild_verify import VerificationError, audit_sources
        from .workspace_store import WorkspaceIntegrityError
        try:
            return audit_sources(self, sources, workspace_connection=self.connection)
        except VerificationError as exc:
            raise WorkspaceIntegrityError("native owner-content source audit failed: " + str(exc)) from exc

    def audit_structure(self):
        return self.bridge.call("rhx_read", self.descriptor, {"op": "audit_structure"})

    def audit_rows(self, role, *, after=None, limit=128):
        return self.bridge.call("rhx_read", self.descriptor, {"op": "audit_rows", "role": role, "after": after, "limit": limit})

    def audit_blob(self, digest, *, offset=0, limit_bytes=1048576):
        return self.bridge.call("rhx_read", self.descriptor, {"op": "audit_blob", "digest": digest, "offset": offset, "limit_bytes": limit_bytes})

    def audit_json_value(self, reference, *, offset=0, limit_bytes=65536):
        if (not isinstance(reference, Mapping) or reference.get("type") != "json-value-v2"
                or type(offset) is not int or offset < 0
                or type(limit_bytes) is not int or not 1 <= limit_bytes <= 65536):
            raise ValueError("native JSON value audit request differs")
        # Native JsonValueRef owns exact shape/tree authentication. This returns
        # one bounded byte block, not the hydrated public Posting value.
        return self.bridge.call("rhx_read", self.descriptor,
            {"op": "json_value", "reference": dict(reference), "offset": offset, "limit_bytes": limit_bytes})

    def audit_temporal(self, role, *, after=None, limit=128):
        if role not in {"terms", "targets", "fragments"}:
            raise ValueError("unknown native temporal audit role")
        return self.bridge.call("rhx_read", self.descriptor,
            {"op": "audit_temporal_" + role, "after": after, "limit": limit})

    def temporal_info(self):
        return self.bridge.call("rhx_read", self.descriptor, {"op": "temporal_info"})

    def audit_graph_probe(self, request):
        op = request.get("op") if isinstance(request, Mapping) else None
        if op in ("audit_graph_posting_roots", "audit_graph_posting_history"):
            if (self.bridge.format_id != POSTING_SEGMENT_FORMAT_ID
                    or self.descriptor["projection_profile_digest"] != self.bridge.profile_digest):
                raise ValueError("unknown native graph audit operation for this descriptor")
        elif op not in ("audit_graph_roots", "audit_graph_node", "audit_graph_inventory"):
            raise ValueError("unknown native graph audit operation")
        # The native graph owner validates each operation's complete closed
        # request and bounded page limits; no other read operation is admitted.
        return self.bridge.call("rhx_read", self.descriptor, dict(request))

    def audit_content(self, *, source, kind, field=None, after=None, limit_bytes=65536):
        if (type(source) is not str or re.fullmatch(r"[0-9a-f]{64}", source) is None
                or kind not in {"metadata", "fields", "text", "short_grams", "positions",
                                "ordinary_current", "ordinary_retained"}
                or type(limit_bytes) is not int or not 4 <= limit_bytes <= 65536
                or ((kind in {"text", "short_grams", "positions"}) != (field is not None))
                or (field is not None and (type(field) is not str or not field))):
            raise ValueError("native audit content request differs from its closed stream contract")
        return self.bridge.call("rhx_read", self.descriptor,
            {"op": "audit_content", "source": source, "kind": kind, "field": field,
             "after": after, "limit_bytes": limit_bytes})
