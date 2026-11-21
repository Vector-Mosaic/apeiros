"""Private speculative current-membership edit. Only the existing Store writer publishes pages."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import io
import json
import marshal
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from typing import BinaryIO

if __name__ == "__main__":
    # -I excludes PYTHONPATH and the working directory. Import this installed
    # package from the fixed sibling location, including on unpacked releases.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "research_core"

from . import owner_content_index

_SCOPE = ("occurrence-experiment", "current")
_FORMAT = "owner-current-tree-v1"
_TAG_BYTES = hashlib.sha256().digest_size


@dataclass
class CurrentTreeJob:
    process: subprocess.Popen
    output: BinaryIO
    request_tag: bytes
    connection: sqlite3.Connection
    file_identity: tuple[str, int, int]
    started_at: float


def _file_identity(path):
    if not path or not os.path.isabs(path):
        return None
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        return None
    return path, info.st_dev, info.st_ino


def _main_file(connection):
    for _, name, path in connection.execute("PRAGMA database_list"):
        if name == "main":
            return _file_identity(path)
    return None


def _request(engine, root, scope, changes, identity):
    # Tuple keys need reification as an ordered list. Root and membership
    # values are the existing owner's plain JSON; preserve numeric/string keys.
    rows = [[key, *changes[key]] for key in sorted(changes, key=owner_content_index._tuple_sort_key)]
    return json.dumps([_FORMAT, identity, engine.packed.profile_sha256, scope, root, rows],
                      ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _supported_engine(engine):
    from .owner_content_pages import OccurrenceIndex, PageObjectStore
    from .workspace_schema import _WorkspaceConnection
    if type(engine) is not OccurrenceIndex or type(engine.packed) is not PageObjectStore:
        return False
    page_store = engine.packed
    # Instance overrides of a validator, codec, scope, etc. cannot be
    # reconstructed in the installed child. Keep such callers on their own path.
    if any(name in ancestor.__dict__ for obj in (engine, page_store)
           for name in vars(obj) for ancestor in type(obj).__mro__):
        return False
    return (engine.compact_page_keys is True and engine.page_bytes == 4096
            and engine._bootstrap_scratch is None
            and page_store.current_root_storage is True and page_store.compressed_storage is True
            and page_store.table == "owner_content_index_node"
            and page_store.digest_column == "node_digest" and page_store.body_column == "node_json"
            and page_store._select_sql == "SELECT node_kind,node_json FROM owner_content_index_node WHERE node_digest=?"
            and page_store._DOMAIN == owner_content_index._DOMAIN
            and owner_content_index._digest(page_store.profile_sha256)
            and type(page_store.connection) in (sqlite3.Connection, _WorkspaceConnection))


def prepare_current_tree(engine, root, scope, changes):
    """Start one fixed-package, query-only reader. Unavailable transports use the writer path."""
    if not changes or scope != _SCOPE or not _supported_engine(engine):
        return None
    connection = engine.packed.connection
    if not connection.in_transaction:
        return None
    try:
        identity = _main_file(connection)
    except (OSError, sqlite3.OperationalError):
        return None
    if identity is None:
        return None
    try:
        request = _request(engine, root, scope, changes, identity)
    except (TypeError, ValueError, UnicodeError):
        # Preserve the ordinary codec's validation and diagnostics for inputs
        # that this private transport cannot represent.
        return None
    tag = hashlib.sha256(request).digest()
    output = None
    process = None
    job = None
    try:
        with tempfile.TemporaryFile() as source:
            source.write(request)
            source.seek(0)
            output = tempfile.TemporaryFile()
            started_at = time.monotonic()
            process = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve())],
                                       stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                                       close_fds=True)
        job = CurrentTreeJob(process, output, tag, connection, identity, started_at)
        return job
    except OSError:
        return None
    finally:
        if job is None:
            try:
                if process is not None:
                    _reap(process)
            finally:
                if output is not None:
                    output.close()


def _reap(process):
    if process.poll() is None:
        process.kill()
    process.wait()


def close_current_tree(job):
    """Reap only this invocation's child and release its anonymous transport."""
    if job is None:
        return
    try:
        _reap(job.process)
    finally:
        job.output.close()


