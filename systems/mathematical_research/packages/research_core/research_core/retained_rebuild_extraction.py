"""Retained extraction/preparation stage, separate from the serving database.

Only this working database owns its component cursors and prepared-run receipts.
The main job catalog may summarize them after commit; there is no cross-database
atomicity claim. A closed marker proves the checks below, not a whole-file hash,
native graph closure, independent qualification, or production readiness.
Catalog closure covers this exact request's prepared and prepared-grams lanes.
Native issuance owns gram semantics; this stage closes the paired immutable
bytes, producer receipts, logical counts, and source/lexical cursor boundaries.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import time
from typing import Any, Callable, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .retained_rebuild_contract import RebuildContractError, request_digest, validate_request
from .retained_rebuild_input import _identity, _plain
from .retained_rebuild_native import NativeBulk, sha256_step
from .retained_rebuild_prepare import FieldPreparer, _cursor
from .retained_rebuild_runs import RunFiles, _sync_directory
from .retained_rebuild_source import SourceExtractor, SourceGroupReader, _retains_capture_descriptor
from . import workspace_recovery as recovery
from . import workspace_schema as schema
from . import workspace_store as store


_VERSION = 2
_CLOSURE = "research_core.retained_extraction_closure.v2"
_FROZEN = "research_core.retained_extraction_frozen.v2"
_FROZEN_ISSUER = object()
_KEY = struct.Struct(">QIQ")
_PHASES = ("running", "receipts", "catalog", "gram_catalog", "outputs", "fields", "closed")
_TAIL_KEYS = frozenset({"project_id", "project_commit", "root_digest", "transition_head_digest",
    "canonical_authority_digest", "schema_version", "root_digest_version", "current_dependency_root_digest",
    "current_dependency_entry_count", "capture_coverage_root_digest", "capture_coverage_entry_count"})
_DDL = (
    "CREATE TABLE rebuild_extraction_stage (singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL, "
    "request_sha256 TEXT NOT NULL, binding_json TEXT NOT NULL, state_json TEXT NOT NULL, closure_json TEXT, closure_sha256 TEXT)",
    "CREATE TABLE rebuild_extraction_receipt (source_id INTEGER NOT NULL, field INTEGER NOT NULL, segment INTEGER NOT NULL, "
    "byte_offset INTEGER NOT NULL, byte_end INTEGER NOT NULL, is_last INTEGER NOT NULL, run_id TEXT NOT NULL UNIQUE, "
    "byte_length INTEGER NOT NULL, gram_run_id TEXT, gram_byte_length INTEGER NOT NULL, gram_records INTEGER NOT NULL, "
    "gram_first_key BLOB NOT NULL, gram_last_key BLOB NOT NULL, response_sha256 BLOB NOT NULL, text_sha256 BLOB NOT NULL, "
    "unit INTEGER UNIQUE, PRIMARY KEY(source_id,field,segment)) WITHOUT ROWID",
    "CREATE INDEX rebuild_extraction_gram_receipt ON rebuild_extraction_receipt(gram_run_id)",
)


def _json(value: Any) -> str:
    return canonical_json_bytes(value).decode("utf-8")


def _natural(value: Any, *, positive: bool = False) -> int:
    if type(value) is not int or not int(positive) <= value <= (1 << 63) - 1:
        raise RebuildContractError("invalid extraction count")
    return value


def _sha(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise RebuildContractError("invalid extraction digest")
    return value


def _run_reference(value: Any) -> tuple[str, int, int, bytes, bytes]:
    if not isinstance(value, dict) or set(value) != {"run_id", "byte_length", "record_count", "first_key", "last_key"}:
        raise RebuildContractError("invalid prepared run reference")
    fences = []
    for name in ("first_key", "last_key"):
        encoded = value[name]
        if not isinstance(encoded, str):
            raise RebuildContractError("invalid prepared run fence")
        try:
            fence = bytes.fromhex(encoded)
        except ValueError as error:
            raise RebuildContractError("invalid prepared run fence") from error
        if not fence or fence.hex() != encoded:
            raise RebuildContractError("noncanonical prepared run fence")
        fences.append(fence)
    count = _natural(value["record_count"], positive=True)
    if fences[0] > fences[1] or (count == 1) != (fences[0] == fences[1]):
        raise RebuildContractError("prepared run count and fences differ")
    return (_sha(value["run_id"]), _natural(value["byte_length"], positive=True), count, *fences)


def _sidecar_free(path: Path) -> None:
    if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise RebuildContractError("immutable extraction database still has a sidecar")


def _checkpoint(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        raise RebuildContractError("extraction freeze requires a committed working database")
    if str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal":
        result = tuple(connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        if result[0] != 0 or result[1] != result[2]:
            raise RebuildContractError("working WAL is not fully checkpointed")
    if str(connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]).lower() != "delete":
        raise RebuildContractError("working database is not in sidecar-free journal mode")


def _main_path(connection: sqlite3.Connection) -> Path:
    databases = tuple(connection.execute("PRAGMA database_list"))
    if any(row[1] not in ("main", "temp") for row in databases):
        raise RebuildContractError("extraction working connection has an attached database")
    name = next((row[2] for row in databases if row[1] == "main"), "")
    if not name or not Path(name).is_absolute():
        raise RebuildContractError("extraction requires an existing file-backed working database")
    path = Path(name)
    _plain(path)
    return path


def _initial_state() -> dict[str, Any]:
    return {"phase": "running", "receipt_after": "", "catalog_after": "", "gram_catalog_after": "", "output_after": [0, 0, 0], "field_after": [0, 0],
        "receipt_count": 0, "receipt_chunks": 0, "catalog_checked": 0, "outputs_checked": 0, "fields_checked": 0,
        "raw_bytes_checked": 0, "last_output_field": [0, 0], "next_segment": 0, "next_offset": 0,
        "gram_catalog_checked": 0, "output_gram_runs": 0, "output_gram_records": 0, "output_generated_grams": 0,
        "output_folded_bytes": 0, "field_gram_runs": 0, "field_gram_records": 0,
        "checked_field_gram_runs": 0, "checked_field_gram_records": 0,
        "last_output_final": True, "units": 0, "bytes": 0, "checkpoint_sequence": 0,
        "capture_units_completed": 0, "capture_bytes_completed": 0}


def _state(connection: sqlite3.Connection) -> dict[str, Any]:
    row = connection.execute("SELECT state_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()
    if row is None:
        raise RebuildContractError("extraction stage checkpoint is absent")
    value = loads_strict_json_object(row[0])
    initial = _initial_state()
    if set(value) != set(initial) or value["phase"] not in _PHASES or type(value["last_output_final"]) is not bool:
        raise RebuildContractError("invalid extraction stage checkpoint")
    for name, default in initial.items():
        if type(default) is int:
            _natural(value[name])
        elif isinstance(default, list):
            if not isinstance(value[name], list) or len(value[name]) != len(default):
                raise RebuildContractError("invalid extraction key cursor")
            for number in value[name]:
                _natural(number)
    for name in ("receipt_after", "catalog_after", "gram_catalog_after"):
        if value[name]:
            _sha(value[name])
    return dict(value)


def _read_closure(connection: sqlite3.Connection, request: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    row = connection.execute("SELECT version,request_sha256,closure_json,closure_sha256,binding_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()
    digest = request_digest(request)
    if row is None or row[0] != _VERSION or row[1] != digest or row[2] is None:
        raise RebuildContractError("extraction has no matching closed request")
    closure = loads_strict_json_object(row[2])
    if (set(closure) != {"schema", "request_sha256", "binding_sha256", "source_tail", "work"}
            or closure["schema"] != _CLOSURE or closure["request_sha256"] != digest
            or closure["binding_sha256"] != hashlib.sha256(row[4].encode()).hexdigest()
            or _json(closure) != row[2] or hashlib.sha256(row[2].encode()).hexdigest() != row[3]
            or _state(connection)["phase"] != "closed"):
        raise RebuildContractError("extraction closure marker differs")
    tail = closure["source_tail"]
    if not isinstance(tail, dict) or set(tail) != _TAIL_KEYS:
        raise RebuildContractError("extraction source tail has an invalid shape")
    source = request["source"]
    for key in ("project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest"):
        if tail[key] != source[key]:
            raise RebuildContractError("extraction source tail differs from the original request")
    for key in ("current_dependency_root_digest", "capture_coverage_root_digest"):
        _sha(tail[key])
    for key in ("schema_version", "root_digest_version", "current_dependency_entry_count", "capture_coverage_entry_count"):
        _natural(tail[key])
    expected = {"source_rows", "physical_sources", "field_count", "field_bytes", "field_chunks", "prepared_chunks",
        "prepared_raw_bytes", "prepared_folded_bytes", "gram_rows", "sorted_gram_rows", "gram_runs", "receipt_count"}
    if not isinstance(closure["work"], dict) or set(closure["work"]) != expected:
        raise RebuildContractError("extraction closure counts have an invalid shape")
    for value in closure["work"].values():
        _natural(value)
    return dict(closure), _sha(row[3])


class FrozenExtraction(SourceGroupReader):
    """Held, identity-checked immutable source facts for an approved consumer."""

    def __init__(self, connection: sqlite3.Connection, path: Path, request: Mapping[str, Any], reference: Mapping[str, Any], *, _issuer=None):
        if _issuer is not _FROZEN_ISSUER:
            raise RebuildContractError("frozen extraction must be issued by verify_frozen")
        super().__init__(connection)
        self.connection, self.path = connection, path
        self._request = json.loads(_json(request))
        self._reference = json.loads(_json(reference))

    def validate_open(self) -> dict[str, Any]:
        """Revalidate the actual held frozen artifact, not a copied success flag."""
        if self.target is not self.connection or not self.connection.in_transaction:
            raise RebuildContractError("frozen extraction lost its held snapshot")
        if (_main_path(self.connection) != self.path
                or self.connection.execute("PRAGMA query_only").fetchone()[0] != 1
                or self._reference["request_sha256"] != request_digest(self._request)):
            raise RebuildContractError("frozen extraction connection or request binding changed")
        if _identity(_plain(self.path, protected=True)) != self._reference["file_identity"]:
            raise RebuildContractError("frozen extraction physical identity changed")
        _sidecar_free(self.path)
        closure, digest = _read_closure(self.connection, self._request)
        if digest != self._reference["closure_sha256"]:
            raise RebuildContractError("frozen extraction closure identity changed")
        return closure

    def _require_transactions(self) -> None:
        self.validate_open()

    def publication_source_tail(self) -> dict[str, Any]:
        closure = self.validate_open()
        return {"request_sha256": self._reference["request_sha256"], "closure_sha256": self._reference["closure_sha256"],
            "source_tail": closure["source_tail"]}

    def construction_binding(self) -> dict[str, str]:
        """Return configured construction identity without starting a worker pool."""
        self.validate_open()
        raw = self.connection.execute("SELECT binding_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()[0]
        binding = loads_strict_json_object(raw)
        return {"casefold_digest": _sha(binding["casefold_sha256"]), "request_sha256": self._reference["request_sha256"]}

    def prepared_stream(self, files: RunFiles) -> dict[str, bytes]:
        """Issue only this closed producer's exact immutable prepared-run lane."""
        self.validate_open()
        row = self.connection.execute("SELECT binding_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()
        binding = loads_strict_json_object(row[0])
        if binding["run_root"] != str(files.root) or binding["max_segment_bytes"] != files.max_segment_bytes:
            raise RebuildContractError("prepared run custody differs from frozen extraction")
        return {"scope": bytes.fromhex(self._reference["request_sha256"]), "stream": b"prepared"}

    def prepared_grams_stream(self, files: RunFiles) -> dict[str, bytes]:
        """Issue the paired native-sorted lane from this actual v2 closure."""
        binding = self.prepared_stream(files)
        return {"scope": binding["scope"], "stream": b"prepared-grams"}

    def __enter__(self):
        return self

    def close(self) -> None:
        try:
            if _identity(_plain(self.path, protected=True)) != self._reference["file_identity"]:
                raise RebuildContractError("frozen extraction changed during consumption")
            _sidecar_free(self.path)
        finally:
            self.connection.close()

    def __exit__(self, kind, value, traceback):
        if kind is None:
            self.close()
        else:
            # A cleanup/readback error must not replace the primary failure.
            try:
                self.close()
            except Exception:
                pass


def verify_frozen(reference: Mapping[str, Any], request: Mapping[str, Any]) -> FrozenExtraction:
    """Verify small closure plus protected exact identity, not a whole-DB hash.

    The attachment owner retains this reference and prevents concurrent writes.
    File identity is checked before and after opening and after consumption;
    filesystem custody remains necessary against replacement through a parent.
    """
    request = validate_request(request)
    if (set(reference) != {"schema", "database_path", "request_sha256", "closure_sha256", "file_identity", "source_commit"}
            or reference["schema"] != _FROZEN or reference["request_sha256"] != request_digest(request)
            or reference["source_commit"] != request["source"]["project_commit"]):
        raise RebuildContractError("frozen extraction reference differs from request")
    path = Path(reference["database_path"])
    if not path.is_absolute() or _identity(_plain(path, protected=True)) != reference["file_identity"]:
        raise RebuildContractError("frozen extraction physical identity differs")
    _sidecar_free(path)
    connection = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, isolation_level=None, timeout=0)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("BEGIN")
        closure, digest = _read_closure(connection, request)
        if digest != reference["closure_sha256"] or _identity(_plain(path, protected=True)) != reference["file_identity"]:
            raise RebuildContractError("frozen extraction binding changed during opening")
        return FrozenExtraction(connection, path, request, reference, _issuer=_FROZEN_ISSUER)
    except BaseException:
        connection.close()
        raise


