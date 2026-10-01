from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.migration_executor import (  # noqa: E402
    MigrationExecutionError,
    execute_offline_migration,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    RecoveryError,
    RecoveryLifecycle,
    prepare_offline_migration,
    rebackup_verified_offline_migration,
    verify_portable_backup_set,
)
from research_core.workspace_schema import (  # noqa: E402
    APPLICATION_VERSION,
    LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
    WorkspaceSchemaError,
    _connect_workspace,
    _iter_statements,
    canonical_payload,
    is_current_store_generation,
    is_direct_mission_generation,
    is_supported_application_version,
    load_migrations,
    open_snapshot_connection,
    owner_content_compressed_storage,
    registered_schema_contract,
    verify_schema,
    verify_schema_contract,
)
from research_core import workspace_store as store_module  # noqa: E402
from research_core import migration_executor as migration_executor_module  # noqa: E402
from research_core import owner_content_access as content_access_module  # noqa: E402
from research_core import owner_content_storage as content_storage_module  # noqa: E402
from research_core.workspace_store import WorkspaceStore  # noqa: E402
import test_workspace_recovery as recovery_fixture  # noqa: E402
import test_workspace_store_successor_writes as successor_fixture  # noqa: E402
from test_workspace_schema10_migration import initialize_schema9_fixture  # noqa: E402


def initialize_schema10_fixture(paths, *, project_id, canonical_snapshot, actor, **kwargs):
    """Frozen native root6 genesis; later fixture writes use the real Store."""

    paths.root.mkdir(parents=True)
    paths = WorkspacePaths.from_root(paths.root)
    for directory in (paths.cas_sha256, paths.staging, paths.backups, paths.recovery):
        directory.mkdir(parents=True, exist_ok=True)
    authority = canonical_payload(
        store_module._verified_live_canonical_authority(canonical_snapshot)
    )
    now = "2026-09-14T00:00:00Z"
    with closing(_connect_workspace(paths.database)) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for migration in load_migrations()[:10]:
            for statement in _iter_statements(migration.sql):
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migration VALUES(?,?,?,?)",
                (migration.version, migration.name, migration.digest_sha256, now),
            )
        connection.execute("PRAGMA user_version=10")
        connection.execute("PRAGMA foreign_keys=ON")
        root = store_module._root6_commitment(
            project_id=project_id,
            schema_contract=registered_schema_contract(10),
            project_commit_no=0,
            canonical_authority_digest=authority.sha256,
            predecessor_project_commit_no=None,
            predecessor_root_digest=None,
            predecessor_transition_head_digest=None,
            transition_head_digest=None,
        )
        connection.execute(
            "INSERT INTO workspace_metadata(singleton,project_id,application_version,"
            "schema_version,root_identity,lifecycle,canonical_authority_json,"
            "canonical_authority_digest,current_writer_epoch,current_project_commit,"
            "current_root_digest,transition_head_digest,created_at,updated_at,"
            "operating_mode,root_digest_version) "
            "VALUES(1,?,?,10,?,'offline',?,?,NULL,0,?,NULL,?,?,'mission_runtime',6)",
            (project_id, APPLICATION_VERSION, paths.root_identity, authority.text,
             authority.sha256, root, now, now),
        )
        store_module._initialize_current_dependency_projection(
            connection, project_id=project_id, current_project_commit=0,
        )
        connection.execute(
            "INSERT INTO project_commit(commit_no,project_id,root_digest,"
            "canonical_authority_digest,transition_head_digest,command_id,"
            "created_by,created_at) VALUES(0,?,?,?,NULL,NULL,?,?)",
            (project_id, root, authority.sha256, actor, now),
        )
        verify_schema(connection, schema_version=10)
    return WorkspaceStore.open(paths, expected_project_id=project_id)


