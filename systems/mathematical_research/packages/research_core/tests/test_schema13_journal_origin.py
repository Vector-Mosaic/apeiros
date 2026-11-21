"""True C0 construction on a private graph from an independently produced older Store."""
from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research_core import native_store as native, owner_content_index as incumbent
from research_core import schema13_index_snapshot as capture, schema13_index_placement as placement
from research_core import schema13_journal_origin as journal, workspace_schema as schema
from research_core.owner_content_projection import projection_profile_digest
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_runtime import connect_working
from schema13_incumbent_fixture import MISSION, PROJECT, create_incumbent_source


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY"), "requires the installed native engine")
class JournalOriginTests(unittest.TestCase):
    def setUp(self):
        self.area = TemporaryDirectory()
        self.addCleanup(self.area.cleanup)
        d = Path(self.area.name)
        original, self.frozen = d / "source-workspace", d / "captured-input"
        self.target = d / "native-shadow.sqlite3"
        create_incumbent_source(original)
        capture.prepare_snapshot(original, PROJECT, MISSION, self.frozen)
        self.addCleanup(self.frozen.chmod, 0o700)
        # The test's release identifier is synthetic; the native producer digest is exact.
        self.request = capture.prepare_request(self.frozen, d / "request.json", release_sha="a" * 40,
                                              native_sha256=os.environ["RH_NATIVE_INDEX_SHA256"], job_id="a" * 32)

    def test_rollback_producer_and_cold_resume(self):
        digest = capture.request_digest(self.request)
        with closing(schema.open_immutable_snapshot_connection(self.frozen / "workspace.sqlite3")) as src:
            src.execute("BEGIN")
            with closing(connect_working(self.target, create=True)) as shadow:
                native.attach(shadow)
                initializer = journal._initialize_empty
                def interrupt_after_real_native_writes(*args):
                    descriptor = initializer(*args)
                    self.assertEqual(descriptor["generation"], 1)
                    self.assertGreater(placement.producer_inventory(shadow, digest)["events"], 0)
                    raise InterruptedError("injected after real finalization")
                with patch.object(journal, "_initialize_empty", interrupt_after_real_native_writes):
                    with self.assertRaisesRegex(InterruptedError, "real finalization"):
                        journal.initialize_shadow(shadow, request=self.request, original=src)
                self.assertIsNone(shadow.execute("SELECT 1 FROM sqlite_schema WHERE name IN ('rhx_index_meta',"
                                                 "'born13_native_producer_seal') LIMIT 1").fetchone())
                with self.assertRaisesRegex(RebuildContractError, "completed native origin"):
                    journal.read_origin(shadow, self.request)
            with closing(connect_working(self.target, create=False)) as resumed:
                native.attach(resumed)
                origin = journal.initialize_shadow(resumed, request=self.request, original=src)
                observation = placement.producer_inventory(resumed, digest)
                self.assertGreater(observation["events"], 0)
                self.assertEqual(origin["zero_tail"]["project_commit"], 0)
                self.assertEqual(origin["seed_descriptor"]["generation"], 1)
                self.assertEqual(origin["initial_source_descriptor"], incumbent.empty_descriptor(projection_profile_digest()))
            with closing(connect_working(self.target, create=False)) as reopened:
                native.attach(reopened)
                self.assertEqual(journal.initialize_shadow(reopened, request=self.request, original=src), origin)
                self.assertEqual(journal.initialize_shadow(reopened, request=self.request, original=src), origin)
                self.assertEqual(placement.producer_inventory(reopened, digest), observation)
                with self.assertRaisesRegex(RebuildContractError, "persisted replay request"):
                    journal.initialize_shadow(reopened, request={**self.request, "job_id":"b"*32}, original=src)
                reopened.execute("UPDATE rhx_rebuild_job SET state_json=json_set(state_json,'$.origin_sha256',?)", ("f"*64,))
                with self.assertRaisesRegex(RebuildContractError, "origin"):
                    journal.read_origin(reopened, self.request)
