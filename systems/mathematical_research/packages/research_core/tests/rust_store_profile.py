"""Disposable, explicit physical-profile introduction for the Rust experiment.

This test owner does not register a production schema or change any science
handler. It admits exactly one database while installed. The base scientific
schema remains generation 12; an append-only introduction binds a separately
identified physical contract (including the new DDL) and native descriptor.
Earlier roots keep their original schema/descriptor interpretation. The ordinary
Store rejects this database when this experimental owner is not installed.

Introduction is setup, not a measured scientific save. Old index storage is
retained here and must be counted in storage comparisons. Temporal import uses
an independently authenticated complete selection stream; the separate explicit
source audit compares its full history rather than inferring it from endpoints.
"""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from functools import lru_cache
from itertools import islice
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from typing import Mapping
from unittest.mock import patch

from research_core import owner_content_access as access
from research_core import owner_content_index as index_module
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes, loads_strict_json_object
from research_core.operation_timing import operation_timing_stage
from rust_index_engine_adapter import (
    MAIN_DDL, TEMP_DDL, RustIndexConnection, RustOwnerContentIndex,
    validate_descriptor as native_descriptor,
)
from rust_store_temporal_source import TemporalSourceHistory


TAG = "rhx-store-profile-v1"
COMMAND = "experimental_rhx_store_profile_introduction"
RESULT = "experimental_rhx_store_profile_introduced"
WITNESS_DDL = (
    "CREATE TABLE rhx_store_profile(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
    "witness_json TEXT NOT NULL, witness_sha256 TEXT NOT NULL)"
)
_WITNESS_FIELDS = frozenset({
    "contract_version", "prototype", "project_id", "source_project_commit",
    "source_root_digest", "source_transition_head_digest", "source_schema_contract",
    "target_schema_contract", "initial_index_descriptor", "command_id", "actor",
    "writer_epoch", "created_at", "canonical_authority_digest",
})


def _fail(message):
    raise store_module.WorkspaceIntegrityError("experimental Store profile: " + message)


@contextmanager
def authenticated_source_scope(connection, *, project_id, verified_schema=None):
    """Reuse the existing full-audit proof only in this exact held snapshot.

    This authenticates the original journal, not the candidate index. It is
    conversion/qualification work, never an ordinary save-time cache or audit.
    """
    if not connection.in_transaction:
        _fail("source qualification requires a held transaction")
    index = store_module._validated_journal_index(connection, project_id=project_id,
        verified_schema=verified_schema or store_module.verify_schema_contract(connection))
    tokens = []
    try:
        for variable, value in (
            (store_module._ACTIVE_AUDIT_JOURNAL_INDEX, index),
            (store_module._ACTIVE_EXPLICIT_HISTORY_READ_CACHE, (connection, {})),
            (store_module._ACTIVE_COMMIT_ENVELOPE_CACHE, (connection, {})),
        ):
            tokens.append((variable, variable.set(value)))
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def _objects(connection, *, temporary=False):
    master = "sqlite_temp_master" if temporary else "sqlite_master"
    return [dict(type=str(row[0]), name=str(row[1]), table=str(row[2]),
                 sql=None if row[3] is None else " ".join(str(row[3]).split()))
            for row in connection.execute(
                f"SELECT type,name,tbl_name,sql FROM {master} "
                "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name")]


@lru_cache(maxsize=1)
def _declared_objects():
    # SQLite itself supplies its normalized CREATE spelling. This does not
    # import corpus rows and is performed only in the staging fixture process.
    with closing(sqlite3.connect(":memory:")) as connection:
        for statement in (*MAIN_DDL, WITNESS_DDL, *TEMP_DDL):
            connection.execute(statement)
        return _objects(connection), _objects(connection, temporary=True)


def _has_profile(connection):
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rhx_store_profile'"
    ).fetchone() is not None