class Schema12ContractTests(unittest.TestCase):
    def test_generation_selection_keeps_exact_retained_contracts(self):
        self.assertEqual(APPLICATION_VERSION, "research-workspace-mission-runtime-v2")
        self.assertTrue(is_supported_application_version(APPLICATION_VERSION))
        self.assertTrue(owner_content_compressed_storage(APPLICATION_VERSION))
        self.assertTrue(
            is_supported_application_version(LEGACY_MISSION_RUNTIME_APPLICATION_VERSION)
        )
        self.assertFalse(
            owner_content_compressed_storage(LEGACY_MISSION_RUNTIME_APPLICATION_VERSION)
        )
        for unsupported in ("", "research-workspace-mission-runtime-v3"):
            with self.subTest(application_version=unsupported):
                self.assertFalse(is_supported_application_version(unsupported))
                with self.assertRaises(WorkspaceSchemaError):
                    owner_content_compressed_storage(unsupported)
        self.assertTrue(is_current_store_generation(12, 6, "mission_runtime"))
        for schema, root in ((9, 5), (10, 6)):
            self.assertFalse(is_current_store_generation(schema, root, "mission_runtime"))
            self.assertTrue(is_direct_mission_generation(schema, root, "mission_runtime"))
        for schema, root in ((9, 6), (10, 5), (11, 6), (12, 5), (13, 6)):
            self.assertFalse(is_direct_mission_generation(schema, root, "mission_runtime"))

        # Use the real small writer fixture to retain old and current roots.
        # Physical storage admission must not become a semantic reindex.
        fixture = successor_fixture.SuccessorWorkspaceWriterTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        with patch.object(store_module, "APPLICATION_VERSION", LEGACY_MISSION_RUNTIME_APPLICATION_VERSION):
            fixture.setUp()
        fixture._commit_context(
            context_id="context.storage", payload={"purpose": "old-storage-phrase"},
            command_id="storage.create", expected_revision=None, expected_digest=None,
        )
        first_head = fixture.store.read_context_revision("context.storage")
        old_cut = int(fixture.store.read_metadata()["current_project_commit"])
        fixture._commit_context(
            context_id="context.storage", payload={"purpose": "new-storage-phrase"},
            command_id="storage.update", expected_revision=int(first_head["revision"]),
            expected_digest=str(first_head["payload_digest"]),
        )
        metadata = fixture.store.read_metadata()
        request = {
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(metadata["canonical_authority_digest"]),
        }
        with self.assertRaises(store_module.OwnerContentStorageMaintenanceError) as active:
            fixture.store.maintain_owner_content_storage(**request, compact=False)
        self.assertEqual(active.exception.report.phase, "admission")
        self.assertFalse(active.exception.report.cut_preserved)
        self.assertEqual(active.exception.report.converted_rows, 0)
        self.assertEqual(fixture.store.read_metadata(), metadata)
        for rejected_lease in (
            store_module._issue_writer_lease(
                project_id=fixture.store.project_id, epoch=fixture.lease.epoch,
                owner="another-principal",
            ),
            store_module._issue_writer_lease(
                project_id=fixture.store.project_id, epoch=fixture.lease.epoch + 1,
                owner=fixture.lease.owner,
            ),
        ):
            with self.subTest(lease=rejected_lease):
                with self.assertRaises(store_module.OwnerContentStorageMaintenanceError) as rejected:
                    fixture.store.maintain_owner_content_storage(
                        **request, compact=False, retained_writer_lease=rejected_lease,
                    )
                self.assertEqual(rejected.exception.report.phase, "admission")
                self.assertEqual(rejected.exception.report.converted_rows, 0)
                self.assertEqual(fixture.store.read_metadata(), metadata)
        baseline_metadata = fixture.store.read_metadata()
        active_epoch = fixture.store.read_active_executive_epoch(fixture.mission_id)

        def writer_rows():
            with fixture.store.snapshot_connection() as connection:
                return tuple(tuple(row) for row in connection.execute(
                    "SELECT * FROM writer_epoch ORDER BY epoch"
                ))

        writers_before = writer_rows()

        def logical_state(store):
            with store.snapshot_connection() as connection:
                pages = {
                    (row[0], row[1]): content_storage_module.decode_page_bytes(row[2])
                    for row in connection.execute(
                        "SELECT node_digest,node_kind,node_json FROM owner_content_index_node"
                    )
                }
                commits = tuple(tuple(row) for row in connection.execute(
                    "SELECT * FROM project_commit ORDER BY commit_no"
                ))
                journals = tuple(tuple(row) for row in connection.execute(
                    "SELECT project_commit_no,digest_sha256,owner_content_index_json "
                    "FROM transition_journal ORDER BY sequence_no"
                ))
                contexts = tuple(tuple(row) for row in connection.execute(
                    "SELECT * FROM context_revision ORDER BY object_id,revision"
                ))
            return pages, commits, journals, contexts

        def queries(store):
            with store.direct_recovery_read_scope():
                return tuple(store.read_owner_content_search_page(
                    mission_id=fixture.mission_id, projection_variant="root",
                    kinds=("context",), fields=("content",), query=phrase,
                    source_project_commit=cut, revision_scope=scope,
                ) for cut, scope, phrase in (
                    (old_cut, "current_at_cut", "old-storage-phrase"),
                    (request["expected_project_commit"], "current_at_cut", "old-storage-phrase"),
                    (request["expected_project_commit"], "current_at_cut", "new-storage-phrase"),
                    (request["expected_project_commit"], "retained_history", "old-storage-phrase"),
                ))

        before_state, before_queries = logical_state(fixture.store), queries(fixture.store)
        self.assertEqual(
            tuple(tuple(item["reference"]["revision"] for item in page["items"])
                  for page in before_queries), ((1,), (), (2,), (1,)),
        )
        real_encode = content_storage_module.encode_page_bytes
        compressed_once = False

        def interrupt_after_acknowledged_page(raw, *, compressed):
            nonlocal compressed_once
            if compressed_once:
                raise RuntimeError("fixture interrupted physical conversion")
            encoded = real_encode(raw, compressed=compressed)
            compressed_once = type(encoded) is bytes
            return encoded

        # One real compressed row commits, then the next batch rolls back.
        # A mixed v2 Store must remain truthful and ordinarily readable.
        with patch.object(content_storage_module, "encode_page_bytes", interrupt_after_acknowledged_page), \
                patch.object(fixture.store, "_assert_writer", wraps=fixture.store._assert_writer) as authenticated, \
                patch.object(fixture.store, "_verify_native_root6_retrieval_boundary",
                             wraps=fixture.store._verify_native_root6_retrieval_boundary) as boundary:
            with self.assertRaises(store_module.OwnerContentStorageMaintenanceError) as partial:
                fixture.store.maintain_owner_content_storage(
                    **request, compact=False, batch_rows=1, retained_writer_lease=fixture.lease,
                )
        self.assertEqual(authenticated.call_count, 1)
        self.assertEqual(boundary.call_count, 1)
        partial_report = partial.exception.report
        self.assertEqual(partial_report.phase, "conversion")
        self.assertEqual(partial_report.effect_state, "known")
        self.assertFalse(partial_report.conversion_complete)
        self.assertTrue(partial_report.cut_preserved)
        self.assertEqual(partial_report.converted_rows, 1)
        self.assertGreaterEqual(partial_report.committed_batches, 1)
        self.assertGreater(partial_report.source_bytes, partial_report.stored_bytes)
        self.assertEqual(fixture.store.read_metadata()["application_version"], APPLICATION_VERSION)
        with fixture.store.snapshot_connection() as connection:
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM owner_content_index_node WHERE typeof(node_json)='text' LIMIT 1"
            ).fetchone())
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM owner_content_index_node WHERE typeof(node_json)='blob' LIMIT 1"
            ).fetchone())
        self.assertEqual(logical_state(fixture.store), before_state)
        self.assertEqual(queries(fixture.store), before_queries)
        self.assertEqual(writer_rows(), writers_before)
        self.assertEqual(fixture.store.read_active_executive_epoch(fixture.mission_id), active_epoch)

        with patch.object(fixture.store, "_assert_writer", wraps=fixture.store._assert_writer) as authenticated, \
                patch.object(content_access_module, "verify_owner_content_relation", side_effect=AssertionError("no source audit")), \
                patch.object(fixture.store, "_verify_native_root6_retrieval_boundary",
                             wraps=fixture.store._verify_native_root6_retrieval_boundary) as boundary:
            complete = fixture.store.maintain_owner_content_storage(
                **request, compact=True, batch_rows=64, retained_writer_lease=fixture.lease,
            )
        self.assertEqual(authenticated.call_count, 1)
        self.assertEqual(boundary.call_count, 1)
        self.assertEqual(complete.phase, "complete")
        self.assertTrue(complete.conversion_complete)
        self.assertTrue(complete.cut_preserved)
        self.assertEqual(complete.effect_state, "known")
        self.assertEqual(complete.compaction_status, "complete")
        self.assertEqual(complete.current_application_version, APPLICATION_VERSION)
        self.assertGreater(complete.converted_rows, 0)
        self.assertGreater(complete.committed_batches, 1)
        self.assertGreater(complete.source_bytes, complete.stored_bytes)
        self.assertGreater(complete.database_bytes_before, 0)
        self.assertGreater(complete.database_bytes_after, 0)
        after_metadata = fixture.store.read_metadata()
        self.assertEqual(
            {key: value for key, value in after_metadata.items() if key != "application_version"},
            {key: value for key, value in baseline_metadata.items() if key != "application_version"},
        )
        reopened = WorkspaceStore.open(fixture.store.paths, expected_project_id=fixture.store.project_id)
        self.assertEqual(logical_state(reopened), before_state)
        self.assertEqual(queries(reopened), before_queries)
        repeated = reopened.maintain_owner_content_storage(
            **request, compact=False, retained_writer_lease=fixture.lease,
        )
        self.assertEqual((repeated.converted_rows, repeated.source_bytes, repeated.stored_bytes), (0, 0, 0))
        self.assertEqual(repeated.compaction_status, "not_requested")

        # A stopped/suspended Host intentionally retains its active writer and
        # bound native Epoch. Physical maintenance must preserve both so the
        # same Goal can continue an ordinary semantic write after resume.
        self.assertEqual(fixture.store.read_active_executive_epoch(fixture.mission_id), active_epoch)
        self.assertEqual(writer_rows(), writers_before)
        self.assertEqual(logical_state(fixture.store), before_state)
        self.assertEqual(queries(fixture.store), before_queries)
        fixture._commit_context(
            context_id="context.storage.continued", payload={"purpose": "same-goal-after-storage"},
            command_id="storage.continued", expected_revision=None, expected_digest=None,
        )
        self.assertEqual(
            fixture.store.read_metadata()["current_project_commit"],
            baseline_metadata["current_project_commit"] + 1,
        )
        self.assertEqual(fixture.store.read_metadata()["current_writer_epoch"], fixture.lease.epoch)
        self.assertEqual(fixture.store.read_active_executive_epoch(fixture.mission_id), active_epoch)

        # The original already-quiesced route remains supported without a lease.
        continued = fixture.store.read_metadata()
        quiesced_request = {
            "expected_project_commit": int(continued["current_project_commit"]),
            "expected_root_digest": str(continued["current_root_digest"]),
            "expected_canonical_authority_digest": str(continued["canonical_authority_digest"]),
        }
        fixture.store.release_writer(fixture.lease, **quiesced_request, lifecycle="quiesced")
        quiesced_metadata = fixture.store.read_metadata()
        quiesced_state = logical_state(fixture.store)
        with patch.object(fixture.store, "_verify_current_boundary", side_effect=AssertionError("no delta audit")):
            quiesced = fixture.store.maintain_owner_content_storage(**quiesced_request, compact=False)
        self.assertEqual((quiesced.converted_rows, quiesced.source_bytes, quiesced.stored_bytes), (0, 0, 0))
        self.assertEqual(quiesced.compaction_status, "not_requested")
        self.assertTrue(quiesced.cut_preserved)
        self.assertEqual(fixture.store.read_metadata(), quiesced_metadata)
        self.assertEqual(logical_state(fixture.store), quiesced_state)
        self.assertEqual(fixture.store.read_active_executive_epoch(fixture.mission_id), active_epoch)

    def test_schema10_migration_bytes_and_contract_remain_distinct(self):
        self.assertEqual(
            load_migrations()[9].digest_sha256,
            "f4289b8fd70dbc2f23d45329876c2d7e4a2b1e05e9557d6147fdabca957b30e1",
        )
        old = registered_schema_contract(10)
        current = registered_schema_contract(12)
        self.assertNotEqual(old["migration_set_digest"], current["migration_set_digest"])
        self.assertNotEqual(old["schema_object_digest"], current["schema_object_digest"])
        self.assertEqual(registered_schema_contract(10), old)

    def test_physical_contract_cannot_be_verified_as_an_older_cut(self):
        with tempfile.TemporaryDirectory(prefix="rh-schema12-contract-") as temporary:
            with closing(_connect_workspace(Path(temporary) / "workspace.sqlite3")) as connection:
                connection.execute("PRAGMA foreign_keys=OFF")
                for migration in load_migrations():
                    for statement in _iter_statements(migration.sql):
                        connection.execute(statement)
                    connection.execute(
                        "INSERT INTO schema_migration VALUES(?,?,?,?)",
                        (migration.version, migration.name, migration.digest_sha256, "fixture"),
                    )
                connection.execute("PRAGMA user_version=12")
                connection.execute("PRAGMA foreign_keys=ON")
                self.assertEqual(verify_schema_contract(connection).schema_version, 12)
                with self.assertRaises(WorkspaceSchemaError):
                    verify_schema_contract(connection, schema_version=10)
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(transition_journal)")
                }
                self.assertIn("owner_content_index_json", columns)
                capture_seek = tuple(connection.execute(
                    "EXPLAIN QUERY PLAN SELECT "
                    "json_extract(auxiliary_writes_json, '$[#-1].primary_key.capture_id') "
                    "FROM transition_journal INDEXED BY transition_journal_capture_commit "
                    "WHERE command_kind='commit_raw_capture' "
                    "AND project_commit_no>? AND project_commit_no<=? ORDER BY project_commit_no",
                    (10, 20),
                ))
                self.assertTrue(any(
                    "transition_journal_capture_commit" in str(row[3])
                    and "SEARCH" in str(row[3])
                    for row in capture_seek
                ), capture_seek)
                for rejected_kind in ("directory", "posting", "unregistered_kind"):
                    with self.subTest(rejected_kind=rejected_kind), self.assertRaises(sqlite3.IntegrityError):
                        connection.execute(
                            "INSERT INTO owner_content_index_node VALUES(?,?,?)",
                            ("a" * 64, rejected_kind, "{}"),
                        )


