"""Checkpointed input bytes and side-by-side scientific materialization.

The caller owns the unpublished output connection and persists ``InputStep.cursor``
in that SAME transaction. Nothing here commits, deletes a generation, captures a
live Store, publishes a native profile, or grants Evidence read authority.

Call ``prepare(cursor)`` outside the transaction, then ``step`` inside it. After
committing the final step, call ``close`` outside a transaction to detach the
immutable input and restore FK enforcement. FK/row/source semantic qualification
is separate: copying bytes is not an integrity audit.

This checks the pinned manifest and every declared input file, not the absence of
unreferenced entries in the portable BackupSet tree. The input custody owner keeps
that separate closed-tree/retention obligation. No unlisted input is opened.

Manifest parsing/canonicalization is one metadata-sized indivisible operation.
Likewise SQLite copies a single scientific row without splitting its SQL value.
Their measured size/duration must participate in actual scale qualification; no
arbitrary scientific size cap disguises those costs. File hashing/copying is
byte-bounded and uses the exact resumable SHA256 owner, never chunk-Merkle hashes.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import ctypes
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import time
from typing import Any, Callable, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .retained_rebuild_contract import RebuildContractError
from . import workspace_recovery as recovery
from . import workspace_schema as schema
from .workspace_paths import _assert_no_reparse_chain, normalize_logical_path

_ALIAS = "retained_input"
_VERSION = 1
_PHASES = ("input_verification", "source_copy", "cas_copy", "done")


class InputMaterializationError(RebuildContractError):
    """Content-free input/copy contract failure."""


def _fail(message: str) -> None:
    raise InputMaterializationError(message)


def _identity(entry: os.stat_result) -> list[int]:
    # Windows path stat and descriptor stat can disagree about whether ctime
    # means birth or metadata-change time. Use their shared explicit birth time,
    # preserving the path-derived identity already saved by Windows receivers.
    timestamp = entry.st_ctime_ns
    if os.name == "nt":
        timestamp = getattr(entry, "st_birthtime_ns", None)
        if type(timestamp) is not int:
            _fail("Windows file identity requires an integer birth timestamp")
    return [entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns,
            timestamp, entry.st_mode, entry.st_nlink]


def _plain(path: Path, *, directory: bool = False, protected: bool = False) -> os.stat_result:
    _assert_no_reparse_chain(path)
    entry = path.lstat()
    if (not (stat.S_ISDIR(entry.st_mode) if directory else stat.S_ISREG(entry.st_mode))
            or not directory and entry.st_nlink != 1):
        _fail("input/output entry is not an independent plain file or directory")
    if protected:
        if (not directory or os.name != "nt") and recovery._write_bit_present((entry.st_mode,)):
            _fail("frozen input custody is writable")
        recovery._verify_windows_paths_write_denied((path,), deny_delete=False)
    return entry


def _child(root: Path, relative: str, *, protected: bool) -> Path:
    if normalize_logical_path(relative) != relative:
        _fail("noncanonical input/output relative path")
    result = root / relative
    for directory in reversed(result.parent.relative_to(root).parents):
        _plain(root / directory, directory=True, protected=protected)
    _plain(result.parent, directory=True, protected=protected)
    _plain(result, protected=protected)
    return result


def _read_chunk(path: Path, offset: int, length: int, expected: list[int], *, protected: bool) -> bytes:
    before = _plain(path, protected=protected)
    if _identity(before) != expected:
        _fail("frozen input changed since its durable boundary")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != expected:
            _fail("input file changed while opening")
        stream.seek(offset)
        result = stream.read(length)
        if len(result) != length or _identity(os.fstat(stream.fileno())) != expected:
            _fail("input file changed while reading")
    if _identity(_plain(path, protected=protected)) != expected:
        _fail("input path changed while reading")
    return result


def _quote(identifier: str) -> str:
    # Identifiers originate in the exact registered schema, never a request.
    return '"' + identifier.replace('"', '""') + '"'


def _mkdirs(root: Path, directory: Path) -> None:
    _plain(root, directory=True)
    current = root
    for component in directory.relative_to(root).parts:
        current = current / component
        if not current.exists():
            current.mkdir(mode=0o700)
            recovery._fsync_directory(current.parent)
        _plain(current, directory=True)


def _flush_file(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _windows_move_write_through(source: Path, destination: Path) -> None:
    """Publish an already-flushed file without copy or replacement."""
    move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
    move.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    move.restype = ctypes.c_int
    if not move(str(source), str(destination), 0x8):  # MOVEFILE_WRITE_THROUGH
        raise ctypes.WinError(ctypes.get_last_error())


def _move_protected_file(source: Path, destination: Path, expected: list[int]) -> None:
    if source.parent != destination.parent:
        _fail("materialization publication must remain in its owned directory")
    if (_identity(_plain(source)) != expected
            or recovery._write_bit_present((expected[5],))):
        _fail("protected materialization differs from its authenticated identity")
    if os.path.lexists(destination):
        _fail("materialization publication destination already exists")
    _windows_move_write_through(source, destination)
    if _identity(_plain(destination)) != expected:
        _fail("protected materialization identity changed during publication")


def _publish_read_only_part(part: Path, destination: Path, expected: list[int]) -> None:
    if os.name == "nt":
        # Data was fsynced through the writable descriptor before protection.
        # FlushFileBuffers rejects the read-only handle formerly opened here.
        # Preserve protection and earn publication through the native barrier.
        _move_protected_file(part, destination, expected)
    else:
        _flush_file(part)
        os.replace(part, destination)
        recovery._fsync_directory(destination.parent)


@dataclass(frozen=True)
class InputStep:
    cursor: dict[str, Any]
    counters: dict[str, int | float | str]
    done: bool


class ResumableFileTarget:
    """Independent fsynced file copies with exact private-cursor recovery.

    The caller durably saves ``target_identity`` before writing any payload and
    saves its byte/hash cursor only after this owner returns. Publication does
    not grant workspace readiness. No input or completed payload is deleted.
    """

    def __init__(self, target: Path | str) -> None:
        self.target = Path(target)
        _plain(self.target, directory=True)

    def _part(self, relative: str) -> Path:
        return self.target / (relative + ".retained-part")

    def _open_part(self, relative: str, state: dict[str, Any]) -> None:
        destination, part = self.target / relative, self._part(relative)
        _mkdirs(self.target, destination.parent)
        if destination.exists():
            _fail("unbound destination already exists")
        try:
            descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            entry = _plain(part)
            # Only an empty orphan can precede the first durable file identity.
            if entry.st_size != 0:
                _fail("unbound nonempty materialization part exists")
        else:
            with os.fdopen(descriptor, "wb") as stream:
                stream.flush()
                os.fsync(stream.fileno())
            recovery._fsync_directory(part.parent)
        entry = _plain(part)
        state["target_identity"] = [entry.st_dev, entry.st_ino]

    def _write_chunk(self, relative: str, state: dict[str, Any], chunk: bytes,
                     offset: int, *, final: bool) -> None:
        destination, part = self.target / relative, self._part(relative)
        # A final rename can survive while its catalog transaction rolls back.
        published = destination.exists()
        path = destination if published else part
        entry = _plain(path)
        if [entry.st_dev, entry.st_ino] != state["target_identity"] or entry.st_size < offset:
            _fail("materialized file differs from its durable identity or extent")
        if published:
            if not final or entry.st_size != offset + len(chunk):
                _fail("published file is inconsistent with the resumed final chunk")
            if recovery._write_bit_present((entry.st_mode,)):
                _fail("published materialization file is writable")
            if _read_chunk(path, offset, len(chunk), _identity(entry), protected=False) != chunk:
                _fail("resumed published tail differs")
            if os.name == "nt":
                # A prior native move may have taken effect without a collected
                # successful return. Re-earn its barrier through only the two
                # already-owned, recoverable names; never unseal or rewrite.
                expected = _identity(entry)
                _move_protected_file(destination, part, expected)
                _move_protected_file(part, destination, expected)
            else:
                # The earlier call may have died after rename but before fsync.
                recovery._fsync_directory(destination.parent)
            return
        if not recovery._write_bit_present((entry.st_mode,)):
            # chmod completed but rename/catalog commit did not. A frozen part
            # is never reopened writable: reconcile its exact final tail, then
            # finish the already-bound publication.
            if (not final or entry.st_size != offset + len(chunk)
                    or _read_chunk(path, offset, len(chunk), _identity(entry), protected=False) != chunk):
                _fail("sealed part differs from resumed final chunk")
            _publish_read_only_part(part, destination, _identity(entry))
            return
        descriptor = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(descriptor, "r+b") as stream:
            opened = os.fstat(stream.fileno())
            if [opened.st_dev, opened.st_ino] != state["target_identity"]:
                _fail("part changed while opening")
            # Trim only this identified part's uncommitted tail after a crash.
            stream.truncate(offset)
            stream.seek(offset)
            stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
            written_identity = _identity(os.fstat(stream.fileno()))
        if final:
            closed_identity = _identity(_plain(part))
            # Windows can finalize the last-write timestamp on handle close.
            # Bind that closed file through the descriptor's identity/extent,
            # not a pre-close timestamp; do not adopt a replacement pathname.
            if (closed_identity[:3] != written_identity[:3]
                    or closed_identity[5:] != written_identity[5:]
                    or os.name == "nt" and closed_identity[4] != written_identity[4]):
                _fail("materialized part changed before read-only protection")
            os.chmod(part, stat.S_IMODE(entry.st_mode) & ~0o222)
            sealed_identity = _identity(_plain(part))
            expected_mode = stat.S_IFMT(written_identity[5]) | (stat.S_IMODE(entry.st_mode) & ~0o222)
            if (sealed_identity[:4] != closed_identity[:4]
                    or sealed_identity[5:] != [expected_mode, written_identity[6]]
                    or os.name == "nt" and sealed_identity[4] != closed_identity[4]):
                _fail("materialized part changed while applying read-only protection")
            _publish_read_only_part(part, destination, sealed_identity)


class InputMaterializer(ResumableFileTarget):
    """One exact portable input and private, unpublished output database.

    ``cursor`` is private durable job state, never public progress JSON: SHA state
    contains up to 63 pending input bytes. ``should_stop`` is a pure cancellation/
    deadline predicate; the caller also installs its SQLite progress handler so an
    unusually costly single SQL row can be interrupted and rolled back.
    """

    def __init__(self, connection: sqlite3.Connection, *, backup_root: Path | str,
                 manifest_sha256: str, target_root: Path | str) -> None:
        if connection.in_transaction:
            _fail("construct input materializer outside a transaction")
        self.connection = connection
        supplied = Path(backup_root)
        target = Path(target_root)
        if not supplied.is_absolute() or not target.is_absolute():
            _fail("input and target roots must be absolute")
        _plain(supplied, directory=True, protected=True)
        _plain(target, directory=True)
        self.root, self.target = supplied.resolve(strict=True), target.resolve(strict=True)
        if self.root == self.target or self.root in self.target.parents or self.target in self.root.parents:
            _fail("input and target trees must be disjoint")
        databases = tuple(connection.execute("PRAGMA database_list"))
        main = next((Path(row[2]).resolve(strict=True) for row in databases if row[1] == "main"), None)
        if main != self.target / "workspace.sqlite3":
            _fail("materializer requires its exact output workspace database")
        target_entry = _plain(self.target / "workspace.sqlite3")
        target_root_entry = _plain(self.target, directory=True)
        if any(row[1] not in ("main", "temp") for row in databases):
            _fail("output already has an attached database")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='rhx_store_profile'").fetchone():
            _fail("scientific copying cannot reopen a published native profile")
        manifest_path = _child(self.root, "manifest.json", protected=True)
        started = time.monotonic()
        manifest_identity = _identity(_plain(manifest_path, protected=True))
        raw = _read_chunk(manifest_path, 0, manifest_identity[2], manifest_identity, protected=True)
        try:
            self.manifest = recovery._manifest_from_payload(loads_strict_json_bytes(raw))
            recovery._require_pinned_completed_backup_manifest(self.manifest, manifest_sha256)
        except Exception as error:
            raise InputMaterializationError("invalid pinned completed BackupSet manifest") from error
        self.manifest_bytes = len(raw)
        manifest = self.manifest
        if (manifest.sqlite_relative_path != "workspace.sqlite3"
                or manifest.store.schema_version != 12 or manifest.store.root_digest_version != 6):
            _fail("retained native rebuild requires the registered schema12/root6 source")
        inventory = [record.to_payload() for record in manifest.evidence_inventory]
        if hashlib.sha256(canonical_json_bytes(inventory)).hexdigest() != manifest.evidence_root_sha256:
            _fail("manifest inventory root differs")
        recovery._validate_backup_relative_paths([
            "manifest.json", "workspace.sqlite3",
            *(record.logical_path for record in manifest.evidence_inventory)])
        self.database = _child(self.root, "workspace.sqlite3", protected=True)
        database_identity = _identity(_plain(self.database, protected=True))
        if database_identity[2] != manifest.sqlite_length:
            _fail("input database length differs from manifest")
        # The fingerprint binds local custody in addition to the canonical pin.
        self.binding = {"manifest": manifest.manifest_sha256,
                        "root": _identity(_plain(self.root, directory=True, protected=True)),
                        "manifest_file": manifest_identity, "database_file": database_identity,
                        "source_path": str(self.root), "target_path": str(self.target),
                        "target_file": [target_entry.st_dev, target_entry.st_ino],
                        "target_root": [target_root_entry.st_dev, target_root_entry.st_ino]}
        self.restorable = frozenset(record.sha256 for record in recovery._restorable_inventory(
            manifest.evidence_inventory, manifest.deletion_directives))
        self.fence = canonical_json_bytes(recovery._deletion_fence_payload(
            manifest.deletion_directives, manifest.tombstones))
        self._check_restore_receipt()
        self.input_bytes = manifest.sqlite_length + sum(item.length for item in manifest.evidence_inventory)
        self.manifest_parse_seconds = time.monotonic() - started
        self._objects: tuple[dict[str, str], ...] | None = None
        self._attached = False

    def _check_restore_receipt(self) -> None:
        manifest = self.manifest
        fence_sha = hashlib.sha256(self.fence).hexdigest()
        files = [{"path": "workspace.sqlite3", "sha256": manifest.sqlite_sha256,
                  "length": manifest.sqlite_length},
                 {"path": "deletion_fence.json", "sha256": fence_sha, "length": len(self.fence)},
                 *({"path": item.logical_path, "sha256": item.sha256, "length": item.length}
                   for item in manifest.evidence_inventory if item.sha256 in self.restorable)]
        tree = hashlib.sha256(canonical_json_bytes(sorted(files, key=lambda item: item["path"]))).hexdigest()
        seal = hashlib.sha256(canonical_json_bytes({
            "format": "research-workspace-read-only-v1", "lifecycle": recovery.RecoveryLifecycle.VERIFIED_READ_ONLY.value,
            "protected_files": sorted(item["path"] for item in files),
            "protected_root_sha256": tree, "writable": False,
            "mission_auto_resume": False, "canonical_effect": "none"})).hexdigest()
        receipt = manifest.restore_test
        if (receipt.evidence_count != len(self.restorable) or receipt.deletion_fence_sha256 != fence_sha
                or receipt.restored_root_sha256 != tree or receipt.read_only_seal_sha256 != seal):
            _fail("restore receipt does not bind the declared input closure")

    def initial_cursor(self) -> dict[str, Any]:
        return {"version": _VERSION, "binding": self.binding, "phase": "input_verification",
                "offset": 0, "hash": None, "object": 0, "table": 0, "after": None,
                "rows": 0, "row_bytes": 0, "largest_row_bytes": 0, "cas": 0,
                "verified_bytes": 0, "copied_bytes": 0, "file_identity": None,
                "target_identity": None, "fence_offset": 0}

    def _cursor(self, cursor: Mapping[str, Any] | None) -> dict[str, Any]:
        state = self.initial_cursor() if cursor is None else dict(cursor)
        if (set(state) != set(self.initial_cursor()) or type(state["version"]) is not int
                or state["version"] != _VERSION):
            _fail("unsupported materialization cursor")
        if state["binding"] != self.binding or state["phase"] not in _PHASES:
            _fail("materialization input, target or cursor identity differs")
        for key in ("offset", "object", "table", "rows", "row_bytes", "largest_row_bytes",
                    "cas", "verified_bytes", "copied_bytes", "fence_offset"):
            if type(state[key]) is not int or state[key] < 0:
                _fail("invalid materialization counter")
        if state["after"] is not None and type(state["after"]) is not int:
            _fail("invalid scientific row cursor")
        if state["cas"] > len(self.manifest.evidence_inventory):
            _fail("invalid CAS cursor")
        if state["hash"] is not None:
            try:
                hashed = bytes.fromhex(state["hash"])
            except (TypeError, ValueError) as error:
                raise InputMaterializationError("invalid private hash checkpoint") from error
            if len(hashed) != 192 or int.from_bytes(hashed[16:24], "big") != state["offset"]:
                _fail("hash and byte cursors differ")
        elif state["offset"]:
            _fail("byte cursor has no hash checkpoint")
        self._check_binding()
        return state

    def _check_binding(self) -> None:
        for path, key, directory in ((self.root, "root", True),
                                     (self.root / "manifest.json", "manifest_file", False),
                                     (self.database, "database_file", False)):
            if _identity(_plain(path, directory=directory, protected=True)) != self.binding[key]:
                _fail("frozen input identity or protection changed")
        for path, key, directory in ((self.target, "target_root", True),
                                     (self.target / "workspace.sqlite3", "target_file", False)):
            entry = _plain(path, directory=directory)
            if [entry.st_dev, entry.st_ino] != self.binding[key]:
                _fail("output database or directory identity changed")

    def prepare(self, cursor: Mapping[str, Any] | None) -> None:
        """Prepare copy-only connection state; never call this on a serving DB."""
        if self.connection.in_transaction:
            _fail("prepare requires no active output transaction")
        state = self._cursor(cursor)
        if state["phase"] == "done":
            self.close()
            return
        self.connection.execute("PRAGMA foreign_keys=OFF")
        if bool(self.connection.execute("PRAGMA foreign_keys").fetchone()[0]):
            _fail("unable to select unpublished construction FK profile")
        if state["phase"] != "input_verification" and not self._attached:
            with closing(schema.open_immutable_snapshot_connection(self.database)) as source:
                schema.verify_schema_contract(source, schema_version=12, allow_sealed_delete=True)
            from .native_store_profile import scientific_schema_objects
            self._objects = tuple(sorted(scientific_schema_objects(),
                                         key=lambda row: (row["type"] != "table", row["name"])))
            self.connection.execute(f"ATTACH DATABASE ? AS {_ALIAS}",
                                    (self.database.as_uri() + "?mode=ro&immutable=1",))
            self._attached = True

    def close(self) -> None:
        """Detach after committed work, retaining every partial/complete output."""
        if self.connection.in_transaction:
            _fail("detach requires a committed or rolled-back output transaction")
        if self._attached:
            self.connection.execute(f"DETACH DATABASE {_ALIAS}")
            self._attached = False
        self.connection.execute("PRAGMA foreign_keys=ON")
        if not self.connection.execute("PRAGMA foreign_keys").fetchone()[0]:
            _fail("unable to restore FK enforcement")

    def step(self, cursor: Mapping[str, Any] | None, *, byte_budget: int,
             row_budget: int, should_stop: Callable[[], bool]) -> InputStep:
        if not self.connection.in_transaction:
            _fail("input step needs the caller's output/checkpoint transaction")
        if any(type(value) is not int or value <= 0 for value in (byte_budget, row_budget)):
            _fail("input unit budgets must be positive integers")
        state = self._cursor(cursor)
        started = time.monotonic()
        if not should_stop():
            if state["phase"] == "input_verification":
                self._database_step(state, byte_budget)
            elif state["phase"] == "source_copy":
                self._science_step(state, byte_budget, row_budget, should_stop)
            elif state["phase"] == "cas_copy":
                self._cas_step(state, byte_budget)
        self._check_binding()
        return InputStep(state, {
            "phase": state["phase"], "verified_bytes": state["verified_bytes"],
            "input_bytes": self.input_bytes,
            "copied_bytes": state["copied_bytes"], "scientific_rows": state["rows"],
            "scientific_row_bytes": state["row_bytes"], "largest_row_bytes": state["largest_row_bytes"],
            "tables_completed": state["table"], "cas_completed": state["cas"],
            "cas_total": len(self.manifest.evidence_inventory), "unit_seconds": time.monotonic() - started,
            "manifest_bytes": self.manifest_bytes, "manifest_parse_seconds": self.manifest_parse_seconds,
        }, state["phase"] == "done")

    def _hash(self, state: dict[str, Any], data: bytes, *, final: bool, expected: str) -> None:
        from .retained_rebuild_native import sha256_step
        raw, digest = sha256_step(self.connection,
                                 None if state["hash"] is None else bytes.fromhex(state["hash"]), data, final)
        state["hash"] = raw.hex()
        state["offset"] += len(data)
        state["verified_bytes"] += len(data)
        if final and (digest is None or digest.hex() != expected):
            _fail("declared input digest differs from exact file bytes")

    def _database_step(self, state: dict[str, Any], budget: int) -> None:
        remaining = self.manifest.sqlite_length - state["offset"]
        if remaining < 0:
            _fail("database cursor exceeds its bound image")
        chunk = _read_chunk(self.database, state["offset"], min(budget, remaining),
                            self.binding["database_file"], protected=True)
        final = len(chunk) == remaining
        self._hash(state, chunk, final=final, expected=self.manifest.sqlite_sha256)
        if final:
            state.update(phase="source_copy", offset=0, hash=None)

    def _science_step(self, state: dict[str, Any], budget: int, rows: int,
                      should_stop: Callable[[], bool]) -> None:
        if not self._attached or self._objects is None:
            _fail("source copy requires prepare after database verification")
        if self.connection.execute("PRAGMA foreign_keys").fetchone()[0]:
            _fail("scientific copy requires unpublished construction profile")
        if state["object"] > len(self._objects):
            _fail("scientific DDL cursor exceeds registered schema")
        if state["object"] < len(self._objects):
            item = self._objects[state["object"]]
            # Creating every index before rows avoids an opaque full-index build
            # at the end. Exact SQL comes from immutable registered migrations.
            self.connection.execute(item["sql"])
            state["object"] += 1
            return
        tables = tuple(item["name"] for item in self._objects if item["type"] == "table")
        if state["table"] > len(tables):
            _fail("scientific table cursor exceeds registered schema")
        if state["table"] >= len(tables):
            self.connection.execute("PRAGMA user_version=12")
            state.update(phase="cas_copy", after=None)
            return
        table = _quote(tables[state["table"]])
        columns = tuple(str(row[1]) for row in self.connection.execute(f"PRAGMA {_ALIAS}.table_info({table})"))
        if not columns or any(name.casefold() in ("rowid", "oid", "_rowid_") for name in columns):
            _fail("registered scientific copy requires an unshadowed rowid")
        names = ",".join(_quote(name) for name in columns)
        sizes = "+".join(f"COALESCE(length(CAST({_quote(name)} AS BLOB)),0)" for name in columns)
        copied = 0
        for _ in range(rows):
            if should_stop():
                return
            predicate, values = ("", ()) if state["after"] is None else ("WHERE rowid>?", (state["after"],))
            row = self.connection.execute(
                f"SELECT rowid,({sizes}) FROM {_ALIAS}.{table} {predicate} ORDER BY rowid LIMIT 1", values).fetchone()
            if row is None:
                state["table"] += 1
                state["after"] = None
                return
            row_id, size = int(row[0]), int(row[1])
            if copied and copied + size > budget:
                return
            # Payload never crosses into Python. Include rowid even for an
            # INTEGER PRIMARY KEY alias so every stored value is preserved.
            self.connection.execute(f"INSERT INTO main.{table}(rowid,{names}) "
                                    f"SELECT rowid,{names} FROM {_ALIAS}.{table} WHERE rowid=?", (row_id,))
            state["after"] = row_id
            state["rows"] += 1
            state["row_bytes"] += size
            state["largest_row_bytes"] = max(state["largest_row_bytes"], size)
            copied += size
            if copied >= budget:
                return

    def _cas_step(self, state: dict[str, Any], budget: int) -> None:
        inventory = self.manifest.evidence_inventory
        if state["cas"] == len(inventory):
            self._fence_step(state, budget)
            return
        record = inventory[state["cas"]]
        path = _child(self.root, record.logical_path, protected=True)
        physical = _identity(_plain(path, protected=True))
        if physical[2] != record.length:
            _fail("CAS length differs from declared inventory")
        copy = record.sha256 in self.restorable
        if state["file_identity"] is None:
            state["file_identity"] = physical
            if copy:
                self._open_part(record.logical_path, state)
            elif (self.target / record.logical_path).exists():
                _fail("actively fenced Blob is present in serving target")
            return
        if physical != state["file_identity"] or state["offset"] > record.length:
            _fail("CAS identity or resume boundary differs")
        offset = state["offset"]
        chunk = _read_chunk(path, offset, min(budget, record.length - offset), physical, protected=True)
        final = offset + len(chunk) == record.length
        self._hash(state, chunk, final=final, expected=record.sha256)
        if copy:
            self._write_chunk(record.logical_path, state, chunk, offset, final=final)
            state["copied_bytes"] += len(chunk)
        if final:
            state.update(cas=state["cas"] + 1, offset=0, hash=None,
                         file_identity=None, target_identity=None)

    def _fence_step(self, state: dict[str, Any], budget: int) -> None:
        relative = "deletion_fence.json"
        if state["target_identity"] is None:
            self._open_part(relative, state)
            return
        offset = state["fence_offset"]
        if offset > len(self.fence):
            _fail("deletion fence cursor exceeds canonical bytes")
        chunk = self.fence[offset:offset + budget]
        final = offset + len(chunk) == len(self.fence)
        self._write_chunk(relative, state, chunk, offset, final=final)
        state["fence_offset"] += len(chunk)
        if final:
            state.update(phase="done", target_identity=None)