class NativeStoreWork:
    """One save's writer-connection counters, not proof of its durable outcome.

    Native totals and peaks live for the connection lifetime. The six-save
    adapter owns one command/writer per request; a different writer is reported
    as incomplete measurement, never combined with an inclusive snapshot. No
    source data, connection identity or error text leaves this collector.
    """
    def __init__(self):
        self.bridge = None
        self.values = {}

    def begin_apply(self, bridge):
        if self.bridge is None:
            self.bridge = bridge
            self.values = {"apply_calls": 0, "successful_finalizations": 0,
                           "stats_snapshots": 0, "observation_errors": 0, "counters": {}}
        if self.bridge is not bridge or self.values["stats_snapshots"]:
            self.values["observation_errors"] += 1
            return
        self.values["apply_calls"] += 1

    def finalized(self, bridge):
        if self.bridge is bridge:
            self.values["successful_finalizations"] += 1

    def closing_connection(self, connection):
        if (self.bridge is None or self.bridge.connection is not connection
                or self.values["stats_snapshots"]):
            return
        # Called only by the actual connection owner after COMMIT/ROLLBACK and
        # post-finalize checks, before close. Reading stats is inside owner cost.
        self.values["stats_snapshots"] = 1
        try:
            value = self.bridge.stats()
            if (type(value) is not dict or set(value) != {"counters", "staged"}
                    or type(value["staged"]) is not bool or type(value["counters"]) is not dict
                    or len(value["counters"]) > 128
                    or any(type(key) is not str or re.fullmatch(r"[a-z][a-z0-9_]{0,99}", key) is None
                           or type(number) is not int or not 0 <= number <= 2**64 - 1
                           for key, number in value["counters"].items())):
                raise ValueError("native work snapshot is not bounded numeric counters")
            self.values.update(counters=dict(value["counters"]), staged=int(value["staged"]),
                               connection_in_transaction=int(connection.in_transaction))
        except Exception:
            # Optional diagnostics must not replace a save's result or failure.
            self.values["observation_errors"] += 1

    def snapshot(self):
        return {key: dict(value) if isinstance(value, dict) else value
                for key, value in self.values.items()}


class _StoreNativeIndex(RustOwnerContentIndex):
    """Bind one native delta to the actual compound Store commit, not its generation."""

    def __init__(self, bridge, descriptor, *, work=None):
        super().__init__(bridge, descriptor)
        self._work = work

    @operation_timing_stage("index_update")
    def apply_delta(self, delta, *, update_lifetime=True):
        if update_lifetime:
            _fail("full Store saves must retain their existing late-finalization boundary")
        if self._work is not None:
            self._work.begin_apply(self.bridge)
        metadata = self.connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        pending = self.connection.execute("SELECT * FROM project_commit ORDER BY commit_no DESC LIMIT 1").fetchone()
        if (metadata is None or pending is None
                or pending["project_id"] != metadata["project_id"]
                or pending["commit_no"] != metadata["current_project_commit"] + 1):
            _fail("native delta lacks the exact pending compound Store commit")
        self._store_cuts = (metadata["project_id"], metadata["current_project_commit"], pending["commit_no"])
        return super().apply_delta(delta, update_lifetime=False,
            store_cut={"project_id": self._store_cuts[0], "previous": self._store_cuts[1],
                "target": self._store_cuts[2]})

    @operation_timing_stage("page_retirement")
    def retire_previous_root(self, previous):
        project, source, target = self._store_cuts
        metadata = self.connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        journal = self.connection.execute("SELECT * FROM transition_journal WHERE project_commit_no=?", (target,)).fetchone()
        if (metadata["project_id"] != project or metadata["current_project_commit"] != target
                or target != source + 1 or journal is None
                or journal["owner_content_index_json"] != store_module.canonical_payload(self.descriptor).text):
            _fail("native finalization preceded the exact Store journal/head publication")
        result = super().retire_previous_root(previous)
        if self._work is not None:
            self._work.finalized(self.bridge)
        return result


class _TemporalQueryIndex(_StoreNativeIndex):
    """Direct temporal candidates with unchanged outer source/privacy checks.

    Exact old Capture inventory lookup may read its retained occurrence by key;
    candidate discovery never scans or filters the retained relation.
    """
    def __init__(self, bridge, descriptor, cut):
        super().__init__(bridge, descriptor)
        self.cut = cut

    def postings(self, directory, *, after=None, reverse=False):
        if directory[0] == "owner_inventory" and directory[3] == "current_at_cut":
            if reverse:
                raise ValueError("temporal query does not expose reverse candidate iteration")
            return self.inventory_at_cut(directory, self.cut, after=after)
        return super().postings(directory, after=after, reverse=reverse)

    def search_field(self, *, directory_prefix, query, after=None, origin_commit_at_most=None,
                     fetch_limit=None):
        if directory_prefix[3] == "current_at_cut":
            if origin_commit_at_most != self.cut:
                _fail("temporal query changed its exact source cut")
            return self.search_field_at_cut(directory_prefix=directory_prefix, query=query,
                after=after, origin_commit_at_most=self.cut, fetch_limit=fetch_limit)
        return super().search_field(directory_prefix=directory_prefix, query=query,
            after=after, origin_commit_at_most=origin_commit_at_most, fetch_limit=fetch_limit)

    def posting(self, directory, key):
        if directory[0] == "owner_inventory" and directory[3] == "current_at_cut":
            directory = (*directory[:3], "retained_history", *directory[4:])
        return super().posting(directory, key)