class Schema12MigrationTests(unittest.TestCase):
    def _fixture(self, *, retained_root5=False):
        fixture = recovery_fixture.WorkspaceRecoveryTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        with patch.object(
            WorkspaceStore, "initialize_direct_mission_workspace",
            side_effect=(initialize_schema9_fixture if retained_root5 else initialize_schema10_fixture),
        ):
            fixture.setUp()
        return fixture

    def _migrate(self, source, *, target, label):
        plan = prepare_offline_migration(
            backup=source, target_schema_version=target,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        if target == 12:
            self.assertEqual(plan.current_schema_version, 10)
            self.assertEqual(tuple(item[0] for item in plan.pending_migrations), (11, 12))
        try:
            with patch.object(
                content_access_module, "verify_owner_content_relation",
                wraps=content_access_module.verify_owner_content_relation,
            ) as audit_content:
                result = execute_offline_migration(
                    plan=plan, backup=source, migration_id=label, actor="test.schema12",
                )
            self.assertEqual(audit_content.call_count, 1 if target == 12 else 0)
            return rebackup_verified_offline_migration(
                source_backup=source, migration_result=result, backup_id=label + "-backup",
                authority_repo_root=recovery_fixture.REPO_ROOT,
            )
        except MigrationExecutionError as failure:
            # Preserve the failure while letting the existing safe staging
            # type/file/line projection identify its originating owner boundary.
            while failure.__cause__ is not None:
                failure = failure.__cause__
            raise failure from None

    def test_native_and_previously_migrated_root6_keep_their_old_cut_contracts(self):
        for retained_root5 in (False, True):
            with self.subTest(retained_root5=retained_root5):
                fixture = self._fixture(retained_root5=retained_root5)
                source = fixture.create_backup("schema12-source")
                if retained_root5:
                    source = self._migrate(source, target=10, label="retained-root6")
                source_database = source.path / "workspace.sqlite3"
                source_bytes = source_database.read_bytes()
                with closing(sqlite3.connect(source_database)) as connection:
                    old_commits = tuple(connection.execute("SELECT * FROM project_commit ORDER BY commit_no"))
                    old_journals = tuple(connection.execute(
                        "SELECT project_commit_no,digest_sha256 FROM transition_journal ORDER BY sequence_no"
                    ))
                    retained_heads = tuple(connection.execute(
                        "SELECT * FROM workspace_root_transition_retained_head ORDER BY ordinal"
                    ))
                    dependency_root = tuple(connection.execute(
                        "SELECT root_digest,entry_count FROM current_dependency_projection"
                    ))
                observed_scopes = []
                original_scope = store_module._schema_root_transition_source_scope

                @contextmanager
                def observed_source_scope(connection, *, transition):
                    index = transition.source_journal_index
                    self.assertIsNotNone(index)
                    self.assertIsNone(index.migration_source_transition)
                    self.assertEqual(
                        index.schema_v10_root_transition is not None, retained_root5,
                    )
                    prior_audit = store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get()
                    prior_schema = index.verified_schema
                    # The existing scope must restore its private authority on
                    # an exception as well as after the real bootstrap reads.
                    with self.assertRaisesRegex(RuntimeError, "source scope exit"):
                        with original_scope(connection, transition=transition):
                            self.assertIs(index.migration_source_transition, transition)
                            raise RuntimeError("source scope exit")
                    self.assertIsNone(index.migration_source_transition)
                    self.assertIs(index.verified_schema, prior_schema)
                    self.assertIs(store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get(), prior_audit)
                    with original_scope(connection, transition=transition):
                        facts = store_module._direct_recovery_facts_from_connection(
                            connection, project_id=fixture.project_id,
                            cut_project_commit=None, journal_index=index,
                        )
                        self.assertIs(facts, index.complete_recovery_facts)
                        # A cached complete derivation alone cannot authorize
                        # reads while physical schema12 still has schema10
                        # metadata. Ordinary generation checks remain strict.
                        with patch.object(index, "migration_source_transition", None):
                            with self.assertRaisesRegex(
                                store_module.WorkspaceIntegrityError,
                                "supported direct Mission store",
                            ):
                                store_module._direct_recovery_facts_from_connection(
                                    connection, project_id=fixture.project_id,
                                    cut_project_commit=None, journal_index=index,
                                )
                        for project, cut in (("project.wrong", None), (fixture.project_id, 0)):
                            with self.assertRaisesRegex(
                                store_module.WorkspaceIntegrityError, "exact issued scope",
                            ):
                                store_module._direct_recovery_facts_from_connection(
                                    connection, project_id=project,
                                    cut_project_commit=cut, journal_index=index,
                                )
                        yield
                    self.assertIsNone(index.migration_source_transition)
                    self.assertIs(index.verified_schema, prior_schema)
                    self.assertIs(store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get(), prior_audit)
                    with self.assertRaisesRegex(
                        store_module.WorkspaceIntegrityError, "supported direct Mission store",
                    ):
                        store_module._direct_recovery_facts_from_connection(
                            connection, project_id=fixture.project_id,
                            cut_project_commit=None, journal_index=index,
                        )
                    observed_scopes.append(True)

                with patch.object(
                    store_module, "_schema_root_transition_source_scope", observed_source_scope,
                ):
                    migrated = self._migrate(source, target=12, label="indexed-root6")
                self.assertEqual(len(observed_scopes), 2)
                self.assertEqual(migrated.manifest.store.schema_version, 12)
                self.assertEqual(migrated.manifest.store.root_digest_version, 6)
                self.assertEqual(migrated.manifest.canonical, source.manifest.canonical)
                self.assertEqual(migrated.manifest.evidence_inventory, source.manifest.evidence_inventory)
                self.assertEqual(source_database.read_bytes(), source_bytes)
                self.assertTrue(verify_portable_backup_set(migrated.path).semantic_verification_passed)
                inspection = fixture.root / "indexed-inspection.sqlite3"
                shutil.copyfile(migrated.path / "workspace.sqlite3", inspection)
                with closing(_connect_workspace(inspection)) as connection:
                    self.assertEqual(tuple(tuple(row) for row in connection.execute(
                        "SELECT * FROM project_commit ORDER BY commit_no"
                    ))[:len(old_commits)], old_commits)
                    # sqlite.Row compares by row type; compare scalar tuples for
                    # the two independently opened connections below.
                    after_journals = tuple(tuple(row) for row in connection.execute(
                        "SELECT project_commit_no,digest_sha256 FROM transition_journal ORDER BY sequence_no"
                    ))
                    self.assertEqual(after_journals[:-1], old_journals)
                    self.assertEqual(tuple(tuple(row) for row in connection.execute(
                        "SELECT * FROM workspace_root_transition_retained_head ORDER BY ordinal"
                    )), retained_heads)
                    self.assertEqual(tuple(tuple(row) for row in connection.execute(
                        "SELECT root_digest,entry_count FROM current_dependency_projection"
                    )), dependency_root)
                    descriptors = tuple(connection.execute(
                        "SELECT owner_content_index_json FROM transition_journal ORDER BY sequence_no"
                    ))
                    self.assertTrue(all(row[0] is None for row in descriptors[:-1]))
                    descriptor = json.loads(descriptors[-1][0])
                    self.assertEqual(set(descriptor), {
                        "contract_version", "projection_profile_digest", "root",
                    })
                    self.assertEqual(descriptor["contract_version"], 2)
                    self.assertEqual(set(descriptor["root"]), {
                        "digest", "kind", "count", "first", "last", "height", "used_bytes",
                    })
                    self.assertEqual(descriptor["root"]["count"], 5)
                    self.assertEqual(tuple(connection.execute(
                        "SELECT 1 FROM workspace_root_contract_transition WHERE target_schema_version=11"
                    )), ())
                    self.assertEqual(tuple(connection.execute(
                        "SELECT 1 FROM owner_content_index_node WHERE node_kind IN ('directory','posting')"
                    )), ())
                    for commit_no in (source.manifest.store.project_commit_id,
                                      migrated.manifest.store.project_commit_id):
                        bindings = store_module._root6_transition_bindings_at_cut(
                            connection, project_id=fixture.project_id,
                            project_commit_no=commit_no,
                        )
                        self.assertIsNotNone(bindings)
                        expected_schema = 10 if commit_no == source.manifest.store.project_commit_id else 12
                        expected_contract = registered_schema_contract(expected_schema)
                        self.assertEqual(
                            bindings.schema_contract_digest,
                            canonical_payload(expected_contract).sha256,
                        )

    def test_fault_before_commit_restores_exact_source_and_after_commit_replays(self):
        fixture = self._fixture()
        source = fixture.create_backup("schema12-fault-source")
        source_digest = hashlib.sha256((source.path / "workspace.sqlite3").read_bytes()).hexdigest()
        with self.assertRaisesRegex(RecoveryError, "schema11 is not"):
            prepare_offline_migration(
                backup=source, target_schema_version=11, lifecycle=RecoveryLifecycle.QUIESCED,
            )
        plan = prepare_offline_migration(
            backup=source, target_schema_version=12, lifecycle=RecoveryLifecycle.QUIESCED,
        )
        prior_audit = store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get()
        for point in (
            "after_migration_statement", "after_schema_v12_owner_content_index",
            "before_migration_commit",
        ):
            reached = []

            def fail(actual, details):
                reached.append(actual)
                if actual == point:
                    raise RuntimeError("injected schema12 fault")

            with self.assertRaises(MigrationExecutionError) as captured:
                execute_offline_migration(
                    plan=plan, backup=source, migration_id="schema12-" + point.replace("_", "-"),
                    actor="test.schema12", fault_hook=fail,
                )
            self.assertIn(point, reached)
            outcome = json.loads((captured.exception.artifact / "attempt-0001.outcome.json").read_text())
            self.assertTrue(outcome["rollback_exact"])
            self.assertEqual(outcome["schema_version"], 10)
            self.assertIs(store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get(), prior_audit)

        def postcommit_fail(actual, details):
            if actual == "after_migration_commit_before_return":
                raise RuntimeError("injected schema12 acknowledgement loss")

        with self.assertRaises(MigrationExecutionError):
            execute_offline_migration(
                plan=plan, backup=source, migration_id="schema12-postcommit",
                actor="test.schema12", fault_hook=postcommit_fail,
            )
        self.assertIs(store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get(), prior_audit)
        with patch.object(
            content_access_module, "verify_owner_content_relation",
            wraps=content_access_module.verify_owner_content_relation,
        ) as audit_content:
            result = execute_offline_migration(
                plan=plan, backup=source, migration_id="schema12-postcommit", actor="test.schema12",
            )
        self.assertEqual(audit_content.call_count, 1)
        self.assertIs(store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get(), prior_audit)
        with closing(open_snapshot_connection(result.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            # Successful sealed reissue must not relax ordinary WAL admission.
            with self.assertRaisesRegex(WorkspaceSchemaError, "not in WAL mode"):
                verify_schema_contract(connection)
        migrated = rebackup_verified_offline_migration(
            source_backup=source, migration_result=result, backup_id="schema12-postcommit-backup",
            authority_repo_root=recovery_fixture.REPO_ROOT,
        )
        self.assertIs(store_module._ACTIVE_AUDIT_JOURNAL_INDEX.get(), prior_audit)
        self.assertEqual(migrated.manifest.store.project_commit_id,
                         source.manifest.store.project_commit_id + 1)
        self.assertEqual(hashlib.sha256((source.path / "workspace.sqlite3").read_bytes()).hexdigest(),
                         source_digest)

        # Reuse is tied to the actual transaction/connection, not a skip flag.
        # A same-connection row write after its full audit must roll back, even
        # when it writes the existing value and leaves the logical rows equal.
        actual_apply = migration_executor_module._apply_offline_migration_plan

        def apply_with_late_write(connection, **kwargs):
            original_hook = kwargs.get("fault_hook")

            def write_after_audit(point, details):
                if point == "before_migration_commit":
                    connection.execute(
                        "UPDATE workspace_metadata SET updated_at=updated_at WHERE singleton=1"
                    )
                if original_hook is not None:
                    original_hook(point, details)

            return actual_apply(connection, **{**kwargs, "fault_hook": write_after_audit})

        with patch.object(
            migration_executor_module, "_apply_offline_migration_plan",
            side_effect=apply_with_late_write,
        ):
            with self.assertRaises(MigrationExecutionError) as changed_after_audit:
                execute_offline_migration(
                    plan=plan, backup=source, migration_id="schema12-changed-after-audit",
                    actor="test.schema12",
                )
        outcome = json.loads((
            changed_after_audit.exception.artifact / "attempt-0001.outcome.json"
        ).read_text())
        self.assertTrue(outcome["rollback_exact"])
        self.assertEqual(outcome["schema_version"], 10)


if __name__ == "__main__":
    unittest.main()
