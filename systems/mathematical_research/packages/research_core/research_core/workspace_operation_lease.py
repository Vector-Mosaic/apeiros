"""One reusable kernel-backed lease primitive for workspace operations.

The lock file carries safe reconciliation metadata, but its existence is never
authority.  Exclusivity comes from the live descriptor-held kernel lock.  A
``HeldKernelLease`` is therefore usable only while its issuing context remains
entered; a lease id by itself is not proof of ownership.
"""

from __future__ import annotations

import errno
import hashlib
import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_bytes


class KernelLeaseError(RuntimeError):
    """Closed failure while acquiring or validating one kernel lease."""

    def __init__(self, code: str, message: str, *, path: Path) -> None:
        super().__init__(message)
        self.code = code
        self.path = path


@dataclass(slots=True)
class _LeaseState:
    descriptor: int
    device: int
    inode: int
    held: bool = True


_LEASE_ISSUER = object()
_RESERVED_METADATA_KEYS = frozenset(
    {
        "acquired_at",
        "format",
        "lease_id",
        "lifecycle",
        "predecessor_abandoned",
        "predecessor_lease_id",
        "released_at",
    }
)


class HeldKernelLease:
    """Opaque proof that one specific descriptor is still kernel-locked."""

    __slots__ = (
        "_issuer",
        "_lease_id",
        "_path",
        "_prior_abandoned",
        "_scope_sha256",
        "_state",
    )

    def __init__(
        self,
        *,
        path: Path,
        lease_id: str,
        prior_abandoned: bool,
        scope_sha256: str,
        state: _LeaseState,
        issuer: object,
    ) -> None:
        if issuer is not _LEASE_ISSUER:
            raise TypeError("HeldKernelLease values are issued only by acquire_kernel_lease")
        object.__setattr__(self, "_issuer", issuer)
        object.__setattr__(self, "_state", state)
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_lease_id", lease_id)
        object.__setattr__(self, "_prior_abandoned", prior_abandoned)
        object.__setattr__(self, "_scope_sha256", scope_sha256)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def lease_id(self) -> str:
        return self._lease_id

    @property
    def prior_abandoned(self) -> bool:
        return self._prior_abandoned

    @property
    def scope_sha256(self) -> str:
        return self._scope_sha256

    def assert_held(self) -> None:
        """Fail unless the original locked descriptor is still live."""

        if self._issuer is not _LEASE_ISSUER or not self._state.held:
            raise KernelLeaseError(
                "kernel_lease_not_held",
                "kernel lease is no longer held",
                path=self.path,
            )
        try:
            current = os.fstat(self._state.descriptor)
        except OSError as exc:
            raise KernelLeaseError(
                "kernel_lease_not_held",
                "kernel lease descriptor is no longer live",
                path=self.path,
            ) from exc
        if current.st_dev != self._state.device or current.st_ino != self._state.inode:
            raise KernelLeaseError(
                "kernel_lease_not_held",
                "kernel lease descriptor identity changed",
                path=self.path,
            )


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _lock_descriptor(descriptor: int) -> None:
    os.lseek(descriptor, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_descriptor(descriptor: int) -> None:
    os.lseek(descriptor, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)


def _write_lock_metadata(descriptor: int, payload: Mapping[str, Any]) -> None:
    raw = canonical_json_bytes(payload)
    os.lseek(descriptor, 0, os.SEEK_SET)
    os.write(descriptor, raw)
    os.ftruncate(descriptor, len(raw))
    os.fsync(descriptor)


@contextmanager
def acquire_kernel_lease(
    lock_path: str | os.PathLike[str],
    *,
    format_name: str,
    scope: Mapping[str, Any],
) -> Iterator[HeldKernelLease]:
    """Acquire one nonblocking descriptor-held lease and persist safe metadata."""

    path = Path(lock_path)
    if not path.is_absolute():
        raise KernelLeaseError(
            "kernel_lease_unsafe",
            "kernel lease path must be absolute",
            path=path,
        )
    if not path.parent.is_dir():
        raise KernelLeaseError(
            "kernel_lease_unsafe",
            "kernel lease parent must already be a directory",
            path=path,
        )
    if path.is_symlink():
        raise KernelLeaseError(
            "kernel_lease_unsafe",
            "kernel lease path is a symlink",
            path=path,
        )
    if not isinstance(format_name, str) or not format_name.strip():
        raise ValueError("kernel lease format_name must be non-empty")
    overlap = _RESERVED_METADATA_KEYS.intersection(scope)
    if overlap:
        raise ValueError(
            "kernel lease scope uses reserved metadata keys: "
            + ", ".join(sorted(overlap))
        )
    normalized_scope = dict(scope)
    scope_sha256 = hashlib.sha256(canonical_json_bytes(normalized_scope)).hexdigest()

    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    locked = False
    state: _LeaseState | None = None
    try:
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"\0")
            os.fsync(descriptor)
            _fsync_directory(path.parent)
        try:
            _lock_descriptor(descriptor)
            locked = True
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise KernelLeaseError(
                    "kernel_lease_busy",
                    "kernel lease is already held by another executor",
                    path=path,
                ) from exc
            raise

        prior_abandoned = False
        prior_lease_id: str | None = None
        prior_raw = b""
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            prior_raw = os.read(descriptor, max(os.fstat(descriptor).st_size, 1))
            prior = loads_strict_json_bytes(prior_raw)
            if isinstance(prior, dict):
                prior_lease_id = prior.get("lease_id")
                prior_abandoned = prior.get("lifecycle") == "held"
        except Exception:
            prior_abandoned = prior_raw not in {b"", b"\0"}

        lease_id = f"lease-{uuid.uuid4().hex}"
        held = {
            "format": format_name.strip(),
            **normalized_scope,
            "lease_id": lease_id,
            "acquired_at": _now(),
            "released_at": None,
            "lifecycle": "held",
            "predecessor_lease_id": prior_lease_id,
            "predecessor_abandoned": prior_abandoned,
        }
        _write_lock_metadata(descriptor, held)
        stat_result = os.fstat(descriptor)
        state = _LeaseState(
            descriptor=descriptor,
            device=stat_result.st_dev,
            inode=stat_result.st_ino,
        )
        lease = HeldKernelLease(
            path=path,
            lease_id=lease_id,
            prior_abandoned=prior_abandoned,
            scope_sha256=scope_sha256,
            state=state,
            issuer=_LEASE_ISSUER,
        )
        try:
            yield lease
        finally:
            released = {**held, "released_at": _now(), "lifecycle": "released"}
            try:
                _write_lock_metadata(descriptor, released)
            finally:
                state.held = False
                _unlock_descriptor(descriptor)
                locked = False
    finally:
        if state is not None:
            state.held = False
        if locked:
            try:
                _unlock_descriptor(descriptor)
            except OSError:
                pass
        os.close(descriptor)


__all__ = [
    "HeldKernelLease",
    "KernelLeaseError",
    "acquire_kernel_lease",
]
