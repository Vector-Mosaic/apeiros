"""Stopped additive native Store transition; execute on RH staging only.

The existing cold-open fixture supplies real scientific rows, source extraction,
native import and authenticated native publication. This file exercises the
actual offline schema executor, private registered execution and public stopped
Store owner; it does not claim qualification of Host containment or activation.
No existing retained database is read, copied, modified or rebuilt.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import owner_content_access as content
from research_core import workspace_schema as schema
from research_core import workspace_store as store
from research_core.owner_content_index import OwnerContentIndex
from research_core.owner_content_projection import PROFILE_SHA256
from research_core.mission_executive import prepare_direct_executive_epoch_failed_before_checkpoint_event
from research_core.research_model import deep_thaw
from research_core.workspace_paths import WorkspacePaths
from test_native_store import NativeStoreColdOpenTests


def _initialize_schema12_fixture(paths, *, project_id, canonical_snapshot, actor, **_kwargs):
    """Frozen schema12 genesis, followed by the unchanged real Store writers.

    The production constructor now creates schema13. An older source must have
    its real registered12 root and physical schema, not a13 DB relabelled12.
    This follows the existing schema10 migration fixture's construction seam.
    """
    # MissionInterface creates its empty root before calling the Store
    # constructor; direct Store fixtures leave creation to this helper.
    if paths.root.exists() or paths.root.is_symlink():
        if paths.root.is_symlink() or not paths.root.is_dir() or any(paths.root.iterdir()):
            raise AssertionError("schema12 fixture requires a new or precreated empty real root")
    else:
        paths.root.mkdir(parents=True)
    paths = WorkspacePaths.from_root(paths.root)
    for directory in (paths.cas_sha256, paths.staging, paths.backups, paths.recovery):
        directory.mkdir(parents=True, exist_ok=True)
    authority = store.canonical_payload(store._verified_live_canonical_authority(canonical_snapshot, project_id=project_id))
    now = "2026-10-29T00:00:00Z"
    with closing(schema._connect_workspace(paths.database)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for migration in schema.load_migrations():
            if migration.version > 12:
                break
            for statement in schema._iter_statements(migration.sql):
                connection.execute(statement)
            connection.execute("INSERT INTO schema_migration VALUES(?,?,?,?)",
                (migration.version, migration.name, migration.digest_sha256, now))
        connection.execute("PRAGMA user_version=12")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        descriptor = OwnerContentIndex(connection, PROFILE_SHA256,
            integrity_error=store.WorkspaceIntegrityError,
            compressed_storage=schema.owner_content_compressed_storage(schema.APPLICATION_VERSION),
            current_root_storage=schema.owner_content_current_root_storage(schema.APPLICATION_VERSION)).bootstrap(())
        if descriptor != store._empty_owner_content_descriptor():
            raise AssertionError("schema12 fixture has another empty owner-content contract")
        root = store._root6_commitment(project_id=project_id,
            schema_contract=schema.registered_schema_contract(12), project_commit_no=0,
            canonical_authority_digest=authority.sha256, predecessor_project_commit_no=None,
            predecessor_root_digest=None, predecessor_transition_head_digest=None,
            transition_head_digest=None)
        connection.execute(
            "INSERT INTO workspace_metadata(singleton,project_id,application_version,schema_version,"
            "root_identity,lifecycle,canonical_authority_json,canonical_authority_digest,current_writer_epoch,"
            "current_project_commit,current_root_digest,transition_head_digest,created_at,updated_at,"
            "operating_mode,root_digest_version) VALUES(1,?,?,12,?,'offline',?,?,NULL,0,?,NULL,?,?,'mission_runtime',6)",
            (project_id, schema.APPLICATION_VERSION, paths.root_identity, authority.text,
             authority.sha256, root, now, now))
        store._initialize_current_dependency_projection(connection, project_id=project_id, current_project_commit=0)
        connection.execute("INSERT INTO project_commit(commit_no,project_id,root_digest,canonical_authority_digest,"
            "transition_head_digest,command_id,created_by,created_at) VALUES(0,?,?,?,NULL,NULL,?,?)",
            (project_id, root, authority.sha256, actor, now))
        connection.execute("COMMIT")
        schema.verify_schema(connection, schema_version=12)
    return store.WorkspaceStore.open(paths, expected_project_id=project_id)


class _InjectedMigrationInterruption(RuntimeError):
    pass


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class Schema13NativeTransitionTests(unittest.TestCase):
    @staticmethod
    def _close_legacy_context(fixture):
        chain = fixture.store.read_executive_epoch_events(
            executive_epoch_id=fixture.executive_epoch_id, mission_id=fixture.mission_id)
        event = prepare_direct_executive_epoch_failed_before_checkpoint_event(
            executive_epoch_id=fixture.executive_epoch_id, mission_id=fixture.mission_id,
            reconciliation={"stage": "goal_runtime",
                "failure_reason": "The historical fixture context ended without a checkpoint."})
        fixture.store.fail_executive_epoch_before_checkpoint(
            mission_id=fixture.mission_id, executive_epoch_id=fixture.executive_epoch_id,
            event=event, expected_event_ordinal=int(chain[-1]["event_ordinal"]),
            expected_event_digest=str(chain[-1]["event_digest"]), lease=fixture.lease,
            command_id="schema13-fixture.close-original-epoch", actor="schema13-test-host",
            expected_canonical_authority_digest=fixture.authority_digest)

    def _fixture(self, *, before_quiesce=None, commissioning_parent=None,
                 commissioning_source_commit=None, commissioning_project_id=None):
        helper = NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        with patch.object(store.WorkspaceStore, "initialize_direct_mission_workspace",
                          side_effect=_initialize_schema12_fixture):
            fixture = helper.fixture(commissioning_parent=commissioning_parent,
                commissioning_source_commit=commissioning_source_commit,
                commissioning_project_id=commissioning_project_id)
        fixture._commit_context(context_id="context.schema13.preserved",
            payload={"purpose": "Strasse retained mathematical context"},
            command_id="schema13.context.first", expected_revision=None, expected_digest=None)
        if before_quiesce is not None:
            before_quiesce(fixture)
        helper.quiesce(fixture)
        # The existing native fixture asks for the then-current schema without
        # an explicit version. Supply its actual12 version; execute the genuine
        # verifier, preserving all physical, root and history validation.
        verify = schema.verify_schema_contract
        def historical_contract(connection, **kwargs):
            kwargs.setdefault("schema_version", 12)
            return verify(connection, **kwargs)
        with patch.object(schema, "verify_schema_contract", side_effect=historical_contract):
            introduction = helper.introduce(fixture)
        fixture.store = store.WorkspaceStore.open(fixture.store.paths)
        self.assertEqual(fixture.store.read_metadata()["schema_version"], 12)
        return helper, fixture, introduction

    @staticmethod
    def _scientific_rows(connection):
        tables = {name for pair in store._REVISION_TABLES.values() for name in pair}
        tables.update({"raw_capture", "raw_capture_artifact", "evidence_item_revision", "evidence_item_head",
                       "capture_scope_annotation_revision", "capture_scope_annotation_head"})
        # Fixture-only complete comparison: these are small authored rows. The
        # migration itself is forbidden from reading the retained science below.
        return {name: tuple(sorted((tuple(row) for row in connection.execute(f"SELECT * FROM {name}")), key=repr))
                for name in sorted(tables)}

    @staticmethod
    def _native_rows(connection):
        return {name: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {name} ORDER BY 1"))
                for name in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs")}

    @staticmethod
    def _execution(connection, *, label):
        history = tuple(tuple(row) for row in connection.execute(
            "SELECT version,name,digest_sha256 FROM schema_migration ORDER BY version"))
        # These bindings identify this private boundary test; they are not
        # presented as an operator-verified BackupSet or deployment approval.
        return schema._OfflineMigrationExecution(
            execution_id=f"schema13-test.{label}", attempt_id=f"schema13-attempt.{label}",
            source_schema_version=12, target_schema_version=13,
            verified_backup_manifest_sha256=store.canonical_payload({"test_fixture": label}).sha256,
            applied_history_sha256=store.canonical_payload(history).sha256,
            plan_sha256=store.canonical_payload({"source": 12, "target": 13, "fixture": label}).sha256,
            started_at="2026-10-29T00:01:00Z", completed_at="2026-10-29T00:01:01Z")

    @staticmethod
    def _upgrade(connection, paths, execution, *, fault_hook=None):
        capability = schema._offline_migration_capability(paths.database, root_identity=paths.root_identity)
        migration = next(item for item in schema.load_migrations() if item.version == 13)
        applied = schema._apply_offline_migration_plan(connection,
            pending_migrations=((migration.version, migration.name, migration.digest_sha256),),
            execution=execution, capability=capability, fault_hook=fault_hook)
        if applied is None:
            raise AssertionError("schema13 executor omitted its authenticated transition")
        if connection.in_transaction or connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise AssertionError("schema13 executor did not restore its ordinary connection boundary")
        return applied.validated_transition(connection, execution)

    def test_native_transition_preserves_science_history_and_original_outcome(self):
        helper, fixture, introduction = self._fixture()
        paths = fixture.store.paths
        with closing(schema._connect_workspace(paths.database)) as connection:
            old = dict(connection.execute("SELECT * FROM workspace_metadata").fetchone())
            old_cut = old["current_project_commit"]
            history = helper.history_rows(connection, old_cut)
            science = self._scientific_rows(connection)
            pages = self._native_rows(connection)
            witness = tuple(connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile").fetchone())
            manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta WHERE singleton=1").fetchone()[0])
            execution = self._execution(connection, label="preservation")
            forbidden = AssertionError("additive migration attempted a corpus/bootstrap audit")
            with patch.object(store, "_validated_transition_journal_chain", side_effect=forbidden), \
                 patch.object(store, "_validated_writer_epoch_chain", side_effect=forbidden), \
                 patch.object(content, "bootstrap_owner_content_index", side_effect=forbidden), \
                 patch.object(content, "iter_authenticated_sources", side_effect=forbidden):
                result = self._upgrade(connection, paths, execution)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(self._scientific_rows(connection), science)
            self.assertEqual(helper.history_rows(connection, old_cut), history)
            self.assertEqual(tuple(connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile").fetchone()), witness)
            after = self._native_rows(connection)
            self.assertEqual(after["rhx_index_blobs"], pages["rhx_index_blobs"])
            old_pages, new_pages = dict(pages["rhx_index_pages"]), dict(after["rhx_index_pages"])
            self.assertTrue(old_pages.keys() & new_pages.keys())
            for identity in old_pages.keys() & new_pages.keys():
                self.assertEqual(new_pages[identity], old_pages[identity])
            current_manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta WHERE singleton=1").fetchone()[0])
            self.assertEqual(current_manifest["roots"]["ordinary"], manifest["roots"]["ordinary"])
            self.assertEqual(current_manifest["temporal"]["tree"]["latest_cut"], old_cut + 1)
            self.assertEqual(result["project_commit_no"], old_cut + 1)
            self.assertEqual(result["source_schema_contract"], profile.declared_physical_contract(12))
            self.assertEqual(result["target_schema_contract"], profile.declared_physical_contract(13))
            self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
        # Simulate a lost success reply: recover through a fresh connection and
        # the original operation; never invoke the effect a second time.
        with closing(schema._connect_workspace(paths.database)) as connection:
            before_changes = connection.total_changes
            recovered = store._validated_schema_v13_root_transition(connection, execution=execution)
            self.assertEqual(recovered, result)
            self.assertEqual(connection.total_changes, before_changes)
            with self.assertRaises(store.WorkspaceIntegrityError):
                store._validated_schema_v13_root_transition(connection,
                    execution=replace(execution, attempt_id="different-attempt"))
            self.assertEqual(connection.total_changes, before_changes)
            physical = schema.verify_schema_contract(connection, schema_version=13)
            self.assertEqual(profile.contract_value(profile.schema_at_cut(connection, old_cut, physical)),
                             profile.declared_physical_contract(12))
            self.assertEqual(profile.contract_value(profile.schema_at_cut(connection, old_cut + 1, physical)),
                             profile.declared_physical_contract(13))
            self.assertEqual(profile.witness(connection), introduction)
        reopened = store.WorkspaceStore.open(paths)
        with reopened.direct_recovery_read_scope():
            before_owner = reopened.read_indexed_observation_owner(mission_id=fixture.mission_id,
                kind="context", identity="context.schema13.preserved", source_project_commit=old_cut)
            after_owner = reopened.read_indexed_observation_owner(mission_id=fixture.mission_id,
                kind="context", identity="context.schema13.preserved", source_project_commit=old_cut + 1)
        self.assertIsNotNone(before_owner)
        self.assertEqual(before_owner, after_owner)

    def test_interruption_after_native_apply_restores_exact_source_and_can_resume(self):
        helper, fixture, _introduction = self._fixture()
        paths = fixture.store.paths
        with closing(schema._connect_workspace(paths.database)) as connection:
            old = dict(connection.execute("SELECT * FROM workspace_metadata").fetchone())
            history = helper.history_rows(connection, old["current_project_commit"])
            pages = self._native_rows(connection)
            science = self._scientific_rows(connection)
            physical = schema.schema_object_digest(connection)
            witness = tuple(connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile").fetchone())
            execution = self._execution(connection, label="interrupted")
            stages = []
            def interrupt(point, _evidence):
                if point.startswith("after_schema_v13_"):
                    stages.append(point)
                if point == "after_schema_v13_native_apply":
                    raise _InjectedMigrationInterruption(point)
            with self.assertRaises(_InjectedMigrationInterruption):
                self._upgrade(connection, paths, execution, fault_hook=interrupt)
            self.assertEqual(stages, ["after_schema_v13_native_apply"])
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
            self.assertEqual(schema.schema_object_digest(connection), physical)
            self.assertEqual(dict(connection.execute("SELECT * FROM workspace_metadata").fetchone()), old)
            self.assertEqual(helper.history_rows(connection, old["current_project_commit"]), history)
            self.assertEqual(self._native_rows(connection), pages)
            self.assertEqual(self._scientific_rows(connection), science)
            self.assertEqual(tuple(connection.execute("SELECT witness_json,witness_sha256 FROM rhx_store_profile").fetchone()), witness)
            self.assertIsNone(connection.execute("SELECT 1 FROM schema_migration WHERE version=13").fetchone())
            self.assertIsNone(connection.execute("SELECT 1 FROM migration_execution WHERE execution_id=?", (execution.execution_id,)).fetchone())
            self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
            result = self._upgrade(connection, paths, execution)
            self.assertEqual(result["source_project_commit"], old["current_project_commit"])
            self.assertEqual(result["project_commit_no"], old["current_project_commit"] + 1)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_stopped_public_owner_requires_real_epoch_closure(self):
        _helper, fixture, _introduction = self._fixture()
        before = dict(fixture.store.read_metadata())
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "closed legacy Executive Epoch"):
            fixture.store.prepare_stopped_schema13_transition(mission_id=fixture.mission_id,
                operation_id="stopped.reject-active-epoch", attempt_id="stopped.active-attempt")
        self.assertEqual(dict(fixture.store.read_metadata()), before)

    def test_stopped_public_owner_preserves_original_without_backup_authority(self):
        helper, fixture, introduction = self._fixture(before_quiesce=self._close_legacy_context)
        owner = fixture.store
        request = owner.prepare_stopped_schema13_transition(mission_id=fixture.mission_id,
            operation_id="stopped.public", attempt_id="stopped.public-attempt")
        before = dict(owner.read_metadata())
        with closing(schema._connect_workspace(owner.paths.database)) as connection:
            history = helper.history_rows(connection, before["current_project_commit"])
            science = self._scientific_rows(connection)
            execution_history = tuple(tuple(row) for row in connection.execute(
                "SELECT execution_id,attempt_id,source_schema_version,target_schema_version,"
                "verified_backup_manifest_sha256,applied_history_sha256,plan_sha256,started_at,"
                "completed_at,status,canonical_effect FROM migration_execution ORDER BY execution_id"))
        with self.assertRaises(store.StaleCommandError):
            owner.transition_stopped_schema13(request=request, mode="verify")
        changed = deep_thaw(request)
        changed["database_identity"]["inode"] += 1
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "physical target"):
            owner.transition_stopped_schema13(request=changed)
        result = owner.transition_stopped_schema13(request=request)
        self.assertEqual(result["source_project_commit"], before["current_project_commit"])
        self.assertEqual(result["project_commit_no"], before["current_project_commit"] + 1)
        with closing(schema._connect_workspace(owner.paths.database)) as connection:
            self.assertEqual(self._scientific_rows(connection), science)
            self.assertEqual(helper.history_rows(connection, before["current_project_commit"]), history)
            self.assertEqual(profile.witness(connection), introduction)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            record = connection.execute("SELECT * FROM migration_execution WHERE execution_id=?",
                (request["operation_id"],)).fetchone()
            self.assertEqual(record["authority_kind"], "stopped_schema13")
            self.assertIsNone(record["verified_backup_manifest_sha256"])
            self.assertEqual(json.loads(record["stopped_source_json"]), deep_thaw(request))
            retained = tuple(tuple(row) for row in connection.execute(
                "SELECT execution_id,attempt_id,source_schema_version,target_schema_version,"
                "verified_backup_manifest_sha256,applied_history_sha256,plan_sha256,started_at,"
                "completed_at,status,canonical_effect FROM migration_execution "
                "WHERE execution_id<>? ORDER BY execution_id", (request["operation_id"],)))
            self.assertEqual(retained, execution_history)
        reopened = store.WorkspaceStore.open(owner.paths)
        metadata = dict(reopened.read_metadata())
        self.assertEqual(reopened.transition_stopped_schema13(request=request, mode="verify"), result)
        self.assertEqual(reopened.transition_stopped_schema13(request=request), result)
        changed = deep_thaw(request)
        changed["attempt_id"] = "changed-after-reply-loss"
        with self.assertRaises(store.CommandConflictError):
            reopened.transition_stopped_schema13(request=changed)
        self.assertEqual(dict(reopened.read_metadata()), metadata)

    def test_stopped_public_owner_recovers_precommit_and_postcommit_interruption(self):
        _helper, fixture, _introduction = self._fixture(before_quiesce=self._close_legacy_context)
        owner = fixture.store
        request = owner.prepare_stopped_schema13_transition(mission_id=fixture.mission_id,
            operation_id="stopped.interrupted", attempt_id="stopped.interrupted-attempt")
        before = dict(owner.read_metadata())
        def before_commit(point, _evidence):
            if point == "after_schema_v13_native_apply":
                raise _InjectedMigrationInterruption(point)
        with self.assertRaises(_InjectedMigrationInterruption):
            owner.transition_stopped_schema13(request=request, fault_hook=before_commit)
        self.assertEqual(dict(owner.read_metadata()), before)
        def after_commit(point, _evidence):
            if point == "after_migration_commit_before_return":
                raise _InjectedMigrationInterruption(point)
        with self.assertRaises(_InjectedMigrationInterruption):
            owner.transition_stopped_schema13(request=request, fault_hook=after_commit)
        reopened = store.WorkspaceStore.open(owner.paths)
        result = reopened.transition_stopped_schema13(request=request, mode="verify")
        self.assertEqual(result["project_commit_no"], before["current_project_commit"] + 1)
        metadata = dict(reopened.read_metadata())
        self.assertEqual(reopened.transition_stopped_schema13(request=request), result)
        self.assertEqual(dict(reopened.read_metadata()), metadata)


if __name__ == "__main__":
    unittest.main()
