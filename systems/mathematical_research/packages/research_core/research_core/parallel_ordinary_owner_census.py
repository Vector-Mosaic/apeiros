"""Parallel native ordinary posting reads for one authenticated v2 or v3 census.

Each thread owns its live read transaction until both portions are exhausted.
The serial issuer retains validation, ordered checkpoints and publication.
A live WAL writer can advance, though reclamation of the pinned WAL must wait.
"""

from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import Context
import os
from pathlib import Path
from queue import SimpleQueue
import resource
import sqlite3

from . import frozen_ordinary_owner_census as census
from . import native_store
from .json_support import canonical_json_bytes


def _reader_count():
    if not sqlite3.threadsafety:
        raise RuntimeError("parallel census requires a thread-safe SQLite build")
    return len(os.sched_getaffinity(0))


def _reader_context():
    # Copy only the authenticated release selection. Keep the warmed library
    # identity cache private, and never inherit a Store connection or proof.
    context = Context()
    binding = native_store._INSTALLED_RUNTIME_COMPATIBILITY
    context.run(binding.set, binding.get())
    admission = native_store._REQUEST_LIBRARY_ADMISSION
    selected = admission.get()
    if selected is not None:
        pid, cache = selected
        context.run(admission.set, (pid, cache.copy()))
    return context