def recover_frozen(database: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    """Finish only an already-closed interrupted freeze; never replay or reset.

    This may checkpoint a retained WAL and apply exact-file protection. It does
    not accept an incomplete stage, create a missing file, or remove any output.
    """
    request = validate_request(request)
    if not database.is_absolute():
        raise RebuildContractError("freeze requires an absolute working database")
    before = _plain(database)
    readonly = not bool(before.st_mode & 0o222)
    if readonly:
        _sidecar_free(database)
    connection = sqlite3.connect(database.as_uri() + ("?mode=ro&immutable=1" if readonly else "?mode=rw"),
        uri=True, isolation_level=None, timeout=0)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
        closure, digest = _read_closure(connection, request)
        if not readonly:
            _checkpoint(connection)
    finally:
        connection.close()
    _sidecar_free(database)
    after = _plain(database)
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise RebuildContractError("working database was replaced during freeze")
    if not readonly:
        recovery._make_owner_read_only(database)
    if os.name == "nt":
        try:
            recovery._verify_windows_paths_write_denied((database,), deny_delete=False)
        except recovery.RecoveryError:
            recovery._apply_windows_write_deny(database, deny_delete=False)
    descriptor = os.open(database, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    _sync_directory(database.parent)
    reference = {"schema": _FROZEN, "database_path": str(database), "request_sha256": request_digest(request),
        "closure_sha256": digest, "file_identity": _identity(_plain(database, protected=True)),
        "source_commit": closure["source_tail"]["project_commit"]}
    with verify_frozen(reference, request):
        pass
    return reference


class ExtractionStage:
    def __init__(self, source_database: Path, working_connection: sqlite3.Connection,
                 request: Mapping[str, Any], *, source_file_identity: list[int], native: NativeBulk,
                 files: RunFiles, initialize: bool = False, field_chunk_bytes: int | None = None,
                 observe: Callable[[Mapping[str, Any]], None] | None = None,
                 transaction_observer: Callable[[str], None] | None = None):
        self.request = validate_request(request)
        self.request_sha256 = request_digest(self.request)
        self.connection, self.native, self.files = working_connection, native, files
        self.path = _main_path(working_connection)
        if working_connection.in_transaction or working_connection.row_factory is not sqlite3.Row or native.connection is not working_connection:
            raise RebuildContractError("extraction requires its own idle Row/native working connection")
        if native.codec.build.hex() != self.request_sha256:
            raise RebuildContractError("native preparation belongs to another exact request")
        field_chunk_bytes = native.config["max_chunk_bytes"] if field_chunk_bytes is None else field_chunk_bytes
        if not 4 <= _natural(field_chunk_bytes, positive=True) <= native.config["max_chunk_bytes"]:
            raise RebuildContractError("source field chunk exceeds configured preparation envelope")
        self.source_path = source_database
        if (not source_database.is_absolute() or source_database != Path(self.request["source"]["backup_root"]) / "workspace.sqlite3"
                or source_database == self.path or _identity(_plain(source_database, protected=True)) != source_file_identity):
            raise RebuildContractError("extraction input differs from authenticated materialization")
        _sidecar_free(source_database)
        self.source_identity = list(source_file_identity)
        self.closed = False
        self.diagnostics_complete = True
        self.transaction_observer = transaction_observer
        self.source = schema.open_immutable_snapshot_connection(source_database)
        try:
            self.source.execute(f"PRAGMA cache_size=-{max(1, self.request['resources']['memory_bytes'] // 24 // 1024)}")
            self.source.execute("BEGIN")
            binding = {"source_file_identity": self.source_identity, "source_database": str(source_database),
                "working_database": str(self.path), "run_root": str(files.root), "field_chunk_bytes": field_chunk_bytes,
                "max_segment_bytes": files.max_segment_bytes, "casefold_sha256": native.codec.casefold.hex(),
                "max_frame_payload": native.codec.max_payload}
            self._measure_transaction("begin")
            working_connection.execute("BEGIN IMMEDIATE")
            if initialize:
                if working_connection.execute("SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone() is not None:
                    raise RebuildContractError("extraction initialization requires an empty working database")
                for statement in _DDL:
                    working_connection.execute(statement)
                working_connection.execute("INSERT INTO rebuild_extraction_stage VALUES(1,?,?,?,?,NULL,NULL)",
                    (_VERSION, self.request_sha256, _json(binding), _json(_initial_state())))
            else:
                existing = working_connection.execute("SELECT version,request_sha256,binding_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()
                if existing is None or tuple(existing) != (_VERSION, self.request_sha256, _json(binding)):
                    raise RebuildContractError("extraction working checkpoint belongs to another binding")
                if _state(working_connection)["phase"] == "closed":
                    raise RebuildContractError("closed extraction must use recover_frozen, not resume preparation")
            self.extractor = SourceExtractor(self.source, working_connection,
                {"request_sha256": self.request_sha256, "source": self.request["source"]}, field_chunk_bytes=field_chunk_bytes,
                hash_step=lambda state, chunk, final: sha256_step(working_connection, state, chunk, final))
            self.preparer = FieldPreparer(working_connection, self.extractor, native, files, observe=observe)
            self.preparer.initialize()
            _state(working_connection)
            self._measure_transaction("commit_start")
            working_connection.execute("COMMIT")
            self._measure_transaction("committed")
        except BaseException:
            try:
                if working_connection.in_transaction:
                    working_connection.execute("ROLLBACK")
                    self._measure_transaction("rolled_back")
                self.source.close()
            except Exception:
                self.diagnostics_complete = False
            raise
        finally:
            self._measure_transaction("end")

    def _measure_transaction(self, event: str) -> None:
        try:
            if self.transaction_observer is not None:
                self.transaction_observer(event)
        except Exception:
            self.diagnostics_complete = False

    def _source_tail(self) -> dict[str, Any]:
        source = self.request["source"]
        metadata = self.source.execute("SELECT schema_version,root_digest_version FROM workspace_metadata WHERE singleton=1").fetchone()
        tail = {name: source[name] for name in ("project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")}
        tail.update(schema_version=int(metadata[0]), root_digest_version=int(metadata[1]))
        if source["project_commit"] == 0:
            bindings = store._root6_transition_bindings_at_cut(self.source, project_id=source["project_id"], project_commit_no=0)
            tail.update(current_dependency_root_digest=bindings.current_dependency_root_digest,
                current_dependency_entry_count=bindings.current_dependency_entry_count,
                capture_coverage_root_digest=bindings.capture_coverage.root_digest,
                capture_coverage_entry_count=bindings.capture_coverage.entry_count)
        else:
            row = self.source.execute("SELECT digest_sha256,current_dependency_root_digest,current_dependency_entry_count,"
                "capture_coverage_root_digest,capture_coverage_entry_count FROM transition_journal WHERE project_commit_no=?",
                (source["project_commit"],)).fetchone()
            if row is None or row[0] != source["transition_head_digest"]:
                raise RebuildContractError("closed extraction lost its original tail")
            tail.update(zip(("current_dependency_root_digest", "current_dependency_entry_count",
                "capture_coverage_root_digest", "capture_coverage_entry_count"), tuple(row)[1:]))
        for name in ("current_dependency_root_digest", "capture_coverage_root_digest"):
            _sha(tail[name])
        for name in ("current_dependency_entry_count", "capture_coverage_entry_count"):
            _natural(tail[name])
        return tail

    def _receipt(self, state: dict[str, Any], available: int) -> tuple[int, int]:
        comparison = ">" if state["receipt_after"] else ">="
        row = self.connection.execute("SELECT receipt_sha256,length(CAST(receipt_json AS BLOB)) FROM rebuild_source_run "
            f"WHERE receipt_sha256{comparison}? ORDER BY receipt_sha256 LIMIT 1", (state["receipt_after"],)).fetchone()
        if row is None:
            state["phase"] = "catalog"
            return 0, 0
        _sha(row[0])
        if row[1] > available:
            return 0, row[1]
        raw = self.connection.execute("SELECT receipt_json FROM rebuild_source_run WHERE receipt_sha256=?", (row[0],)).fetchone()[0]
        receipt = loads_strict_json_object(raw)
        if (_json(receipt) != raw or hashlib.sha256(raw.encode()).hexdigest() != row[0]
                or set(receipt) != {"request_sha256", "retention", "chunks"} or receipt["request_sha256"] != self.request_sha256):
            raise RebuildContractError("prepared source receipt is not bound")
        retention = receipt["retention"]
        if not isinstance(retention, dict) or set(retention) != {"kind", "reference"} or retention["kind"] != "immutable_run":
            raise RebuildContractError("preparation lacks an immutable-run receipt")
        reference = retention["reference"]
        if (not isinstance(reference, dict) or set(reference) != {"segments", "kind"}
                or reference["kind"] != "prepared_sorted_chunks.v2" or not isinstance(reference["segments"], list)
                or not isinstance(receipt["chunks"], list)):
            raise RebuildContractError("preparation receipt kind differs")
        chunks = {}
        for chunk in receipt["chunks"]:
            if (not isinstance(chunk, dict) or set(chunk) != {"source_id", "field", "segment", "offset", "end", "is_last", "sha256"}
                    or type(chunk["is_last"]) is not bool):
                raise RebuildContractError("invalid retained source chunk receipt")
            for name in ("source_id", "field", "segment", "offset", "end"):
                _natural(chunk[name], positive=name == "source_id")
            _sha(chunk["sha256"])
            key = (chunk["source_id"], chunk["field"], chunk["segment"])
            if key in chunks or chunk["field"] > 3 or chunk["end"] < chunk["offset"]:
                raise RebuildContractError("conflicting retained source chunk receipt")
            chunks[key] = chunk
        if not chunks:
            raise RebuildContractError("empty preparation receipt")
        for part in reference["segments"]:
            if not isinstance(part, dict) or set(part) != {"text", "grams", "response_sha256", "text_sha256"}:
                raise RebuildContractError("invalid prepared segment receipt")
            text_id, text_bytes, text_count, key_bytes, last_key = _run_reference(part["text"])
            if len(key_bytes) != _KEY.size or text_count != 1 or last_key != key_bytes:
                raise RebuildContractError("prepared segment has a different source key")
            key = _KEY.unpack(key_bytes)
            chunk = chunks.pop(key, None)
            if chunk is None:
                raise RebuildContractError("prepared segment omits or repeats its source chunk")
            text_digest = bytes.fromhex(_sha(part["text_sha256"]))
            response_digest = bytes.fromhex(_sha(part["response_sha256"]))
            self._registered(b"prepared", (text_id, text_bytes, text_count, key_bytes, last_key))
            grams = (None, 0, 0, b"", b"") if part["grams"] is None else _run_reference(part["grams"])
            if grams[0] is not None:
                self._registered(b"prepared-grams", grams)
            self.connection.execute("INSERT INTO rebuild_extraction_receipt VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                (*key, chunk["offset"], chunk["end"], int(chunk["is_last"]), text_id, text_bytes,
                 *grams, response_digest, text_digest))
            state["receipt_chunks"] += 1
        if chunks:
            raise RebuildContractError("prepared receipt lost source chunks")
        state.update(receipt_after=row[0], receipt_count=state["receipt_count"] + 1)
        return row[1], 0

    def _registered(self, stream: bytes, reference: tuple[Any, ...]) -> None:
        if reference[1] > self.files.max_segment_bytes:
            raise RebuildContractError("prepared immutable run exceeds its construction envelope")
        registered = self.connection.execute("SELECT byte_length,record_count,first_key,last_key,consumed_bytes,consumed_records "
            "FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id=?",
            (bytes.fromhex(self.request_sha256), stream, reference[0])).fetchone()
        if registered is None or tuple(registered) != (*reference[1:], 0, 0):
            raise RebuildContractError("prepared run catalog differs from its producer receipt")

    def _catalog(self, state: dict[str, Any], available: int) -> tuple[int, int]:
        comparison = ">" if state["catalog_after"] else ">="
        row = self.connection.execute("SELECT run_id,byte_length,record_count,first_key,last_key,consumed_bytes,consumed_records "
            f"FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id{comparison}? ORDER BY run_id LIMIT 1",
            (bytes.fromhex(self.request_sha256), b"prepared", state["catalog_after"])).fetchone()
        if row is None:
            if state["catalog_checked"] != state["receipt_chunks"]:
                raise RebuildContractError("prepared run catalog inventory differs from source receipts")
            state["phase"] = "gram_catalog"
            return 0, 0
        receipt = self.connection.execute("SELECT source_id,field,segment,byte_length FROM rebuild_extraction_receipt WHERE run_id=?", (row[0],)).fetchone()
        if receipt is None:
            raise RebuildContractError("prepared run catalog contains an unreceipted segment")
        key = _KEY.pack(*tuple(receipt)[:3])
        if tuple(row)[1:] != (receipt[3], 1, key, key, 0, 0):
            raise RebuildContractError("prepared run catalog changed before source freeze")
        state.update(catalog_after=row[0], catalog_checked=state["catalog_checked"] + 1)
        return 0, 0

    def _gram_catalog(self, state: dict[str, Any], available: int) -> tuple[int, int]:
        comparison = ">" if state["gram_catalog_after"] else ">="
        row = self.connection.execute("SELECT run_id,byte_length,record_count,first_key,last_key,consumed_bytes,consumed_records "
            f"FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id{comparison}? ORDER BY run_id LIMIT 1",
            (bytes.fromhex(self.request_sha256), b"prepared-grams", state["gram_catalog_after"])).fetchone()
        if row is None:
            state["phase"] = "outputs"
            return 0, 0
        # This is a physical-reference inventory, not a logical occurrence count.
        # Multiple authenticated chunks may deliberately share one immutable run.
        receipt = self.connection.execute("SELECT gram_byte_length,gram_records,gram_first_key,gram_last_key "
            "FROM rebuild_extraction_receipt WHERE gram_run_id=? LIMIT 1", (row[0],)).fetchone()
        if receipt is None or tuple(row)[1:] != (*receipt, 0, 0):
            raise RebuildContractError("prepared gram catalog contains an unreceipted or changed run")
        if row[1] > available:
            return 0, row[1]
        # Native issuance owns the strict sorted-key grammar. Here the exact
        # immutable bytes are hashed once per physical reference, never decoded
        # into a Python per-gram collection or scanned again for each shared use.
        self.files.verify(row[0], row[1])
        state.update(gram_catalog_after=row[0], gram_catalog_checked=state["gram_catalog_checked"] + 1)
        return row[1], 0

    def _output(self, state: dict[str, Any], available: int) -> tuple[int, int]:
        where = "WHERE (source_id,field,segment)>(?,?,?) " if state["outputs_checked"] else ""
        row = self.connection.execute("SELECT source_id,field,segment,unit,request_sha256,run_id,gram_run_id,response_sha256,text_sha256 FROM rebuild_prepare_output "
            + where + "ORDER BY source_id,field,segment LIMIT 1", tuple(state["output_after"]) if where else ()).fetchone()
        if row is None:
            if not state["last_output_final"] or state["outputs_checked"] != state["receipt_chunks"]:
                raise RebuildContractError("prepared output and source receipts do not close")
            state["phase"] = "fields"
            return 0, 0
        source_id, field, segment, unit, request_sha, run_id, gram_run_id, response_sha, text_sha = row
        _natural(source_id, positive=True)
        _natural(segment)
        if _natural(field) > 3:
            raise RebuildContractError("prepared output references an invalid field")
        if self.connection.execute("SELECT 1 FROM rebuild_source_field WHERE source_id=? AND field_no=?", (source_id, field)).fetchone() is None:
            raise RebuildContractError("prepared output references a field outside source extraction")
        receipt = self.connection.execute("SELECT byte_offset,byte_end,is_last,run_id,byte_length,gram_run_id,gram_byte_length,"
            "gram_records,gram_first_key,gram_last_key,response_sha256,text_sha256,unit FROM rebuild_extraction_receipt "
            "WHERE source_id=? AND field=? AND segment=?", (source_id, field, segment)).fetchone()
        if (receipt is None or (receipt[3], receipt[5], receipt[10], receipt[11]) != (run_id, gram_run_id, response_sha, text_sha)
                or type(response_sha) is not bytes or len(response_sha) != 32 or type(text_sha) is not bytes or len(text_sha) != 32
                or receipt[12] is not None):
            raise RebuildContractError("prepared output lacks its exact source receipt")
        if receipt[4] > available:
            return 0, receipt[4]
        completed = self.connection.execute("SELECT completed_chunks FROM rebuild_prepare_state WHERE singleton=1").fetchone()[0]
        if not 1 <= _natural(unit, positive=True) <= _natural(completed):
            raise RebuildContractError("prepared output unit is outside its committed prefix")
        if self.connection.execute("SELECT 1 FROM rebuild_extraction_receipt WHERE unit=?", (unit,)).fetchone() is not None:
            raise RebuildContractError("prepared output repeats a committed unit")
        if [source_id, field] != state["last_output_field"]:
            if not state["last_output_final"]:
                raise RebuildContractError("prepared field lacks its final output")
            state.update(last_output_field=[source_id, field], next_segment=0, next_offset=0, field_gram_runs=0, field_gram_records=0)
        if segment != state["next_segment"] or receipt[0] != state["next_offset"] or segment and state["last_output_final"]:
            raise RebuildContractError("prepared field chunks have a gap or follow finality")
        records = tuple(self.files.records({"run_id": run_id, "byte_length": receipt[4]}, max_bytes=receipt[4]))
        if len(records) != 1 or records[0][0] != _KEY.pack(source_id, field, segment) or records[0][2] != receipt[4]:
            raise RebuildContractError("prepared run differs from its exact source chunk")
        frames = tuple(self.native.codec.frames(records[0][1]))
        if len(frames) != 1:
            raise RebuildContractError("prepared run must contain one exact frame")
        if hashlib.sha256(frames[0].raw).digest() != text_sha:
            raise RebuildContractError("prepared text frame differs from its issued receipt")
        prepared = self.native.codec.prepared_text(frames[0])
        if ((prepared.source, prepared.field, prepared.segment, prepared.frame.unit, prepared.request_digest)
                != (source_id, field, segment, unit, request_sha)
                or prepared.cursor.raw_bytes != receipt[1] or prepared.cursor.finished != bool(receipt[2])):
            raise RebuildContractError("prepared frame differs from durable source/output cursors")
        expected_gram_digest = hashlib.sha256(b"").digest() if gram_run_id is None else bytes.fromhex(_sha(gram_run_id))
        if ((prepared.gram_bytes, prepared.sorted_records, prepared.first_key, prepared.last_key, prepared.gram_digest)
                != (receipt[6], receipt[7], receipt[8], receipt[9], expected_gram_digest)
                or (gram_run_id is None) != (prepared.sorted_records == 0)):
            raise RebuildContractError("prepared text commitment differs from its paired gram run")
        gram_runs = int(gram_run_id is not None)
        field_runs = state["field_gram_runs"] + gram_runs
        field_records = state["field_gram_records"] + _natural(prepared.sorted_records)
        if prepared.cursor.finished:
            final = self.connection.execute("SELECT next_segment,cursor,gram_runs,gram_records FROM rebuild_prepare_field WHERE source_id=? AND field=?", (source_id, field)).fetchone()
            if (final is None or final[0] != segment + 1 or _cursor(final[1]) != prepared.cursor
                    or tuple(final)[2:] != (field_runs, field_records)):
                raise RebuildContractError("final lexical cursor differs from its retained prepared frame")
        # The UNIQUE unit index plus range and final cardinality close the exact
        # contiguous committed unit set without ordering by field or rescanning.
        self.connection.execute("UPDATE rebuild_extraction_receipt SET unit=? WHERE source_id=? AND field=? AND segment=?",
            (unit, source_id, field, segment))
        state.update(output_after=[source_id, field, segment], outputs_checked=state["outputs_checked"] + 1,
            output_gram_runs=state["output_gram_runs"] + gram_runs,
            output_gram_records=state["output_gram_records"] + prepared.sorted_records,
            output_generated_grams=state["output_generated_grams"] + _natural(prepared.gram_count),
            output_folded_bytes=state["output_folded_bytes"] + len(prepared.folded_utf8),
            field_gram_runs=field_runs, field_gram_records=field_records,
            next_segment=segment + 1, next_offset=receipt[1], last_output_final=bool(receipt[2]))
        return receipt[4], 0

    def _field(self, state: dict[str, Any], available: int) -> tuple[int, int]:
        first = state["fields_checked"] == 0
        row = self.connection.execute("SELECT source_id,field_no,byte_count,next_offset,next_segment,complete,typeof(utf8),length(utf8) "
            "FROM rebuild_source_field " + ("" if first else "WHERE (source_id,field_no)>(?,?) ")
            + "ORDER BY source_id,field_no LIMIT 1", () if first else tuple(state["field_after"])).fetchone()
        next_prepared = self.connection.execute("SELECT source_id,field FROM rebuild_prepare_field "
            + ("" if first else "WHERE (source_id,field)>(?,?) ")
            + "ORDER BY source_id,field LIMIT 1", () if first else tuple(state["field_after"])).fetchone()
        if (None if row is None else tuple(row)[:2]) != (None if next_prepared is None else tuple(next_prepared)):
            raise RebuildContractError("source and preparation field inventories differ")
        if row is None:
            self._finish(state)
            return 0, 0
        source_id, field, size, offset, segments, complete, storage_type, retained_size = row
        if field not in (0, 1, 2, 3) or self.connection.execute("SELECT 1 FROM rebuild_source_item WHERE source_id=?", (source_id,)).fetchone() is None:
            raise RebuildContractError("prepared field is outside the exact physical source inventory")
        prepared = self.connection.execute("SELECT next_segment,cursor,gram_runs,gram_records FROM rebuild_prepare_field WHERE source_id=? AND field=?", (source_id, field)).fetchone()
        retains_descriptor = _retains_capture_descriptor(self.connection, source_id, field)
        retained = (storage_type == "blob" and retained_size == size) if retains_descriptor else storage_type == "null"
        if not retained:
            raise RebuildContractError("prepared original-field retention differs from its source binding",
                                       reason="invalid_source", operation="retained_input")
        if prepared is None or not complete or offset != size or prepared[0] != segments or segments < 1:
            raise RebuildContractError("source and preparation field cursors do not close")
        cursor = _cursor(prepared[1])
        last = self.connection.execute("SELECT segment,byte_end,is_last FROM rebuild_extraction_receipt WHERE source_id=? AND field=? "
            "ORDER BY segment DESC LIMIT 1", (source_id, field)).fetchone()
        if not cursor.finished or cursor.raw_bytes != size or last is None or tuple(last) != (segments - 1, size, 1):
            raise RebuildContractError("final prepared field differs from the source extent")
        state.update(field_after=[source_id, field], fields_checked=state["fields_checked"] + 1,
            checked_field_gram_runs=state["checked_field_gram_runs"] + _natural(prepared[2]),
            checked_field_gram_records=state["checked_field_gram_records"] + _natural(prepared[3]),
            raw_bytes_checked=state["raw_bytes_checked"] + size)
        return 0, 0

    def _finish(self, state: dict[str, Any]) -> None:
        source = self.extractor._load_state()
        prepared = self.connection.execute("SELECT next_unit,completed_chunks,raw_bytes,folded_bytes,gram_rows,sorted_gram_rows,gram_runs FROM rebuild_prepare_state WHERE singleton=1").fetchone()
        if (source["phase"] != "complete" or not all(source[key] for key in ("journal_prefix_complete", "source_authentication_complete", "capture_complete"))
                or self.connection.execute("SELECT 1 FROM rebuild_source_chunk LIMIT 1").fetchone() is not None
                or prepared is None or prepared[0] != prepared[1] + 1
                or state["outputs_checked"] != prepared[1] or prepared[1] != source["field_chunks"]
                or state["raw_bytes_checked"] != prepared[2] or prepared[2] != source["field_bytes"]
                or state["output_folded_bytes"] != prepared[3] or state["output_generated_grams"] != prepared[4]
                or state["output_gram_records"] != prepared[5] or state["checked_field_gram_records"] != prepared[5]
                or state["output_gram_runs"] != prepared[6] or state["checked_field_gram_runs"] != prepared[6]
                or state["fields_checked"] != source["physical_sources"] * 4):
            raise RebuildContractError("extraction/preparation closure counts differ")
        binding = self.connection.execute("SELECT binding_json FROM rebuild_extraction_stage WHERE singleton=1").fetchone()[0]
        closure = {"schema": _CLOSURE, "request_sha256": self.request_sha256, "binding_sha256": hashlib.sha256(binding.encode()).hexdigest(),
            "source_tail": self._source_tail(), "work": {
            "source_rows": source["source_rows"], "physical_sources": source["physical_sources"], "field_count": state["fields_checked"],
            "field_bytes": source["field_bytes"], "field_chunks": source["field_chunks"], "prepared_chunks": prepared[1],
            "prepared_raw_bytes": prepared[2], "prepared_folded_bytes": prepared[3], "gram_rows": prepared[4],
            "sorted_gram_rows": prepared[5], "gram_runs": prepared[6], "receipt_count": state["receipt_count"]}}
        raw = _json(closure)
        self.connection.execute("UPDATE rebuild_extraction_stage SET closure_json=?,closure_sha256=? WHERE singleton=1",
            (raw, hashlib.sha256(raw.encode()).hexdigest()))
        state["phase"] = "closed"

    def progress(self) -> dict[str, Any]:
        if self.closed:
            raise RebuildContractError("extraction working connection is closed")
        state = _state(self.connection)
        source = self.extractor._load_state()
        prepared = self.connection.execute("SELECT completed_chunks,raw_bytes,folded_bytes,gram_rows,sorted_gram_rows,gram_runs FROM rebuild_prepare_state WHERE singleton=1").fetchone()
        authentication_units = authentication_bytes = capture_journals = 0
        if self.connection.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='rebuild_auth_state'").fetchone():
            counts = self.connection.execute("SELECT json_extract(state_json,'$.completed_units'),json_extract(state_json,'$.completed_bytes') "
                "FROM rebuild_auth_state WHERE singleton=1").fetchone()
            authentication_units, authentication_bytes = (_natural(value) for value in counts)
        if self.connection.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='rebuild_capture_state'").fetchone():
            capture_journals = _natural(self.connection.execute("SELECT json_extract(state_json,'$.sequence') "
                "FROM rebuild_capture_state WHERE singleton=1").fetchone()[0])
        return {"phase": state["phase"], "source_phase": source["phase"], "checkpoint_sequence": state["checkpoint_sequence"],
            "complete": state["phase"] == "closed", "units": state["units"], "bytes": state["bytes"],
            "source_complete": source["phase"] == "complete", "source_rows": source["source_rows"], "physical_sources": source["physical_sources"],
            "source_kind_index": source["kind_index"], "authentication_units": authentication_units,
            "authentication_bytes": authentication_bytes, "capture_journals": capture_journals,
            "capture_units_completed": state["capture_units_completed"], "capture_bytes_completed": state["capture_bytes_completed"],
            "authenticated_journal_prefix": source["next_sequence"] - 1, "journal_total": self.request["source"]["project_commit"],
            "prepared_chunks": prepared[0], "prepared_raw_bytes": prepared[1], "prepared_folded_bytes": prepared[2], "gram_rows": prepared[3],
            "sorted_gram_rows": prepared[4], "gram_runs": prepared[5], "gram_catalog_checked": state["gram_catalog_checked"],
            "receipts_checked": state["receipt_count"], "catalog_checked": state["catalog_checked"],
            "outputs_checked": state["outputs_checked"], "fields_checked": state["fields_checked"],
            "required_bytes": 0, "stopped": False, "diagnostics_complete": self.diagnostics_complete and self.preparer.diagnostics_complete}

    def step(self, budget: Mapping[str, Any]) -> dict[str, Any]:
        if self.closed or self.connection.in_transaction:
            raise RebuildContractError("extraction stage requires its idle working connection")
        if set(budget) - {"max_units", "max_bytes", "deadline_monotonic", "stop_requested"}:
            raise RebuildContractError("unknown extraction budget field")
        maximum, byte_budget = _natural(budget["max_units"], positive=True), _natural(budget["max_bytes"], positive=True)
        deadline = budget.get("deadline_monotonic", time.monotonic() + self.request["resources"]["unit_target_ms"] / 1000)
        stop = budget.get("stop_requested", lambda: False)
        if type(deadline) not in (int, float) or not 0 < deadline < float("inf") or not callable(stop):
            raise RebuildContractError("invalid extraction stop/deadline")
        if _identity(_plain(self.source_path, protected=True)) != self.source_identity:
            raise RebuildContractError("immutable extraction input identity changed")
        used = units = required = 0
        stopped = False
        transaction_ended = False
        self._measure_transaction("begin")
        interrupted = lambda: int(stop() or time.monotonic() >= deadline)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.set_progress_handler(interrupted, 10000)
            self.source.set_progress_handler(interrupted, 10000)
            state = _state(self.connection)
            while units < maximum and used < byte_budget and state["phase"] != "closed":
                if stop() or time.monotonic() >= deadline:
                    stopped = True
                    break
                if state["phase"] == "running":
                    queued = self.connection.execute("SELECT 1 FROM rebuild_source_chunk LIMIT 1").fetchone() is not None
                    if self.preparer.has_pending or queued:
                        # Preparation owns a fresh scheduling unit, not the
                        # leftover time after source/authentication work. Its
                        # native receive is bounded; one frame decode+fsync+
                        # ack then completes atomically even across the target.
                        self.connection.set_progress_handler(None, 0)
                        self.source.set_progress_handler(None, 0)
                        prepared = self.preparer.step(max_chunks=maximum - units, max_bytes=byte_budget - used,
                            deadline_monotonic=deadline, stop_requested=stop)
                        units += prepared["chunks"]
                        used += prepared["raw_bytes"]
                        required = max(required, prepared["required_bytes"])
                        source_complete = self.extractor._load_state()["phase"] == "complete"
                    else:
                        result = self.extractor.step({"max_units": maximum - units, "max_bytes": byte_budget - used,
                            "deadline_monotonic": deadline, "stop_requested": stop})
                        units += result["units"]
                        used += result["bytes"]
                        replay = result.get("capture_replay")
                        if replay is not None:
                            state["capture_units_completed"] += _natural(replay["units"])
                            state["capture_bytes_completed"] += _natural(replay["bytes"])
                        required = result.get("required_bytes", 0)
                        for key in ("source_authentication", "capture_replay"):
                            required = max(required, (result.get(key) or {}).get("required_bytes") or 0)
                        source_complete = result["complete"]
                    # Do not let an expired scheduling handler discard finished
                    # component work while recording its scalar checkpoint.
                    self.connection.set_progress_handler(None, 0)
                    self.source.set_progress_handler(None, 0)
                    if source_complete and self.connection.execute("SELECT 1 FROM rebuild_source_chunk LIMIT 1").fetchone() is None:
                        state["phase"] = "receipts"
                    break
                operation = {"receipts": self._receipt, "catalog": self._catalog, "gram_catalog": self._gram_catalog,
                    "outputs": self._output, "fields": self._field}[state["phase"]]
                consumed, required = operation(state, byte_budget - used)
                if required:
                    break
                units += 1
                used += consumed
            state["units"] += units
            state["bytes"] += used
            state["checkpoint_sequence"] += 1
            self.connection.set_progress_handler(None, 0)
            self.source.set_progress_handler(None, 0)
            self.connection.execute("UPDATE rebuild_extraction_stage SET state_json=? WHERE singleton=1", (_json(state),))
            self._measure_transaction("commit_start")
            self.connection.execute("COMMIT")
            self._measure_transaction("committed")
            # Transaction timing ends at durable COMMIT. Observer publication
            # and ephemeral native-ticket acknowledgement are post-commit work.
            transaction_ended = True
            self._measure_transaction("end")
            self.preparer.committed()
        except BaseException:
            # Native continuation and memory results cannot survive rollback.
            # Retained DB/runs stay; this instance must be discarded and reopened.
            try:
                self.connection.set_progress_handler(None, 0)
                self.source.set_progress_handler(None, 0)
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                    self._measure_transaction("rolled_back")
            except Exception:
                self.diagnostics_complete = False
            if not transaction_ended:
                self._measure_transaction("end")
            try:
                self.close()
            except Exception:
                self.diagnostics_complete = False
            raise
        result = self.progress()
        result.update(required_bytes=required, stopped=stopped or bool(stop()))
        return result

    def freeze(self) -> dict[str, Any]:
        if self.closed or self.connection.in_transaction or _state(self.connection)["phase"] != "closed":
            raise RebuildContractError("only closed extraction can freeze")
        output, batch = self.native.prepare()
        if output or batch["pending"] or batch["failed_total"]:
            raise RebuildContractError("native preparation is not drained before freeze")
        # Cancellation is terminal. The parsed idle batch, not cancel's reply,
        # proves there are no uncollected submitted outcomes.
        try:
            self.native.cancel()
            _checkpoint(self.connection)
            self.source.close()
            self.connection.close()
            self.closed = True
        except BaseException:
            try:
                self.close()
            except Exception:
                self.diagnostics_complete = False
            raise
        return recover_frozen(self.path, self.request)

    def close(self) -> None:
        if self.closed:
            return
        try:
            self.native.cancel()
        except Exception:
            self.diagnostics_complete = False
        try:
            self.source.close()
        finally:
            self.connection.close()
            self.closed = True
