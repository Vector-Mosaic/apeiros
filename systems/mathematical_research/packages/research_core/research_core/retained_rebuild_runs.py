"""Immutable bounded native build runs, retained outside the serving database.

The native builder owns record encodings and comparison.  Core frames opaque
already-sorted records, fsyncs a bounded segment, then commits its reference and
the producer's dequeue/cursor in the producer's SQLite transaction.  Separate
sorted segments are NOT a sorted stream: native merge closes that boundary.
No failed/stopped build deletes these results.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import struct
import tempfile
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
        self.max_segment_bytes = max_segment_bytes

    def publish(self, records: Iterable[tuple[bytes, bytes]]) -> Mapping[str, Any]:
        """Create one bounded sorted segment under the held job attempt lease.

        Native worker threads do not publish files. The single Core producer
        serializes this custody boundary; no record truncation or overwrite of
        a published destination is permitted.
        """
        descriptor, name = tempfile.mkstemp(prefix=".run-", dir=self.root)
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
            destination = self.path(run_id)
            pending = self.root / (".publish-" + run_id)
            # The deterministic pending name makes the only publication crash
            # window recoverable without a directory scan or deleting unknown
            # orphans. Protection precedes publication, never follows it.
            if pending.exists():
                self._finish_publication(run_id, size, pending)
            elif destination.exists():
                self.verify(run_id, size)
            else:
                os.chmod(temporary, 0o400)
                os.rename(temporary, pending)
                _sync_directory(self.root)
                self._finish_publication(run_id, size, pending)
            # Even reuse closes an earlier rename/fsync interruption before a
            # producer is allowed to commit a reference to this run.
            _sync_directory(self.root)
            return {"run_id": run_id, "byte_length": size, "record_count": count,
                    "first_key": first, "last_key": last}
        finally:
            # Incomplete temporary is at most this selected bounded unit. Never
            # remove a published run or owning directory on failure.
            if temporary.exists():
                os.chmod(temporary, 0o600)
                temporary.unlink()

    def _finish_publication(self, run_id: str, size: int, pending: Path) -> None:
        destination = self.path(run_id)
        _assert_no_reparse_chain(pending)
        if destination.exists():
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
        _sync_directory(self.root)
        self.verify(run_id, size)

    def path(self, run_id: str) -> Path:
        if (not isinstance(run_id, str) or len(run_id) != 64
                or any(char not in "0123456789abcdef" for char in run_id)):
            raise RebuildContractError("invalid immutable run identity")
        path = self.root / (run_id + ".run")
        _assert_no_reparse_chain(path)
        return path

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
                    if identity(after) != identity(entry) or identity(linked) != identity(entry):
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
                if len(header) != _LENGTHS.size:
                    raise RebuildContractError("truncated immutable run record")
                key_size, value_size = _LENGTHS.unpack(header)
                extent = _LENGTHS.size + key_size + value_size
                if extent > size - position:
                    raise RebuildContractError("invalid immutable run record extent")
                if extent > budget - consumed:
                    return
                key, value = os.read(descriptor, key_size), os.read(descriptor, value_size)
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