@contextmanager
def _open_reader(store, project):
    from . import native_store_profile, workspace_schema
    from .workspace_store import _owner_content_binding_at_cut

    with store.direct_recovery_read_scope(), store.snapshot_connection() as connection:
        if (not workspace_schema._is_read_only_workspace_snapshot(connection)
                or not connection.in_transaction
                or (not getattr(connection, "_workspace_immutable_snapshot", False)
                    and connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal")):
            raise ValueError("parallel census requires a read-only WAL or sealed snapshot")
        metadata = store.read_metadata()
        cut = metadata["current_project_commit"]
        binding = _owner_content_binding_at_cut(connection, project_id=project, source_project_commit=cut)
        index = native_store_profile.index(connection, binding["owner_content_index"], source_cut=cut)
        basis = canonical_json_bytes([
            project, metadata["root_identity"], metadata["current_root_digest"],
            metadata["canonical_authority_digest"], index.descriptor, index.bridge.library_sha256,
        ])

        def read(request):
            page = index.bridge.call("rhx_read", index.descriptor, request)
            if (not connection.in_transaction or not isinstance(page, dict)
                    or page.get("projection_profile_digest") != index.profile_digest
                    or ("snapshot_cut" in page and page["snapshot_cut"] != cut)):
                raise ValueError("census read left its pinned Store snapshot")
            return page

        yield (cut, basis), read


class _Lane:
    def __init__(self):
        self.inbox = SimpleQueue()
        self.ready = Future()

    def run(self, open_reader):
        with open_reader() as (source, read):
            self.ready.set_result(source)
            while work := self.inbox.get():
                request, reply = work
                reply.set_result(read(request))
                del work, request, reply

    def receive(self, reply):
        # A failed transaction or an unexpected context exit may leave a
        # reply unset. Always wait on the reader's own lifetime as well.
        wait((reply, self.worker), return_when=FIRST_COMPLETED)
        if self.worker.done():
            self.worker.result()
            raise RuntimeError("census reader exited before completing its work")
        return reply.result()


class _Ranges:
    def __init__(self, limit, progress, stopped):
        self.limit = limit
        self.progress = progress
        self.stopped = stopped
        self.stopping = False
        self.lanes = []
        self.idle = deque()
        self.pending = deque()
        self.pin = None
        self.closed = False

    def cancelled(self):
        if not self.stopping:
            try:
                self.stopping = bool(self.stopped())
            except KeyboardInterrupt:
                self.stopping = True
        return self.stopping

    def start(self, pool, count, open_reader, *, immutable):
        # Keep the first real transaction pinned while it warms the process's
        # immutable DDL and Unicode caches. Concurrent cold misses can each
        # replay the whole migration history. For an immutable image also
        # avoid contention while SQLite parses each connection's schema.
        # Live WAL connections already gate initial schema parsing on the
        # directory mutex and can overlap authentication on a moving cut.
        self.readers = count
        source = None
        for end in (range(1, count + 1) if immutable else (1, count)):
            opening, workers = set(), set()
            while len(self.lanes) < end:
                if self.cancelled():
                    raise KeyboardInterrupt
                lane = _Lane()
                self.lanes.append(lane)
                lane.worker = pool.submit(_reader_context().run, lane.run, open_reader)
                opening.add(lane.ready)
                workers.add(lane.worker)
            while opening:
                done, _ = wait(opening | workers, return_when=FIRST_COMPLETED)
                for result in done:
                    current = result.result()
                    if result in workers:
                        raise RuntimeError("census reader exited during snapshot admission")
                    if source is not None and current != source:
                        raise ValueError("census readers opened different Store snapshots")
                    source = current
                    opening.remove(result)
                self.cut = source[0]
                self.report({"phase": "pinning", "readers_ready": end - len(opening), "complete": False})
        # All lanes remain independent and concurrently scan the same view.
        self.idle.extend(self.lanes)

    def close(self, *, check):
        if self.closed:
            return
        self.closed = True
        for lane in self.lanes:
            lane.inbox.put(None)
        if check:
            for lane in self.lanes:
                lane.worker.result()

    def submit(self, request):
        lane = self.idle.popleft()
        reply = Future()
        self.pending.append((request, lane, reply))
        lane.inbox.put((request, reply))

    def receive(self, request):
        expected, lane, reply = self.pending.popleft()
        if expected != request:
            raise ValueError("census continuation differs from its prefetched range")
        page = lane.receive(reply)
        self.idle.append(lane)
        return page

    def read(self, request):
        if self.cancelled() and not self.pending:
            raise KeyboardInterrupt
        if request.get("frontier"):
            if self.pending or self.pin is not None:
                raise ValueError("frontier requested during a pending census range")
            self.submit(request)
            return self.receive(request)
        offset = request["offset"]
        if offset == 0:
            if self.pending or self.pin is not None or request["root_sha256"] is not None:
                raise ValueError("census changed roles before completing its ranges")
            self.submit(request)
            page = self.receive(request)
            normal = request["op"] == "audit_normal_ordinary_owner_census"
            census._validate_page(page, request["role"], 0, request["limit"], normal=normal,
                                  complete_normal=request.get("complete_normal", False))
            self.total = page["total_rows"]
            self.pin = dict(request, limit=self.limit, root_sha256=page["root_sha256"])
            # This may be the one-row probe of a checkpoint. Wait for the
            # issuer to identify the first unsaved offset before prefetching.
            return page
        if (self.pin is None or request != dict(self.pin, offset=offset)
                or offset >= self.total or offset % self.limit):
            raise ValueError("census continuation differs from its source or extent")
        start = self.pending[-1][0]["offset"] + self.limit if self.pending else offset
        while self.idle and start < self.total and not self.cancelled():
            self.submit(dict(self.pin, offset=start))
            start += self.limit
        if not self.pending:
            raise KeyboardInterrupt
        return self.receive(request)

    def read_many(self, requests):
        """The issuer supplies ordered, possibly noncontiguous changed ranges.

        The full collector derives its own contiguous lookahead. Here only the
        authenticated plan may dispatch a read. Drain the same bounded prefix
        on interruption and return results in physical ordinal order.
        """
        if self.pending or self.pin is not None:
            raise ValueError("pending full census cannot enter an incremental plan")
        while True:
            while self.idle and not self.cancelled():
                request = next(requests, None)
                if request is None:
                    break
                self.submit(request)
            if not self.pending:
                if self.cancelled():
                    raise KeyboardInterrupt
                return
            yield self.receive(self.pending[0][0])

    def report(self, row):
        if row["complete"]:
            if self.pending:
                raise ValueError("census ended before consuming its prefetched ranges")
            self.pin = None
            if row["portion"] == "frozen" and row["role"] == "events":
                # Surface any failure on transaction exit before publication.
                self.close(check=True)
        if self.progress is not None:
            try:
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                self.progress(dict(row, readers=self.readers, pending=len(self.pending),
                                   snapshot_cut=self.cut, peak_rss_kib=peak))
            except KeyboardInterrupt:
                self.stopping = True
        if self.cancelled() and not self.pending:
            raise KeyboardInterrupt


def generate_parallel(store, project, directory, *, release, limit=65536, progress=None,
                      stopped=lambda: False, incremental=False, complete_normal=False):
    """Issue v2 or v3 inside the caller's release_native_environment.

    One range per reader may be outstanding. On a cooperative stop, admit
    no more work, commit the contiguous in-flight prefix and raise
    KeyboardInterrupt. A read failure preserves every preceding checkpoint.
    """
    # Teardown runs before publication while the issuer still holds its
    # operation-directory lock. The Store's connection lifecycle needs its
    # own directory lock, including when called outside the CLI.
    return _issue(lambda: _open_reader(store, project), store.paths.root, directory,
                  release=release, limit=limit, progress=progress, stopped=stopped, incremental=incremental,
                  complete_normal=complete_normal, immutable=store._sealed_read_only_identity is not None)


def _issue(open_reader, workspace, directory, *, release, limit, progress, stopped, incremental=False,
           complete_normal=False, immutable=True):
    """Share the ordered issuer between live WAL and authenticated offline index readers.

    Each caller owns its source admission. Readers enter separate transactions
    and supply the same authenticated cut and basis before any ranges start.
    The offline default sequences opening only. It conveys no authority
    over source identity, validation or access.
    """
    operation = Path(directory).resolve(strict=True)
    if operation.samefile(workspace) or workspace in operation.parents or operation in workspace.parents:
        raise ValueError("operation and Store directories must be separate")
    count = _reader_count()
    ranges = _Ranges(limit, progress, stopped)
    with ThreadPoolExecutor(max_workers=count, thread_name_prefix="rh-census") as pool:
        try:
            ranges.start(pool, count, open_reader, immutable=immutable)
            return census.generate(ranges.read, directory, limit=limit, progress=ranges.report,
                                   include_normal=True, release=release, incremental=incremental,
                                   complete_normal=complete_normal, _read_many=ranges.read_many)
        finally:
            ranges.close(check=False)
