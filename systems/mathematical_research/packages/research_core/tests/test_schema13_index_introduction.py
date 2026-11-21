"""Original physical and scientific authority for a schema13-born index transition."""

from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from research_core import native_schema13_introduction as introduction
from research_core import native_store_profile as profile
from research_core import workspace_schema as schema
from research_core import workspace_store as store
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
from schema13_incumbent_fixture import MISSION, create_incumbent_source


class Schema13IntroductionSourceTests(unittest.TestCase):
    def create_store(self, *, owner=None, quiesce=True):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return create_incumbent_source(Path(directory.name) / "original", owner=owner, quiesce=quiesce)

    def test_source_requires_original_quiesced_service_principal(self):
        for ws, message in ((self.create_store(quiesce=False), "cleanly quiesced"),
                            (self.create_store(owner="other-principal"), "preceding service principal")):
            with self.subTest(message=message), closing(schema._connect_workspace(ws.paths.database)) as connection:
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaisesRegex(store.WorkspaceIntegrityError, message):
                    introduction.anchor_source(connection, ws.paths)
                connection.rollback()
                self.assertFalse(profile.has_profile(connection))

    def test_source_binds_untouched_history_and_refuses_unverified_index(self):
        ws = self.create_store()
        original = dict(ws.read_metadata())
        with closing(schema._connect_workspace(ws.paths.database)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            anchor = introduction.anchor_source(connection, ws.paths)
            self.assertEqual(anchor.tail["root_digest"], original["current_root_digest"])
            self.assertEqual(anchor.owner, stable_principal_owner_binding(attest_current_principal()))
            journal = connection.execute("SELECT owner_content_index_json FROM transition_journal WHERE project_commit_no=?",
                                         (original["current_project_commit"],)).fetchone()[0]
            self.assertEqual(store.canonical_payload(anchor.descriptor).text, journal)
            with self.assertRaisesRegex(store.WorkspaceIntegrityError, "verified native construction"):
                introduction.publish(connection, source=anchor, verified_index={"root_digest": "a" * 64},
                                     command_id="unverified", created_at="2026-11-21T00:00:00Z")
            connection.execute("UPDATE transition_journal SET owner_content_index_json='{}' WHERE project_commit_no=?",
                               (original["current_project_commit"],))
            with self.assertRaises(store.WorkspaceIntegrityError):
                introduction.anchor_source(connection, ws.paths)
            connection.rollback()
        reopened = store.WorkspaceStore.open(ws.paths)
        self.assertEqual(dict(reopened.read_metadata()), original)
        with reopened.direct_recovery_read_scope():
            page = reopened.read_owner_content_search_page(mission_id=MISSION,
                projection_variant="root", kinds=("strategy",), fields=(), query="",
                source_project_commit=original["current_project_commit"], revision_scope="current_at_cut")
            self.assertEqual(len(page["items"]), 1)
