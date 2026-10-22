"""Selected-row reuse boundaries; run only with the staging-admitted native library.

The existing small native publication fixture supplies genuine Store rows and
the real immutable-snapshot guard. The synthetic schema-proof return below
checks cache routing/lifetime, not migration validation or corpus qualification.
"""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core import workspace_schema as schema
from research_core import workspace_store as store


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the exact staging-admitted native library")
class SelectedReadAuthenticationTests(unittest.TestCase):
    def fixture(self):
        from test_native_store import NativeStoreColdOpenTests

        owner = NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(owner.doCleanups)
        return owner._profile_read_fixture()

    def test_transition_proof_reuse_has_exact_scope_and_argument_boundaries(self):
        fixture, _ = self.fixture()
        proof10, proof12 = object(), object()
        validate = store._validated_schema_root_transition

        def complete(connection, **arguments):
            return {10: proof10, 12: proof12}[arguments["target_schema_version"]]

        with mock.patch.object(store, "_validate_schema_root_transition_uncached", side_effect=complete) as owner:
            with fixture.store.direct_recovery_read_scope():
                connection = fixture.store._direct_recovery_read_connection.get()
                facts = store._direct_read_authentication(connection)
                self.assertIsNotNone(facts)
                self.assertIs(validate(connection, target_schema_version=10), proof10)
                self.assertIs(validate(connection, target_schema_version=10), proof10)
                self.assertIs(validate(connection, target_schema_version=12), proof12)
                self.assertEqual(owner.call_count, 2)
                for arguments in (
                    {"validated_journals": ()}, {"execution": object()},
                    {"_precommit_schema_contract": {}}, {"_verified_schema": object()},
                ):
                    def excluded(inner, **actual):
                        self.assertIsNone(store._direct_read_authentication(inner))
                        return proof10
                    with mock.patch.object(store, "_validate_schema_root_transition_uncached", side_effect=excluded) as excluded_owner:
                        validate(connection, target_schema_version=10, **arguments)
                        self.assertEqual(excluded_owner.call_count, 1)
                    self.assertIs(store._direct_read_authentication(connection), facts)
                with closing(schema.open_snapshot_connection(fixture.store.paths.database)) as other:
                    other.execute("BEGIN")
                    self.assertIsNone(store._direct_read_authentication(other))
                    validate(other, target_schema_version=10)
                    validate(other, target_schema_version=10)
                self.assertEqual(owner.call_count, 4)
                # The active audit route cannot borrow the direct-read proof.
                token = store._ACTIVE_AUDIT_JOURNAL_INDEX.set(object())
                try:
                    self.assertIsNone(store._direct_read_authentication(connection))
                    validate(connection, target_schema_version=10)
                finally:
                    store._ACTIVE_AUDIT_JOURNAL_INDEX.reset(token)
                self.assertEqual(owner.call_count, 5)
            self.assertIsNone(store._ACTIVE_DIRECT_READ_AUTHENTICATION.get())
            self.assertEqual(facts.schema_transitions, {})
            with fixture.store.direct_recovery_read_scope():
                validate(fixture.store._direct_recovery_read_connection.get(), target_schema_version=10)
            self.assertEqual(owner.call_count, 6)
            # Generic snapshot and writer connections never receive the cache.
            with closing(schema._connect_workspace(fixture.store.paths.database)) as writer:
                writer.execute("BEGIN")
                validate(writer, target_schema_version=10)
                validate(writer, target_schema_version=10)
                writer.execute("ROLLBACK")
            self.assertEqual(owner.call_count, 8)

    def test_selected_rows_preserve_envelope_and_reuse_one_canonical_field(self):
        fixture, introduction = self.fixture()
        commit_no = introduction["source_project_commit"] + 1
        project_id = introduction["project_id"]
        with fixture.store.snapshot_connection() as connection:
            baseline = store._validated_commit_envelope(connection, project_id=project_id, commit_no=commit_no)
        with fixture.store.direct_recovery_read_scope():
            connection = fixture.store._direct_recovery_read_connection.get()
            facts = store._direct_read_authentication(connection)
            with store._selected_capture_authentication_rows(connection, commit_nos=(commit_no,), blob_digests=()):
                selected = facts.selected
                self.assertEqual(set(selected.journals), {commit_no})
                self.assertEqual(set(selected.results), {commit_no})
                statements = []
                connection.set_trace_callback(statements.append)
                try:
                    self.assertIs(store._exact_commit_row(connection, commit_no), selected.commits[commit_no])
                    self.assertIs(store._exact_journal_rows(connection, commit_no), selected.journals[commit_no])
                    self.assertIs(store._exact_result_rows(connection, commit_no), selected.results[commit_no])
                finally:
                    connection.set_trace_callback(None)
                self.assertEqual(statements, [])
                actual = store._validated_commit_envelope(connection, project_id=project_id, commit_no=commit_no)
                self.assertEqual(dict(actual.row), dict(baseline.row))
                self.assertEqual(actual.changed_heads, baseline.changed_heads)
                self.assertEqual(actual.auxiliary_writes, baseline.auxiliary_writes)
                row = selected.journals[commit_no][0]
                key = (id(row), "authorization_json", True)
                retained = selected.canonical_fields[key]
                # Envelope and root6 cut validation retain the exact same row
                # and canonical payload, rather than parse equivalent copies.
                with mock.patch.object(store, "loads_strict_json_object", side_effect=AssertionError("reparsed selected field")):
                    document, payload = store._canonical_read_field(connection, row, "authorization_json", object_only=True)
                self.assertIs(document, retained[1])
                self.assertIs(payload, retained[2])
            self.assertIsNone(facts.selected)
            self.assertEqual(selected.canonical_fields, {})
            self.assertEqual(selected.journals, {})
        # An oversized row is still readable through its exact owner. The
        # residency budget is not a new source-size or validity restriction.
        with fixture.store.direct_recovery_read_scope():
            connection = fixture.store._direct_recovery_read_connection.get()
            with mock.patch.object(store.sys, "getsizeof", return_value=16 * 1024 * 1024 + 1):
                with store._selected_capture_authentication_rows(connection, commit_nos=(commit_no,), blob_digests=()):
                    facts = store._direct_read_authentication(connection)
                    self.assertEqual(facts.selected.commits, {})
                    self.assertEqual(facts.selected.journals, {})
                    actual = store._validated_commit_envelope(connection, project_id=project_id, commit_no=commit_no)
                    self.assertEqual(dict(actual.row), dict(baseline.row))

    def test_failure_teardown_and_new_snapshot_reauthenticate_selected_corruption(self):
        fixture, introduction = self.fixture()
        commit_no = introduction["source_project_commit"] + 1
        project_id = introduction["project_id"]
        validate = store._validated_schema_root_transition
        with self.assertRaisesRegex(RuntimeError, "fixture scope exit"):
            with fixture.store.direct_recovery_read_scope():
                connection = fixture.store._direct_recovery_read_connection.get()
                facts = store._direct_read_authentication(connection)
                with mock.patch.object(store, "_validate_schema_root_transition_uncached",
                        side_effect=[store.WorkspaceIntegrityError("fixture proof failure"), object()]) as owner:
                    with self.assertRaisesRegex(store.WorkspaceIntegrityError, "fixture proof failure"):
                        validate(connection, target_schema_version=10)
                    self.assertEqual(facts.schema_transitions, {})
                    validate(connection, target_schema_version=10)
                    self.assertEqual(owner.call_count, 2)
                with store._selected_capture_authentication_rows(connection, commit_nos=(commit_no,), blob_digests=()):
                    selected = facts.selected
                    store._validated_commit_envelope(connection, project_id=project_id, commit_no=commit_no)
                    bridge = connection._native_store_bridge
                    prior_digest = bridge.library_sha256
                    bridge.library_sha256 = "0" * 64
                    try:
                        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "owned read snapshot"):
                            store._exact_commit_row(connection, commit_no)
                    finally:
                        bridge.library_sha256 = prior_digest
                    raise RuntimeError("fixture scope exit")
        self.assertIsNone(store._ACTIVE_DIRECT_READ_AUTHENTICATION.get())
        self.assertIsNone(fixture.store._direct_recovery_read_connection.get())
        self.assertEqual(facts.schema_transitions, {})
        self.assertEqual(facts.writers, {})
        self.assertEqual(selected.canonical_fields, {})
        with closing(sqlite3.connect(fixture.store.paths.database)) as writer:
            original = writer.execute("SELECT auxiliary_writes_json FROM transition_journal WHERE project_commit_no=?", (commit_no,)).fetchone()[0]
            writer.execute("UPDATE transition_journal SET auxiliary_writes_json='[ ]' WHERE project_commit_no=?", (commit_no,))
            writer.commit()
        try:
            with fixture.store.direct_recovery_read_scope():
                connection = fixture.store._direct_recovery_read_connection.get()
                with store._selected_capture_authentication_rows(connection, commit_nos=(commit_no,), blob_digests=()):
                    with self.assertRaisesRegex(store.WorkspaceIntegrityError, "dependency encoding is stale"):
                        store._validated_commit_envelope(connection, project_id=project_id, commit_no=commit_no)
        finally:
            with closing(sqlite3.connect(fixture.store.paths.database)) as writer:
                writer.execute("UPDATE transition_journal SET auxiliary_writes_json=? WHERE project_commit_no=?", (original, commit_no))
                writer.commit()


if __name__ == "__main__":
    unittest.main()
