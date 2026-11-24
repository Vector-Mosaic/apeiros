"""Replay a genuine incumbent Store, interrupt a native write, and authenticate the whole cursor."""
from contextlib import closing, contextmanager
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from research_core import native_schema13_introduction as introduction
from research_core import native_store_profile as profile
from research_core import schema13_index_placement as placement
from research_core import schema13_index_snapshot as snapshot
from research_core import schema13_index_transition as transition
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_runtime import connect_working
from research_core.workspace_paths import WorkspacePaths
from schema13_incumbent_fixture import MISSION, PROJECT, create_incumbent_source


LIMITS = dict(journal_bytes=8_000_000, journal_items=10_000, affected_owners=1000,
              source_bytes=16_000_000, projection_bytes=32_000_000, source_fields=20_000,
              scope_actions=10_000)


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY"), "requires the installed native engine")
class Schema13IndexTransitionTests(unittest.TestCase):
    def setUp(self):
        self.area = TemporaryDirectory()
        self.addCleanup(self.area.cleanup)
        self.directory = Path(self.area.name)
        self.source = self.directory / "original"
        create_incumbent_source(self.source)
        self.frozen = self.directory / "capture"
        receipt = snapshot.prepare_snapshot(self.source, PROJECT, MISSION, self.frozen)
        self.addCleanup(self.frozen.chmod, 0o700)
        self.assertEqual(receipt["project_commit"], 6)
        self.database_identity = receipt["original_database_identity"]
        # A test release identity is independent of the actual native artifact digest.
        self.request = snapshot.prepare_request(self.frozen, self.directory / "request.json",
            release_sha="6" * 40, native_sha256=os.environ["RH_NATIVE_INDEX_SHA256"], job_id="6" * 32)

    def catch_up(self, shadow, progress=None):
        return transition.catch_up(shadow, request=self.request, source_database=self.frozen / "workspace.sqlite3",
                                   limits=LIMITS, progress=progress)

    @contextmanager
    def verified(self, shadow):
        paths = WorkspacePaths.from_root(self.source)
        with closing(schema._connect_workspace(paths.database)) as original:
            original.execute("BEGIN IMMEDIATE")
            try:
                source = introduction.anchor_source(original, paths)
                with placement._read_shadow(shadow, with_native=True) as reader:
                    yield transition.verified_index(reader, request=self.request, source=source), source
            finally:
                original.rollback()

    def test_root_retrieval_authenticates_the_schema_effective_at_the_selected_cut(self):
        shadow = self.directory / "historical-cut.sqlite3"
        self.catch_up(shadow)
        installed = placement.install(self.source, project_id=PROJECT, mission_id=MISSION, request=self.request,
            shadow_database=shadow, expected_database_identity=self.database_identity,
            command_id="test.historical-root-basis", created_at="2026-11-21T00:00:00Z")
        self.assertEqual(installed["project_commit"], 7)
        paths = WorkspacePaths.from_root(self.source)
        store = store_module.WorkspaceStore.open(paths)
        with store.snapshot_connection() as connection:
            witness = profile.witness(connection)
            source_cut, source_root_digest = witness["source_project_commit"], witness["source_root_digest"]
        with store.direct_recovery_read_scope():
            selected = store.read_root_retrieval_cut(cut_project_commit=source_cut)
            self.assertEqual(selected["root_digest"], source_root_digest)
            self.assertEqual(selected["observed_project_commit"], source_cut + 1)
            head = store.read_root_retrieval_cut()
            self.assertEqual(head["project_commit"], source_cut + 1)
            self.assertNotEqual(selected["root_digest"], head["root_digest"])

        original = store_module._root6_schema_contract_at_cut

        def corrupted_basis(connection, *, project_commit_no, physical_schema):
            basis = original(connection, project_commit_no=project_commit_no, physical_schema=physical_schema)
            if project_commit_no == source_cut:
                return {**basis, "schema_object_digest": "0" * 64}
            return basis

        with (store.direct_recovery_read_scope(),
              mock.patch.object(store_module, "_root6_schema_contract_at_cut", side_effect=corrupted_basis)):
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "differs from its root6 commitment"):
                store.read_root_retrieval_cut(cut_project_commit=source_cut)

    def test_complete_zero_to_six_binding_rejects_changed_origin_or_endpoint(self):
        shadow = self.directory / "complete.sqlite3"
        result = self.catch_up(shadow)
        with self.verified(shadow) as (issued, source):
            binding = issued.publication_binding()
            self.assertEqual(binding["zero_tail"]["project_commit"], 0)
            self.assertIsNone(binding["zero_tail"]["transition_head_digest"])
            self.assertEqual(binding["seed_descriptor"]["generation"], 1)
            self.assertEqual(binding["captured_source_tail"], source.tail)
            self.assertEqual((binding["source_cut"], binding["catchup_count"], binding["descriptor"]["generation"]),
                             (6, 6, 7))
            self.assertEqual(binding["source_descriptor"], source.descriptor)
            self.assertEqual(binding["ordered_catchup_sha256"], result["ordered_catchup_sha256"])
            for key, changed in (("source_root_digest", "d"*64), ("source_cut", 7), ("catchup_count", True),
                                 ("seed_descriptor", dict(binding["seed_descriptor"], generation=2)),
                                 ("descriptor", dict(binding["descriptor"], generation=6)),
                                 ("source_authority_digest", "e"*64)):
                altered = deepcopy(binding)
                altered[key] = changed
                del altered["qualification_sha256"]
                altered["qualification_sha256"] = transition._certification(altered)
                with self.subTest(key=key), self.assertRaises(RebuildContractError):
                    transition.validate_publication_binding(altered)
            with self.assertRaisesRegex(RebuildContractError, "certification digest"):
                transition.validate_publication_binding(dict(binding, qualification_sha256="f"*64))

        # The newest checkpoint and native manifest both remain genuine. Reopening for
        # publication must still reject a missing original cut in the middle of the chain.
        with closing(connect_working(shadow, create=False)) as damaged:
            damaged.execute("DELETE FROM born13_index_cut WHERE cut=3")
        self.assertEqual(transition.status(shadow, self.request)["completed_cut"], 6)
        with self.assertRaisesRegex(RebuildContractError, "checkpoint lost"):
            with self.verified(shadow):
                pass

    def test_finalized_uncommitted_cut_rolls_back_and_corrupt_checkpoint_fails_on_reopen(self):
        shadow = self.directory / "interrupted.sqlite3"
        def interrupt(event):
            if event.get("point") == "native_finalized_before_outer_commit" and event.get("cut") == 2:
                raise InterruptedError("interrupt C2 after native finalization")
        with self.assertRaisesRegex(InterruptedError, "interrupt C2"):
            self.catch_up(shadow, progress=interrupt)
        checkpoint = transition.status(shadow, self.request)
        self.assertEqual(checkpoint["completed_cut"], 1)
        with closing(connect_working(shadow, create=False)) as damaged:
            rows = damaged.execute("SELECT cut,chain_digest FROM born13_index_cut ORDER BY cut").fetchall()
            self.assertEqual([row[0] for row in rows], [1])
            digest = rows[0][1]
            damaged.execute("UPDATE born13_index_cut SET chain_digest=? WHERE cut=1", ("0"*64,))
        with self.assertRaisesRegex(RebuildContractError, "checkpoint digest"):
            transition.status(shadow, self.request)
        with closing(connect_working(shadow, create=False)) as repaired:
            repaired.execute("UPDATE born13_index_cut SET chain_digest=? WHERE cut=1", (digest,))
        self.assertEqual(transition.status(shadow, self.request), checkpoint)
        self.assertEqual(self.catch_up(shadow)["source_cut"], 6)
        with self.verified(shadow) as (issued, _):
            self.assertEqual(issued.publication_binding()["descriptor"]["generation"], 7)

        installed = placement.install(self.source, project_id=PROJECT, mission_id=MISSION, request=self.request,
            shadow_database=shadow, expected_database_identity=self.database_identity,
            command_id="original-schema13.native-index", created_at="2026-11-21T00:00:00Z")
        self.assertEqual(installed["project_commit"], 7)
        paths = WorkspacePaths.from_root(self.source)
        with closing(schema._connect_workspace(paths.database)) as current:
            witness = profile.witness(current)
            self.assertEqual(witness["construction"]["zero_tail"]["project_commit"], 0)
            self.assertEqual(witness["construction"]["catchup_count"], 6)
            current.execute("BEGIN IMMEDIATE")
            current.execute("UPDATE rhx_rebuild_job SET state_json=json_set(state_json,'$.origin_sha256',?)",
                            ("e"*64,))
            with self.assertRaisesRegex(RebuildContractError, "origin"):
                profile.witness(current)
            current.rollback()
            self.assertEqual(profile.witness(current), witness)
