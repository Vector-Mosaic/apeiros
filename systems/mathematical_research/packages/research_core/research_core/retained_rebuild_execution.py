"""One custodian-admitted Python repair over unchanged retained build work.

The original request remains the input/native/format binding. A fixed immutable
per-attempt record admits a qualified compatible Python executor at an exact
saved checkpoint. It neither migrates a cursor nor certifies compatibility by
itself: the root custodian supplies the retained qualification evidence. No
source tree, request, checkpoint or receipt is written by this owner.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .retained_rebuild_contract import (
    CONTRACT_VERSION, RECOVERY_VERSION, MAX_REQUEST_BYTES, RebuildContractError,
    request_digest, validate_completion, validate_execution_binding, validate_id,
)
from .retained_rebuild_runtime import ALGORITHM_ID, _plain


_ISSUER = object()
_RELEASE = re.compile(r"[0-9a-f]{40}\Z")


def _fail(message: str, *, checkpoint: bool = False) -> None:
    raise RebuildContractError(message, reason="binding_mismatch",
        operation="retained_checkpoint" if checkpoint else "request_validate")


def _sha(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _identity(entry: os.stat_result) -> list[int]:
    return [entry.st_dev, entry.st_ino]


def _file_identity(entry: os.stat_result) -> tuple[int, ...]:
    return (entry.st_dev, entry.st_ino, entry.st_mode, entry.st_nlink,
            entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)


def _root_directory(path: Path) -> None:
    entry = _plain(path, directory=True)
    if os.name != "posix" or entry.st_uid != 0 or entry.st_mode & 0o022:
        _fail("execution control parent is not root-owned")


def _read_control(path: Path, *, immutable: bool = True, maximum: int = MAX_REQUEST_BYTES):
    before = _plain(path)
    if (os.name != "posix" or before.st_uid != 0
            or before.st_mode & (0o222 if immutable else 0o022)
            or not 0 < before.st_size <= maximum):
        _fail("execution control custody differs")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if _file_identity(os.fstat(descriptor)) != _file_identity(before):
            _fail("execution control changed at open")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(maximum + 1)
        if (len(raw) != before.st_size
                or _file_identity(os.fstat(descriptor)) != _file_identity(before)
                or _file_identity(_plain(path)) != _file_identity(before)):
            _fail("execution control changed during read")
    finally:
        os.close(descriptor)
    return loads_strict_json_object(raw), hashlib.sha256(raw).hexdigest()


def _prepared_tree() -> Path | None:
    # Ordinary source-tree API/fixtures are not claimed to be a prepared release.
    # A real prepared entry cannot opt out merely by omitting its receipt argv.
    tree = Path(__file__).absolute().parents[5]
    if tree.name != "tree":
        return None
    if _RELEASE.fullmatch(tree.parent.name) is None:
        _fail("prepared executor has an invalid release path")
    return tree


def require_execution_binding(request, binding_path: Path | None) -> Path | None:
    tree = _prepared_tree()
    if tree is not None and tree.parent.name != request["software"]["release_sha"] and binding_path is None:
        _fail("changed prepared Python requires an execution binding")
    if binding_path is not None and tree is None:
        _fail("repair execution requires an immutable prepared tree")
    return tree


def _bind_request(binding, request) -> None:
    if (binding["job_id"] != request["job_id"] or binding["request_sha256"] != request_digest(request)
            or binding["original_release_sha"] != request["software"]["release_sha"]):
        _fail("execution names another immutable request")
    compatible = binding["compatibility"]
    for name in ("native_sha256", "format_id", "algorithm_id", "projection_digest", "filesystem_capability_sha256"):
        if compatible[name] != request["software"][name]:
            _fail("repair changes a bound native, format or scientific input")


def _read_binding(request, request_path: Path, job_root: Path, attempt_id: str, binding_path: Path):
    validate_id(attempt_id, "execution attempt")
    expected = job_root.parent / "executions" / (attempt_id + ".json")
    if (not job_root.is_absolute() or job_root.name != "state" or job_root.parent.name != request["job_id"]
            or request_path != job_root.parent / "request.json" or binding_path != expected):
        _fail("execution escaped its fixed retained job")
    for path in (job_root.parent, expected.parent):
        _root_directory(path)
    frozen_request, _ = _read_control(request_path)
    if frozen_request != request:
        _fail("execution request changed during admission")
    value, digest = _read_control(expected)
    binding = validate_execution_binding(value)
    if binding["attempt_id"] != attempt_id or _sha(binding) != digest:
        _fail("execution record is not its exact canonical attempt")
    _bind_request(binding, request)
    return binding, digest


def _admit_software(tree: Path, binding) -> None:
    from .native_store import FORMAT_ID, LEGACY_FORMAT_ID
    from .owner_content_projection import projection_profile_digest

    executor, compatible = binding["executor"], binding["compatibility"]
    if tree.parent.name != executor["release_sha"]:
        _fail("execution source differs from its prepared release")
    _root_directory(tree.parent)
    _root_directory(tree)
    # Fixed source ancestors and files must stay in the same protected closure;
    # no archive-wide rehash or mutable sibling module selector is introduced.
    module = Path(__file__).absolute()
    for path in module.parents:
        _root_directory(path)
        if path == tree:
            break
    for path in (module, module.with_name("retained_rebuild_contract.py")):
        entry = _plain(path)
        if os.name != "posix" or entry.st_uid != 0 or entry.st_mode & 0o022:
            _fail("execution source is writable outside its custodian")
    software, digest = _read_control(tree.parent / "software.json", immutable=False, maximum=256 * 1024)
    capabilities = software.get("capabilities")
    if (software.get("schema") != "wc.rh_staging_retained_rebuild_software.v1"
            or software.get("status") != "prepared"
            or software.get("release_sha") != executor["release_sha"]
            or digest != executor["software_receipt_sha256"]
            or software.get("contract_sha256") != executor["contract_sha256"]
            or software.get("native_sha256") != compatible["native_sha256"]
            or software.get("filesystem_capability_sha256") != compatible["filesystem_capability_sha256"]
            or not isinstance(capabilities, Mapping)
            or hashlib.sha256(module.with_name("retained_rebuild_contract.py").read_bytes()).hexdigest()
                != executor["contract_sha256"]):
        _fail("executor differs from its admitted prepared software")
    current = {"contract_version": CONTRACT_VERSION, "recovery_version": RECOVERY_VERSION,
        "algorithm_id": ALGORITHM_ID, "projection_digest": projection_profile_digest()}
    if any(compatible[name] != expected or type(capabilities.get(name)) is not type(expected)
           or capabilities.get(name) != expected for name, expected in current.items()):
        _fail("executor cannot reopen the admitted checkpoint contract")
    selected = compatible["format_id"]
    default_format = capabilities.get("format_id")
    formats = capabilities.get("construction_format_ids", [default_format])
    allowed = ([LEGACY_FORMAT_ID],) if default_format == LEGACY_FORMAT_ID else (
        [FORMAT_ID], [LEGACY_FORMAT_ID, FORMAT_ID]) if default_format == FORMAT_ID else ()
    # This is Python protocol support, not permission to change the loaded
    # native library. Its SHA remains exact above; open_target also binds the
    # requested format to the actual runtime before a construction transaction.
    if formats not in allowed or selected not in formats:
        _fail("executor cannot construct the admitted format")


def _bind_target(job_root: Path, binding) -> None:
    for name, path, directory in (
        ("state_identity", job_root, True), ("workspace_identity", job_root / "workspace", True),
        ("database_identity", job_root / "workspace" / "workspace.sqlite3", False),
    ):
        if _identity(_plain(path, directory=directory)) != binding["target"][name]:
            _fail("execution target incarnation differs", checkpoint=True)


@dataclass(frozen=True)
class PreparedExecution:
    binding: dict[str, Any]
    binding_sha256: str
    job_root: Path
    _issuer: object


@dataclass(frozen=True)
class _AdmittedExecution:
    prepared: PreparedExecution
    job: Any
    _issuer: object


def prepare_execution(request, request_path: Path, job_root: Path, attempt_id: str,
                      action: str, binding_path: Path | None) -> PreparedExecution | None:
    """Read custody/source admission under the existing attempt lease."""
    tree = require_execution_binding(request, binding_path)
    if binding_path is None:
        return None
    binding, digest = _read_binding(request, request_path, job_root, attempt_id, binding_path)
    if binding["action"] != action:
        _fail("execution names another action")
    assert tree is not None
    _admit_software(tree, binding)
    _bind_target(job_root, binding)
    return PreparedExecution(binding, digest, job_root, _ISSUER)


def bind_execution(job, layout, prepared: PreparedExecution | None) -> None:
    """Bind pristine durable saved state before the first progress/build effect."""
    if prepared is None:
        return
    if type(prepared) is not PreparedExecution or prepared._issuer is not _ISSUER:
        _fail("execution was not admitted by its source owner")
    binding = prepared.binding
    if _sha(binding) != prepared.binding_sha256:
        _fail("admitted execution record was changed")
    if (prepared.job_root != layout.root or job.job_root != layout.root
            or binding["attempt_id"] != job.attempt_id or binding["action"] != job.action):
        _fail("admitted execution moved to another attempt")
    _bind_request(binding, job.request)
    _bind_target(layout.root, binding)
    saved = job._load()
    if (saved != job.state or saved["sequence"] != binding["checkpoint"]["sequence"]
            or _sha(saved) != binding["checkpoint"]["state_sha256"]):
        _fail("execution checkpoint changed before admission", checkpoint=True)
    job._retained_execution = _AdmittedExecution(prepared, job, _ISSUER)


def completion_execution(job) -> dict[str, str] | None:
    """Only an actually admitted job may add publishing executor provenance."""
    admitted = getattr(job, "_retained_execution", None)
    if admitted is None:
        require_execution_binding(job.request, None)
        return None
    if (type(admitted) is not _AdmittedExecution or admitted._issuer is not _ISSUER
            or admitted.job is not job):
        _fail("publication has no admitted execution")
    binding = admitted.prepared.binding
    if _sha(binding) != admitted.prepared.binding_sha256:
        _fail("publishing execution record was changed")
    _bind_request(binding, job.request)
    if binding["attempt_id"] != job.attempt_id or binding["action"] != "resume":
        _fail("publication differs from its admitted resume attempt")
    return {"attempt_id": binding["attempt_id"], "release_sha": binding["executor"]["release_sha"],
            "binding_sha256": admitted.prepared.binding_sha256}


def verify_completion_execution(completion, request, job_root: Path) -> None:
    """Later readers retain the original request plus the actual publisher.

    The original admission checkpoint is historical here, not a requirement to
    rewind completed work. A later seal/resume has its own fresh attempt record.
    """
    completion = validate_completion(completion)
    reference = completion.get("execution")
    if reference is None:
        return
    attempt = reference["attempt_id"]
    binding, digest = _read_binding(request, job_root.parent / "request.json", job_root, attempt,
        job_root.parent / "executions" / (attempt + ".json"))
    if (binding["action"] != "resume" or digest != reference["binding_sha256"]
            or binding["executor"]["release_sha"] != reference["release_sha"]
            or completion["job_id"] != binding["job_id"]
            or completion["request_sha256"] != binding["request_sha256"]
            or completion["release_sha"] != binding["original_release_sha"]
            or any(completion[name] != binding["compatibility"][name]
                   for name in ("native_sha256", "format_id", "projection_digest"))):
        _fail("completion publisher differs from its immutable execution")
    _bind_target(job_root, binding)
