"""Private completed-catch-up image and same-inode restoration.

Root must issue exact stopped/reader-free admission and mount protected
originals/source/CAS/evidence read-only. This staging-only owner does not infer
reader containment from a kernel lease or silently ignore SQLite sidecars.

This is deliberately an opaque recovery image, not a runnable clone, BackupSet,
root rebind, new native publication, or general retention service. It copies one
clean database and its small deletion fence. Existing immutable CAS/source and
all provenance remain retained references. No image or database is deleted.
"""
from __future__ import annotations

from contextlib import ExitStack, closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import time

from research_core import native_store, native_store_profile as profile
from research_core import retained_migration_catchup as catchup
from research_core import retained_migration_seed as seed
from research_core import workspace_recovery as recovery, workspace_store as store
from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
from research_core.retained_rebuild_contract import validate_id
from research_core.retained_rebuild_input import (
    ResumableFileTarget, _identity, _plain, _read_chunk,
)
from research_core.retained_rebuild_job import StopControl, StopRequested, atomic_snapshot
from research_core.retained_rebuild_native import sha256_step
from research_core.workspace_operation_lease import acquire_kernel_lease
from research_core.workspace_paths import PRIVATE_RESTORE_MARKER, WorkspacePaths
from research_core.workspace_retained_derivative import _disjoint, _new_directory
from research_core.workspace_schema import _WorkspaceConnection

SCHEMA = "research_core.private_c_protection.v1"
MARKER = PRIVATE_RESTORE_MARKER
ADMISSION = "research_core.private_c_protection_admission.v1"
MAX_CHUNK = 64 * 1024 * 1024
MAX_METADATA = 8 * 1024 * 1024
CHECKPOINT_FIELDS = frozenset({"target", "project_id", "native_cut", "descriptor", "metadata_sha256",
    "seed_result_sha256", "catchup_binding_sha256", "catchup_result_sha256", "cursor_sha256",
    "execution_sha256", "source_binding_sha256", "source_root", "source_manifest_sha256",
    "deletion_fence_sha256"})
BINDING_FIELDS = frozenset({"schema", "action", "target_root", "mission_id", "project_id",
    "database_identity", "target_directory_identity", "image_root", "state_root", "source_identity",
    "image_directory_identity", "state_directory_identity", "restore_from",
    "checkpoint", "retained_references", "byte_budget", "disk_reserve_bytes", "image_receipt"})
RECEIPT_FIELDS = frozenset({"schema", "status", "action", "binding_sha256", "checkpoint",
    "database_sha256", "database_bytes", "image_identity", "retained_references",
    "same_target_incarnation", "ordinary_store_eligible", "maximum_repeated_bytes", "canonical_effect"})


def fail(message):
    raise recovery.RecoveryError("private_c_protection_invalid", message)


