"""One loaded publication lifecycle over the genuine finite catch-up fixture.

RH staging only. The importer fixture builds/seals a real seed, creates a real
successor BackupSet, and runs the actual resumable catch-up owner. Only issuer
custody is mocked for the unprivileged fixture's sealed admission files. No
scientific journal, native descriptor or completed catch-up receipt is invented.
"""
from contextlib import closing, contextmanager
from copy import deepcopy
import hashlib
import os
import sqlite3
from unittest.mock import patch
import uuid

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import retained_migration_catchup as catchup
from research_core import retained_migration_seed as seed
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes, loads_strict_json_bytes
from test_native_writer_admission import writer_record
from test_retained_migration_catchup import RetainedMigrationCatchupTests as _Fixture


class RetainedMigrationPublicationTests(_Fixture):
    """Select this one method explicitly; do not rerun inherited fixture tests."""

    @contextmanager
    def _publication_executor(self, paths):
        # Catch-up was admitted against the original construction producer.
        # Publication establishes a new lineage produced by this actual executor.
        executor = os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"]
        record = writer_record(paths, project_id=self.fixture.project_id,
            producer=executor, writer=executor,
            native_profile=self.original_descriptor["projection_profile_digest"],
            qualification=os.environ["RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256"])
        path = self.case_root / ("publication-admission-" + uuid.uuid4().hex + ".json")
        body = canonical_json_bytes(record)
        path.write_bytes(body)
        path.chmod(0o444)
        self.addCleanup(path.chmod, 0o600)
        environment = dict(RH_NATIVE_INDEX_LIBRARY=os.environ["RH_NATIVE_INDEX_WRITER_TEST_LIBRARY"],
            RH_NATIVE_INDEX_SHA256=executor, RH_NATIVE_INDEX_WRITER_ADMISSION=str(path),
            RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256=hashlib.sha256(body).hexdigest())
        with patch.dict(os.environ, environment), patch.object(native, "_admission_custody"):
            yield

    @staticmethod
    def _publication_snapshot(database):
        # Exact whole-row comparison is limited to this small authored fixture.
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            objects = tuple(connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master "
                "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"))
            tables = [row[1] for row in objects if row[0] == "table"]
            return objects, {name: sorted(connection.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '"'), key=repr) for name in tables}

    @staticmethod
    def _source_history(connection, cut):
        return {table: tuple(tuple(row) for row in connection.execute(
            f"SELECT * FROM {table} WHERE {column}<=? ORDER BY {order}", (cut,)))
            for table, column, order in (
                ("project_commit", "commit_no", "commit_no"),
                ("transition_journal", "project_commit_no", "project_commit_no"),
                ("command_result", "project_commit_no", "command_id"))}

    def _ordinary_matches(self, store, cut, query, scope="current_at_cut"):
        with store.direct_recovery_read_scope():
            page = store.read_owner_content_search_page(mission_id=self.fixture.mission_id,
                projection_variant="root", kinds=("context",), fields=("content",),
                query=query, source_project_commit=cut, revision_scope=scope)
        return sorted((item["reference"]["identity"], item["reference"]["revision"])
            for item in page["items"] if item["reference"]["identity"] == self.context_id)

    def test_completed_catchup_publication_rollback_and_cold_successor(self):
        paths, _backup, binding, result = self._caught_up()
        base, endpoint = self.request["source"]["project_commit"], result["native_cut"]
        self.assertGreater(endpoint, base)
        self.assertNotEqual(self.request["software"]["native_sha256"],
                            os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"])
        source = self.catchup_source_store
        cases = ((base, "strasse", "current_at_cut"),
                 (endpoint, "strasse", "current_at_cut"),
                 (endpoint, "replacement", "current_at_cut"),
                 (endpoint, "strasse", "retained_history"))
        expected = {case: self._ordinary_matches(source, *case) for case in cases}
        self.assertEqual(expected[cases[0]], [(self.context_id, self.source_context["revision"])])
        self.assertEqual(expected[cases[1]], [])
        self.assertEqual(expected[cases[2]], [(self.context_id, self.source_context["revision"] + 2)])
        with closing(schema.open_immutable_snapshot_connection(self.catchup_source_paths.database)) as connection:
            connection.execute("BEGIN")
            source_schema = schema.verify_schema_contract(connection, schema_version=12, allow_sealed_delete=True)
            source_history = self._source_history(connection, endpoint)
        with closing(sqlite3.connect(paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            metadata = dict(connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone())
            next_writer = connection.execute("SELECT MAX(epoch)+1 FROM writer_epoch").fetchone()[0]
            original_witness = loads_strict_json_bytes(connection.execute(
                "SELECT witness_json FROM rhx_store_profile WHERE singleton=1").fetchone()[0].encode())
            original_state = connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0]
            self.assertEqual(self._source_history(connection, endpoint), source_history)
        arguments = dict(source_metadata=metadata, source_schema=source_schema,
            catchup_binding=binding, catchup_result=result,
            command_id="migration-publication.fixture", actor="migration-publication-fixture",
            writer_epoch=next_writer, created_at=store_module._utc_now(), target_paths=paths)
        baseline = self._publication_snapshot(paths.database)

        # The old producer admission must not silently authorize a publication
        # whose writer is now the producer of the caught-up native lineage.
        with self._candidate(paths), closing(schema._connect_workspace(paths.database)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "producer differs"):
                profile.publish_migrated_profile(connection, **arguments)
            connection.execute("ROLLBACK")
        self.assertEqual(self._publication_snapshot(paths.database), baseline)

        with self._publication_executor(paths):
            changed = deepcopy(result)
            changed["native_cut"] += 1
            with closing(schema._connect_workspace(paths.database)) as connection:
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "durable catch-up"):
                    profile.publish_migrated_profile(connection, **{**arguments, "catchup_result": changed})
                connection.execute("ROLLBACK")
            self.assertEqual(self._publication_snapshot(paths.database), baseline)

            with closing(schema._connect_workspace(paths.database)) as connection:
                connection.execute("BEGIN IMMEDIATE")
                rolled_back = profile.publish_migrated_profile(connection, **arguments)
                self.assertEqual(rolled_back["contract_version"], 2)
                for table in (seed.TABLE, catchup.TABLE):
                    self.assertIsNone(connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone())
                connection.set_authorizer(lambda code, first, second, database, trigger:
                    sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
                    else sqlite3.SQLITE_OK)
                with self.assertRaises(sqlite3.DatabaseError):
                    connection.execute("COMMIT")
                connection.set_authorizer(None)
                connection.execute("ROLLBACK")
                native.bridge_for(connection).call("rhx_abort")
            self.assertEqual(self._publication_snapshot(paths.database), baseline)
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
                store_module.WorkspaceStore.open(paths)

            with closing(schema._connect_workspace(paths.database)) as connection:
                connection.execute("BEGIN IMMEDIATE")
                published = profile.publish_migrated_profile(connection, **arguments)
                self.assertEqual(published, rolled_back)
                connection.execute("COMMIT")

            # Cold ordinary opening authenticates the new witness without a
            # private migration scope, and retains the serial roots through C.
            reopened = store_module.WorkspaceStore.open(paths, expected_project_id=self.fixture.project_id)
            self.assertEqual(reopened.read_metadata()["current_project_commit"], endpoint + 1)
            with reopened.snapshot_connection() as connection:
                self.assertEqual(profile.witness(connection), published)
                self.assertEqual(published["migration"]["original_witness"], original_witness)
                self.assertEqual(connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0], original_state)
                self.assertEqual(self._source_history(connection, endpoint), source_history)
                verified = profile.verify_schema_contract(connection)
                for cut in (base, endpoint):
                    self.assertEqual(profile.contract_value(profile.schema_at_cut(connection, cut, verified)),
                                     schema.registered_schema_contract(12))
                self.assertEqual(profile.contract_value(profile.schema_at_cut(connection, endpoint + 1, verified)),
                                 published["target_schema_contract"])
            for case, matches in expected.items():
                self.assertEqual(self._ordinary_matches(reopened, *case), matches)
                if case[0] == endpoint:
                    self.assertEqual(self._ordinary_matches(reopened, endpoint + 1, *case[1:]), matches)

            prior = reopened.read_context_revision(self.context_id)
            metadata = reopened.read_metadata()
            lease = reopened.claim_writer(owner="migration-publication-fixture",
                creation_basis="ordinary successor after completed migration publication",
                expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            outcome = reopened.commit_context_revision(executive_epoch_id=self.fixture.epoch_id,
                context_id=self.context_id,
                payload={"mission_id": self.fixture.mission_id, "purpose": "publication successor sentinel"},
                expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                lease=lease, command_id="migration-publication.successor", actor="migration-publication-fixture",
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            self.assertEqual(outcome.project_commit, endpoint + 2)
            metadata = reopened.read_metadata()
            reopened.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            cold = store_module.WorkspaceStore.open(paths, expected_project_id=self.fixture.project_id)
            self.assertEqual(cold.read_context_revision(self.context_id)["revision"], prior["revision"] + 1)
            self.assertEqual(self._ordinary_matches(cold, endpoint + 2, "publication successor"),
                             [(self.context_id, prior["revision"] + 1)])
            self.assertEqual(self._ordinary_matches(cold, endpoint + 1, "publication successor"), [])
            for case, matches in expected.items():
                self.assertEqual(self._ordinary_matches(cold, *case), matches)
            with cold.snapshot_connection() as connection:
                self.assertEqual(connection.execute("SELECT state_json FROM rhx_rebuild_job WHERE singleton=1").fetchone()[0], original_state)
                self.assertEqual(self._source_history(connection, endpoint), source_history)

        self.assertEqual(source.read_metadata()["current_project_commit"], endpoint)
        with closing(schema.open_immutable_snapshot_connection(self.catchup_source_paths.database)) as connection:
            self.assertEqual(self._source_history(connection, endpoint), source_history)
