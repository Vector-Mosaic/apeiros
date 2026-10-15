"""Loaded retained-seed proof on a small genuine build; RH staging only.

The original producer performs the real build/seal/copy. The candidate only
normalizes an independent copy. Issuer custody is mocked as in the existing
writer-admission fixture; actual admission bytes, native ABI, paths, producer,
target, source history and transactions are real. The successor test transports
one delta captured from an actual serial Store save, not a catch-up importer or
a claim that a migration shadow is an ordinary Store.
"""
from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
import uuid

from research_core import native_store as native
from research_core import owner_content_access as access
from research_core import retained_migration_seed as seed
from research_core import workspace_recovery as recovery
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes
from research_core.workspace_paths import WorkspacePaths
from test_native_writer_admission import writer_record, _LOADED_KEYS
from test_retained_staging_derivative import RetainedStagingDerivativeTests as _Fixture


@unittest.skipUnless(all(os.environ.get(key) for key in _LOADED_KEYS),
                     "requires original/candidate staging natives and qualification seed")
class RetainedMigrationSeedTests(_Fixture):
    """Select these three methods explicitly; inherited copy tests are unchanged."""

    def _prepared(self):
        report = self.prepare()
        paths = self.assert_complete(report)
        self.producer_library = os.environ["RH_NATIVE_INDEX_LIBRARY"]
        receipt = self.state_root / "result.json"
        self.arguments = dict(request_path=self.request_path, job_root=self.job_root,
            derivative_root=paths.root, derivative_receipt=receipt,
            derivative_receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),
            completion_sha256=self.completion_sha256, mission_id=self.fixture.mission_id,
            producer_library=self.producer_library)
        with store_module.WorkspaceStore.open(paths).snapshot_connection() as connection:
            self.original_descriptor = seed.loads_strict_json_bytes(connection.execute(
                "SELECT witness_json FROM rhx_store_profile").fetchone()[0].encode())["initial_index_descriptor"]
        return paths

    @contextmanager
    def _candidate(self, paths):
        record = writer_record(paths, project_id=self.fixture.project_id,
            producer=self.request["software"]["native_sha256"],
            writer=os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"],
            native_profile=self.original_descriptor["projection_profile_digest"],
            qualification=os.environ["RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256"])
        record_path = self.case_root / ("seed-admission-" + uuid.uuid4().hex + ".json")
        body = canonical_json_bytes(record)
        record_path.write_bytes(body)
        record_path.chmod(0o444)
        self.addCleanup(record_path.chmod, 0o600)
        environment = dict(RH_NATIVE_INDEX_LIBRARY=os.environ["RH_NATIVE_INDEX_WRITER_TEST_LIBRARY"],
            RH_NATIVE_INDEX_SHA256=record["writer_native_sha256"],
            RH_NATIVE_INDEX_WRITER_ADMISSION=str(record_path),
            RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256=hashlib.sha256(body).hexdigest())
        with patch.dict(os.environ, environment), patch.object(native, "_admission_custody"):
            yield

    @staticmethod
    def _snapshot(database):
        # Whole rows only for this small authored fixture, never production.
        with closing(sqlite3.connect(database)) as connection:
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                if row[0] not in {"rhx_index_meta", seed.TABLE}]
            return {name: sorted(connection.execute('SELECT * FROM "' + name.replace('"', '""') + '"'), key=repr)
                    for name in tables}

    def _normalize(self):
        return seed.normalize(**self.arguments, attempt_id=uuid.uuid4().hex)

    def _open_native(self, paths):
        connection = sqlite3.connect(paths.database, isolation_level=None,
                                     factory=schema._WorkspaceConnection)
        connection.row_factory = sqlite3.Row
        bridge = native.attach(connection)
        return connection, bridge

    def _matches(self, bridge, descriptor, cut, query, scope="current_at_cut"):
        index = native.NativeIndex(bridge, descriptor, source_cut=cut)
        return sorted((row.key[1], row.key[2]) for row in index.search_field(
            directory_prefix=("lexical", self.fixture.project_id, self.fixture.mission_id,
                              scope, "root", "context", "content"),
            query=query, origin_commit_at_most=cut) if row.key[:2] == ("context", self.context_id))

    def test_normalize_rollback_cold_reconcile_and_ordinary_store_fence(self):
        paths = self._prepared()
        original_rows = self._snapshot(paths.database)
        with closing(sqlite3.connect(paths.database)) as connection:
            original_meta = connection.execute("SELECT manifest,next_page FROM rhx_index_meta").fetchone()
        cut = self.request["source"]["project_commit"]
        with self._candidate(paths):
            with closing(self._open_native(paths)[0]) as connection:
                bridge = native.bridge_for(connection)
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.call("rhx_seed_normalize", {"contract": seed.NATIVE_CONTRACT,
                        "origin_descriptor": self.original_descriptor, "project_id": self.fixture.project_id,
                        "source_cut": cut, "introduction_cut": cut + 1})

            def deny_commit(connection):
                connection.set_authorizer(lambda code, first, second, database, trigger:
                    sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
                    else sqlite3.SQLITE_OK)
                connection.execute("COMMIT")
            with patch.object(seed, "_commit", side_effect=deny_commit), self.assertRaises(sqlite3.DatabaseError):
                self._normalize()
            with closing(sqlite3.connect(paths.database)) as connection:
                self.assertEqual(connection.execute("SELECT manifest,next_page FROM rhx_index_meta").fetchone(), original_meta)
                self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (seed.TABLE,)).fetchone())
            self.assertEqual(self._snapshot(paths.database), original_rows)
            def commit_then_lose_ack(connection):
                connection.execute("COMMIT")
                raise RuntimeError("fixture acknowledgment lost after actual seed COMMIT")
            with patch.object(seed, "_commit", side_effect=commit_then_lose_ack), self.assertRaisesRegex(RuntimeError, "acknowledgment"):
                self._normalize()
            # A fresh call observes the atomic row and does not repeat the
            # native generation-1-only operation after the lost acknowledgment.
            result = self._normalize()
            self.assertEqual(result["descriptor"]["generation"], 2)
            self.assertFalse(result["ordinary_store_eligible"])
            self.assertEqual(result["executor_qualification_sha256"], os.environ["RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256"])
            self.assertEqual(self._normalize(), result)
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
                store_module.WorkspaceStore.open(paths)
            with closing(self._open_native(paths)[0]) as connection:
                bridge = native.bridge_for(connection)
                self.assertEqual(self._matches(bridge, result["descriptor"], cut, "strasse"),
                                 [(self.context_id, self.source_context["revision"])])
                self.assertEqual(self._matches(bridge, result["descriptor"], cut - 1, "strasse"), [])
            self.assertEqual(self._snapshot(paths.database), original_rows)

    def test_seed_rejects_wrong_receipt_and_consumed_derivative(self):
        paths = self._prepared()
        with self._candidate(paths):
            with self.assertRaises(recovery.RecoveryError):
                seed.normalize(**{**self.arguments, "derivative_receipt_sha256": "0" * 64}, attempt_id=uuid.uuid4().hex)
            store = store_module.WorkspaceStore.open(paths)
            metadata = store.read_metadata()
            lease = store.claim_writer(owner="seed-consumed-fixture", creation_basis="actual writer before rejected normalization",
                expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            with self.assertRaisesRegex(recovery.RecoveryError, "consumed|inactive"):
                self._normalize()
            metadata = store.read_metadata()
            store.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            with self.assertRaisesRegex(recovery.RecoveryError, "rebind"):
                self._normalize()

    def test_real_serial_next_delta_at_b_plus_one_rollback_retry_and_cold_queries(self):
        paths = self._prepared()
        serial_parent = self.case_root / "serial" / "research-staging" / "workspaces"
        serial_parent.mkdir(parents=True)
        serial_root = serial_parent / self.fixture.mission_id
        self.prepare(arm="serial", target_root=serial_root, state_root=self.case_root / "serial-state")
        serial = store_module.WorkspaceStore.open(WorkspacePaths.from_root(serial_root))
        cut = self.request["source"]["project_commit"]
        metadata = serial.read_metadata()
        self.assertEqual(metadata["current_project_commit"], cut)
        prior = serial.read_context_revision(self.context_id)
        lease = serial.claim_writer(owner="seed-next-delta-fixture", creation_basis="genuine next nonempty source save",
            expected_project_commit=cut, expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        deltas = []
        apply = access.apply_owner_content_delta
        def capture(connection, **arguments):
            deltas.append(arguments["delta"])
            return apply(connection, **arguments)
        with patch.object(access, "apply_owner_content_delta", side_effect=capture):
            outcome = serial.commit_context_revision(executive_epoch_id=self.fixture.epoch_id,
                context_id=self.context_id, payload={"mission_id": self.fixture.mission_id, "purpose": "new seed replacement"},
                expected_head_revision=prior["revision"], expected_head_payload_digest=prior["payload_digest"],
                lease=lease, command_id="seed.actual.source.next", actor="seed-next-delta-fixture",
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        self.assertEqual(outcome.project_commit, cut + 1)
        self.assertEqual(len(deltas), 1)
        self.assertTrue(deltas[0].added_current)
        self.assertFalse(deltas[0].pending_capture_projection)
        with serial.direct_recovery_read_scope():
            expected = {}
            for selected_cut, query, scope in ((cut, "strasse", "current_at_cut"),
                    (cut + 1, "strasse", "current_at_cut"), (cut + 1, "replacement", "current_at_cut"),
                    (cut + 1, "strasse", "retained_history")):
                page = serial.read_owner_content_search_page(mission_id=self.fixture.mission_id,
                    projection_variant="root", kinds=("context",), fields=("content",), query=query,
                    source_project_commit=selected_cut, revision_scope=scope)
                expected[(selected_cut, query, scope)] = sorted(
                    (item["reference"]["identity"], item["reference"]["revision"])
                    for item in page["items"] if item["reference"]["identity"] == self.context_id)
        with self._candidate(paths):
            result = self._normalize()
            normalized = result["descriptor"]
            initial = self._snapshot(paths.database)
            with closing(self._open_native(paths)[0]) as connection:
                bridge = native.bridge_for(connection)
                connection.execute("BEGIN IMMEDIATE")
                changed = native._apply_delta_stream(bridge.save_content, normalized, deltas[0],
                    store_cut={"project_id": self.fixture.project_id, "previous": cut, "target": cut + 1})
                bridge.call("rhx_finalize", normalized, changed)
                connection.execute("ROLLBACK")
                bridge.call("rhx_abort")
            self.assertEqual(self._snapshot(paths.database), initial)
            self.assertEqual(self._normalize(), result)
            with closing(self._open_native(paths)[0]) as connection:
                bridge = native.bridge_for(connection)
                connection.execute("BEGIN IMMEDIATE")
                retried = native._apply_delta_stream(bridge.save_content, normalized, deltas[0],
                    store_cut={"project_id": self.fixture.project_id, "previous": cut, "target": cut + 1})
                self.assertEqual(retried, changed)
                bridge.call("rhx_finalize", normalized, retried)
                connection.execute("COMMIT")
            with closing(self._open_native(paths)[0]) as connection:
                bridge = native.bridge_for(connection)
                for (selected_cut, query, scope), matches in expected.items():
                    self.assertEqual(self._matches(bridge, retried, selected_cut, query, scope), matches)
            with self.assertRaisesRegex(recovery.RecoveryError, "consumed|changed"):
                self._normalize()
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "physical schema"):
                store_module.WorkspaceStore.open(paths)


if __name__ == "__main__":
    unittest.main()