def sha(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def identity(value, length):
    return isinstance(value, list) and len(value) == length and all(type(n) is int and n >= 0 for n in value)


def canonical_path(value):
    if not isinstance(value, str):
        fail("path must be a canonical absolute string")
    path = Path(value)
    if not path.is_absolute() or path != path.resolve(strict=False):
        fail("path must be canonical and absolute")
    return path


def validate_binding(binding):
    if (not isinstance(binding, dict) or set(binding) != BINDING_FIELDS
            or binding["schema"] != SCHEMA or binding["action"] not in {"protect", "restore"}
            or any(not isinstance(binding[k], str) or not binding[k].strip() for k in ("project_id", "mission_id"))
            or not identity(binding["database_identity"], 2) or not identity(binding["target_directory_identity"], 2)
            or not identity(binding["image_directory_identity"], 2) or not identity(binding["state_directory_identity"], 2)
            or not identity(binding["source_identity"], 7) or binding["source_identity"][2] <= 0
            or type(binding["byte_budget"]) is not int or not 0 < binding["byte_budget"] <= MAX_CHUNK
            or type(binding["disk_reserve_bytes"]) is not int or binding["disk_reserve_bytes"] < 2 * 1024 ** 3):
        fail("invalid closed private C binding")
    boundary = binding["checkpoint"]
    if (not isinstance(boundary, dict) or set(boundary) != CHECKPOINT_FIELDS
            or not isinstance(boundary["target"], dict)
            or set(boundary["target"]) != {"workspace_root", "root_identity", "database_identity"}
            or boundary["target"]["workspace_root"] != binding["target_root"]
            or boundary["target"]["database_identity"] != binding["database_identity"]
            or not catchup._digest(boundary["target"]["root_identity"])
            or boundary["project_id"] != binding["project_id"]
            or type(boundary["native_cut"]) is not int or boundary["native_cut"] <= 0
            or any(not catchup._digest(boundary[name]) for name in CHECKPOINT_FIELDS
                if name.endswith("sha256") and name != "execution_sha256")
            or boundary["execution_sha256"] is not None and not catchup._digest(boundary["execution_sha256"])):
        fail("invalid exact completed C checkpoint")
    native_store.validate_descriptor(boundary["descriptor"])
    roots = [canonical_path(binding[name]) for name in ("target_root", "image_root", "state_root")]
    _disjoint(*roots, canonical_path(boundary["source_root"]))
    refs = binding["retained_references"]
    if not isinstance(refs, list) or not 1 <= len(refs) <= 32:
        fail("bounded retained source/evidence references are required")
    paths = set()
    for item in refs:
        if (not isinstance(item, dict) or set(item) != {"path", "identity", "directory"}
                or type(item["directory"]) is not bool or not identity(item["identity"], 2 if item["directory"] else 7)):
            fail("invalid retained reference")
        path = canonical_path(item["path"])
        if str(path) in paths or any(path == root or root in path.parents or path in root.parents for root in roots[1:]):
            fail("retained reference overlaps recovery output or is repeated")
        paths.add(str(path))
    if not any(item["path"] == boundary["source_root"] and item["directory"] for item in refs):
        fail("immutable source C custody must remain a retained reference")
    if binding["action"] == "protect":
        if (binding["image_receipt"] is not None or binding["restore_from"] is not None
                or binding["source_identity"][:2] != binding["database_identity"]):
            fail("protection source must be the exact private C database")
    else:
        receipt = binding["image_receipt"]
        if (not isinstance(receipt, dict) or set(receipt) != RECEIPT_FIELDS
                or receipt["schema"] != SCHEMA or receipt["status"] != "complete" or receipt["action"] != "protect"
                or not catchup._digest(receipt["binding_sha256"]) or not catchup._digest(receipt["database_sha256"])
                or receipt["checkpoint"] != boundary or receipt["same_target_incarnation"] != binding["database_identity"]
                or receipt["retained_references"] != refs or receipt["ordinary_store_eligible"] is not False
                or receipt["canonical_effect"] != "none" or not identity(receipt["image_identity"], 7)
                or receipt["image_identity"][:4] != binding["source_identity"][:4]
                or receipt["database_bytes"] != binding["source_identity"][2]
                or binding["source_identity"][:2] == binding["database_identity"]
                or type(receipt["maximum_repeated_bytes"]) is not int
                or not 0 < receipt["maximum_repeated_bytes"] <= MAX_CHUNK):
            fail("restore requires the exact protected independent C image receipt")
        start = binding["restore_from"]
        if (not isinstance(start, dict) or set(start) != {"project_commit", "metadata_sha256",
                "native_manifest_sha256", "profile_witness_sha256"}
                or type(start["project_commit"]) is not int or start["project_commit"] < boundary["native_cut"]
                or any(not catchup._digest(start[name]) for name in start if name.endswith("sha256"))):
            fail("restore must name its exact stopped post-C rehearsal boundary")
    return binding


def small(path, maximum=MAX_METADATA):
    path = Path(path)
    pin = _identity(_plain(path))
    if not 0 < pin[2] <= maximum:
        fail("bounded metadata extent differs")
    raw = _read_chunk(path, 0, pin[2], pin, protected=False)
    value = loads_strict_json_bytes(raw)
    if canonical_json_bytes(value) != raw:
        fail("metadata is not canonical")
    return value


def clean(database):
    # Even a zero-byte WAL/SHM is an unresolved open/checkpoint lifecycle here.
    # This owner never checkpoints, unlinks, ignores, or consumes a sidecar.
    seed._sidecar_free(database)


def stopped_boundary(database, paths, project_id):
    """Read exact inactive rehearsal scalars, not an ordinary Store admission."""
    clean(database)
    pin = _identity(_plain(database))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        row = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        if row is None:
            fail("restore predecessor metadata is absent")
        metadata = dict(row)
        if (metadata["project_id"] != project_id or metadata["root_identity"] != paths.root_identity
                or metadata["current_writer_epoch"] is not None or metadata["lifecycle"] not in {"offline", "quiesced"}
                or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone()):
            fail("restore predecessor is not inactive at the exact target")
        raw, _ = seed._manifest(connection)
        witness = connection.execute("SELECT witness_sha256 FROM rhx_store_profile WHERE singleton=1").fetchone()
        if witness is None or not catchup._digest(witness[0]):
            fail("restore predecessor profile receipt is absent")
        value = {"project_commit": metadata["current_project_commit"], "metadata_sha256": sha(metadata),
            "native_manifest_sha256": hashlib.sha256(raw).hexdigest(), "profile_witness_sha256": witness[0]}
    clean(database)
    if _identity(_plain(database)) != pin:
        fail("restore predecessor changed during admission")
    return value


def complete_boundary(database, paths):
    """Bounded exact-C admission; no native load or whole-corpus audit."""
    clean(database)
    pin = _identity(_plain(database))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1",
                               uri=True, isolation_level=None)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        catchup._target_schema(connection, started=True)
        seed_binding, seed_result = profile._migration_control(connection, seed.TABLE, seed.DDL)
        binding, result = profile._migration_control(
            connection, catchup.TABLE, catchup.control_ddl(connection))
        catchup.validate_completed_receipt(binding, result, seed_result=seed_result)
        seed_again, result_again, original = catchup._seed_record(connection, sha(seed_result))
        if seed_binding != seed_again or seed_result != result_again or original != binding["original_witness"]:
            fail("completed C original/seed provenance differs")
        metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
        expected = dict(binding["source_metadata"], root_identity=paths.root_identity)
        if (metadata != expected or metadata["current_writer_epoch"] is not None
                or metadata["lifecycle"] not in {"quiesced", "offline"}
                or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone()
                or result["target"] != {"workspace_root": str(paths.root),
                    "root_identity": paths.root_identity,
                    "database_identity": binding["target"]["database_identity"]}
                or catchup._manifest_descriptor(connection, result["descriptor"]) != result["native_cut"]):
            fail("database is not its inactive, complete private C boundary")
        raw = connection.execute(f"SELECT length(CAST(cursor_json AS BLOB)),"
            f"substr(cursor_json,1,1048577) FROM {catchup.TABLE} WHERE singleton=1").fetchone()
        if raw is None or not 0 < raw[0] <= 1048576:
            fail("completed private cursor exceeds its bound")
        cursor = loads_strict_json_bytes(raw[1].encode())
        if (cursor["phase"] != "complete" or cursor["native_cut"] != result["native_cut"]
                or cursor["descriptor"] != result["descriptor"]):
            fail("completed result and durable cursor differ")
        execution = catchup.execution_record(connection)
        if execution != result.get("execution"):
            fail("completed execution fence differs")
        if execution is not None:
            catchup.validate_execution_record(binding, execution, boundary={
                "native_cut": cursor["native_cut"], "units": cursor["units"],
                "descriptor": cursor["descriptor"]})
        value = {"target": binding["target"], "project_id": metadata["project_id"], "native_cut": result["native_cut"],
            "descriptor": result["descriptor"], "metadata_sha256": sha(metadata),
            "seed_result_sha256": sha(seed_result), "catchup_binding_sha256": sha(binding),
            "catchup_result_sha256": sha(result), "cursor_sha256": sha(cursor),
            "execution_sha256": None if execution is None else sha(execution),
            "source_binding_sha256": binding["source_binding_sha256"],
            "source_root": binding["source_root"],
            "source_manifest_sha256": binding["source_manifest_sha256"],
            "deletion_fence_sha256": result["deletion_fence_sha256"]}
    clean(database)
    if _identity(_plain(database)) != pin:
        fail("private C changed during bounded admission")
    return value