class ExperimentalStoreProfile:
    """Explicit fixture scope, with normal connection/transaction ownership.

    The extension belongs to each existing Store connection, not a second
    writer or an external process. Nothing is retained in a cross-request page
    cache. Unrelated database connections continue through their original owners.
    """

    def __init__(self, database: Path):
        self.database = Path(database).resolve(strict=True)
        self.expected_profile = None
        self._stack = None
        self._original_connect = schema._connect_workspace
        self._original_schema = schema.verify_schema_contract
        self._original_cut = store_module._root6_schema_contract_at_cut
        self._original_bindings = store_module._root6_transition_bindings_at_cut
        self._original_index = index_module.OwnerContentIndex
        self._original_descriptor = index_module.validate_descriptor
        self._original_apply = access.apply_owner_content_delta
        self._original_query = access.query_index_candidates
        self._original_store_connection = store_module.WorkspaceStore._connection
        self._descriptor_connection = ContextVar("experimental_native_descriptor_connection", default=None)
        self._temporal_query = ContextVar("experimental_native_temporal_query", default=None)
        self._operation_work = ContextVar("experimental_native_store_work", default=None)

    @contextmanager
    def capture_work(self):
        """Optional exact owner-call scope; nested scopes restore their parent."""
        work = NativeStoreWork()
        token = self._operation_work.set(work)
        try:
            yield work
        finally:
            self._operation_work.reset(token)

    @contextmanager
    def _descriptor_scope(self, connection):
        token = self._descriptor_connection.set(connection if self._owns(connection) else None)
        try:
            yield
        finally:
            self._descriptor_connection.reset(token)

    def _bound(self, function):
        def checked(connection, *args, **kwargs):
            with self._descriptor_scope(connection):
                return function(connection, *args, **kwargs)
        return checked

    def _owns(self, connection):
        paths = [str(row[2]) for row in connection.execute("PRAGMA database_list") if str(row[1]) == "main"]
        return len(paths) == 1 and bool(paths[0]) and Path(paths[0]).resolve() == self.database

    def bridge(self, connection):
        if not self._owns(connection):
            _fail("connection is outside the one disposable database")
        bridge = getattr(connection, "_rhx_fixture_bridge", None)
        if bridge is None:
            # RustIndexConnection refuses loading inside a transaction. The
            # connect wrapper establishes this before Store begins its write.
            bridge = RustIndexConnection(connection)
            connection._rhx_fixture_bridge = bridge
        if self.expected_profile is None:
            self.expected_profile = bridge.profile_digest
        if bridge.profile_digest != self.expected_profile:
            _fail("admitted native profile changed between connections")
        return bridge

    def _connect(self, database, **kwargs):
        connection = self._original_connect(database, **kwargs)
        try:
            if self._owns(connection) and _has_profile(connection):
                self.bridge(connection)
            return connection
        except BaseException:
            connection.close()
            raise

    def descriptor(self, value, profile):
        if not isinstance(value, Mapping) or value.get("prototype") != "rhx-index-v1":
            return self._original_descriptor(value, profile)
        if self._descriptor_connection.get() is None:
            raise ValueError("native journal descriptor requires its exact experimental Store connection")
        return native_descriptor(dict(value), projection_profile_digest=self.expected_profile)

    def _physical_contract(self, connection, *, allow_sealed_delete=False):
        """Exact base+extension DDL; no rhx-prefix or TEMP wildcard exemption."""
        declared_main, declared_temp = _declared_objects()
        names = {row["name"] for row in declared_main}
        objects = _objects(connection)
        extra = [row for row in objects if row["name"] in names]
        base = [row for row in objects if row["name"] not in names]
        if extra != declared_main:
            _fail("native or witness DDL differs from its exact declaration")
        if store_module._digest(canonical_json_bytes(base)) != schema.registered_schema_contract(12)["schema_object_digest"]:
            _fail("base scientific schema has changed or an undeclared object exists")
        temporary = _objects(connection, temporary=True)
        if temporary not in ([], declared_temp):
            _fail("TEMP objects differ from the complete declared native overlay")
        if any(str(row[1]) not in {"main", "temp"} for row in connection.execute("PRAGMA database_list")):
            _fail("an attached database is not permitted")
        profile = schema.connection_profile(connection)
        if allow_sealed_delete:
            if (not profile.foreign_keys or profile.journal_mode != "delete"
                    or (profile.synchronous != 2 and not schema._is_read_only_workspace_snapshot(connection))
                    or not schema._has_sealed_compatible_busy_retry_profile(profile)
                    or profile.trusted_schema):
                _fail("sealed connection profile is invalid")
        else:
            profile = schema.verify_connection_profile(connection)
        migrations = tuple(schema.load_migrations())
        if (schema._applied_migrations(connection) != {
                item.version: (item.name, item.digest_sha256) for item in migrations}
                or int(connection.execute("PRAGMA user_version").fetchone()[0]) != 12):
            _fail("base registered migrations or user_version differ")
        return schema.SchemaContractVerification(
            schema_version=12, migration_digest=schema.migration_set_digest(migrations),
            schema_object_digest=schema.schema_object_digest(connection), connection_profile=profile)

    @staticmethod
    def _contract(verified):
        return {"schema_version": verified.schema_version,
                "migration_set_digest": verified.migration_digest,
                "schema_object_digest": verified.schema_object_digest}

    def witness(self, connection):
        with self._descriptor_scope(connection):
            return self._witness(connection)

    def _witness(self, connection):
        """Authenticate the fixed introduction without recursively trusting it.

        The ordinary exact journal/result/writer validator still runs; the root
        check here uses the explicitly bound old and new schema contracts. It
        does not ask the cut selector to justify its own introduction boundary.
        """
        rows = tuple(connection.execute("SELECT * FROM rhx_store_profile LIMIT 2"))
        if len(rows) != 1 or rows[0]["singleton"] != 1:
            _fail("introduction witness is absent or repeated")
        row = rows[0]
        value = loads_strict_json_object(row["witness_json"])
        payload = store_module.canonical_payload(value)
        if (set(value) != _WITNESS_FIELDS or payload.text != row["witness_json"]
                or payload.sha256 != row["witness_sha256"]
                or type(value["contract_version"]) is not int or value["contract_version"] != 1
                or value["prototype"] != TAG
                or type(value["source_project_commit"]) is not int or value["source_project_commit"] < 0
                or value["source_schema_contract"] != schema.registered_schema_contract(12)):
            _fail("introduction witness fields or source contract differ")
        descriptor = self.descriptor(value["initial_index_descriptor"], self.expected_profile)
        if descriptor.get("prototype") != "rhx-index-v1" or descriptor["generation"] != 1:
            _fail("introduction descriptor is not the native import generation")
        old = value["source_project_commit"]
        boundary = old + 1
        previous = connection.execute("SELECT * FROM project_commit WHERE commit_no=?", (old,)).fetchone()
        current = connection.execute("SELECT * FROM project_commit WHERE commit_no=?", (boundary,)).fetchone()
        journal = store_module._validated_commit_envelope(connection,
            project_id=value["project_id"], commit_no=boundary, _validate_root6_generation=False)
        authorization = {"prototype": TAG, "witness_sha256": payload.sha256}
        request = store_module.canonical_payload({"command_kind": COMMAND, **authorization})
        if previous is None or current is None or journal is None or (
            previous["root_digest"] != value["source_root_digest"]
            or previous["transition_head_digest"] != value["source_transition_head_digest"]
            or previous["canonical_authority_digest"] != value["canonical_authority_digest"]
            or current["canonical_authority_digest"] != value["canonical_authority_digest"]
            or any(journal.row[key] != value[key] for key in ("project_id", "command_id", "actor", "writer_epoch", "created_at"))
            or journal.row["command_kind"] != COMMAND
            or journal.row["request_digest"] != request.sha256
            or journal.row["authorization_json"] != store_module.canonical_payload(authorization).text
            or journal.row["canonical_effect"] != "none"
            or journal.changed_heads or journal.changed_head_rows
            or journal.auxiliary_writes or journal.evidence_head_advances
            or journal.result_payload_digest != store_module.canonical_payload(RESULT).sha256
            or dict(journal.owner_content_index or {}) != descriptor
        ):
            _fail("introduction differs from its append-only journal/result/predecessor")
        expected_root = store_module._root6_commitment(
            project_id=value["project_id"], schema_contract=value["target_schema_contract"],
            project_commit_no=boundary, canonical_authority_digest=value["canonical_authority_digest"],
            predecessor_project_commit_no=old, predecessor_root_digest=value["source_root_digest"],
            predecessor_transition_head_digest=value["source_transition_head_digest"],
            transition_head_digest=journal.row["digest_sha256"])
        if current["root_digest"] != expected_root:
            _fail("introduction root does not bind its exact physical/profile contract")
        predecessor = None if old == 0 else connection.execute(
            "SELECT * FROM project_commit WHERE commit_no=?", (old - 1,)).fetchone()
        if old and predecessor is None:
            _fail("source predecessor is missing")
        source_root = store_module._root6_commitment(
            project_id=value["project_id"], schema_contract=value["source_schema_contract"],
            project_commit_no=old, canonical_authority_digest=value["canonical_authority_digest"],
            predecessor_project_commit_no=None if predecessor is None else old - 1,
            predecessor_root_digest=None if predecessor is None else predecessor["root_digest"],
            predecessor_transition_head_digest=None if predecessor is None else predecessor["transition_head_digest"],
            transition_head_digest=previous["transition_head_digest"])
        if source_root != previous["root_digest"]:
            _fail("source cut does not retain its original root6 schema commitment")
        if old:
            prior = store_module._validated_commit_envelope(connection,
                project_id=value["project_id"], commit_no=old, _validate_root6_generation=False)
            if prior is None or any(journal.row[key] != prior.row[key] for key in (
                "current_dependency_root_digest", "current_dependency_entry_count",
                "capture_coverage_root_digest", "capture_coverage_entry_count")):
                _fail("nonsemantic introduction changed dependency or Capture facts")
        metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
        if metadata is None or metadata["project_id"] != value["project_id"] or metadata["current_project_commit"] < boundary:
            _fail("introduction is outside the current Store lineage")
        return value

    def verify_schema_contract(self, connection, *, allow_sealed_delete=False, schema_version=schema.SCHEMA_VERSION):
        if not self._owns(connection) or not _has_profile(connection):
            return self._original_schema(connection, allow_sealed_delete=allow_sealed_delete, schema_version=schema_version)
        if schema_version != 12:
            _fail("experimental physical contract is not this scientific generation")
        verified = self._physical_contract(connection, allow_sealed_delete=allow_sealed_delete)
        witness = self.witness(connection)
        if witness["target_schema_contract"] != self._contract(verified):
            _fail("current physical schema differs from the sealed introduction")
        return verified

    def _cut(self, connection, *, project_commit_no, physical_schema):
        if self._owns(connection) and _has_profile(connection):
            witness = self.witness(connection)
            if project_commit_no <= witness["source_project_commit"]:
                # The original selector also handles pre-schema12 roots.
                original = witness["source_schema_contract"]
                physical_schema = replace(physical_schema,
                    migration_digest=original["migration_set_digest"],
                    schema_object_digest=original["schema_object_digest"])
        return self._original_cut(connection, project_commit_no=project_commit_no, physical_schema=physical_schema)

    def _bindings(self, connection, **kwargs):
        with self._descriptor_scope(connection):
            result = self._original_bindings(connection, **kwargs)
        if self._owns(connection) and _has_profile(connection):
            witness = self.witness(connection)
            native = (result.owner_content_index or {}).get("prototype") == "rhx-index-v1"
            if native != (kwargs["project_commit_no"] > witness["source_project_commit"]):
                _fail("descriptor profile differs from its authenticated introduction cut")
        return result

    def _index(self, connection, profile, descriptor=None, **kwargs):
        if isinstance(descriptor, Mapping) and descriptor.get("prototype") == "rhx-index-v1":
            if not self._owns(connection) or not _has_profile(connection):
                _fail("native index used outside its introduced Store")
            with self._descriptor_scope(connection):
                self.descriptor(descriptor, profile)
            query = self._temporal_query.get()
            if query is not None and query[0] is connection:
                return _TemporalQueryIndex(self.bridge(connection), dict(descriptor), query[1])
            return _StoreNativeIndex(self.bridge(connection), dict(descriptor), work=self._operation_work.get())
        return self._original_index(connection, profile, descriptor, **kwargs)

    def _apply(self, connection, *, descriptor, delta, update_lifetime=True, index=None):
        if not isinstance(descriptor, Mapping) or descriptor.get("prototype") != "rhx-index-v1":
            return self._original_apply(connection, descriptor=descriptor, delta=delta,
                update_lifetime=update_lifetime, index=index)
        if not connection.in_transaction or delta.pending_capture_projection:
            _fail("native delta requires the Store transaction and completed Capture projections")
        if index is None:
            index = self._index(connection, self.expected_profile, descriptor)
        if (index.connection is not connection or index.profile_digest != self.expected_profile
                or index.descriptor != descriptor):
            _fail("native update view differs from the exact connection/profile/predecessor")
        return index.apply_delta(delta, update_lifetime=update_lifetime)

    def _query(self, connection, **kwargs):
        descriptor = kwargs.get("descriptor", {})
        if descriptor.get("prototype") == "rhx-index-v1" and kwargs.get("revision_scope") == "current_at_cut":
            if kwargs.get("historical_current") and kwargs.get("head_at_cut") is None:
                raise ValueError("historical current search requires exact historical head selection")
            token = self._temporal_query.set((connection, kwargs["source_project_commit"]))
            try:
                # The direct temporal stream has already selected the exact
                # historical head. Preserve all original query/source checks,
                # but do not request the incumbent retained-scan fallback.
                return self._original_query(connection, **{**kwargs, "historical_current": False})
            finally:
                self._temporal_query.reset(token)
        return self._original_query(connection, **kwargs)

    def __enter__(self):
        if self._stack is not None:
            raise ValueError("experimental Store scope cannot be nested or reused while active")
        self._stack = ExitStack()
        @contextmanager
        def store_connection(store, *args, **kwargs):
            # Borrowed checkpoint/recovery scopes do not own connection close;
            # their inner exits must not take a premature cumulative snapshot.
            borrowed = (store._checkpoint_write_connection.get() is not None
                        or store._direct_recovery_read_connection.get() is not None)
            with self._original_store_connection(store, *args, **kwargs) as connection:
                with self._descriptor_scope(connection):
                    try:
                        yield connection
                    finally:
                        work = self._operation_work.get()
                        if work is not None and not borrowed:
                            work.closing_connection(connection)
        for owner, name, replacement in (
            (schema, "_connect_workspace", self._connect),
            (store_module, "_connect_workspace", self._connect),
            (schema, "verify_schema_contract", self.verify_schema_contract),
            (store_module, "verify_schema_contract", self.verify_schema_contract),
            (store_module, "_root6_schema_contract_at_cut", self._cut),
            (store_module, "_root6_transition_bindings_at_cut", self._bindings),
            (store_module, "_validated_commit_envelope", self._bound(store_module._validated_commit_envelope)),
            (store_module, "_validated_transition_journal_chain", self._bound(store_module._validated_transition_journal_chain)),
            (store_module.WorkspaceStore, "_connection", store_connection),
            (index_module, "validate_descriptor", self.descriptor),
            (index_module, "OwnerContentIndex", self._index),
            (access, "apply_owner_content_delta", self._apply),
            (access, "query_index_candidates", self._query),
        ):
            self._stack.enter_context(patch.object(owner, name, replacement))
        return self

    def __exit__(self, *exc):
        stack, self._stack = self._stack, None
        return stack.__exit__(*exc)

    def introduce(self, store, *, lease, command_id, created_at, fault_hook=None, progress=None,
                  scratch_observer=None):
        """Import from an authentic old-schema snapshot, append one atomic cut.

        Caller must own this disposable Store and its actual writer lease. The
        retained original source is not modified by this operation. The original
        rows and previous physical index remain byte-for-byte in this database.
        An optional scratch_observer returns a context manager for the exact
        history spool; its exit runs before that connection and path are closed.
        """
        if self._stack is None or Path(store.paths.database).resolve() != self.database:
            _fail("introduction requires the exact installed disposable scope")
        with closing(self._original_connect(self.database)) as connection, closing(
            self._original_connect(self.database, read_only=True)
        ) as source, self._descriptor_scope(connection):
            if _has_profile(connection):
                _fail("this disposable Store already has an introduction")
            bridge = self.bridge(connection)  # extension setup is outside BEGIN
            connection.execute("BEGIN IMMEDIATE")
            try:
                store._assert_writer(connection, lease)
                store._verify_current_boundary(connection)
                source.execute("BEGIN")
                old = dict(source.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
                original_schema = self._original_schema(source)
                if (old["schema_version"], old["root_digest_version"], old["operating_mode"]) != (12, 6, "mission_runtime"):
                    _fail("introduction only accepts the fully authenticated schema12/root6 source")
                if not store_module.owner_content_current_root_storage(old["application_version"]):
                    _fail("introduction requires the current-root serving policy; old physical snapshots are not reinterpreted")
                if dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()) != old:
                    _fail("read snapshot and locked writer source cuts differ")
                source_binding = self._original_bindings(source, project_id=store.project_id,
                    project_commit_no=old["current_project_commit"])
                descriptor = bridge.begin_import(temporal={"project_id": store.project_id,
                    "source_cut": old["current_project_commit"],
                    "target_cut": old["current_project_commit"] + 1})
                counts = {}
                with (TemporaryDirectory(prefix="rhx-temporal-source-", dir=self.database.parent) as scratch,
                      closing(sqlite3.connect(Path(scratch) / "history.sqlite")) as history_db,
                      scratch_observer(Path(scratch) / "history.sqlite") if scratch_observer else nullcontext(),
                      authenticated_source_scope(source, project_id=store.project_id, verified_schema=original_schema)):
                    history = TemporalSourceHistory(history_db, project_id=store.project_id,
                        cut=old["current_project_commit"])
                    for scope, argument in (("retained_history", "retained"), ("current_at_cut", "current")):
                        def sources():
                            for projected in access.iter_authenticated_sources(source, project_id=store.project_id,
                                    source_project_commit=old["current_project_commit"], revision_scope=scope):
                                history.add_source(projected, current=argument == "current")
                                yield projected
                        count = 0
                        for descriptor, batch_count in bridge.import_source_batches(sources(), scope=argument):
                            count += batch_count
                            if progress is not None:
                                progress(**{argument + "_sources": count})
                        counts[argument] = count
                    history.add_journals(source, store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get().journals)
                    history.build()
                    events = iter(history.events())
                    while batch := tuple(islice(events, 4096)):
                        bridge.import_temporal_events(batch)
                    descriptor = bridge.finish_temporal_import()
                self.descriptor(descriptor, self.expected_profile)
                bridge.finalize(None, descriptor)
                connection.execute(WITNESS_DDL)
                target = self._physical_contract(connection)
                witness = dict(contract_version=1, prototype=TAG, project_id=store.project_id,
                    source_project_commit=old["current_project_commit"], source_root_digest=old["current_root_digest"],
                    source_transition_head_digest=old["transition_head_digest"],
                    source_schema_contract=self._contract(original_schema), target_schema_contract=self._contract(target),
                    initial_index_descriptor=descriptor, command_id=command_id, actor=lease.owner,
                    writer_epoch=lease.epoch, created_at=created_at, canonical_authority_digest=old["canonical_authority_digest"])
                encoded = store_module.canonical_payload(witness)
                connection.execute("INSERT INTO rhx_store_profile VALUES(1,?,?)", (encoded.text, encoded.sha256))
                self._append_introduction(connection, old, witness, encoded.sha256, source_binding)
                self.verify_schema_contract(connection)
                store._verify_current_boundary(connection)
                if fault_hook is not None:
                    fault_hook("before_introduction_commit", connection)
                connection.execute("COMMIT")
                return {"source_project_commit": old["current_project_commit"],
                    "introduction_project_commit": old["current_project_commit"] + 1,
                    "imported_sources": counts, "native_profile": self.expected_profile,
                    "witness_sha256": encoded.sha256}
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                bridge.abort()
                raise
            finally:
                if source.in_transaction:
                    source.execute("ROLLBACK")

    @staticmethod
    def _append_introduction(connection, old, witness, witness_digest, binding):
        """No scientific delta: preserve writer, dependency and Capture facts."""
        commit = old["current_project_commit"] + 1
        authorization = store_module.canonical_payload({"prototype": TAG, "witness_sha256": witness_digest})
        request = store_module.canonical_payload({"command_kind": COMMAND, "prototype": TAG, "witness_sha256": witness_digest})
        empty = store_module.canonical_payload([])
        journal = dict(sequence_no=commit, project_id=witness["project_id"], project_commit_no=commit,
            command_id=witness["command_id"], command_kind=COMMAND, request_digest=request.sha256,
            actor=witness["actor"], writer_epoch=witness["writer_epoch"], changed_heads=[],
            auxiliary_writes_digest=empty.sha256, evidence_head_advances_digest=empty.sha256,
            authorization_digest=authorization.sha256, canonical_effect="none",
            predecessor_digest=old["transition_head_digest"], created_at=witness["created_at"],
            result_payload_digest=store_module.canonical_payload(RESULT).sha256,
            changed_head_rows_digest=empty.sha256,
            current_dependency_root_digest=binding.current_dependency_root_digest,
            current_dependency_entry_count=binding.current_dependency_entry_count,
            capture_coverage_root_digest=binding.capture_coverage.root_digest,
            capture_coverage_entry_count=binding.capture_coverage.entry_count,
            owner_content_index=witness["initial_index_descriptor"])
        digest = store_module._digest(canonical_json_bytes(journal))
        root = store_module._root6_commitment(project_id=witness["project_id"],
            schema_contract=witness["target_schema_contract"], project_commit_no=commit,
            canonical_authority_digest=old["canonical_authority_digest"],
            predecessor_project_commit_no=old["current_project_commit"], predecessor_root_digest=old["current_root_digest"],
            predecessor_transition_head_digest=old["transition_head_digest"], transition_head_digest=digest)
        connection.execute("INSERT INTO project_commit(commit_no,project_id,root_digest,canonical_authority_digest,transition_head_digest,command_id,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (commit, witness["project_id"], root, old["canonical_authority_digest"], digest,
             witness["command_id"], witness["actor"], witness["created_at"]))
        row = {key: journal[key] for key in (
            "sequence_no", "project_id", "project_commit_no", "command_id", "command_kind", "request_digest",
            "actor", "writer_epoch", "canonical_effect", "predecessor_digest", "created_at", "result_payload_digest",
            "current_dependency_root_digest", "current_dependency_entry_count", "capture_coverage_root_digest", "capture_coverage_entry_count")}
        row.update(changed_heads_json="[]", changed_head_rows_json="[]", auxiliary_writes_json="[]",
            auxiliary_writes_digest=empty.sha256, evidence_head_advances_json="[]",
            evidence_head_advances_digest=empty.sha256, authorization_json=authorization.text,
            owner_content_index_json=store_module.canonical_payload(witness["initial_index_descriptor"]).text,
            digest_sha256=digest)
        connection.execute(f"INSERT INTO transition_journal({','.join(row)}) VALUES({','.join('?' for _ in row)})", tuple(row.values()))
        result = store_module.canonical_payload(dict(result=RESULT, project_commit=commit,
            root_digest=root, transition_digest=digest, changed_heads=[], auxiliary_writes_digest=empty.sha256,
            evidence_head_advances_digest=empty.sha256, auxiliary_write_count=0, canonical_effect="none"))
        connection.execute("INSERT INTO command_result(command_id,actor,request_digest,writer_epoch,result_digest,result_json,project_commit_no,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (witness["command_id"], witness["actor"], request.sha256, witness["writer_epoch"],
             result.sha256, result.text, commit, witness["created_at"]))
        connection.execute("UPDATE current_dependency_projection SET current_project_commit=? WHERE singleton=1 AND current_project_commit=?",
            (commit, old["current_project_commit"]))
        if connection.execute("SELECT changes()").fetchone()[0] != 1:
            _fail("dependency projection preimage changed during introduction")
        connection.execute("UPDATE workspace_metadata SET current_project_commit=?,current_root_digest=?,transition_head_digest=?,updated_at=? WHERE singleton=1",
            (commit, root, digest, witness["created_at"]))
