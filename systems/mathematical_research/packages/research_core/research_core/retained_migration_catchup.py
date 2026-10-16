"""Finite, staging-only snapshot import into an independently prepared seed.

Source science is copied, never replayed as commands. Native updates retain the
source's original cuts. All mutation stays behind the private seed fence; this
module does not publish an ordinary Store, capture a source, or start a Mission.
Preflight has no target effects. Each mutation attempt needs a separately issued
exact preflight/runtime/start-cursor and native-prefix cost admission. Its time
ceiling is an operational overrun guard, not a proven native interruption bound;
practical transaction duration and rollback loss need the admitted evidence.
An explicitly selected completed private predecessor permits a new finite source
round. Its receipt remains immutable in the new binding; only newer native cuts
are applied, and older executors reject the private round-control layout.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import time

from . import native_store as native, native_store_profile as profile
from . import retained_migration_seed as seed, workspace_recovery as recovery
from . import workspace_schema as schema, workspace_store as store
from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .retained_rebuild_contract import is_sqlite_interrupt, validate_id
from .retained_rebuild_input import ResumableFileTarget, _child, _identity, _plain, _read_chunk
from .retained_rebuild_job import StopControl, StopRequested, atomic_snapshot
from .retained_rebuild_native import sha256_step
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import WorkspacePaths
from .workspace_retained_derivative import _disjoint, _new_directory

SCHEMA = "research_core.retained_migration_catchup.v1"
PREFLIGHT = "research_core.retained_migration_catchup_preflight.v1"
ADMISSION = "research_core.retained_migration_catchup_admission.v1"
ROUND_SCHEMA = "research_core.retained_migration_catchup.v2"
ROUND_PREFLIGHT = "research_core.retained_migration_catchup_preflight.v2"
ROUND_ADMISSION = "research_core.retained_migration_catchup_admission.v2"
TABLE = "rhx_migration_catchup"
DDL = ("CREATE TABLE rhx_migration_catchup(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
       "binding_json TEXT NOT NULL,binding_sha256 TEXT NOT NULL,cursor_json TEXT NOT NULL,"
       "result_json TEXT,result_sha256 TEXT)")
SOURCE_ALIAS = "catchup_source"
LIMIT_KEYS = frozenset({"journal_bytes", "journal_items", "affected_owners", "source_bytes",
                        "projection_bytes", "source_fields", "scope_actions"})
COPY_LIMIT_KEYS = frozenset({"rows", "bytes", "cas_bytes", "disk_reserve_bytes"})


def _sha(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _fail(message):
    raise recovery.RecoveryError("retained_migration_catchup_invalid", message)


def _quote(value):
    return '"' + value.replace('"', '""') + '"'


def _record(path, expected, *, issuer=False, maximum=8 * 1024 * 1024):
    path = Path(path)
    if not path.is_absolute() or path != path.resolve(strict=True):
        _fail("metadata path is not canonical")
    if issuer:
        native._admission_custody(path, kind="migration catch-up")
    before = _identity(_plain(path, protected=True))
    if not 0 < before[2] <= maximum:
        _fail("metadata exceeds its admitted bounded size")
    raw = path.read_bytes()
    value = loads_strict_json_bytes(raw)
    if (_identity(_plain(path, protected=True)) != before
            or hashlib.sha256(raw).hexdigest() != expected or canonical_json_bytes(value) != raw):
        _fail("metadata identity, canonical encoding or digest differs")
    return value


def _limits(value, keys):
    if not isinstance(value, dict) or set(value) != keys or any(type(v) is not int or v <= 0 for v in value.values()):
        _fail("closed positive work limits required")
    return dict(value)


def _max_units(value):
    if value is not None and (type(value) is not int or value <= 0):
        _fail("max_units must be a positive integer")


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _tables():
    return tuple(item["name"] for item in profile.scientific_schema_objects() if item["type"] == "table")


def _columns(connection, table, *, database="main"):
    columns = tuple(str(row[1]) for row in connection.execute(f"PRAGMA {database}.table_info({_quote(table)})"))
    if not columns or any(name.casefold() in {"rowid", "oid", "_rowid_"} for name in columns):
        _fail("scientific tables require their unshadowed row identities")
    return columns


def _sizes(connection, table, after, limit, *, database="main"):
    columns = _columns(connection, table, database=database)
    size = "+".join(f"COALESCE(length(CAST({_quote(name)} AS BLOB)),0)" for name in columns)
    where, args = ("", ()) if after is None else ("WHERE rowid>?", (after,))
    return tuple(connection.execute(f"SELECT rowid,({size}) FROM {database}.{_quote(table)} "
        f"{where} ORDER BY rowid LIMIT ?", (*args, limit)))


def _seed_record(connection, expected):
    row = connection.execute(f"SELECT * FROM {seed.TABLE} WHERE singleton=1").fetchone()
    if row is None:
        _fail("target lacks its private seed fence")
    binding = loads_strict_json_bytes(row["binding_json"].encode())
    result = loads_strict_json_bytes(row["result_json"].encode())
    if (row["binding_sha256"] != _sha(binding) or row["result_sha256"] != _sha(result)
            or row["result_sha256"] != expected or result.get("binding_sha256") != _sha(binding)
            or result.get("schema") != seed.SCHEMA or result.get("status") != "complete"
            or result.get("ordinary_store_eligible") is not False or result.get("catch_up_complete") is not False
            or result.get("seed_source_cut") != binding["source"]["project_commit"]):
        _fail("exact completed private seed receipt differs")
    witness_row = connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile WHERE singleton=1").fetchone()
    if witness_row is None or witness_row[1] != result["witness_sha256"]:
        _fail("original construction provenance changed")
    witness = loads_strict_json_bytes(witness_row[0].encode())
    if _sha(witness) != witness_row[1] or canonical_json_bytes(witness).decode() != witness_row[0]:
        _fail("original witness is corrupt")
    return binding, result, witness


def control_ddl(connection):
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()
    if row is None or row[0] not in (DDL, EXECUTION_DDL, ROUND_DDL):
        _fail("private catch-up control layout differs")
    if row[0] == ROUND_DDL:
        marker = connection.execute(f"SELECT round_marker FROM {TABLE} WHERE singleton=1").fetchone()
        if marker is None or marker[0] != ROUND_SCHEMA:
            _fail("private source-round fence differs")
    return row[0]


def _target_schema(connection, *, started):
    main, temporary = profile.expected_schema_objects()
    expected = [*main, dict(type="table", name=seed.TABLE, table=seed.TABLE, sql=seed.DDL)]
    if started:
        expected.append(dict(type="table", name=TABLE, table=TABLE, sql=control_ddl(connection)))
    if (profile._objects(connection) != sorted(expected, key=lambda item: (item["type"], item["name"]))
            or profile._objects(connection, temporary=True) not in ([], temporary)):
        _fail("private target physical schema differs")


def _manifest_descriptor(connection, descriptor):
    raw, _ = seed._manifest(connection)
    value = loads_strict_json_bytes(raw)
    if (hashlib.sha256(raw).hexdigest() != descriptor["root_digest"]
            or value["generation"] != descriptor["generation"]):
        _fail("native manifest differs from durable migration cursor")
    return value["temporal"]["tree"]["latest_cut"]


def _target_read_uri(database):
    """A cold, sidecar-free seed can be inspected under a read-only mount.

    The isolated launcher owns process exclusion. We additionally recheck the
    exact database/sidecar observation after the immutable read. Existing WAL
    is never ignored; that case uses SQLite's normal read-only WAL reader.
    """
    before = _identity(_plain(database))
    cold = not any(Path(str(database) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    return database.as_uri() + ("?mode=ro&immutable=1" if cold else "?mode=ro"), before, cold


def _check_target_read(database, before, cold):
    if cold:
        seed._sidecar_free(database)
        if _identity(_plain(database)) != before:
            _fail("cold target changed during immutable inspection")


class Inputs:
    """One pinned completed BackupSet plus one exact physically independent seed."""
    def __init__(self, *, source_binding_path, source_binding_sha256, target_root,
                  seed_result_sha256, mission_id, predecessor_result_sha256=None, predecessor=None):
        self.source = None
        try:
            self._initialize(source_binding_path=source_binding_path, source_binding_sha256=source_binding_sha256,
                target_root=target_root, seed_result_sha256=seed_result_sha256, mission_id=mission_id,
                predecessor_result_sha256=predecessor_result_sha256, predecessor=predecessor)
        except BaseException:
            self.close()
            raise

    def _initialize(self, *, source_binding_path, source_binding_sha256, target_root,
                     seed_result_sha256, mission_id, predecessor_result_sha256, predecessor):
        if predecessor_result_sha256 is not None and not _digest(predecessor_result_sha256):
            _fail("source round requires the exact completed predecessor result digest")
        if predecessor is not None and predecessor_result_sha256 is None:
            _fail("predecessor provenance needs explicit source-round selection")
        self.predecessor = predecessor
        self.adopting = False
        self.source_binding_path = Path(source_binding_path)
        self.external = _record(self.source_binding_path, source_binding_sha256, issuer=True)
        required = {"schema", "status", "source_root", "source_manifest_sha256",
                    "source_database_sha256", "source_database_identity", "inspection_receipt_path",
                    "inspection_receipt_sha256", "project_id", "mission_id"}
        if (not required <= set(self.external) or self.external["schema"] != "rh.retained_catchup_source.v1"
                or self.external["status"] != "admitted" or self.external["mission_id"] != mission_id):
            _fail("source lacks its genuine admitted portable inspection binding")
        self.inspection = _record(self.external["inspection_receipt_path"],
                                 self.external["inspection_receipt_sha256"])
        self.root = Path(self.external["source_root"])
        self.database = self.root / "workspace.sqlite3"
        self.manifest_path = self.root / "manifest.json"
        self.identity = _identity(_plain(self.database, protected=True))
        if self.identity[:2] != self.external["source_database_identity"]:
            _fail("source database incarnation differs from inspected bytes")
        _plain(self.root, directory=True, protected=True)
        seed._sidecar_free(self.database)
        manifest_identity = _identity(_plain(self.manifest_path, protected=True))
        if manifest_identity[2] > 16 * 1024 * 1024:
            _fail("source manifest exceeds its bounded inventory")
        self.manifest = recovery._manifest_from_payload(loads_strict_json_bytes(self.manifest_path.read_bytes()))
        recovery._require_pinned_completed_backup_manifest(self.manifest, self.external["source_manifest_sha256"])
        if (self.manifest.sqlite_sha256 != self.external["source_database_sha256"]
                or self.manifest.sqlite_length != self.identity[2]
                or self.manifest.store.project_id != self.external["project_id"]
                or self.inspection.get("manifest_sha256") != self.manifest.manifest_sha256
                or self.inspection.get("database_sha256") != self.manifest.sqlite_sha256
                or self.inspection.get("database_length") != self.identity[2]
                or self.inspection.get("project_id") != self.manifest.store.project_id
                or self.inspection.get("project_commit") != self.manifest.store.project_commit_id
                or self.inspection.get("project_root_digest") != self.manifest.store.project_root_digest
                or self.inspection.get("transition_head") != self.manifest.store.transition_head
                or self.inspection.get("source_root_identity") != self.manifest.store.root_identity
                or self.inspection.get("read_only_tree_verified") is not True):
            _fail("source manifest and issued inspected SQLite binding differ")
        self.source = schema.open_immutable_snapshot_connection(self.database)
        self.source.row_factory = sqlite3.Row
        schema.verify_schema_contract(self.source, schema_version=12, allow_sealed_delete=True)
        if profile.has_profile(self.source):
            _fail("finite source must be the incumbent scientific schema12 profile")
        self.metadata = dict(self.source.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
        m = self.manifest.store
        if (self.metadata["project_id"] != m.project_id or self.metadata["current_project_commit"] != m.project_commit_id
                or self.metadata["current_root_digest"] != m.project_root_digest
                or self.metadata["transition_head_digest"] != m.transition_head
                or self.metadata["root_identity"] != m.root_identity
                or self.metadata["canonical_authority_digest"] != m.canonical_authority_digest
                or self.metadata["current_writer_epoch"] is not None
                or self.metadata["lifecycle"] not in {"quiesced", "offline"}
                or self.source.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone()):
            _fail("snapshot metadata is not its exact inactive manifest boundary")
        target, _, _ = recovery._validated_staging_target_path(Path(target_root), mission_id=mission_id)
        recovery._require_provider_free_staging_environment(target_root=target, mission_id=mission_id)
        self.paths = WorkspacePaths.from_root(target)
        self.paths.revalidate_physical(require_root=True, require_database=True)
        _disjoint(self.root, self.paths.root)
        self.target_identity = _identity(_plain(self.paths.database))[:2]
        target_uri, target_before, target_cold = _target_read_uri(self.paths.database)
        with closing(sqlite3.connect(target_uri, uri=True, isolation_level=None)) as target_connection:
            target_connection.row_factory = sqlite3.Row
            target_connection.execute("BEGIN")
            self.seed_binding, self.seed_result, self.original_witness = _seed_record(target_connection, seed_result_sha256)
            self.started = target_connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone() is not None
            _target_schema(target_connection, started=self.started)
            if predecessor_result_sha256 is not None:
                if not self.started:
                    _fail("source round requires an already completed private predecessor")
                if self.predecessor is None:
                    self.predecessor = completed_predecessor(target_connection, predecessor_result_sha256,
                        seed_result=self.seed_result, paths=self.paths)
                validate_predecessor(self.predecessor, seed_result=self.seed_result)
                if _sha(self.predecessor["result"]) != predecessor_result_sha256:
                    _fail("selected predecessor result differs from admitted lineage")
                saved = _control_json(target_connection, "binding_json")
                self.adopting = saved == self.predecessor["binding"]
                if self.adopting and completed_predecessor(target_connection, predecessor_result_sha256,
                        seed_result=self.seed_result, paths=self.paths) != self.predecessor:
                    _fail("completed predecessor changed before source-round inspection")
                if not self.adopting and (saved.get("schema") != ROUND_SCHEMA
                        or saved.get("predecessor") != self.predecessor):
                    _fail("target is neither the exact predecessor nor this retained source round")
            if not self.started and _manifest_descriptor(target_connection, self.seed_result["descriptor"]) != self.seed_result["seed_source_cut"]:
                _fail("seed is no longer its unused normalized boundary")
        _check_target_read(self.paths.database, target_before, target_cold)
        expected_target = self.seed_binding["target"]
        if (expected_target["workspace_root"] != str(self.paths.root)
                or expected_target["database_identity"] != self.target_identity
                or expected_target["root_identity"] != self.paths.root_identity
                or self.seed_binding["mission_id"] != mission_id):
            _fail("private seed target binding differs")
        self.base = (self.seed_result["seed_source_cut"] if self.predecessor is None
                     else self.predecessor["result"]["native_cut"])
        self.end = self.metadata["current_project_commit"]
        if self.end <= self.base:
            _fail("finite source contains no successor tail")
        base_row = self.source.execute("SELECT * FROM project_commit WHERE commit_no=?", (self.base,)).fetchone()
        original_source = (self.seed_binding["source"] if self.predecessor is None
                           else self.predecessor["result"]["source"])
        self.base_source = original_source
        if (base_row is None or base_row["project_id"] != original_source["project_id"]
                or base_row["root_digest"] != original_source["root_digest"]
                or base_row["transition_head_digest"] != original_source["transition_head_digest"]
                or base_row["canonical_authority_digest"] != original_source["canonical_authority_digest"]):
            _fail("source does not share the exact authenticated predecessor ancestor")
        if self.predecessor is not None and base_row["created_at"] != self.predecessor["binding"]["source_interval"]["source_created_at"]:
            _fail("source predecessor timestamp differs from retained lineage")
        store._validated_commit_envelope(self.source, project_id=m.project_id, commit_no=self.base, _allow_sealed_delete=True)
        tail = store._validated_commit_envelope(self.source, project_id=m.project_id, commit_no=self.end, _allow_sealed_delete=True)
        self.tail = {"project_id": m.project_id, "project_commit": self.end,
            "root_digest": self.metadata["current_root_digest"], "transition_head_digest": self.metadata["transition_head_digest"],
            "canonical_authority_digest": self.metadata["canonical_authority_digest"],
            "schema_version": 12, "root_digest_version": 6,
            **{name: getattr(tail, name) for name in ("current_dependency_root_digest", "current_dependency_entry_count",
                                                     "capture_coverage_root_digest", "capture_coverage_entry_count")}}
        self.records = tuple(recovery._restorable_inventory(self.manifest.evidence_inventory, self.manifest.deletion_directives))
        restorable = {record.sha256 for record in self.records}
        for record in self.manifest.evidence_inventory:
            if record.sha256 not in restorable and (self.paths.root / record.logical_path).exists():
                _fail("newly fenced CAS exists in seed; preserve it and resolve custody before import")
        self.fence = recovery._deletion_fence_payload(self.manifest.deletion_directives, self.manifest.tombstones)
        self.protected = [(self.source_binding_path, _identity(_plain(self.source_binding_path, protected=True))),
                          (self.manifest_path, manifest_identity), (self.database, self.identity),
                          (Path(self.external["inspection_receipt_path"]), _identity(_plain(Path(self.external["inspection_receipt_path"]), protected=True)))]
        self.binding = {"schema": SCHEMA, "source_binding_sha256": source_binding_sha256,
            "source_root": str(self.root), "source_database_identity": self.identity,
            "source_manifest_sha256": self.manifest.manifest_sha256,
            "source_database_sha256": self.manifest.sqlite_sha256,
            "source_inspection_sha256": self.external["inspection_receipt_sha256"],
            "source": self.tail, "source_schema_contract": schema.registered_schema_contract(12),
            "source_metadata": self.metadata, "seed_result_sha256": seed_result_sha256,
            "seed_binding": self.seed_binding, "seed_result": self.seed_result,
            "original_witness": self.original_witness,
            "source_interval": {"base_cut": self.base, "source_cut": self.end,
                "base_created_at": base_row["created_at"],
                "source_created_at": self.source.execute("SELECT created_at FROM project_commit WHERE commit_no=?", (self.end,)).fetchone()[0]},
            "target": {"workspace_root": str(self.paths.root), "root_identity": self.paths.root_identity,
                       "database_identity": self.target_identity},
            "scientific_tables": list(_tables()), "deletion_fence": self.fence}
        if self.predecessor is not None:
            self.binding.update(schema=ROUND_SCHEMA, predecessor=self.predecessor)

    def check(self):
        for path, identity in self.protected:
            if _identity(_plain(path, protected=True)) != identity:
                _fail("protected source custody changed")
        self.paths.revalidate_physical(require_root=True, require_database=True)
        if _identity(_plain(self.paths.database))[:2] != self.target_identity:
            _fail("target database incarnation changed")

    def close(self):
        if self.source is not None:
            self.source.close()


def _initial_preflight(inputs):
    return {"phase": "tables", "table": 0, "after": None, "rows": 0, "bytes": 0,
            "largest_row_bytes": 0, "tables": [], "table_rows": 0, "table_bytes": 0,
            "next_cut": inputs.base + 1, "cuts": 0, "plans_sha256": _sha([]), "work_maxima": {},
            "work_totals": {}, "peak_cuts": {}, "cut_plan_sha256": [],
            "previous_journal": inputs.base_source["transition_head_digest"], "units": 0}


def preflight(*, source_binding_path, source_binding_sha256, target_root, seed_result_sha256,
               mission_id, state_root, attempt_id, limits, copy_limits, max_units=None, stop=None,
               predecessor_result_sha256=None):
    """Resumable metadata/row-size/tail inspection, with no target writes."""
    from . import retained_migration_delta as delta_owner
    validate_id(attempt_id, "catch-up preflight attempt")
    _max_units(max_units)
    limits, copy_limits = _limits(limits, LIMIT_KEYS), _limits(copy_limits, COPY_LIMIT_KEYS)
    stop, state_root = stop or StopControl(), Path(state_root)
    inputs = Inputs(source_binding_path=source_binding_path, source_binding_sha256=source_binding_sha256,
        target_root=target_root, seed_result_sha256=seed_result_sha256, mission_id=mission_id,
        predecessor_result_sha256=predecessor_result_sha256)
    try:
        cache = delta_owner.SourceCache(inputs.source)
        if inputs.started and not inputs.adopting:
            _fail("preflight does not inspect a partially consumed seed")
        _disjoint(inputs.root, inputs.paths.root, state_root)
        _new_directory(state_root)
        binding = {**inputs.binding, "limits": limits, "copy_limits": copy_limits}
        with ExitStack() as stack:
            stack.enter_context(acquire_kernel_lease(state_root / "attempt.lock", format_name=SCHEMA,
                                                    scope={"state_root": str(state_root)}))
            stack.enter_context(stop.installed())
            ledger = stack.enter_context(closing(sqlite3.connect(state_root / "preflight.sqlite3", isolation_level=None)))
            ledger.execute("PRAGMA journal_mode=WAL")
            ledger.execute("PRAGMA synchronous=FULL")
            ledger.execute("CREATE TABLE IF NOT EXISTS preflight(singleton INTEGER PRIMARY KEY CHECK(singleton=1),binding_json TEXT NOT NULL,cursor_json TEXT NOT NULL)")
            row = ledger.execute("SELECT binding_json,cursor_json FROM preflight WHERE singleton=1").fetchone()
            if row is None:
                cursor = _initial_preflight(inputs)
                ledger.execute("INSERT INTO preflight VALUES(1,?,?)", (canonical_json_bytes(binding).decode(), canonical_json_bytes(cursor).decode()))
            else:
                if loads_strict_json_bytes(row[0].encode()) != binding:
                    _fail("preflight resume binding differs")
                cursor = loads_strict_json_bytes(row[1].encode())
            count, last_report, in_flight = 0, time.monotonic(), None
            def readback(status, failure=None):
                report = {"schema": PREFLIGHT if inputs.predecessor is None else ROUND_PREFLIGHT,
                    "status": status, "attempt_id": attempt_id,
                    "binding": binding, "binding_sha256": _sha(binding), **cursor,
                    "total_cuts": inputs.end - inputs.base, "cas_files": len(inputs.records),
                    "cas_bytes": sum(record.length for record in inputs.records), "target_changed": False,
                    "observed_at": recovery._now(), "in_flight_unit": in_flight, "failure": failure}
                atomic_snapshot(state_root / "progress.json", report)
                atomic_snapshot(state_root / f"{attempt_id}.progress.json", report)
                if status != "active":
                    atomic_snapshot(state_root / f"{attempt_id}.result.json", report)
                    atomic_snapshot(state_root / "result.json", report)
                return report
            def progress(observation):
                nonlocal last_report, in_flight
                stop.check()
                in_flight = observation
                if time.monotonic() - last_report >= 1:
                    readback("active")
                    last_report = time.monotonic()
            readback("active")
            try:
                while cursor["phase"] != "complete":
                    stop.check()
                    inputs.check()
                    if max_units is not None and count >= max_units:
                        return readback("stopped")
                    previous_phase = cursor["phase"]
                    if cursor["phase"] == "tables":
                        tables = _tables()
                        if cursor["table"] == len(tables):
                            cursor["phase"] = "cuts"
                        else:
                            # The sizing statement does not materialize bodies;
                            # SQLite interruption is meaningful only with this
                            # owner's actual stop intent and unchanged ledger.
                            inputs.source.set_progress_handler(lambda: int(stop.requested), 4096)
                            try:
                                rows = _sizes(inputs.source, tables[cursor["table"]], cursor["after"], copy_limits["rows"])
                            finally:
                                inputs.source.set_progress_handler(None, 0)
                            stop.check()
                            if not rows:
                                cursor["tables"].append({"table": tables[cursor["table"]], "rows": cursor["table_rows"], "bytes": cursor["table_bytes"]})
                                cursor.update(table=cursor["table"] + 1, after=None, table_rows=0, table_bytes=0)
                            else:
                                size = sum(int(row[1]) for row in rows)
                                largest = max(int(row[1]) for row in rows)
                                if largest > copy_limits["bytes"]:
                                    _fail("one scientific row exceeds admitted copy unit")
                                cursor.update(after=int(rows[-1][0]), rows=cursor["rows"] + len(rows), bytes=cursor["bytes"] + size,
                                    table_rows=cursor["table_rows"] + len(rows), table_bytes=cursor["table_bytes"] + size,
                                    largest_row_bytes=max(cursor["largest_row_bytes"], largest))
                    elif cursor["phase"] == "cuts":
                        if cursor["next_cut"] > inputs.end:
                            cursor["phase"] = "complete"
                        else:
                            plan = delta_owner.inspect_cut(inputs.source, project_id=inputs.tail["project_id"],
                                cut=cursor["next_cut"], limits=limits, cache=cache, progress=progress)
                            if plan["previous_journal_digest"] != cursor["previous_journal"]:
                                _fail("source journal tail is not contiguous with the retained ancestor")
                            cursor["previous_journal"] = plan["journal_digest"]
                            cursor["plans_sha256"] = _sha([cursor["plans_sha256"], plan])
                            cursor["cut_plan_sha256"].append(_sha(plan))
                            for name, value in plan["work"].items():
                                if type(value) is int:
                                    cursor["work_totals"][name] = cursor["work_totals"].get(name, 0) + value
                                    if value > cursor["work_maxima"].get(name, -1):
                                        cursor["work_maxima"][name] = value
                                        cursor["peak_cuts"][name] = cursor["next_cut"]
                            cursor.update(next_cut=cursor["next_cut"] + 1, cuts=cursor["cuts"] + 1)
                    else:
                        _fail("unknown preflight phase")
                    cursor["units"] += 1
                    inputs.check()
                    ledger.execute("UPDATE preflight SET cursor_json=? WHERE singleton=1", (canonical_json_bytes(cursor).decode(),))
                    count += 1
                    in_flight = None
                    if cursor["phase"] != previous_phase or time.monotonic() - last_report >= 1:
                        readback("active")
                        last_report = time.monotonic()
                return readback("complete")
            except BaseException as error:
                inputs.source.set_progress_handler(None, 0)
                cursor = loads_strict_json_bytes(ledger.execute("SELECT cursor_json FROM preflight WHERE singleton=1").fetchone()[0].encode())
                inputs.check()
                if isinstance(error, StopRequested) or stop.requested and is_sqlite_interrupt(error):
                    in_flight = None
                    return readback("stopped")
                readback("failed", failure=type(error).__name__)
                raise
    finally:
        inputs.close()


RESULT_FIELDS = frozenset({"schema", "status", "binding_sha256", "seed_result_sha256",
    "source", "source_schema_contract", "source_manifest_sha256", "source_database_sha256",
    "source_inspection_sha256", "target", "descriptor", "native_cut", "metadata_sha256",
    "scientific_tables", "scientific_rows", "scientific_bytes", "cas_files", "cas_bytes",
    "deletion_fence_sha256", "plans_sha256", "executor_native_sha256",
    "executor_qualification_sha256", "ordinary_store_eligible", "canonical_effect"})
BINDING_FIELDS = frozenset({"schema", "source_binding_sha256", "source_root",
    "source_database_identity", "source_manifest_sha256", "source_database_sha256",
    "source_inspection_sha256", "source", "source_schema_contract", "source_metadata",
    "seed_result_sha256", "seed_binding", "seed_result", "original_witness",
    "source_interval", "target", "scientific_tables", "deletion_fence", "limits",
    "copy_limits", "preflight_sha256", "executor_native_sha256",
    "executor_qualification_sha256", "expected",
    "original_deletion_fence"})
ROUND_BINDING_FIELDS = BINDING_FIELDS | {"predecessor"}
PREDECESSOR_FIELDS = frozenset({"binding", "result", "cursor_sha256"})

# A private control-column fence, not a scientific/native format change. Older
# Core rejects this exact physical layout instead of silently losing provenance.
EXECUTION_DDL = DDL[:-1] + ", execution_json TEXT)"
# The predecessor body lives once, in the closed binding that publication
# retains. This extra column is only an old-executor physical-layout fence.
ROUND_DDL = EXECUTION_DDL[:-1] + ", round_marker TEXT)"
EXECUTION_SCHEMA = "research_core.retained_migration_executors.v1"
CONTINUATION_FIELDS = frozenset({"operation_binding_sha256", "previous_executor_native_sha256",
    "previous_executor_qualification_sha256", "previous_execution_sha256", "writer_admission_sha256"})
EXECUTION_FIELDS = frozenset({"schema", "binding_sha256", "origin", "segments"})
BOUNDARY_FIELDS = frozenset({"native_cut", "units", "descriptor"})
ORIGIN_FIELDS = BOUNDARY_FIELDS | {"cursor_sha256", "executor_native_sha256", "executor_qualification_sha256"}
SEGMENT_FIELDS = frozenset({"previous_sha256", "start", "end", "start_cursor_sha256",
    "first_admission", "first_admission_sha256", "last_admission_sha256", "writer_admission",
    "executor_native_sha256", "executor_qualification_sha256"})


def _executor(value):
    return value["executor_native_sha256"], value["executor_qualification_sha256"]


def _boundary(cursor):
    return {name: cursor[name] for name in BOUNDARY_FIELDS}


def execution_record(connection):
    ddl = control_ddl(connection)
    if ddl == DDL:
        return None
    row = connection.execute(f"SELECT length(CAST(execution_json AS BLOB)), "
        f"substr(CAST(execution_json AS BLOB),1,1048577) FROM {TABLE} WHERE singleton=1").fetchone()
    if ddl == ROUND_DDL and row is not None and row[0] is None:
        return None
    if row is None or row[0] is None or not 0 < row[0] <= 1048576:
        _fail("private executor segments are absent or exceed their bound")
    value = loads_strict_json_bytes(row[1])
    if canonical_json_bytes(value) != row[1]:
        _fail("private executor segments are not canonical")
    return value


def _control_json(connection, column):
    if column not in {"binding_json", "cursor_json", "result_json"}:
        _fail("unknown private control field")
    row = connection.execute(f"SELECT length(CAST({column} AS BLOB)),"
        f"substr(CAST({column} AS BLOB),1,1048577) FROM {TABLE} WHERE singleton=1").fetchone()
    if row is None or row[0] is None or not 0 < row[0] <= 1048576:
        _fail("private source-round control is incomplete or exceeds its bound")
    value = loads_strict_json_bytes(row[1])
    if not isinstance(value, dict) or canonical_json_bytes(value) != row[1]:
        _fail("private source-round control is not a canonical object")
    return value


def validate_predecessor(value, *, seed_result, depth=0):
    """Portable completed source-round lineage, with no target or issuer effects."""
    if (not isinstance(value, dict) or set(value) != PREDECESSOR_FIELDS
            or not _digest(value["cursor_sha256"]) or depth >= 64
            or len(canonical_json_bytes(value)) > 1048576):
        _fail("source-round predecessor is malformed or exceeds its bound")
    validate_completed_receipt(value["binding"], value["result"], seed_result=seed_result,
                               _depth=depth + 1)
    return value


def completed_predecessor(connection, expected_result_sha256, *, seed_result, paths):
    """Authenticate the actual unpublished C boundary, not a progress file."""
    binding = _control_json(connection, "binding_json")
    result = _control_json(connection, "result_json")
    cursor = _control_json(connection, "cursor_json")
    row = connection.execute(f"SELECT binding_sha256,result_sha256 FROM {TABLE} WHERE singleton=1").fetchone()
    if (row is None or row[0] != _sha(binding) or row[1] != _sha(result)
            or row[1] != expected_result_sha256):
        _fail("completed predecessor digests differ")
    validate_completed_receipt(binding, result, seed_result=seed_result)
    if (cursor.get("phase") != "complete" or cursor.get("native_cut") != result["native_cut"]
            or cursor.get("next_cut") != result["native_cut"] + 1
            or cursor.get("descriptor") != result["descriptor"]
            or cursor.get("plans_sha256") != result["plans_sha256"]
            or any(cursor.get(key) != result[field] for key, field in (
                ("rows", "scientific_rows"), ("bytes", "scientific_bytes"),
                ("cas", "cas_files"), ("cas_bytes", "cas_bytes")))
            or execution_record(connection) != result.get("execution")
            or _manifest_descriptor(connection, result["descriptor"]) != result["native_cut"]):
        _fail("completed predecessor cursor, executor or native boundary differs")
    metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
    if (_sha(metadata) != result["metadata_sha256"]
            or metadata["current_writer_epoch"] is not None
            or metadata["lifecycle"] not in {"offline", "quiesced"}
            or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone()):
        _fail("completed predecessor is not its inactive scientific endpoint")
    fence_path = paths.root / "deletion_fence.json"
    before = _identity(_plain(fence_path, protected=True))
    if before[2] > 1048576:
        _fail("completed predecessor deletion fence exceeds its bound")
    fence_raw = fence_path.read_bytes()
    if (_identity(_plain(fence_path, protected=True)) != before
            or hashlib.sha256(fence_raw).hexdigest() != result["deletion_fence_sha256"]):
        _fail("completed predecessor deletion fence differs")
    return {"binding": binding, "result": result, "cursor_sha256": _sha(cursor)}


def validate_execution_record(binding, value, *, boundary):
    """Closed, portable provenance; no paths, issuer effects or corpus reads.

    A segment records work actually committed by one qualified executor pair.
    Its first admission is the handoff, not a grant for every later attempt;
    ordinary per-attempt admission/progress/result records remain retained.
    """
    try:
        if (not isinstance(value, dict) or set(value) != EXECUTION_FIELDS
                or value["schema"] != EXECUTION_SCHEMA or value["binding_sha256"] != _sha(binding)
                or not isinstance(value["origin"], dict) or set(value["origin"]) != ORIGIN_FIELDS
                or not isinstance(value["segments"], list) or not 1 <= len(value["segments"]) <= 64
                or len(canonical_json_bytes(value)) > 1048576):
            _fail("executor provenance has an undeclared or oversized shape")
        origin = value["origin"]
        if (_executor(origin) != _executor(binding) or not _digest(origin["cursor_sha256"])
                or origin["native_cut"] < binding["source_interval"]["base_cut"]):
            _fail("executor origin differs from immutable catch-up binding")
        previous, pair = {name: origin[name] for name in BOUNDARY_FIELDS}, _executor(origin)
        predecessor = _sha(origin)
        profile_digest = binding["seed_result"]["descriptor"]["projection_profile_digest"]
        for at, segment in enumerate(value["segments"]):
            if (not isinstance(segment, dict) or set(segment) != SEGMENT_FIELDS
                    or segment["previous_sha256"] != predecessor
                    or segment["start"] != previous or _executor(segment) == pair
                    or not _digest(segment["start_cursor_sha256"])
                    or not _digest(segment["last_admission_sha256"])):
                _fail("executor segments are reordered, discontinuous or relabeled")
            first = segment["first_admission"]
            grant = segment["writer_admission"]
            _validate_admission_shape(first)
            continuation = first.get("continuation")
            preceding = None if at == 0 else dict(value, segments=value["segments"][:at])
            if (segment["first_admission_sha256"] != _sha(first)
                    or first["schema"] != (ROUND_ADMISSION if binding["schema"] == ROUND_SCHEMA else ADMISSION)
                    or first["start"] != {"kind": "cursor", "sha256": segment["start_cursor_sha256"]}
                    or first["preflight_sha256"] != binding["preflight_sha256"]
                    or not binding["source_interval"]["base_cut"] <= first["through_native_cut"] <= binding["source_interval"]["source_cut"]
                    or first["through_native_cut"] < previous["native_cut"]
                    or first["binding_sha256"] != _sha({name: item for name, item in binding.items()
                        if name not in {"preflight_sha256", "executor_native_sha256", "executor_qualification_sha256",
                                        "expected", "original_deletion_fence"}})
                    or _executor(first) != _executor(segment) or continuation is None
                    or continuation["operation_binding_sha256"] != _sha(binding)
                    or (continuation["previous_executor_native_sha256"], continuation["previous_executor_qualification_sha256"]) != pair
                    or continuation["previous_execution_sha256"] != (None if preceding is None else _sha(preceding))
                    or continuation["writer_admission_sha256"] != _sha(grant)
                    or at == 0 and segment["start_cursor_sha256"] != origin["cursor_sha256"]):
                _fail("executor handoff differs from its exact prior cursor/admission")
            native.validate_writer_admission(grant, writer_native_sha256=segment["executor_native_sha256"],
                                              projection_profile_digest=profile_digest)
            target = grant["target"]
            if (grant["qualification_sha256"] != segment["executor_qualification_sha256"]
                    or grant["producer_native_sha256"] != binding["original_witness"]["native_sha256"]
                    or target["workspace_root"] != binding["target"]["workspace_root"]
                    or target["root_identity"] != binding["target"]["root_identity"]
                    or target["database_identity"] != binding["target"]["database_identity"]
                    or target["project_id"] != binding["source"]["project_id"]):
                _fail("executor compatibility grant names another origin or target")
            end = segment["end"]
            if (set(previous) != BOUNDARY_FIELDS or not isinstance(end, dict) or set(end) != BOUNDARY_FIELDS
                    or any(type(row[name]) is not int or row[name] < 0 for row in (previous, end)
                           for name in ("native_cut", "units"))
                    or not previous["native_cut"] <= end["native_cut"] <= binding["source_interval"]["source_cut"]
                    or end["units"] <= previous["units"]):
                _fail("executor segment has no actual committed unit or invalid cut range")
            before = native.validate_descriptor(previous["descriptor"], profile_digest)
            after = native.validate_descriptor(end["descriptor"], profile_digest)
            if (segment["last_admission_sha256"] == segment["first_admission_sha256"]
                    and end["native_cut"] > first["through_native_cut"]):
                _fail("executor segment exceeds its sole retained admission")
            if (end["native_cut"] == previous["native_cut"] and after != before
                    or end["native_cut"] > previous["native_cut"] and after["generation"] <= before["generation"]):
                _fail("executor segment descriptor disagrees with its native advancement")
            previous, pair, predecessor = end, _executor(segment), _sha(segment)
        if any(previous[name] != expected for name, expected in boundary.items()):
            _fail("executor provenance does not reach the saved native boundary")
        return pair
    except (KeyError, TypeError, ValueError) as error:
        _fail("executor provenance is malformed: " + type(error).__name__)


def validate_completed_receipt(binding, result, *, seed_result, _depth=0):
    """Closed pure receipt validation shared with later truthful publication."""
    if not isinstance(binding, dict):
        _fail("completed catch-up binding must be an object")
    is_round = binding.get("schema") == ROUND_SCHEMA
    if (set(binding) != (ROUND_BINDING_FIELDS if is_round else BINDING_FIELDS)
            or binding["schema"] not in {SCHEMA, ROUND_SCHEMA} or not isinstance(seed_result, dict)
            or not isinstance(binding["seed_binding"], dict)
            or not isinstance(binding["original_witness"], dict)
            or not isinstance(binding["source"], dict) or set(binding["source"]) != profile._SOURCE_TAIL_FIELDS
            or not isinstance(binding["source_metadata"], dict)
            or not isinstance(binding["target"], dict)
            or set(binding["target"]) != {"workspace_root", "root_identity", "database_identity"}
            or not isinstance(binding["source_interval"], dict)
            or set(binding["source_interval"]) != {"base_cut", "source_cut", "base_created_at", "source_created_at"}
            or not isinstance(binding["expected"], dict)
            or set(binding["expected"]) != {"scientific_rows", "scientific_bytes", "cas_files", "cas_bytes", "plans_sha256"}
            or not isinstance(binding["original_deletion_fence"], dict)
            or set(binding["original_deletion_fence"]) != {"identity", "sha256", "value"}
            or binding["scientific_tables"] != list(_tables())
            or binding["source_schema_contract"] != schema.registered_schema_contract(12)
            or any(not _digest(binding[name]) for name in (
                "source_binding_sha256", "source_manifest_sha256", "source_database_sha256",
                "source_inspection_sha256", "seed_result_sha256", "preflight_sha256",
                "executor_native_sha256", "executor_qualification_sha256"))):
        _fail("completed catch-up binding has an undeclared or malformed shape")
    _limits(binding["limits"], LIMIT_KEYS)
    _limits(binding["copy_limits"], COPY_LIMIT_KEYS)
    profile._validate_source_tail(binding["source"])
    predecessor = None
    if is_round:
        predecessor = validate_predecessor(binding["predecessor"], seed_result=seed_result, depth=_depth)
    expected_base = seed_result.get("seed_source_cut") if predecessor is None else predecessor["result"]["native_cut"]
    try:
        prepared, original, metadata, source = (binding["seed_binding"], binding["original_witness"],
                                               binding["source_metadata"], binding["source"])
        target = {key: prepared["target"][key] for key in binding["target"]}
        if (binding["seed_result"] != seed_result or binding["seed_result_sha256"] != _sha(seed_result)
                or seed_result["binding_sha256"] != _sha(prepared)
                or prepared["schema"] != seed.SCHEMA or seed_result["schema"] != seed.SCHEMA
                or seed_result["status"] != "complete" or seed_result["ordinary_store_eligible"] is not False
                or seed_result["catch_up_complete"] is not False or seed_result["canonical_effect"] != "none"
                or prepared["original_witness_sha256"] != _sha(original)
                or seed_result["witness_sha256"] != _sha(original)
                or prepared["request_sha256"] != original["request_sha256"]
                or seed_result["boundary_sha256"] != prepared["original_boundary_sha256"]
                or seed_result["seed_source_cut"] != prepared["source"]["project_commit"]
                or original["source_project_commit"] != seed_result["seed_source_cut"]
                or prepared["source"]["project_id"] != source["project_id"]
                or binding["target"] != target
                or binding["source_interval"]["base_cut"] != expected_base
                or binding["source_interval"]["source_cut"] != source["project_commit"]
                or type(expected_base) is not int or source["project_commit"] <= expected_base
                or predecessor is not None and (
                    predecessor["binding"]["seed_binding"] != prepared
                    or predecessor["binding"]["original_witness"] != original
                    or predecessor["result"]["target"] != binding["target"]
                    or predecessor["result"]["source"]["project_id"] != source["project_id"]
                    or binding["source_interval"]["base_created_at"] != predecessor["binding"]["source_interval"]["source_created_at"]
                    or binding["original_deletion_fence"]["sha256"] != predecessor["result"]["deletion_fence_sha256"])
                or metadata["project_id"] != source["project_id"]
                or metadata["current_project_commit"] != source["project_commit"]
                or metadata["current_root_digest"] != source["root_digest"]
                or metadata["transition_head_digest"] != source["transition_head_digest"]
                or metadata["canonical_authority_digest"] != source["canonical_authority_digest"]
                or metadata["current_writer_epoch"] is not None or metadata["lifecycle"] not in {"offline", "quiesced"}
                or binding["original_deletion_fence"]["sha256"] != _sha(binding["original_deletion_fence"]["value"])):
            _fail("completed catch-up provenance relationships differ")
    except (KeyError, TypeError):
        _fail("completed catch-up provenance is incomplete")
    if (not isinstance(result, dict) or set(result) not in (RESULT_FIELDS, RESULT_FIELDS | {"execution"})
            or result["schema"] != binding["schema"] or result["status"] != "complete"
            or result["binding_sha256"] != _sha(binding)
            or result["seed_result_sha256"] != _sha(seed_result)
            or binding["seed_result"] != seed_result
            or type(result["native_cut"]) is not int or type(seed_result.get("seed_source_cut")) is not int
            or seed_result["seed_source_cut"] >= result["native_cut"]
            or result["native_cut"] != binding["source"]["project_commit"]
            or result["ordinary_store_eligible"] is not False or result["canonical_effect"] != "none"
            or result["scientific_tables"] != len(binding["scientific_tables"])
            or result["metadata_sha256"] != _sha(dict(binding["source_metadata"], root_identity=binding["target"]["root_identity"]))
            or result["deletion_fence_sha256"] != _sha(binding["deletion_fence"])):
        _fail("completed catch-up receipt differs from its exact private binding")
    for name in ("source", "source_schema_contract", "source_manifest_sha256", "source_database_sha256",
                 "source_inspection_sha256", "target"):
        if result[name] != binding[name]:
            _fail("completed catch-up source, target or executor differs")
    final_executor = (_executor(binding) if "execution" not in result else validate_execution_record(
        binding, result["execution"], boundary={"native_cut": result["native_cut"], "descriptor": result["descriptor"]}))
    if _executor(result) != final_executor:
        _fail("completed catch-up final executor differs from its retained segments")
    for name in ("scientific_rows", "scientific_bytes", "cas_files", "cas_bytes"):
        if type(result[name]) is not int or result[name] < 0 or result[name] != binding["expected"][name]:
            _fail("completed catch-up coverage differs")
    if result["plans_sha256"] != binding["expected"]["plans_sha256"]:
        _fail("completed source-cut sequence differs")
    try:
        normalized = native.validate_descriptor(seed_result["descriptor"])
        descriptor = native.validate_descriptor(result["descriptor"], normalized["projection_profile_digest"])
    except (KeyError, TypeError, ValueError):
        _fail("completed catch-up native descriptor is malformed")
    if descriptor["generation"] <= normalized["generation"]:
        _fail("caught-up descriptor has no native successor history")
    if predecessor is not None and descriptor["generation"] <= predecessor["result"]["descriptor"]["generation"]:
        _fail("source-round descriptor has no successor to its retained predecessor")
    return result


def _validate_admission_shape(value):
    keys = {"schema", "status", "preflight_sha256", "binding_sha256", "executor_native_sha256",
            "executor_qualification_sha256", "unit_qualification_sha256", "stop_resume_verified",
            "attempt_id", "start", "through_native_cut", "unit_seconds_ceiling"}
    if (not isinstance(value, dict) or set(value) not in (keys, keys | {"continuation"})
            or value["schema"] not in {ADMISSION, ROUND_ADMISSION} or value["status"] != "qualified"
            or value["stop_resume_verified"] is not True
            or any(not _digest(value[name])
                   for name in ("executor_native_sha256", "executor_qualification_sha256", "unit_qualification_sha256"))
            or not isinstance(value["start"], dict) or set(value["start"]) != {"kind", "sha256"}
            or not isinstance(value["start"]["kind"], str)
            or value["start"]["kind"] not in (
                {"predecessor", "cursor"} if value["schema"] == ROUND_ADMISSION else {"seed", "cursor"})
            or not _digest(value["start"]["sha256"])
            or type(value["through_native_cut"]) is not int
            or type(value["unit_seconds_ceiling"]) not in (int, float)
            or not 0 < value["unit_seconds_ceiling"] <= 3600):
        _fail("mutation requires an exact attempt, start-cursor, prefix-cost and stop/resume admission")
    validate_id(value["attempt_id"], "catch-up admission attempt")
    if any(not _digest(value[name]) for name in ("binding_sha256", "preflight_sha256")):
        _fail("admission source/preflight digest differs")
    if "continuation" in value:
        record = value["continuation"]
        if (not isinstance(record, dict) or set(record) != CONTINUATION_FIELDS
                or value["start"]["kind"] != "cursor"
                or any(not _digest(record[name]) for name in CONTINUATION_FIELDS - {"previous_execution_sha256"})
                or record["previous_execution_sha256"] is not None and not _digest(record["previous_execution_sha256"])):
            _fail("executor continuation must bind exact origin, prior executor and compatibility grant")
    return value


def _admission(path, expected, *, preflight_sha256, inspected, attempt_id):
    value = _validate_admission_shape(_record(path, expected, issuer=True, maximum=16384))
    if (value["preflight_sha256"] != preflight_sha256 or value["binding_sha256"] != inspected["binding_sha256"]
            or value["schema"] != (ROUND_ADMISSION if inspected["binding"]["schema"] == ROUND_SCHEMA else ADMISSION)
            or value["attempt_id"] != attempt_id
            or not inspected["binding"]["source_interval"]["base_cut"] <= value["through_native_cut"] <= inspected["binding"]["source_interval"]["source_cut"]):
        _fail("attempt admission differs from its preflight/source interval")
    return value


class CatchupJob:
    def __init__(self, inputs, *, state_root, attempt_id, inspected, preflight_sha256,
                 admission, admission_sha256, stop):
        self.inputs, self.paths, self.stop = inputs, inputs.paths, stop
        self.state_root, self.attempt_id = state_root, attempt_id
        self.limits = _limits(inspected["binding"]["limits"], LIMIT_KEYS)
        self.copy_limits = _limits(inspected["binding"]["copy_limits"], COPY_LIMIT_KEYS)
        self.inspected = inspected
        self.files = ResumableFileTarget(self.paths.root)
        from .retained_migration_delta import SourceCache
        self.delta_cache = SourceCache(inputs.source)
        self.admission, self.admission_sha256 = admission, admission_sha256
        self.unit_seconds_ceiling = admission["unit_seconds_ceiling"]
        self.through_native_cut = admission["through_native_cut"]
        self.connection = None
        self.attached = False
        self.binding = {**inputs.binding, "limits": self.limits, "copy_limits": self.copy_limits,
            "preflight_sha256": preflight_sha256,
            "executor_native_sha256": admission["executor_native_sha256"],
            "executor_qualification_sha256": admission["executor_qualification_sha256"],
            "expected": {"scientific_rows": inspected["rows"], "scientific_bytes": inspected["bytes"],
                "cas_files": inspected["cas_files"], "cas_bytes": inspected["cas_bytes"],
                "plans_sha256": inspected["plans_sha256"]}}
        self.cursor = {}
        self.execution = None
        self.execution_start = None

    def _initial_cursor(self, descriptor):
        return {"phase": "clear", "table": 0, "after": None,
                "rows": 0, "bytes": 0, "table_rows": 0, "table_bytes": 0,
                "cas": 0, "cas_bytes": 0, "offset": 0, "hash": None,
                "file_identity": None, "target_identity": None, "reuse": None,
                "next_cut": self.inputs.base + 1, "native_cut": self.inputs.base,
                "descriptor": descriptor, "plans_sha256": _sha([]), "units": 0}

    def _adopt_round(self):
        """Retain completed C and fence old executors in one atomic handoff."""
        predecessor = self.inputs.predecessor
        if (predecessor is None or "continuation" in self.admission
                or self.admission["start"] != {"kind": "predecessor", "sha256": _sha(predecessor)}):
            _fail("new source round requires its exact completed-predecessor admission")
        actual = completed_predecessor(self.connection, _sha(predecessor["result"]),
                                       seed_result=self.inputs.seed_result, paths=self.paths)
        if actual != predecessor:
            _fail("completed predecessor changed before atomic source-round handoff")
        if len(canonical_json_bytes(self.binding)) > 1048576:
            _fail("source-round lineage exceeds the publication binding bound")
        native.validate_reader_for_producer(self.bridge, self.binding["original_witness"]["native_sha256"])
        grant = self.bridge.writer_admission
        native.validate_writer_admission(grant, writer_native_sha256=self.bridge.library_sha256,
            projection_profile_digest=predecessor["result"]["descriptor"]["projection_profile_digest"])
        if (grant["producer_native_sha256"] != self.binding["original_witness"]["native_sha256"]
                or any(grant["target"][key] != value for key, value in self.binding["target"].items())
                or grant["target"]["project_id"] != self.inputs.tail["project_id"]):
            _fail("source-round writer admission names another producer or target")
        ddl = control_ddl(self.connection)
        if ddl == DDL:
            self.connection.execute(f"ALTER TABLE {TABLE} ADD COLUMN execution_json TEXT")
        if ddl != ROUND_DDL:
            self.connection.execute(f"ALTER TABLE {TABLE} ADD COLUMN round_marker TEXT")
        self.cursor = self._initial_cursor(predecessor["result"]["descriptor"])
        self.connection.execute(f"UPDATE {TABLE} SET binding_json=?,binding_sha256=?,cursor_json=?,"
            "result_json=NULL,result_sha256=NULL,execution_json=NULL,round_marker=? WHERE singleton=1",
            (canonical_json_bytes(self.binding).decode(), _sha(self.binding),
             canonical_json_bytes(self.cursor).decode(), ROUND_SCHEMA))
        _target_schema(self.connection, started=True)

    def open(self):
        connection = self.connection = sqlite3.connect(self.paths.database.as_uri() + "?mode=rw",
            uri=True, timeout=0, isolation_level=None, factory=schema._WorkspaceConnection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA synchronous=FULL")
        if str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
            _fail("private target must retain its qualified WAL profile")
        self.bridge = native.attach(connection)
        qualification = None if self.bridge.writer_admission is None else self.bridge.writer_admission["qualification_sha256"]
        if (self.bridge.library_sha256 != self.admission["executor_native_sha256"]
                or qualification != self.admission["executor_qualification_sha256"]):
            _fail("actual loaded runtime differs from admitted executor")
        connection.execute("BEGIN IMMEDIATE")
        try:
            _seed_record(connection, self.binding["seed_result_sha256"])
            row = connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone()
            _target_schema(connection, started=row is not None)
            if row is None:
                if "continuation" in self.admission:
                    _fail("unused seed cannot claim a prior executor continuation")
                if self.admission["start"] != {"kind": "seed", "sha256": self.binding["seed_result_sha256"]}:
                    _fail("attempt admission does not name the unused seed boundary")
                if _manifest_descriptor(connection, self.inputs.seed_result["descriptor"]) != self.inputs.base:
                    _fail("seed native boundary was consumed")
                metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
                if _sha(metadata) != self.inputs.seed_result["metadata_sha256"]:
                    _fail("seed scientific boundary changed before import")
                connection.execute(DDL)
                self.cursor = self._initial_cursor(self.inputs.seed_result["descriptor"])
                connection.execute(f"INSERT INTO {TABLE} VALUES(1,?,?,?,NULL,NULL)",
                    (canonical_json_bytes(self.binding).decode(), _sha(self.binding), canonical_json_bytes(self.cursor).decode()))
            elif self.inputs.adopting:
                self._adopt_round()
            else:
                row = connection.execute(f"SELECT * FROM {TABLE} WHERE singleton=1").fetchone()
                saved_binding = loads_strict_json_bytes(row["binding_json"].encode())
                # Origin executor is immutable. All scientific/source/target
                # fields still equal the current admitted operation exactly.
                expected = dict(self.binding)
                for name in ("executor_native_sha256", "executor_qualification_sha256"):
                    expected[name] = saved_binding.get(name)
                fields = ROUND_BINDING_FIELDS if self.inputs.predecessor is not None else BINDING_FIELDS
                if (set(saved_binding) != fields or saved_binding != expected
                        or row["binding_json"] != canonical_json_bytes(saved_binding).decode()
                        or row["binding_sha256"] != _sha(saved_binding)
                        or any(not _digest(saved_binding[name]) for name in ("executor_native_sha256", "executor_qualification_sha256"))):
                    _fail("catch-up resume is bound to another exact operation")
                self.binding = saved_binding
                self.cursor = loads_strict_json_bytes(row["cursor_json"].encode())
                if self.admission["start"] != {"kind": "cursor", "sha256": _sha(self.cursor)}:
                    _fail("attempt admission does not name the exact durable start cursor")
                if _manifest_descriptor(connection, self.cursor["descriptor"]) != self.cursor["native_cut"]:
                    _fail("native state and durable catch-up cut disagree")
                self.execution = execution_record(connection)
                prior = (_executor(self.binding) if self.execution is None else
                    validate_execution_record(self.binding, self.execution, boundary=_boundary(self.cursor)))
                continuation = self.admission.get("continuation")
                if continuation is None:
                    if self.execution is not None or prior != _executor(self.admission):
                        _fail("compatible executor replacement requires explicit exact-cursor continuation")
                else:
                    grant = self.bridge.writer_admission
                    native.validate_reader_for_producer(self.bridge, self.binding["original_witness"]["native_sha256"])
                    if (continuation["operation_binding_sha256"] != _sha(self.binding)
                            or (continuation["previous_executor_native_sha256"], continuation["previous_executor_qualification_sha256"]) != prior
                            or continuation["previous_execution_sha256"] != (None if self.execution is None else _sha(self.execution))
                            or continuation["writer_admission_sha256"] != _sha(grant)):
                        _fail("executor continuation is stale or names another runtime, grant or operation")
                self.execution_start = {"cursor_sha256": _sha(self.cursor), **_boundary(self.cursor)}
            if self.through_native_cut < self.cursor["native_cut"]:
                _fail("attempt prefix ends before its durable native boundary")
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.set_progress_handler(lambda: int(self.stop.requested), 4096)

    def _attach(self):
        if not self.attached:
            self.connection.execute(f"ATTACH DATABASE ? AS {SOURCE_ALIAS}",
                (self.inputs.database.as_uri() + "?mode=ro&immutable=1",))
            self.attached = True

    def _detach(self):
        if self.attached:
            self.connection.execute(f"DETACH DATABASE {SOURCE_ALIAS}")
            self.attached = False

    def _save(self):
        self._save_execution()
        self.connection.execute(f"UPDATE {TABLE} SET cursor_json=? WHERE singleton=1",
                                (canonical_json_bytes(self.cursor).decode(),))

    def _save_execution(self):
        """First real unit and its private layout fence commit or roll back together."""
        pair = _executor(self.admission)
        prior = _executor(self.binding) if self.execution is None else _executor(self.execution["segments"][-1])
        if self.execution is None and prior == pair:
            return
        if self.execution is None:
            if self.execution_start is None:
                _fail("replacement has no admitted durable predecessor")
            self.execution = {"schema": EXECUTION_SCHEMA, "binding_sha256": _sha(self.binding),
                "origin": {**self.execution_start, "executor_native_sha256": prior[0],
                    "executor_qualification_sha256": prior[1]}, "segments": []}
            if control_ddl(self.connection) == DDL:
                self.connection.execute(f"ALTER TABLE {TABLE} ADD COLUMN execution_json TEXT")
        segments = self.execution["segments"]
        if not segments or _executor(segments[-1]) != pair:
            if self.execution_start is None or "continuation" not in self.admission:
                _fail("new runtime has no exact handoff admission")
            previous = self.execution["origin"] if not segments else segments[-1]
            segments.append({"previous_sha256": _sha(previous),
                "start": {name: self.execution_start[name] for name in BOUNDARY_FIELDS},
                "end": _boundary(self.cursor), "start_cursor_sha256": self.execution_start["cursor_sha256"],
                "first_admission": self.admission, "first_admission_sha256": self.admission_sha256,
                "last_admission_sha256": self.admission_sha256, "writer_admission": self.bridge.writer_admission,
                "executor_native_sha256": pair[0], "executor_qualification_sha256": pair[1]})
        else:
            segments[-1]["end"] = _boundary(self.cursor)
            segments[-1]["last_admission_sha256"] = self.admission_sha256
        validate_execution_record(self.binding, self.execution, boundary=_boundary(self.cursor))
        self.connection.execute(f"UPDATE {TABLE} SET execution_json=? WHERE singleton=1",
                                (canonical_json_bytes(self.execution).decode(),))

    def _scientific(self):
        cursor, tables = self.cursor, self.binding["scientific_tables"]
        if cursor["table"] == len(tables):
            cursor["phase"] = "cas"
            return
        table = tables[cursor["table"]]
        quoted = _quote(table)
        if cursor["phase"] == "clear":
            ids, size = [], 0
            for identity, row_bytes in _sizes(self.connection, table, None, self.copy_limits["rows"]):
                if row_bytes > self.copy_limits["bytes"]:
                    _fail("existing scientific row exceeds admitted clear unit")
                if ids and size + row_bytes > self.copy_limits["bytes"]:
                    break
                ids.append(identity)
                size += row_bytes
            if ids:
                if table == "workspace_metadata":
                    replacement = _sizes(self.connection, table, None, 2, database=SOURCE_ALIAS)
                    if len(ids) != 1 or len(replacement) != 1:
                        _fail("metadata singleton differs before endpoint copy")
                    if size + int(replacement[0][1]) > self.copy_limits["bytes"]:
                        _fail("atomic metadata replacement exceeds admitted copy unit")
                self.connection.execute(f"DELETE FROM {quoted} WHERE rowid IN (" + ",".join("?" for _ in ids) + ")", ids)
                if table == "workspace_metadata":
                    # Keep its required target-admission singleton present at
                    # every durable boundary, including process interruption.
                    cursor.update(phase="copy", after=None)
                    self._scientific()
            else:
                cursor.update(phase="copy", after=None)
            return
        available = _sizes(self.connection, table, cursor["after"], self.copy_limits["rows"], database=SOURCE_ALIAS)
        rows, size = [], 0
        for row in available:
            if int(row[1]) > self.copy_limits["bytes"]:
                _fail("scientific row exceeds qualified copy unit")
            if rows and size + int(row[1]) > self.copy_limits["bytes"]:
                break
            rows.append(row)
            size += int(row[1])
        if not rows:
            expected = self.inspected["tables"][cursor["table"]]
            if expected != {"table": table, "rows": cursor["table_rows"], "bytes": cursor["table_bytes"]}:
                _fail("scientific row coverage differs from immutable preflight")
            cursor.update(table=cursor["table"] + 1, phase="clear", after=None, table_rows=0, table_bytes=0)
            return
        columns = _columns(self.connection, table, database=SOURCE_ALIAS)
        names = ",".join(_quote(name) for name in columns)
        start, end = int(rows[0][0]), int(rows[-1][0])
        self.connection.execute(f"INSERT INTO main.{quoted}(rowid,{names}) "
            f"SELECT rowid,{names} FROM {SOURCE_ALIAS}.{quoted} WHERE rowid>=? AND rowid<=? ORDER BY rowid", (start, end))
        # SQL-to-SQL exact typed value equality; no scientific bodies in logs or
        # Python. Rowids are copied even when aliased by INTEGER PRIMARY KEY.
        different = " OR ".join(f"typeof(a.{_quote(name)})!=typeof(b.{_quote(name)}) OR "
            f"CAST(a.{_quote(name)} AS BLOB) IS NOT CAST(b.{_quote(name)} AS BLOB)" for name in columns)
        if self.connection.execute(f"SELECT 1 FROM main.{quoted} a JOIN {SOURCE_ALIAS}.{quoted} b ON a.rowid=b.rowid "
                f"WHERE a.rowid>=? AND a.rowid<=? AND ({different}) LIMIT 1", (start, end)).fetchone():
            _fail("scientific copy did not preserve exact typed source values")
        if table == "workspace_metadata":
            # The only physical-custody exception. No scientific/current writer
            # field changes; publication later owns its separate closed epoch.
            self.connection.execute("UPDATE workspace_metadata SET root_identity=? WHERE singleton=1", (self.paths.root_identity,))
        cursor.update(after=end, rows=cursor["rows"] + len(rows), bytes=cursor["bytes"] + size,
                      table_rows=cursor["table_rows"] + len(rows), table_bytes=cursor["table_bytes"] + size)

    def _cas(self):
        cursor = self.cursor
        if cursor["cas"] == len(self.inputs.records):
            cursor["phase"] = "fence"
            return
        record = self.inputs.records[cursor["cas"]]
        source = _child(self.inputs.root, record.logical_path, protected=True)
        identity = _identity(_plain(source, protected=True))
        target = self.paths.root / record.logical_path
        if identity[2] != record.length:
            _fail("CAS source length differs from admitted manifest")
        if cursor["file_identity"] is None:
            cursor["file_identity"] = identity
            cursor["reuse"] = target.exists()
            if cursor["reuse"]:
                existing = _identity(_plain(target, protected=True))
                if existing[2] != record.length or existing[:2] == identity[:2]:
                    _fail("existing CAS is not an independent exact-length protected object")
                cursor["target_identity"] = existing[:2]
            else:
                self.files._open_part(record.logical_path, cursor)
            return
        if identity != cursor["file_identity"]:
            _fail("CAS source changed within retained copy")
        offset = cursor["offset"]
        amount = min(self.copy_limits["cas_bytes"], record.length - offset)
        chunk = _read_chunk(source, offset, amount, identity, protected=True)
        final = offset + amount == record.length
        hashed, digest = sha256_step(self.connection, None if cursor["hash"] is None else bytes.fromhex(cursor["hash"]), chunk, final)
        if final and (digest is None or digest.hex() != record.sha256):
            _fail("CAS bytes differ from the completed source manifest")
        if cursor["reuse"]:
            existing = _identity(_plain(target, protected=True))
            if existing[:2] != cursor["target_identity"] or _read_chunk(target, offset, amount, existing, protected=True) != chunk:
                _fail("existing target CAS differs from exact source bytes")
        else:
            self.files._write_chunk(record.logical_path, cursor, chunk, offset, final=final)
            path = target if final else self.files._part(record.logical_path)
            written = _identity(_plain(path, protected=final))
            if written[:2] != cursor["target_identity"] or _read_chunk(path, offset, amount, written, protected=final) != chunk:
                _fail("new CAS failed exact written-byte readback")
        cursor.update(offset=offset + amount, hash=hashed.hex(), cas_bytes=cursor["cas_bytes"] + amount)
        if final:
            cursor.update(cas=cursor["cas"] + 1, offset=0, hash=None, file_identity=None, target_identity=None, reuse=None)

    def _fence(self):
        raw = canonical_json_bytes(self.inputs.fence)
        if len(raw) > self.copy_limits["cas_bytes"]:
            _fail("deletion fence exceeds admitted indivisible metadata unit")
        destination = self.paths.root / "deletion_fence.json"
        if destination.exists() and destination.read_bytes() == raw:
            _plain(destination, protected=True)
            # Finish a prior rename whose directory fsync or cursor COMMIT
            # was interrupted before advancing the durable migration phase.
            recovery._fsync_directory(destination.parent)
        else:
            # Preserve the original fence's complete bytes in the operation's
            # binding before dispatch; never replace an unidentified file.
            old = self.binding["original_deletion_fence"]
            if (_identity(_plain(destination, protected=True)) != old["identity"]
                    or hashlib.sha256(destination.read_bytes()).hexdigest() != old["sha256"]):
                _fail("old deletion fence changed before exact replacement")
            temporary = self.paths.root / (".catchup-fence-" + _sha(self.binding) + ".json")
            if temporary.exists():
                if temporary.read_bytes() != raw:
                    _fail("retained fence publication differs")
                _plain(temporary, protected=True)
            else:
                recovery._write_exclusive(temporary, raw, read_only=True)
            os.replace(temporary, destination)
            recovery._fsync_directory(destination.parent)
        self.cursor["phase"] = "native"

    def _native(self):
        from . import retained_migration_delta as delta_owner
        cursor = self.cursor
        if cursor["next_cut"] > self.inputs.end:
            if cursor["plans_sha256"] != self.inspected["plans_sha256"]:
                _fail("source-cut plan sequence differs from admitted preflight")
            cursor["phase"] = "complete"
            return
        cut = cursor["next_cut"]
        last_report = float("-inf")
        reported_states = set()
        def progress(observation):
            nonlocal last_report
            self.stop.check()
            phase = (observation.get("point"), observation.get("phase"), observation.get("apply_phase"))
            # First dispatch/phase states cannot disappear inside the interval.
            # Repeated source fields/control callbacks remain sampled, not a
            # filesystem write for every native before/after pair.
            if phase not in reported_states or time.monotonic() - last_report >= 1:
                self.unit_progress = {"cut": cut, **observation}
                self.readback("active")
                last_report = time.monotonic()
                reported_states.add(phase)
        plan, delta = delta_owner.prepare_cut(self.inputs.source, project_id=self.inputs.tail["project_id"],
            cut=cut, limits=self.limits, cache=self.delta_cache, progress=progress)
        if _sha(plan) != self.inspected["cut_plan_sha256"][cut - self.inputs.base - 1]:
            _fail("source cut differs from its individually admitted preflight plan")
        self.stop.check()
        descriptor = delta_owner.apply_cut(self.connection, previous_descriptor=cursor["descriptor"], delta=delta,
            project_id=self.inputs.tail["project_id"], previous_cut=cursor["native_cut"], target_cut=cut,
            progress=progress)
        self.unit_progress = None
        cursor.update(descriptor=descriptor, native_cut=cut, next_cut=cut + 1,
                      plans_sha256=_sha([cursor["plans_sha256"], plan]))

    def _completed(self):
        metadata = dict(self.connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
        if metadata != dict(self.inputs.metadata, root_identity=self.paths.root_identity):
            _fail("copied endpoint metadata differs beyond physical root custody")
        if _manifest_descriptor(self.connection, self.cursor["descriptor"]) != self.inputs.end:
            _fail("native endpoint differs from finite source cut")
        result = {"schema": self.binding["schema"], "status": "complete", "binding_sha256": _sha(self.binding),
            "seed_result_sha256": self.binding["seed_result_sha256"],
            **{key: self.binding[key] for key in ("source", "source_schema_contract", "source_manifest_sha256",
                "source_database_sha256", "source_inspection_sha256", "target", "executor_native_sha256", "executor_qualification_sha256")},
            "descriptor": self.cursor["descriptor"], "native_cut": self.cursor["native_cut"],
            "metadata_sha256": _sha(metadata), "scientific_tables": len(_tables()),
            "scientific_rows": self.cursor["rows"], "scientific_bytes": self.cursor["bytes"],
            "cas_files": self.cursor["cas"], "cas_bytes": self.cursor["cas_bytes"],
            "deletion_fence_sha256": _sha(self.inputs.fence), "plans_sha256": self.cursor["plans_sha256"],
            "ordinary_store_eligible": False, "canonical_effect": "none"}
        if self.execution is not None:
            final = self.execution["segments"][-1]
            result.update(execution=self.execution, executor_native_sha256=final["executor_native_sha256"],
                          executor_qualification_sha256=final["executor_qualification_sha256"])
        if len(canonical_json_bytes(result)) > 1048576:
            _fail("completed catch-up provenance exceeds its publication bound")
        validate_completed_receipt(self.binding, result, seed_result=self.inputs.seed_result)
        self.connection.execute(f"UPDATE {TABLE} SET result_json=?,result_sha256=? WHERE singleton=1",
                                (canonical_json_bytes(result).decode(), _sha(result)))
        return result

    def readback(self, status, *, failure=None, stop_reason=None):
        report = {"schema": self.binding["schema"], "status": status, "attempt_id": self.attempt_id,
            "binding_sha256": _sha(self.binding), "observed_at": recovery._now(),
            "admission_sha256": self.admission_sha256,
            "unit_qualification_sha256": self.admission["unit_qualification_sha256"],
            "admitted_start": self.admission["start"], "through_native_cut": self.through_native_cut,
            "unit_seconds_ceiling": self.unit_seconds_ceiling, "cursor_sha256": _sha(self.cursor),
            "phase": self.cursor.get("phase", "admission"), "tables_completed": self.cursor.get("table", 0),
            "tables_total": len(_tables()), "rows_completed": self.cursor.get("rows", 0),
            "rows_total": self.inspected["rows"], "scientific_bytes_completed": self.cursor.get("bytes", 0),
            "scientific_bytes_total": self.inspected["bytes"], "cas_files_completed": self.cursor.get("cas", 0),
            "cas_files_total": self.inspected["cas_files"], "cas_bytes_completed": self.cursor.get("cas_bytes", 0),
            "cas_bytes_total": self.inspected["cas_bytes"], "native_cut": self.cursor.get("native_cut", self.inputs.base),
            "source_cut": self.inputs.end, "native_commits_total": self.inputs.end - self.inputs.base,
            "units": self.cursor.get("units", 0), "ordinary_store_eligible": False,
            "canonical_effect": "none", "failure": failure}
        report["in_flight_unit"] = getattr(self, "unit_progress", None)
        if self.inputs.predecessor is not None:
            report.update(predecessor_result_sha256=_sha(self.inputs.predecessor["result"]),
                          base_native_cut=self.inputs.base)
        active = self.binding if self.execution is None else self.execution["segments"][-1]
        report.update(execution_sha256=None if self.execution is None else _sha(self.execution),
            executor_native_sha256=active["executor_native_sha256"],
            executor_qualification_sha256=active["executor_qualification_sha256"])
        if stop_reason is not None:
            report["stop_reason"] = stop_reason
        if status == "complete":
            row = self.connection.execute(f"SELECT result_json,result_sha256 FROM {TABLE} WHERE singleton=1").fetchone()
            report.update(result=loads_strict_json_bytes(row[0].encode()), result_sha256=row[1])
        atomic_snapshot(self.state_root / "progress.json", report)
        atomic_snapshot(self.state_root / f"{self.attempt_id}.progress.json", report)
        if status != "active":
            atomic_snapshot(self.state_root / "result.json", report)
            atomic_snapshot(self.state_root / f"{self.attempt_id}.result.json", report)
        return report

    def run(self, max_units):
        import shutil
        self.open()
        self.readback("active")
        count, last_report = 0, time.monotonic()
        try:
            while self.cursor["phase"] != "complete":
                self.stop.check()
                if max_units is not None and count >= max_units:
                    return self.readback("stopped", stop_reason="max_units")
                # This is admission, not an elapsed-time guess. Never begin an
                # unsupported native unit. The endpoint+1 sentinel performs
                # only completion bookkeeping and needs no fictitious cut grant.
                if (self.cursor["phase"] == "native"
                        and self.cursor["next_cut"] <= self.inputs.end
                        and self.cursor["next_cut"] > self.through_native_cut):
                    return self.readback("stopped", stop_reason="native_prefix")
                self.inputs.check()
                if shutil.disk_usage(self.paths.root).free <= self.copy_limits["disk_reserve_bytes"]:
                    _fail("disk reserve reached; preserve current work and request a capacity decision")
                phase = self.cursor["phase"]
                if phase in {"clear", "copy"}:
                    self._attach()
                else:
                    self._detach()
                self.connection.execute("BEGIN IMMEDIATE")
                unit_started = time.monotonic()
                try:
                    if phase in {"clear", "copy"}:
                        self._scientific()
                    elif phase == "cas":
                        self._cas()
                    elif phase == "fence":
                        self._fence()
                    elif phase == "native":
                        self._native()
                    else:
                        _fail("unknown migration phase")
                    self.cursor["units"] += 1
                    self._save()
                    if self.cursor["phase"] == "complete":
                        self._completed()
                    self.inputs.check()
                    self.connection.execute("COMMIT")
                except BaseException as error:
                    self.connection.set_progress_handler(None, 0)
                    if self.connection.in_transaction:
                        self.connection.execute("ROLLBACK")
                    self.bridge.call("rhx_abort")
                    row = self.connection.execute(f"SELECT cursor_json FROM {TABLE} WHERE singleton=1").fetchone()
                    self.cursor = loads_strict_json_bytes(row[0].encode())
                    self.execution = execution_record(self.connection)
                    if self.execution is not None:
                        validate_execution_record(self.binding, self.execution, boundary=_boundary(self.cursor))
                    if _manifest_descriptor(self.connection, self.cursor["descriptor"]) != self.cursor["native_cut"]:
                        _fail("failed unit did not restore its durable native boundary")
                    if isinstance(error, StopRequested) or self.stop.requested and is_sqlite_interrupt(error):
                        self.unit_progress = None
                        raise StopRequested()
                    raise
                count += 1
                if time.monotonic() - unit_started > self.unit_seconds_ceiling:
                    _fail("completed unit exceeded attempt time ceiling; saved work retained, remaining admission requires review")
                if self.cursor["phase"] != phase or time.monotonic() - last_report >= 1:
                    self.readback("active")
                    last_report = time.monotonic()
            return self.readback("complete")
        except StopRequested:
            return self.readback("stopped", stop_reason="signal")
        except BaseException as error:
            self.readback("failed", failure=type(error).__name__)
            raise


def run(*, source_binding_path, source_binding_sha256, target_root, seed_result_sha256,
        mission_id, state_root, attempt_id, preflight_path, preflight_sha256,
        admission_path, admission_sha256, max_units=None, stop=None,
        predecessor_result_sha256=None):
    validate_id(attempt_id, "catch-up attempt")
    _max_units(max_units)
    inspected = _record(preflight_path, preflight_sha256)
    is_round = inspected.get("schema") == ROUND_PREFLIGHT
    if (inspected.get("schema") not in (PREFLIGHT, ROUND_PREFLIGHT) or inspected.get("status") != "complete"
            or inspected.get("phase") != "complete" or inspected.get("target_changed") is not False
            or not isinstance(inspected.get("binding"), dict)
            or inspected["binding"].get("schema") != (ROUND_SCHEMA if is_round else SCHEMA)
            or inspected.get("binding_sha256") != _sha(inspected.get("binding"))
            or inspected.get("cuts") != inspected.get("total_cuts")
            or not isinstance(inspected.get("cut_plan_sha256"), list)
            or len(inspected["cut_plan_sha256"]) != inspected["total_cuts"]
            or any(not _digest(item) for item in inspected["cut_plan_sha256"])):
        _fail("mutation requires complete exact immutable-source preflight")
    predecessor = inspected["binding"].get("predecessor") if is_round else None
    if (is_round and (not _digest(predecessor_result_sha256)
                      or not isinstance(predecessor, dict)
                      or _sha(predecessor.get("result")) != predecessor_result_sha256)
            or not is_round and predecessor_result_sha256 is not None):
        _fail("round mutation requires the exact explicitly selected predecessor result")
    admitted = _admission(admission_path, admission_sha256, preflight_sha256=preflight_sha256,
                          inspected=inspected, attempt_id=attempt_id)
    inputs = Inputs(source_binding_path=source_binding_path, source_binding_sha256=source_binding_sha256,
        target_root=target_root, seed_result_sha256=seed_result_sha256, mission_id=mission_id,
        predecessor_result_sha256=predecessor_result_sha256, predecessor=predecessor)
    stop, state_root = stop or StopControl(), Path(state_root)
    try:
        if inspected["binding"] != dict(inputs.binding, limits=inspected["binding"]["limits"], copy_limits=inspected["binding"]["copy_limits"]):
            _fail("preflight source or exact seed target differs")
        _disjoint(inputs.root, inputs.paths.root, state_root)
        _new_directory(state_root)
        job = CatchupJob(inputs, state_root=state_root, attempt_id=attempt_id, inspected=inspected,
            preflight_sha256=preflight_sha256, admission=admitted, admission_sha256=admission_sha256, stop=stop)
        # Retain the exact original fence before the first mutation. A resume
        # retrieves this from the atomic binding after replacement, not today's
        # file as if it were the original.
        if inputs.started and not inputs.adopting:
            with closing(sqlite3.connect(inputs.paths.database.as_uri() + "?mode=ro", uri=True)) as conn:
                prior = loads_strict_json_bytes(conn.execute(f"SELECT binding_json FROM {TABLE} WHERE singleton=1").fetchone()[0].encode())
                job.binding["original_deletion_fence"] = prior["original_deletion_fence"]
        else:
            fence_path = inputs.paths.root / "deletion_fence.json"
            identity = _identity(_plain(fence_path, protected=True))
            if identity[2] > 1024 * 1024:
                _fail("old deletion fence exceeds bounded metadata")
            raw = fence_path.read_bytes()
            if _identity(_plain(fence_path, protected=True)) != identity:
                _fail("old deletion fence changed while binding the operation")
            job.binding["original_deletion_fence"] = {"identity": identity,
                "sha256": hashlib.sha256(raw).hexdigest(), "value": loads_strict_json_bytes(raw)}
        with ExitStack() as stack:
            scope = {"target_root": str(inputs.paths.root), "state_root": str(state_root)}
            stack.enter_context(acquire_kernel_lease(recovery._staging_import_lock_path(inputs.paths.root), format_name=SCHEMA, scope=scope))
            stack.enter_context(acquire_kernel_lease(state_root / "attempt.lock", format_name=SCHEMA, scope=scope))
            stack.enter_context(store.WorkspaceStore(inputs.paths, inputs.tail["project_id"])._checkpoint_source_operation())
            stack.enter_context(stop.installed())
            if any((state_root / f"{attempt_id}.{kind}.json").exists() for kind in ("progress", "result")):
                _fail("attempt evidence already exists; reconcile it and issue a fresh admission")
            try:
                return job.run(max_units)
            finally:
                if job.connection is not None:
                    job.connection.close()
    finally:
        inputs.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "run"))
    for name in ("source-binding-path", "source-binding-sha256", "target-root", "seed-result-sha256",
                 "mission-id", "state-root", "attempt-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--limits-json")
    parser.add_argument("--copy-limits-json")
    for name in ("preflight-path", "preflight-sha256", "admission-path", "admission-sha256"):
        parser.add_argument("--" + name)
    parser.add_argument("--max-units", type=int)
    parser.add_argument("--predecessor-result-sha256")
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    if action == "preflight":
        args["limits"] = loads_strict_json_bytes(args.pop("limits_json").encode())
        args["copy_limits"] = loads_strict_json_bytes(args.pop("copy_limits_json").encode())
        for name in ("preflight_path", "preflight_sha256", "admission_path", "admission_sha256"):
            args.pop(name)
        result = preflight(**args)
    else:
        args.pop("limits_json")
        args.pop("copy_limits_json")
        result = run(**args)
    print(canonical_json_bytes(result).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