def save_private(path, value):
    # Hash state can contain pending source bytes. This stays in a private0700
    # state directory, never in progress/result stdout or the public receipt.
    if len(canonical_json_bytes(value)) > MAX_METADATA:
        fail("private state exceeds its metadata bound")
    atomic_snapshot(path, value)


class ByteJob:
    """Root-issued boundary admission + one fsynced byte cursor per attempt.

    `binding` is a stable root-issued canonical record, not inferred from a
    progress file. A fresh root-owned attempt admission separately pins the
    current cursor and current reader/process-free target observation. The
    public run entrypoint validates both under the canonical leases.
    """

    def __init__(self, binding, *, attempt_id, stop=None):
        validate_binding(binding)
        validate_id(attempt_id, "private C attempt")
        self.binding, self.digest = binding, sha(binding)
        target, _, _ = recovery._validated_staging_target_path(
            Path(binding["target_root"]), mission_id=binding["mission_id"])
        recovery._require_provider_free_staging_environment(
            target_root=target, mission_id=binding["mission_id"])
        self.paths = WorkspacePaths.from_root(target)
        self.image_root, self.state_root = Path(binding["image_root"]), Path(binding["state_root"])
        _disjoint(target, self.image_root, self.state_root, Path(binding["checkpoint"]["source_root"]))
        for path in (self.image_root, self.state_root):
            recovery._reject_production_path(path, label="private C recovery image/state")
            _plain(path, directory=True)  # Exact directories pre-created by issuer.
        # Image custody may already have been root-sealed before restore. Never
        # demand a writable directory or change its protection to resume.
        if binding["action"] == "restore":
            _plain(self.image_root, directory=True, protected=True)
        else:
            _new_directory(self.image_root)
        _new_directory(self.state_root)
        self.image = self.image_root / "workspace.sqlite3"
        self.marker = target / MARKER
        self.files = ResumableFileTarget(self.image_root)
        self.attempt_id, self.stop = attempt_id, stop or StopControl()
        self.admission_sha256 = None
        self.state_file = self.state_root / "state.json"
        self.state = None
        self.hasher = None

    def identity_checks(self):
        b = self.binding
        if (_identity(_plain(self.paths.root, directory=True))[:2] != b["target_directory_identity"]
                or _identity(_plain(self.paths.database))[:2] != b["database_identity"]
                or self.paths.root_identity != b["checkpoint"]["target"]["root_identity"]):
            fail("original private target incarnation changed")
        for path, key in ((self.image_root, "image_directory_identity"), (self.state_root, "state_directory_identity")):
            if _identity(_plain(path, directory=True))[:2] != b[key]:
                fail("image or private cursor directory incarnation changed")
        clean(self.paths.database)
        for item in b["retained_references"]:
            if set(item) != {"path", "identity", "directory"}:
                fail("retained reference has undeclared fields")
            pin = _identity(_plain(Path(item["path"]), directory=item["directory"], protected=True))
            if (pin[:2] if item["directory"] else pin) != item["identity"]:
                fail("retained source/CAS/evidence reference changed")
        source = self.paths.database if b["action"] == "protect" else self.image
        if _identity(_plain(source, protected=b["action"] == "restore")) != b["source_identity"]:
            fail("admitted byte source identity changed")
        if self.state is not None and b["action"] == "restore" and self.state["phase"] in {"copy", "verify"}:
            self.check_marker()

    def open(self, expected_cursor_sha256):
        self.identity_checks()
        if self.state_file.exists():
            saved = small(self.state_file)
            if set(saved) != {"binding_sha256", "cursor"} or saved["binding_sha256"] != self.digest:
                fail("state belongs to another protected boundary")
            self.state = saved["cursor"]
            if sha(self.state) != expected_cursor_sha256:
                fail("fresh attempt does not name exact durable cursor")
        else:
            if expected_cursor_sha256 is not None:
                fail("expected recovery state is missing")
            if self.binding["action"] == "protect":
                if self.marker.exists() or self.marker.is_symlink() or self.image.exists():
                    fail("unbound image or existing restore fence")
                if complete_boundary(self.paths.database, self.paths) != self.binding["checkpoint"]:
                    fail("root-issued completed C boundary differs")
            elif self.marker.exists() or self.marker.is_symlink():
                fail("existing restore marker has no matching durable operation")
            elif stopped_boundary(self.paths.database, self.paths, self.binding["project_id"]) != self.binding["restore_from"]:
                fail("restore predecessor differs from its admitted disposable rehearsal boundary")
            self.state = {"phase": "prepare", "offset": 0, "hash": None,
                "target_identity": None, "final_identity": None, "marker_identity": None,
                "units": 0, "database_sha256": None,
                "receipt": None}
            self.save()
        keys = {"phase", "offset", "hash", "target_identity", "final_identity", "marker_identity",
                "units", "database_sha256", "receipt"}
        s = self.state
        if (set(s) != keys or s["phase"] not in {"prepare", "copy", "verify", "complete"}
                or type(s["offset"]) is not int or not 0 <= s["offset"] <= self.binding["source_identity"][2]
                or type(s["units"]) is not int or s["units"] < 0):
            fail("invalid private byte cursor")
        if s["hash"] is not None:
            raw = bytes.fromhex(s["hash"])
            if len(raw) != 192 or int.from_bytes(raw[16:24], "big") != s["offset"]:
                fail("resumable SHA and byte cursor differ")
        elif s["offset"]:
            fail("byte cursor has no hash state")
        if s["phase"] in {"verify", "complete"}:
            if (s["offset"] != self.binding["source_identity"][2] or not identity(s["final_identity"], 7)
                    or s["final_identity"][:2] != s["target_identity"] or not catchup._digest(s["database_sha256"])):
                fail("completed byte cursor lacks exact destination identity")
            self.check_final_identity()
        if s["phase"] == "complete" and (not isinstance(s["receipt"], dict)
                or set(s["receipt"]) != RECEIPT_FIELDS or s["receipt"]["binding_sha256"] != self.digest
                or s["receipt"]["database_sha256"] != s["database_sha256"]):
            fail("completed durable receipt differs")

    def save(self):
        save_private(self.state_file, {"binding_sha256": self.digest, "cursor": self.state})

    def marker_value(self):
        return {"schema": SCHEMA, "binding_sha256": self.digest,
            "target_root": str(self.paths.root), "database_identity": self.binding["database_identity"],
            "state_root": str(self.state_root), "image_root": str(self.image_root)}

    def check_marker(self):
        pin = _identity(_plain(self.marker, protected=True))
        if small(self.marker, 16384) != self.marker_value():
            fail("restore fence differs from exact retained operation")
        if self.state["marker_identity"] is not None and pin != self.state["marker_identity"]:
            fail("restore fence incarnation changed")

    def check_final_identity(self):
        destination = self.image if self.binding["action"] == "protect" else self.paths.database
        if _identity(_plain(destination, protected=self.binding["action"] == "protect")) != self.state["final_identity"]:
            fail("completed destination custody changed after streamed verification")

    def prepare(self):
        if self.binding["action"] == "protect":
            self.files._open_part("workspace.sqlite3", self.state)
        else:
            receipt = self.binding["image_receipt"]
            if (not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA
                    or receipt.get("status") != "complete" or receipt.get("action") != "protect"
                    or receipt.get("checkpoint") != self.binding["checkpoint"]
                    or receipt.get("database_bytes") != self.binding["source_identity"][2]
                    or receipt.get("image_identity", [])[:4] != self.binding["source_identity"][:4]
                    or receipt.get("retained_references") != self.binding["retained_references"]):
                fail("restore does not name exact completed protected C image")
            # A crash may leave a still-prepare cursor and the already-created
            # marker, but no payload is written until copy phase is durable.
            if stopped_boundary(self.paths.database, self.paths, self.binding["project_id"]) != self.binding["restore_from"]:
                fail("restore predecessor changed before its first overwrite")
            # Protect bytes first; no SQL is opened on the target after this
            # durable fence until all bytes are restored and verified.
            if self.marker.exists() or self.marker.is_symlink():
                self.check_marker()
                recovery._fsync_directory(self.paths.root)
            else:
                recovery._write_exclusive(self.marker, canonical_json_bytes(self.marker_value()), read_only=True)
                recovery._fsync_directory(self.paths.root)
            self.state["marker_identity"] = _identity(_plain(self.marker, protected=True))
            self.state["target_identity"] = self.binding["database_identity"]
        self.state["phase"] = "copy"

    def copy(self):
        s, b = self.state, self.binding
        offset, total = s["offset"], b["source_identity"][2]
        source = self.paths.database if b["action"] == "protect" else self.image
        amount = min(b["byte_budget"], total - offset)
        chunk = _read_chunk(source, offset, amount, b["source_identity"], protected=b["action"] == "restore")
        final = offset + amount == total
        hashed, digest = sha256_step(self.hasher, None if s["hash"] is None else bytes.fromhex(s["hash"]), chunk, final)
        if final and b["action"] == "restore" and digest.hex() != b["image_receipt"]["database_sha256"]:
            fail("protected image digest differs; keep recovery fence")
        if b["action"] == "protect":
            if shutil.disk_usage(self.image_root).free <= total - offset + b["disk_reserve_bytes"]:
                fail("insufficient remaining image capacity; preserve partial")
            self.files._write_chunk("workspace.sqlite3", s, chunk, offset, final=final)
            destination = self.image if final else self.files._part("workspace.sqlite3")
        else:
            self.check_marker()
            destination = self.paths.database
            descriptor = os.open(destination, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(descriptor, "r+b") as stream:
                if _identity(os.fstat(stream.fileno()))[:2] != b["database_identity"]:
                    fail("restore target changed while opening")
                stream.seek(offset)
                if stream.write(chunk) != len(chunk):
                    fail("short restore write")
                if final:
                    stream.truncate(total)  # Only now remove a post-C extra tail.
                stream.flush()
                os.fsync(stream.fileno())
        pin = _identity(_plain(destination))
        if pin[:2] != s["target_identity"] or _read_chunk(destination, offset, amount, pin, protected=False) != chunk:
            fail("fsynced destination bytes failed immediate readback")
        s.update(offset=offset + amount, hash=hashed.hex())
        if final:
            s.update(phase="verify", database_sha256=digest.hex(), final_identity=pin)

    def verify(self):
        b, s = self.binding, self.state
        self.check_final_identity()
        if b["action"] == "restore":
            self.check_marker()
        database = self.image if b["action"] == "protect" else self.paths.database
        if _identity(_plain(database))[2] != b["source_identity"][2]:
            fail("completed image/restore extent differs")
        if complete_boundary(database, self.paths) != b["checkpoint"]:
            fail("restored private C scalar/control boundary differs")
        fence = self.paths.root / "deletion_fence.json"
        # Rehearsal publication and a Context-only successor do not alter this
        # file. Any drift requires a new recovery decision, not blind overwrite.
        value = small(fence, 1048576)
        if sha(value) != b["checkpoint"]["deletion_fence_sha256"]:
            fail("retained deletion fence differs; keep restore fence")
        if b["action"] == "protect":
            saved_fence = self.image_root / "deletion_fence.json"
            if saved_fence.exists():
                if small(saved_fence, 1048576) != value:
                    fail("existing recovery deletion-fence copy differs")
                recovery._fsync_directory(self.image_root)
            else:
                recovery._write_exclusive(saved_fence, canonical_json_bytes(value), read_only=True)
                recovery._fsync_directory(self.image_root)
        s["receipt"] = {"schema": SCHEMA, "status": "complete", "action": b["action"],
            "binding_sha256": self.digest, "checkpoint": b["checkpoint"],
            "database_sha256": s["database_sha256"], "database_bytes": s["offset"],
            "image_identity": _identity(_plain(self.image, protected=True)),
            "retained_references": b["retained_references"],
            "same_target_incarnation": b["database_identity"], "ordinary_store_eligible": False,
            "maximum_repeated_bytes": b["byte_budget"], "canonical_effect": "none"}
        s["phase"] = "complete"
        self.check_final_identity()

    def readback(self, status, *, terminal=False, failure=None):
        s = self.state or {}
        value = {"schema": SCHEMA, "status": status, "action": self.binding["action"],
            "attempt_id": self.attempt_id, "binding_sha256": self.digest,
            "admission_sha256": self.admission_sha256,
            "observed_at": recovery._now(), "phase": s.get("phase", "admission"),
            "completed_bytes": s.get("offset", 0), "total_bytes": self.binding["source_identity"][2],
            "units": s.get("units", 0), "maximum_repeated_bytes": self.binding["byte_budget"],
            "cursor_sha256": None if not s else sha(s), "failure": failure,
            "restore_fenced": self.marker.exists() or self.marker.is_symlink()}
        atomic_snapshot(self.state_root / "progress.json", value)
        atomic_snapshot(self.state_root / f"{self.attempt_id}.progress.json", value)
        if terminal:
            atomic_snapshot(self.state_root / f"{self.attempt_id}.result.json", value)
        return value

    def run(self, *, expected_cursor_sha256, max_units=None):
        if any((self.state_root / f"{self.attempt_id}.{kind}.json").exists() for kind in ("progress", "result")):
            fail("attempt already has evidence; reconcile and issue a fresh attempt")
        self.open(expected_cursor_sha256)
        self.readback("active")
        emitted, units = time.monotonic(), 0
        try:
            while self.state["phase"] != "complete":
                self.stop.check()
                if max_units is not None and units >= max_units:
                    return self.readback("stopped", terminal=True)
                self.identity_checks()
                before = self.state["phase"]
                getattr(self, before)()
                self.state["units"] += 1
                self.identity_checks()
                self.save()
                units += 1
                if before != self.state["phase"] or time.monotonic() - emitted >= 1:
                    self.readback("active")
                    emitted = time.monotonic()
            # Completion is durable before fence clearance; an interrupted
            # clearance resumes here, rechecks C and then removes only marker.
            self.check_final_identity()
            if complete_boundary(self.image if self.binding["action"] == "protect" else self.paths.database,
                                 self.paths) != self.binding["checkpoint"]:
                fail("completed private C boundary changed")
            atomic_snapshot(self.state_root / "receipt.json", self.state["receipt"])
            if self.binding["action"] == "restore":
                if self.marker.exists() or self.marker.is_symlink():
                    self.check_marker()
                    self.marker.unlink()
                # Retry may observe an earlier unlink whose directory fsync
                # was interrupted. Absence alone is not durable clearance.
                recovery._fsync_directory(self.paths.root)
            return self.readback("complete", terminal=True)
        except StopRequested:
            return self.readback("stopped", terminal=True)
        except BaseException as error:
            if self.state_file.exists():
                self.state = small(self.state_file)["cursor"]
            self.readback("failed", terminal=True, failure=type(error).__name__)
            raise


def run(*, binding_path, binding_sha256, admission_path, admission_sha256, attempt_id, stop=None, max_units=None):
    """Run one root-admitted protection/restore attempt; never infer authority.

    Required issuer evidence: exact target root/inode/current stat, no live
    Mission/build/import/publisher/probe or SQLite reader handle, absent WAL/SHM/
    journal, protected originals/CAS/source/receipts and finite capacity.
    A restore additionally names the qualified image receipt and the disposable
    post-C rehearsal boundary it may replace. Never infer authority from image
    existence. No operation is launched merely by importing this module.
    """
    validate_id(attempt_id, "private C attempt")
    if max_units is not None and (type(max_units) is not int or max_units <= 0):
        fail("max_units must be a positive integer")
    binding = validate_binding(catchup._record(binding_path, binding_sha256, issuer=True))
    admitted = catchup._record(admission_path, admission_sha256, issuer=True)
    keys = {"schema", "status", "attempt_id", "binding_sha256", "cursor_sha256", "target_identity",
        "target_directory_identity", "process_free", "readers_absent", "eligibility_evidence_sha256",
        "qualification_sha256"}
    if (not isinstance(admitted, dict) or set(admitted) != keys or admitted["schema"] != ADMISSION
            or admitted["status"] != "admitted" or admitted["attempt_id"] != attempt_id
            or admitted["binding_sha256"] != binding_sha256
            or admitted["cursor_sha256"] is not None and not catchup._digest(admitted["cursor_sha256"])
            or not identity(admitted["target_identity"], 7)
            or admitted["target_identity"][:2] != binding["database_identity"]
            or admitted["target_directory_identity"] != binding["target_directory_identity"]
            or admitted["process_free"] is not True or admitted["readers_absent"] is not True
            or not catchup._digest(admitted["eligibility_evidence_sha256"])
            or not catchup._digest(admitted["qualification_sha256"])):
        fail("fresh exact stopped-target admission is required")
    # Validate roots and custody before creating any new state/image directory.
    for source in (Path(binding_path), Path(admission_path)):
        for output in (Path(binding["image_root"]), Path(binding["state_root"])):
            if source == output or output in source.parents:
                fail("issued input cannot reside inside mutable output")
    job = ByteJob(binding, attempt_id=attempt_id, stop=stop)
    job.admission_sha256 = admission_sha256
    try:
        with ExitStack() as stack:
            scope = {"target_root": str(job.paths.root), "state_root": str(job.state_root)}
            stack.enter_context(acquire_kernel_lease(recovery._staging_import_lock_path(job.paths.root),
                format_name=SCHEMA, scope=scope))
            stack.enter_context(acquire_kernel_lease(job.state_root / "attempt.lock", format_name=SCHEMA, scope=scope))
            # Same canonical source-claim lease, without ordinary Store opening
            # or bypassing the persistent restore fence through a public flag.
            stack.enter_context(acquire_kernel_lease(job.paths.root.parent / f".{job.paths.root.name}{store._CHECKPOINT_SOURCE_LOCK}",
                format_name="research-workspace-checkpoint-source-lock-v1",
                scope={"project_id": binding["project_id"], "root_identity": job.paths.root_identity}))
            stack.enter_context(job.stop.installed())
            if _identity(_plain(job.paths.database)) != admitted["target_identity"]:
                fail("stopped target changed since fresh admission")
            job.hasher = sqlite3.connect(":memory:", isolation_level=None, factory=_WorkspaceConnection)
            # This connection hashes supplied chunks only; it never opens the
            # target or source database. An ordinary target-bound writer grant
            # must not be misapplied to :memory: (or bypass a restore marker).
            job.hasher._native_store_bridge = native_store.NativeConnection(job.hasher,
                library_binding=(os.environ.get("RH_NATIVE_INDEX_LIBRARY"),
                                 os.environ.get("RH_NATIVE_INDEX_SHA256")))
            return job.run(expected_cursor_sha256=admitted["cursor_sha256"], max_units=max_units)
    finally:
        if job.hasher is not None:
            job.hasher.close()