def _ready(payload, root):
    from .owner_content_pages import OccurrenceIndex
    # Marshal carries only same-interpreter data from the single fixed child,
    # through an anonymous inherited file. Check the private frame before
    # decoding. No Python object hooks, pickle reducers or file paths execute.
    try:
        with io.BytesIO(payload) as stream:
            value = marshal.load(stream)
            if stream.tell() != len(payload):
                return None
    except (ValueError, TypeError, EOFError):
        return None
    if not isinstance(value, tuple) or len(value) != 5 or value[0] != "ready":
        return None
    _, successor, proofs, retained, reads = value
    if (type(successor) is not dict or set(successor) != OccurrenceIndex._SUMMARY
            or not owner_content_index._digest(successor.get("digest"))
            or type(proofs) is not dict or root["digest"] not in proofs
            or type(retained) is not dict or type(reads) is not int or reads < len(proofs)):
        return None
    for digest, proof in proofs.items():
        if (not owner_content_index._digest(digest) or type(proof) is not tuple or len(proof) != 2
                or type(proof[0]) is not str or type(proof[1]) is not bytes or len(proof[1]) != _TAG_BYTES):
            return None
    for digest, entry in retained.items():
        if (not owner_content_index._digest(digest) or type(entry) is not tuple or len(entry) != 2
                or type(entry[0]) is not bytes or type(entry[1]) is not tuple
                or any(not owner_content_index._digest(ref) for ref in entry[1])
                or hashlib.sha256(entry[0]).hexdigest() != digest):
            return None
    return successor, proofs, retained, reads


def take_current_tree(job, root, scope, changes, engine):
    """Return a sealed candidate; caller still verifies each proof against its own SQLite transaction."""
    if (job is None or job.output.closed or engine.packed.connection is not job.connection
            or scope != _SCOPE or not _supported_engine(engine)):
        return None
    try:
        # Limit only the writer's additional wait for this optional result.
        # The ordinary edit owns its normal lifetime after fallback.
        overlap = max(0.0, time.monotonic() - job.started_at)
        if (not job.connection.in_transaction or job.process.wait(timeout=overlap) != 0
                or _main_file(job.connection) != job.file_identity):
            return None
        if hashlib.sha256(_request(engine, root, scope, changes, job.file_identity)).digest() != job.request_tag:
            return None
        job.output.seek(0)
        message = job.output.read()
    except subprocess.TimeoutExpired:
        close_current_tree(job)
        return None
    except (OSError, sqlite3.OperationalError, TypeError, ValueError, UnicodeError):
        return None
    if len(message) <= 2 * _TAG_BYTES:
        return None
    view = memoryview(message)
    body, tag, seal = view[:-2*_TAG_BYTES], view[-2*_TAG_BYTES:-_TAG_BYTES], view[-_TAG_BYTES:]
    if tag != job.request_tag:
        return None
    checksum = hashlib.sha256(tag)
    checksum.update(body)
    if checksum.digest() != seal:
        return None
    return _ready(body, root)


class _WitnessReader:
    """Record the exact physical row for every ordinary page lookup in the reader snapshot."""
    def __init__(self, connection):
        self.connection = connection
        self.proofs = {}
        self.select_sql = None

    def execute(self, sql, args):
        if sql != self.select_sql:
            raise RuntimeError("current tree reader attempted a different Store operation")
        row = self.connection.execute(sql, args).fetchone()
        if row is not None:
            digest, = args
            if type(row[1]) is not bytes:
                raise ValueError("current tree requires admitted framed bytes")
            if digest not in self.proofs:
                self.proofs[digest] = (row[0], hashlib.sha256(row[1]).digest())
        return _OneRow(row)


class _OneRow:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


def _proposal(request):
    version, file_binding, profile, scope, root, rows = json.loads(request)
    path, device, inode = file_binding
    identity = (path, device, inode)
    if (version != _FORMAT or tuple(scope) != _SCOPE or not owner_content_index._digest(profile)
            or _file_identity(path) != identity):
        return None
    changes = {tuple(key): (old, new) for key, old, new in rows}
    if len(changes) != len(rows):
        return None
    with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro", uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if _main_file(db) != identity:
            return None
        reader = _WitnessReader(db)
        engine = owner_content_index._page_engine(reader, profile, ValueError,
                                                   compressed_storage=True, current_root_storage=True)
        reader.select_sql = engine.packed._select_sql
        with engine.operation():
            successor = engine._edit(root, _SCOPE, changes)
            retained = {}
            stack = [successor["digest"]]
            while stack:
                digest = stack.pop()
                if digest in retained or digest not in engine._pending:
                    continue
                _, raw, refs = engine._pending[digest]
                retained[digest] = (raw, refs)
                stack.extend(refs)
            if _main_file(db) != identity:
                return None
            return "ready", successor, reader.proofs, retained, engine.packed.node_reads


def _run():
    if len(sys.argv) != 1:
        return 2
    request = sys.stdin.buffer.read()
    try:
        result = _proposal(request)
    except (OSError, sqlite3.OperationalError, ValueError):
        # A read-only snapshot can legitimately differ from the uncommitted
        # writer. The writer recomputes there and owns integrity diagnostics.
        result = None
    tag = hashlib.sha256(request).digest()
    payload = marshal.dumps(result)
    checksum = hashlib.sha256(tag)
    checksum.update(payload)
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.write(tag)
    sys.stdout.buffer.write(checksum.digest())
    return 0


if __name__ == "__main__":
    sys.exit(_run())
