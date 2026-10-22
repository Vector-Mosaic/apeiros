"""Exact local custody, resource partition and input stage for retained jobs.

No capture, transport, activation, compilation or cleanup is performed here.
The root custodian supplies an immutable request/software/input closure. This owner
checks that binding again before opening its retained, unpublished destination.
Resource partitions are execution budgets; their scale/stop feasibility must be
demonstrated through the actual staging lane, not inferred from these numbers.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import time
from typing import Any, Iterator, Mapping

from .json_support import loads_strict_json_bytes
from .native_store import FORMAT_ID, LEGACY_FORMAT_ID, attach
from .owner_content_projection import projection_profile_digest
from .retained_rebuild_contract import (
    MAX_REQUEST_BYTES, NATIVE_SHA256_ENV, RebuildContractError,
    request_digest, validate_request,
)
from .retained_rebuild_input import InputMaterializer
from .retained_rebuild_job import RetainedJob, StopControl
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import WorkspacePaths, _assert_no_reparse_chain
from .workspace_schema import _WorkspaceConnection, _connect_workspace
from . import workspace_recovery as recovery


ALGORITHM_ID = "rhx-retained-bulk-sorted-v2"


def _bind_semantic_projection(request: Mapping[str, Any]) -> None:
    if request["software"]["projection_digest"] != projection_profile_digest():
        raise RebuildContractError("selected semantic projection differs from retained request",
                                   reason="binding_mismatch", operation="request_validate")


def connect_working(database: Path, *, create: bool) -> sqlite3.Connection:
    """Explicit URI-enabled owned writer; ATTACH must honor mode=ro/immutable.

    Ordinary Store factories retain their behavior. This retained-job connection
    selects the same declared FK/FULL/WAL/busy/trusted-schema profile, but opts
    into SQLite URI interpretation explicitly rather than a compile-time default.
    """
    _assert_no_reparse_chain(database)
    if database.exists():
        _plain(database)
    elif not create:
        raise RebuildContractError("working database does not exist")
    connection = sqlite3.connect(database.resolve(strict=False).as_uri() + ("?mode=rwc" if create else "?mode=rw"),
        uri=True, timeout=0, isolation_level=None, factory=_WorkspaceConnection)
    try:
        connection._workspace_read_only_snapshot = False
        connection._workspace_immutable_snapshot = False
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=0")
        connection.execute("PRAGMA trusted_schema=OFF")
        if str(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]).casefold() != "wal":
            raise RebuildContractError("retained working connection requires WAL")
        connection.execute("PRAGMA synchronous=FULL")
        return connection
    except BaseException:
        connection.close()
        raise


def _plain(path: Path, *, directory: bool = False) -> os.stat_result:
    if not path.is_absolute():
        raise RebuildContractError("job custody requires absolute paths")
    _assert_no_reparse_chain(path)
    entry = path.lstat()
    if not (stat.S_ISDIR(entry.st_mode) if directory else stat.S_ISREG(entry.st_mode)):
        raise RebuildContractError("job path is not an ordinary file or directory")
    if not directory and entry.st_nlink != 1:
        raise RebuildContractError("job file is not independently owned")
    return entry


def read_request(path: Path) -> dict[str, Any]:
    before = _plain(path)
    if before.st_size > MAX_REQUEST_BYTES:
        raise RebuildContractError("request exceeds its closed envelope")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        identity = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        if identity(os.fstat(descriptor)) != identity(before):
            raise RebuildContractError("request changed while opening")
        raw = os.read(descriptor, MAX_REQUEST_BYTES + 1)
        if identity(os.fstat(descriptor)) != identity(before) or identity(_plain(path)) != identity(before):
            raise RebuildContractError("request changed while reading")
    finally:
        os.close(descriptor)
    return validate_request(loads_strict_json_bytes(raw))


@dataclass(frozen=True)
class JobLayout:
    root: Path
    workspace: WorkspacePaths
    work: Path
    runs: Path

    @classmethod
    def open(cls, root: Path, request: Mapping[str, Any], *, create: bool) -> "JobLayout":
        _bind_semantic_projection(request)
        _plain(root, directory=True)
        root = root.resolve(strict=True)
        source = Path(request["source"]["backup_root"])
        _plain(source, directory=True)
        source = source.resolve(strict=True)
        if root == source or root in source.parents or source in root.parents:
            raise RebuildContractError("input and retained job roots overlap")
        for path in (root / "workspace", root / "work", root / "runs"):
            if create and not path.exists():
                path.mkdir(mode=0o700)
            _plain(path, directory=True)
        return cls(root, WorkspacePaths.from_root(root / "workspace"), root / "work", root / "runs")

    def require_disk_headroom(self, request: Mapping[str, Any]) -> None:
        # This preserves the selected OS/recovery reserve, not an invented
        # fair-share reserve for competing workloads on the dedicated host.
        if shutil.disk_usage(self.root).free <= request["resources"]["disk_reserve_bytes"]:
            raise RebuildContractError("selected retained-job disk reserve is exhausted")


def resource_plan(request: Mapping[str, Any]) -> dict[str, int]:
    """Phase-exclusive commitments inside the one admitted request envelope.

    This is an execution allocation, not a measured RSS bound. Three SQLite
    caches share one eighth; native workers OR assembly get one half; immutable
    Python residency gets one eighth only during assembly; the remaining quarter
    covers transport copies, Python/metadata and callback work. Preparation can
    use the disabled run-cache share for its received frames/metadata. Native checks its
    own concurrent allocations. No worker/connection receives the whole request.
    """
    total = request["resources"]["memory_bytes"]
    if total < 256 * 1024:
        raise RebuildContractError("selected aggregate budget cannot admit a packed execution unit",
                                   reason="resource_budget", operation="configure")
    native = total // 2
    batch = min(64 * 1024 * 1024, max(16 * 1024 * 1024, total // 32))
    cache = native // 4
    from .retained_rebuild_run_pump import RunPump, _MAX_WORK_KEY, _OUTPUT

    # Match native bulk_merge_many::cursor_bound and the shared write/reopen
    # bulk_packed::admit_continuation reservation. RHXCUR03 stores bounded keys
    # as hex strings; the eightfold charge covers the complete compact frontier,
    # not just the cursor's current serialized length. Use the pump's real fixed
    # namespaces and the full native legal key envelope, never observed short
    # keys or a smaller scientific admission bound.
    key = _MAX_WORK_KEY
    prefix, output = len(RunPump._input_prefix(0)), len(_OUTPUT)
    cursor_base = 1024 + (2 * output + 2) + (2 * key + 2)
    cursor_input = 1024 + (2 * prefix + 2) + 2 * (2 * key + 2)
    # Each possibly full input needs its namespace/boundary, compact binding
    # decode, descriptor copies, and immutable body/index/boundary residency.
    window = (prefix + key + 1024
              + (4 * (4 * key + 1024) + 512)
              + (2 * key + 256)
              + (batch + 4 * (batch // 16 + 1) + 2 * key + 4096))
    # Reserve the *next* complete output buffer and all boundary key copies on
    # persistence as well as reopen. Cursor-only admission would overcommit once
    # the queued windows filled, even though its initial empty cursor fitted.
    fixed = 3 * batch + output + 1024 + 3 * key + batch
    fan_in = 0
    cursor = 0
    for candidate in range(1, 17):
        extent = cursor_base + candidate * cursor_input
        if fixed + 8 * extent + candidate * window > native - cache:
            break
        fan_in, cursor = candidate, extent
    return {"native_bytes": native, "sqlite_cache_bytes": total // 24,
            "run_cache_bytes": total // 8, "transport_bytes": total // 4,
            "native_cache_bytes": cache, "max_cursor_bytes": cursor,
            "max_batch_bytes": batch, "packed_target_bytes": min(4 * 1024 * 1024, batch),
            "merge_fan_in": fan_in}


def native_configuration(request: Mapping[str, Any]) -> dict[str, Any]:
    """Partition one aggregate request; do not assign its whole RAM to each pool."""
    resources = request["resources"]
    aggregate = resources["memory_bytes"]
    plan = resource_plan(request)
    memory = plan["native_bytes"]
    response = min(64 * 1024 * 1024, aggregate // 16)
    # Worst lexical expansion receives a conservative bounded envelope. Native
    # admission checks the actual frame and raises before accepting an oversized
    # execution unit. A field continues across any number of these chunks.
    payload = min(response - 1024, plan["max_batch_bytes"] - 1024)
    # Sorted-v2 reserves encoded keys/run framing and fold expansion, not the
    # old occurrence-frame multiplier. 512 exceeds this selected Folder's
    # native worst encoded factor (124 * 3); native also checks its actual
    # bound and charges sort/output memory before accepting a unit.
    chunk = min(65536, (payload - 4096) // 512)
    if chunk < 4:
        raise RebuildContractError("selected memory budget cannot hold one lexical execution unit")
    inflight = min(resources["workers"] * 2, max(1, memory // (chunk * 1664 + 8192)),
                   max(1, (aggregate // 8) // (payload + 128)))
    return {
        "format_id": request["software"]["format_id"],
        "build_digest": request_digest(request), "workers": resources["workers"],
        "max_inflight": inflight, "memory_bytes": memory, "max_chunk_bytes": chunk,
        "max_frame_payload": payload, "max_batch_input": min(response, inflight * (chunk + 256)),
        "max_batch_frames": inflight, "max_response_bytes": response,
        "max_call_ms": min(250, resources["unit_target_ms"]),
    }


def assembly_configuration(request: Mapping[str, Any]) -> dict[str, Any]:
    plan = resource_plan(request)
    if plan["merge_fan_in"] < 2:
        raise RebuildContractError("selected aggregate budget cannot reserve two legal merge heads and packed continuation windows",
                                   reason="resource_budget", operation="configure")
    return {"action": "configure_assembly", "memory_bytes": plan["native_bytes"],
            "cache_bytes": plan["native_cache_bytes"], "packed_target_bytes": plan["packed_target_bytes"],
            "max_batch_bytes": plan["max_batch_bytes"]}


def bind_manifest(request: Mapping[str, Any], manifest: Any) -> None:
    source = request["source"]
    actual = {
        "manifest_sha256": manifest.manifest_sha256, "database_sha256": manifest.sqlite_sha256,
        "project_id": manifest.store.project_id, "project_commit": manifest.store.project_commit_id,
        "root_digest": manifest.store.project_root_digest, "transition_head_digest": manifest.store.transition_head,
        "canonical_authority_digest": manifest.store.canonical_authority_digest,
        "captured_at": manifest.created_at,
    }
    if any(source[name] != value for name, value in actual.items()):
        raise RebuildContractError("portable BackupSet differs from exact rebuild request")
    if manifest.store.current_writer_epoch is not None or manifest.store.writer_lifecycle not in {"offline", "quiesced"}:
        raise RebuildContractError("retained destination requires an inactive source writer boundary")


def read_bound_manifest(request: Mapping[str, Any]) -> Any:
    """Reopen canonical metadata after construction; no input body rehash.

    Manifest parsing remains a disclosed metadata-sized indivisible operation.
    Original body bytes were materialized/authenticated by their durable owner;
    independent verification owns its further selected coverage.
    """
    from .retained_rebuild_input import _child, _identity, _read_chunk
    root = Path(request["source"]["backup_root"])
    path = _child(root, "manifest.json", protected=True)
    identity = _identity(path.lstat())
    raw = _read_chunk(path, 0, identity[2], identity, protected=True)
    manifest = recovery._manifest_from_payload(loads_strict_json_bytes(raw))
    recovery._require_pinned_completed_backup_manifest(manifest, request["source"]["manifest_sha256"])
    bind_manifest(request, manifest)
    return manifest


def read_filesystem_capability(layout: JobLayout, request: Mapping[str, Any]) -> dict[str, Any]:
    """Only the controller's fixed, root-owned admitted job-control artifact.

    The controller proves this came from its actual fixed fixture on this mount.
    Core verifies the immutable hash and the CAS owner checks the live filesystem;
    neither treats an arbitrary caller's boolean as qualification.
    """
    from .retained_rebuild_input import _identity, _plain as protected, _read_chunk
    path = layout.root.parent / "filesystem-capability.json"
    entry = protected(path, protected=True)
    if entry.st_size > 64 * 1024:
        raise RebuildContractError("filesystem capability exceeds its closed envelope")
    raw = _read_chunk(path, 0, entry.st_size, _identity(entry), protected=True)
    if hashlib.sha256(raw).hexdigest() != request["software"]["filesystem_capability_sha256"]:
        raise RebuildContractError("filesystem capability differs from immutable request", reason="binding_mismatch", operation="request_validate")
    value = loads_strict_json_bytes(raw)
    if not isinstance(value, dict):
        raise RebuildContractError("filesystem capability is not an object")
    return value


@contextmanager
def held_attempt(layout: JobLayout, request: Mapping[str, Any], stop: StopControl) -> Iterator[None]:
    """One process across every component DB; SQLite locks alone are not enough."""
    scope = {"job_id": request["job_id"], "request_sha256": request_digest(request)}
    with acquire_kernel_lease(layout.root / "attempt.lock", format_name="rh-retained-rebuild-v1", scope=scope):
        with stop.installed():
            yield


def open_target(layout: JobLayout, request: Mapping[str, Any], *, create: bool, read_only: bool = False) -> sqlite3.Connection:
    """Load the exact native artifact before any target transaction."""
    software = request["software"]
    if (software["format_id"] not in (LEGACY_FORMAT_ID, FORMAT_ID) or software["algorithm_id"] != ALGORITHM_ID
            or os.environ.get(NATIVE_SHA256_ENV) != software["native_sha256"]):
        raise RebuildContractError("selected implementation differs from retained request")
    # The request binds the canonical semantic projection contract. The native
    # descriptor's similarly named profile binds its physical format, Unicode
    # configuration and schema; it is not this semantic digest. Check semantics
    # before even creating the target file. attach() admits the exact native
    # artifact and format; native descriptor consumers bind its physical profile.
    _bind_semantic_projection(request)
    database = layout.workspace.database
    existed = database.exists()
    if existed:
        _plain(database)
    elif not create:
        raise RebuildContractError("retained target does not exist")
    read_only = read_only or existed and not bool(_plain(database).st_mode & 0o222)
    connection = (_connect_workspace(database, read_only=True, immutable=True) if read_only
                  else connect_working(database, create=create))
    try:
        bridge = attach(connection)
        if (bridge.library_sha256 != software["native_sha256"]
                or bridge.format_id != software["format_id"]):
            raise RebuildContractError("loaded native implementation or construction format differs from request")
        # Two active SQLite owners plus native workers do not each receive the
        # full aggregate RAM allowance. No corpus-sized TEMP table is introduced.
        connection.execute(f"PRAGMA cache_size=-{max(1, resource_plan(request)['sqlite_cache_bytes'] // 1024)}")
        if read_only:
            connection.execute("PRAGMA query_only=ON")
        known = connection.execute("SELECT 1 FROM sqlite_master WHERE name='rhx_rebuild_job'").fetchone()
        if known is None:
            objects = connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            if read_only or not create or objects is not None:
                raise RebuildContractError("existing target lacks its exact retained-job checkpoint")
            # Recover an empty target created before the initial tiny catalog
            # transaction. Never reset or overwrite an existing output schema.
            connection.execute("BEGIN IMMEDIATE")
            try:
                RetainedJob.initialize(connection, request)
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return connection
    except BaseException:
        connection.close()
        raise


class MaterializationStage:
    """Adapt the existing input owner to the target's authoritative transaction."""

    def __init__(self, job: RetainedJob, layout: JobLayout) -> None:
        self.job, self.layout = job, layout
        self.materializer = InputMaterializer(job.connection,
            backup_root=job.request["source"]["backup_root"],
            manifest_sha256=job.request["source"]["manifest_sha256"], target_root=layout.workspace.root)
        bind_manifest(job.request, self.materializer.manifest)

    def step(self) -> None:
        job = self.job
        self.layout.require_disk_headroom(job.request)
        self.materializer.prepare(job.state["components"].get("input"))

        def unit(_connection: sqlite3.Connection, budget: Mapping[str, int]) -> Mapping[str, Any]:
            deadline = time.monotonic() + budget["unit_target_ms"] / 1000
            step = self.materializer.step(job.state["components"].get("input"),
                byte_budget=budget["max_bytes"], row_budget=budget["max_units"],
                should_stop=lambda: job.stop.requested or time.monotonic() >= deadline)
            state = dict(job.state)
            state["components"] = {**state["components"], "input": step.cursor}
            phase = "authentication" if step.done else step.cursor["phase"]
            units = "source_rows" if phase == "source_copy" else "bytes"
            completed = step.cursor["rows"] if units == "source_rows" else step.cursor["verified_bytes"]
            if step.done:
                units, completed = "journal_rows", 0
            state.update(phase=phase, unit=units, completed_units=completed,
                         completed_bytes=0 if step.done else step.cursor["copied_bytes"])
            return state

        def observation():
            cursor = job.state["components"]["input"]
            # Input hashing and CAS copying are different completed work. The
            # full input hash total is not a denominator for later copy work.
            copying = cursor["phase"] == "cas_copy"
            work = job.state["completed_units"]
            if copying:
                work = cursor["copied_bytes"]
            job.observe({"unit": job.state["unit"], "completed_units": work,
                "total_units": self.materializer.input_bytes if cursor["phase"] == "input_verification" else None,
                "pending_units": None, "read_bytes": cursor["verified_bytes"],
                "written_bytes": cursor["copied_bytes"]}, stage=job.state["phase"])

        job.run_unit(unit, observation=observation)
        if job.state["phase"] == "authentication":
            self.materializer.close()

    def close(self) -> None:
        self.materializer.close()
