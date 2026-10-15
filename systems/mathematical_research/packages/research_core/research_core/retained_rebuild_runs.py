"""Immutable bounded native build runs, retained outside the serving database.

The native builder owns record encodings and comparison.  Core frames opaque
already-sorted records, fsyncs a bounded segment, then commits its reference and
the producer's dequeue/cursor in the producer's SQLite transaction.  Separate
sorted segments are NOT a sorted stream: native merge closes that boundary.
No failed/stopped build deletes these results.

The original flat root remains the frozen extraction's custody binding. New
payloads use a deterministic hash-sharded sibling; legacy payloads are read in
place, never moved, copied or cleaned up as part of this compatibility repair.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import struct
import tempfile
from collections import OrderedDict
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from .retained_rebuild_contract import RebuildContractError
from .workspace_paths import _assert_no_reparse_chain

RUN_DDL = (
    "CREATE TABLE rhx_rebuild_runs (run_id TEXT NOT NULL, scope BLOB NOT NULL, "
    "stream BLOB NOT NULL, byte_length INTEGER NOT NULL, record_count INTEGER NOT NULL, "
    "first_key BLOB NOT NULL, last_key BLOB NOT NULL, consumed_bytes INTEGER NOT NULL DEFAULT 0, "
    "consumed_records INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(scope,stream,run_id)) WITHOUT ROWID"
)
_LENGTHS = struct.Struct("<QQ")
_REFERENCE = ("run_id", "byte_length", "record_count", "first_key", "last_key")


def _identity(value):
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
            value.st_ctime_ns, value.st_mode, value.st_nlink)


@dataclass(frozen=True)
class _Resident:
    body: bytes
    identity: tuple
    descriptor: tuple
    generation: int
    charge: int


def _sync_directory(path: Path) -> None:
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class RunFiles:
    def __init__(self, root: Path, *, max_segment_bytes: int) -> None:
        if not root.is_absolute() or type(max_segment_bytes) is not int or max_segment_bytes <= 16:
            raise RebuildContractError("invalid retained run resource envelope")
        _assert_no_reparse_chain(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not stat.S_ISDIR(root.lstat().st_mode):
            raise RebuildContractError("run root is not an ordinary directory")
        self.root = root
        self.sharded_root = root.with_name(root.name + "-sharded-v1")
        entry = root.lstat()
        self._root_identity = (entry.st_dev, entry.st_ino)
        self._root_owner = getattr(entry, "st_uid", None)
        self._durable_directories: dict[Path, tuple[int, int]] = {}
        self.max_segment_bytes = max_segment_bytes
        self._resident = OrderedDict()
        self._resident_bytes = 0
        self._residency_binding = None
        self._resident_limit = 0
        self._residency_generation = 0
        self._strict = set()
        self._pending_strict = set()
        self._metrics = dict.fromkeys(("run_bytes_produced", "run_files_produced", "run_bytes_published_new",
            "run_files_published_new", "run_files_reused", "run_auth_bytes", "run_read_bytes",
            "run_cache_hit_bytes", "run_cache_misses", "run_strict_inspection_bytes"), 0)

    @staticmethod
    def _run_id(run_id: str) -> None:
        if (not isinstance(run_id, str) or len(run_id) != 64
                or any(char not in "0123456789abcdef" for char in run_id)):
            raise RebuildContractError("invalid immutable run identity")

    @staticmethod
    def _entry(path: Path):
        # Unlike exists(), lstat does not hide a dangling symlink or access error.
        try:
            return path.lstat()
        except FileNotFoundError:
            return None

    def _storage_directory(self, path: Path, *, create: bool = False) -> None:
        """Validate only the fixed ancestry; never enumerate payload directories."""
        _assert_no_reparse_chain(self.root)
        root = self.root.lstat()
        if not stat.S_ISDIR(root.st_mode) or (root.st_dev, root.st_ino) != self._root_identity:
            raise RebuildContractError("retained run root incarnation changed")
        relative = path.relative_to(self.sharded_root)
        if len(relative.parts) > 2 or any(part not in (".tmp",) and (
                len(part) != 2 or any(char not in "0123456789abcdef" for char in part))
                for part in relative.parts) or (".tmp" in relative.parts and relative.parts != (".tmp",)):
            raise RebuildContractError("invalid sharded run directory")
        directories = [self.sharded_root]
        for part in relative.parts:
            directories.append(directories[-1] / part)
        for directory in directories:
            entry = self._entry(directory)
            prior = self._durable_directories.get(directory)
            if entry is None and prior is not None:
                raise RebuildContractError("sharded run directory incarnation changed")
            if entry is None and create:
                directory.mkdir(mode=0o700)
                entry = directory.lstat()
            if entry is None:
                continue
            if (not stat.S_ISDIR(entry.st_mode)
                    or getattr(entry, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                    or entry.st_dev != root.st_dev
                    or os.name == "posix" and (entry.st_uid != self._root_owner or entry.st_mode & 0o022)):
                raise RebuildContractError("sharded run directory custody differs")
            identity = (entry.st_dev, entry.st_ino)
            if prior is not None and prior != identity:
                raise RebuildContractError("sharded run directory incarnation changed")
            if create and prior is None:
                # Also closes a previous process's mkdir/fsync interruption.
                # Cache only successful syncs, keyed to the checked incarnation.
                _sync_directory(directory.parent)
                self._durable_directories[directory] = identity

    def _new_path(self, run_id: str) -> Path:
        self._run_id(run_id)
        parent = self.sharded_root / run_id[:2] / run_id[2:4]
        return parent / (run_id + ".run")

    def _publication(self, run_id: str) -> tuple[Path, Path, bool]:
        destination = self.path(run_id)
        new = self._new_path(run_id)
        pending = new.with_name(".publish-" + run_id)
        if destination != new and self._entry(pending) is not None:
            raise RebuildContractError("run publication conflicts across storage layouts")
        existed = self._entry(destination) is not None
        if existed and destination == new:
            # A successful reuse must retain its containing directory chain,
            # not only the final directory entry, across a later power loss.
            self._storage_directory(new.parent, create=True)
        return destination, pending, existed

    def bind_residency(self, connection: sqlite3.Connection, epoch: str, max_bytes: int) -> None:
        """Assign only the owner's cache share; rebind always drops old custody.

        Main owns the aggregate memory envelope, including native's copied input,
        SQLite buffers and the temporary read/BLOB transfer. Cache charges include
        a conservative second byte extent plus descriptor/object overhead. No
        fraction of global memory is independently claimed here.
        """
        if not isinstance(connection, sqlite3.Connection) or type(epoch) is not str or not epoch or type(max_bytes) is not int or max_bytes < 0:
            raise RebuildContractError("invalid run residency binding")
        self.invalidate_residency()
        self._residency_binding = (connection, epoch)
        self._resident_limit = max_bytes

    def invalidate_residency(self) -> None:
        """Call on failed/unknown COMMIT or rollback; SQL remains authoritative."""
        self._resident.clear()
        self._resident_bytes = 0
        self._residency_generation += 1
        self._strict.clear()
        self._pending_strict.clear()

    def close(self) -> None:
        self.invalidate_residency()
        self._residency_binding = None
        self._resident_limit = 0

    def measurement_snapshot(self) -> dict[str, int]:
        """Attempt-local byte custody costs, not durable scientific progress.

        These are not checkpointed scientific progress. Invalidate does not erase
        cost already incurred; a reopened process starts a new measurement epoch.
        Produced extents count complete publication attempts, including reuse;
        inspection extents count completed native inspection requests, whose
        cache hits/decode work and SQLite allocation are measured by their owners.
        """
        return {**self._metrics, "run_resident_bytes": self._resident_bytes,
                "run_resident_entries": len(self._resident)}

    def _descriptor(self, reference: Mapping[str, Any]) -> tuple:
        self._run_id(reference["run_id"])
        size, count = reference["byte_length"], reference["record_count"]
        if (type(size) is not int or not 0 < size <= self.max_segment_bytes or type(count) is not int
                or count <= 0 or type(reference["first_key"]) is not bytes or type(reference["last_key"]) is not bytes):
            raise RebuildContractError("invalid packed run descriptor")
        return tuple(reference[key] for key in _REFERENCE)

    @contextmanager
    def resident(self, reference: Mapping[str, Any], *, connection: sqlite3.Connection):
        """Borrow authenticated immutable bytes, never cached catalog/EOF state.

        Strict ordering is deliberately a separate native-earned fact. Every hit
        reopens the protected path and checks its held identity before and after
        borrowing; consumers read the immutable cached bytes, not mutable mmap.
        """
        descriptor_key = self._descriptor(reference)
        generation = self._residency_generation
        if self._residency_binding is None or self._residency_binding[0] is not connection:
            raise RebuildContractError("run residency is not bound to this connection/attempt")
        path = self.path(reference["run_id"])
        entry = path.lstat()
        if (not stat.S_ISREG(entry.st_mode) or entry.st_size != reference["byte_length"]
                or entry.st_nlink != 1 or entry.st_mode & 0o222):
            self.invalidate_residency()
            raise RebuildContractError("resident run is no longer protected")
        held = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        primary = None
        candidate = None
        try:
            if _identity(os.fstat(held)) != _identity(entry):
                raise RebuildContractError("resident run changed during opening")
            cached = self._resident.get(descriptor_key)
            if cached is not None:
                if cached.identity != _identity(entry):
                    raise RebuildContractError("resident run identity changed")
                self._resident.move_to_end(descriptor_key)
                self._metrics["run_cache_hit_bytes"] += len(cached.body)
                candidate = cached
            else:
                self._metrics["run_cache_misses"] += 1
                with os.fdopen(os.dup(held), "rb") as reader:
                    body = reader.read(reference["byte_length"] + 1)
                self._metrics["run_read_bytes"] += len(body)
                self._metrics["run_auth_bytes"] += len(body)
                if len(body) != reference["byte_length"] or hashlib.sha256(body).hexdigest() != reference["run_id"]:
                    raise RebuildContractError("resident run content differs")
                candidate = _Resident(body, _identity(entry), descriptor_key, generation,
                    2 * len(body) + 2 * (len(reference["first_key"]) + len(reference["last_key"])) + 4096)
            yield candidate
        except BaseException as error:
            primary = error
            raise
        finally:
            try:
                if (generation != self._residency_generation or _identity(os.fstat(held)) != _identity(entry)
                        or _identity(path.lstat()) != _identity(entry) or self.path(reference["run_id"]) != path):
                    self.invalidate_residency()
                    raise RebuildContractError("resident run changed during use")
                if primary is None and candidate is not None and candidate.charge <= self._resident_limit:
                    if descriptor_key not in self._resident:
                        while self._resident and candidate.charge > self._resident_limit - self._resident_bytes:
                            removed_key, removed = self._resident.popitem(last=False)
                            self._resident_bytes -= removed.charge
                            self._strict.discard(removed_key)
                        self._resident[descriptor_key] = candidate
                        self._resident_bytes += candidate.charge
                    if descriptor_key in self._pending_strict:
                        self._strict.add(descriptor_key)
                self._pending_strict.discard(descriptor_key)
            except Exception:
                self.invalidate_residency()
                if primary is None or isinstance(primary, GeneratorExit):
                    raise
            finally:
                if primary is not None:
                    self.invalidate_residency()
                os.close(held)

    def inspect_resident(self, reference: Mapping[str, Any], resident: _Resident, inspect) -> None:
        """Cache only native strict inspection earned for these exact bytes."""
        descriptor = self._descriptor(reference)
        if (type(resident) is not _Resident or resident.descriptor != descriptor
                or resident.generation != self._residency_generation):
            raise RebuildContractError("strict inspection resident binding differs")
        if descriptor not in self._strict:
            request = {"action": "inspect", "sha256": reference["run_id"],
                "records": reference["record_count"], "first_key": list(reference["first_key"]),
                "last_key": list(reference["last_key"])}
            result = inspect(request, resident.body)
            self._metrics["run_strict_inspection_bytes"] += len(resident.body)
            expected = {"sha256": reference["run_id"], "byte_count": reference["byte_length"],
                        "record_count": reference["record_count"], "first_key": request["first_key"],
                        "last_key": request["last_key"], "strict": True}
            if result != expected:
                raise RebuildContractError("native strict run inspection differs")
            self._pending_strict.add(descriptor)

    def publish_packed(self, body: bytes | memoryview, reference: Mapping[str, Any]) -> Mapping[str, Any]:
        """Durably publish native-authored framing without Python record rewrite.

        This establishes byte custody only. It does not authorize strict/sorted
        shortcuts from a caller's metadata; native inspection owns that fact.
        """
        reference = dict(zip(_REFERENCE, self._descriptor(reference)))
        immutable = type(body) is bytes or (type(body) is memoryview and body.readonly
            and body.c_contiguous and body.ndim == 1 and body.format == "B" and type(body.obj) is bytes)
        if not immutable or len(body) != reference["byte_length"]:
            raise RebuildContractError("packed run bytes differ from native descriptor")
        self._metrics["run_auth_bytes"] += len(body)
        if hashlib.sha256(body).hexdigest() != reference["run_id"]:
            raise RebuildContractError("packed run bytes differ from native descriptor")
        self._metrics["run_bytes_produced"] += len(body)
        self._metrics["run_files_produced"] += 1
        destination, pending, existed = self._publication(reference["run_id"])
        if self._entry(pending) is not None:
            self._finish_publication(reference["run_id"], len(body), pending)
        elif existed:
            self.verify(reference["run_id"], len(body))
            _sync_directory(destination.parent)
        else:
            self._storage_directory(destination.parent, create=True)
            descriptor, name = tempfile.mkstemp(prefix=".run-", dir=destination.parent)
            temporary = Path(name)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(body)
                    output.flush()
                    os.fsync(output.fileno())
                os.chmod(temporary, 0o400)
                os.rename(temporary, pending)
                _sync_directory(pending.parent)
                self._finish_publication(reference["run_id"], len(body), pending)
            finally:
                if temporary.exists():
                    os.chmod(temporary, 0o600)
                    temporary.unlink()
        self._metrics["run_files_reused" if existed else "run_files_published_new"] += 1
        if not existed:
            self._metrics["run_bytes_published_new"] += len(body)
        return {key: reference[key] for key in _REFERENCE}

    def publish(self, records: Iterable[tuple[bytes, bytes]]) -> Mapping[str, Any]:
        """Create one bounded sorted segment under the held job attempt lease.

        Native worker threads do not publish files. The single Core producer
        serializes this custody boundary; no record truncation or overwrite of
        a published destination is permitted.
        """
        # This framing route learns the content identity only after writing.
        # Keep its bounded temporary outside the saturated legacy directory too.
        temporary_root = self.sharded_root / ".tmp"
        self._storage_directory(temporary_root, create=True)
        descriptor, name = tempfile.mkstemp(prefix=".run-", dir=temporary_root)
        temporary = Path(name)
        digest = hashlib.sha256()
        size = count = 0
        first = last = None
        try:
            with os.fdopen(descriptor, "wb") as output:
                for key, value in records:
                    if type(key) is not bytes or type(value) is not bytes:
                        raise RebuildContractError("native run record must be bytes")
                    if last is not None and key < last:
                        raise RebuildContractError("native run segment is not sorted")
                    extent = _LENGTHS.size + len(key) + len(value)
                    if extent > self.max_segment_bytes - size:
                        raise RebuildContractError("run segment exceeds execution envelope; split the unit")
                    for block in (_LENGTHS.pack(len(key), len(value)), key, value):
                        output.write(block)
                        digest.update(block)
                    first = key if first is None else first
                    last = key
                    count += 1
                    size += extent
                if count == 0:
                    raise RebuildContractError("empty run segment")
                output.flush()
                os.fsync(output.fileno())
            run_id = digest.hexdigest()
            destination, pending, existed = self._publication(run_id)
            self._metrics["run_bytes_produced"] += size
            self._metrics["run_files_produced"] += 1
            # The deterministic pending name makes the only publication crash
            # window recoverable without a directory scan or deleting unknown
            # orphans. Protection precedes publication, never follows it.
            if self._entry(pending) is not None:
                self._finish_publication(run_id, size, pending)
            elif existed:
                self.verify(run_id, size)
                _sync_directory(destination.parent)
            else:
                self._storage_directory(destination.parent, create=True)
                os.chmod(temporary, 0o400)
                os.rename(temporary, pending)
                _sync_directory(temporary_root)
                _sync_directory(pending.parent)
                self._finish_publication(run_id, size, pending)
            self._metrics["run_files_reused" if existed else "run_files_published_new"] += 1
            if not existed:
                self._metrics["run_bytes_published_new"] += size
            return {"run_id": run_id, "byte_length": size, "record_count": count,
                    "first_key": first, "last_key": last}
        finally:
            # Incomplete temporary is at most this selected bounded unit. Never
            # remove a published run or owning directory on failure.
            if temporary.exists():
                os.chmod(temporary, 0o600)
                temporary.unlink()

    def _finish_publication(self, run_id: str, size: int, pending: Path) -> None:
        destination = self._new_path(run_id)
        # Legacy pending files and two-link states are retained evidence, not
        # permission to add/delete entries in the old directory. Only recover
        # this new layout's exact deterministic publication.
        if pending != destination.with_name(".publish-" + run_id) or self.path(run_id) != destination:
            raise RebuildContractError("run publication escaped its sharded destination")
        self._storage_directory(destination.parent, create=True)
        _assert_no_reparse_chain(pending)
        if self._entry(destination) is not None:
            left, right = pending.lstat(), destination.lstat()
            same = (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)
            if same and left.st_nlink == right.st_nlink == 2:
                with self._verified_file(run_id, size, _path=pending, _links=2):
                    pass
                pending.unlink()  # Exact extra link; destination retains bytes.
            else:
                self.verify(run_id, size)
                with self._verified_file(run_id, size, _path=pending):
                    pass
                # Independent, identical bounded pending copy only.
                os.chmod(pending, 0o600)
                pending.unlink()
        else:
            with self._verified_file(run_id, size, _path=pending):
                pass
            if os.name == "nt":
                # Windows rename is no-replace and needs no linked-readonly
                # deletion. Production POSIX uses link's no-replace guarantee.
                os.rename(pending, destination)
            else:
                os.link(pending, destination, follow_symlinks=False)
                pending.unlink()
        _sync_directory(destination.parent)
        self.verify(run_id, size)

    def path(self, run_id: str) -> Path:
        """Resolve one exact content identity without scans or read-side writes.

        Absent identities name their new destination. Existing flat files retain
        precedence, but a second candidate is an error rather than a fallback
        which could conceal corruption or an unadmitted layout migration.
        """
        new = self._new_path(run_id)
        self._storage_directory(new.parent)
        legacy = self.root / (run_id + ".run")
        legacy_pending = self.root / (".publish-" + run_id)
        new_pending = new.with_name(".publish-" + run_id)
        if self._entry(legacy_pending) is not None:
            raise RebuildContractError("legacy pending run publication requires explicit recovery")
        old_entry, new_entry = self._entry(legacy), self._entry(new)
        pending_entry = self._entry(new_pending)
        if old_entry is not None and (new_entry is not None or pending_entry is not None):
            raise RebuildContractError("immutable run conflicts across storage layouts")
        for entry in (old_entry, new_entry, pending_entry):
            if entry is not None and (not stat.S_ISREG(entry.st_mode)
                    or getattr(entry, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
                raise RebuildContractError("retained run is not an ordinary file")
        return legacy if old_entry is not None else new

    @contextmanager
    def _verified_file(self, run_id: str, expected_length: int, *, _path: Path | None = None, _links: int = 1):
        if not 0 < expected_length <= self.max_segment_bytes:
            raise RebuildContractError("run extent exceeds bound")
        path = self.path(run_id) if _path is None else _path
        entry = path.lstat()
        if (not stat.S_ISREG(entry.st_mode) or entry.st_size != expected_length
                or entry.st_nlink != _links or entry.st_mode & 0o222):
            raise RebuildContractError("retained run extent differs")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            observed = os.fstat(descriptor)
            if (observed.st_dev, observed.st_ino, observed.st_size) != (entry.st_dev, entry.st_ino, entry.st_size):
                raise RebuildContractError("retained run changed during opening")
            digest = hashlib.sha256()
            remaining = expected_length
            while remaining:
                block = os.read(descriptor, min(1024 * 1024, remaining))
                if not block:
                    raise RebuildContractError("retained run is truncated")
                digest.update(block)
                self._metrics["run_read_bytes"] += len(block)
                self._metrics["run_auth_bytes"] += len(block)
                remaining -= len(block)
            if os.read(descriptor, 1) or digest.hexdigest() != run_id:
                raise RebuildContractError("retained run content differs")
            primary = None
            try:
                yield descriptor
            except BaseException as error:
                primary = error
                raise
            finally:
                try:
                    after = os.fstat(descriptor)
                    linked = path.lstat()
                    identity = lambda value: (value.st_dev, value.st_ino, value.st_size,
                                              value.st_mtime_ns, value.st_ctime_ns, value.st_mode, value.st_nlink)
                    if (identity(after) != identity(entry) or identity(linked) != identity(entry)
                            or _path is None and self.path(run_id) != path):
                        raise RebuildContractError("retained run changed during use", reason="binding_mismatch", operation="run_read")
                except Exception:
                    if primary is None or isinstance(primary, GeneratorExit):
                        raise
                    # A pre-existing scientific failure already rejects the
                    # unit. Do not replace it during reader unwinding.
        finally:
            os.close(descriptor)

    def verify(self, run_id: str, expected_length: int) -> None:
        with self._verified_file(run_id, expected_length):
            pass

    def next_record_extent(self, reference: Mapping[str, Any], offset: int) -> int:
        """Inspect only a fixed transport header after whole-run authentication."""
        size = reference["byte_length"]
        if type(offset) is not int or not 0 <= offset < size:
            raise RebuildContractError("invalid next-record cursor")
        with self._verified_file(reference["run_id"], size) as descriptor:
            os.lseek(descriptor, offset, os.SEEK_SET)
            header = os.read(descriptor, _LENGTHS.size)
            self._metrics["run_read_bytes"] += len(header)
            if len(header) != _LENGTHS.size:
                raise RebuildContractError("truncated next run header")
            key_size, value_size = _LENGTHS.unpack(header)
            extent = _LENGTHS.size + key_size + value_size
            if extent > size - offset:
                raise RebuildContractError("next record exceeds run extent")
            return extent

    def records(self, reference: Mapping[str, Any], *, offset: int = 0,
                max_bytes: int | None = None) -> Iterator[tuple[bytes, bytes, int]]:
        """Read a validated segment prefix, returning exact successor byte offsets."""
        size = reference["byte_length"]
        if type(offset) is not int or not 0 <= offset <= size:
            raise RebuildContractError("invalid immutable run cursor")
        budget = self.max_segment_bytes if max_bytes is None else max_bytes
        if type(budget) is not int or budget < 0:
            raise RebuildContractError("invalid run read budget")
        with self._verified_file(reference["run_id"], size) as descriptor:
            os.lseek(descriptor, offset, os.SEEK_SET)
            consumed = 0
            position = offset
            while position < size:
                header = os.read(descriptor, _LENGTHS.size)
                self._metrics["run_read_bytes"] += len(header)
                if len(header) != _LENGTHS.size:
                    raise RebuildContractError("truncated immutable run record")
                key_size, value_size = _LENGTHS.unpack(header)
                extent = _LENGTHS.size + key_size + value_size
                if extent > size - position:
                    raise RebuildContractError("invalid immutable run record extent")
                if extent > budget - consumed:
                    return
                key, value = os.read(descriptor, key_size), os.read(descriptor, value_size)
                self._metrics["run_read_bytes"] += len(key) + len(value)
                if len(key) != key_size or len(value) != value_size:
                    raise RebuildContractError("truncated immutable run record")
                consumed += extent
                position += extent
                yield key, value, position


def register_run(connection: sqlite3.Connection, *, scope: bytes, stream: bytes,
                 reference: Mapping[str, Any]) -> None:
    """Register byte-content identity, NOT a producer occurrence or multiset.

    Duplicate-sensitive native streams retain each logical occurrence in the
    pump ordinal catalog before merging. Prepared field frames have their own
    unique source/field/segment key, enforced in the producer transaction.
    """
    if not connection.in_transaction:
        raise RebuildContractError("run reference requires producer transaction")
    values = (reference["run_id"], scope, stream, reference["byte_length"], reference["record_count"],
              reference["first_key"], reference["last_key"])
    found = connection.execute(
        "SELECT run_id,scope,stream,byte_length,record_count,first_key,last_key FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id=?",
        (scope, stream, reference["run_id"]),
    ).fetchone()
    if found is not None:
        if tuple(found) != values:
            raise RebuildContractError("immutable run binding differs")
        return
    connection.execute(
        "INSERT INTO rhx_rebuild_runs(run_id,scope,stream,byte_length,record_count,first_key,last_key) VALUES (?,?,?,?,?,?,?)",
        values,
    )


def drain_native_output(connection: sqlite3.Connection, files: RunFiles, *,
                        max_bytes: int, max_rows: int = 1024) -> Mapping[str, int]:
    """Legacy set-semantics helper for isolated guards, not duplicate-sensitive runs.

    The construction pipeline uses RunPump's occurrence catalog. This helper
    alone must not feed a Reject merge: content-addressed reference deduplication
    does not preserve producer multiplicity.
    """
    if not connection.in_transaction:
        raise RebuildContractError("native drain requires output transaction")
    descriptors = connection.execute(
        "SELECT seq,length(key),length(value) FROM rhx_bulk_output ORDER BY seq LIMIT ?", (max_rows,),
    ).fetchall()
    selected: list[int] = []
    extent = 0
    for sequence, key_bytes, value_bytes in descriptors:
        row_extent = _LENGTHS.size + key_bytes + value_bytes
        if row_extent > min(max_bytes, files.max_segment_bytes) - extent:
            break
        selected.append(sequence)
        extent += row_extent
    if not selected:
        required = _LENGTHS.size + descriptors[0][1] + descriptors[0][2] if descriptors else 0
        return {"records": 0, "bytes": 0, "segments": 0, "required_bytes": required}
    rows = connection.execute(
        "SELECT seq,scope,stream,key,value FROM rhx_bulk_output WHERE seq<=? ORDER BY scope,stream,key", (selected[-1],),
    ).fetchall()
    if sorted(row[0] for row in rows) != selected:
        raise RebuildContractError("native output queue changed during drain")
    groups: dict[tuple[bytes, bytes], list[tuple[bytes, bytes]]] = {}
    for _, scope, stream, key, value in rows:
        groups.setdefault((scope, stream), []).append((key, value))
    for (scope, stream), records in groups.items():
        # Comparator is the native-defined canonical binary run key, not IDs
        # guessed by Core or semantic owner ordering inferred from allocation.
        reference = files.publish(records)
        register_run(connection, scope=scope, stream=stream, reference=reference)
    connection.execute("DELETE FROM rhx_bulk_output WHERE seq<=?", (selected[-1],))
    return {"records": len(rows), "bytes": extent, "segments": len(groups), "required_bytes": 0}
