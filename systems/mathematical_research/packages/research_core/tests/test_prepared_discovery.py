"""The inactive scientific seed goes through the same scoped Discovery protocol."""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_inactive_mission_preparation as preparations
from test_discovery_feed import AcknowledgedIndex
from research_core.discovery_feed import advance_feed
from research_core.mission_discovery import _source_authorized
from research_core.mission_preparation import MISSION_ID, PROJECT_ID
from research_core.prepared_discovery import PreparedDiscoveryReader
from research_core.project_preparation import BSD_STATE_PATH
from research_core.workspace_store import WorkspaceIntegrityError


class PreparedDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = preparations.InactiveMissionPreparationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.prepare()
        self.reader = self.open_reader()
        self.sink = AcknowledgedIndex()
        self.cursor = self.fixture.parent / "feed" / "state.json"

    def open_reader(self, project=PROJECT_ID, mission=MISSION_ID):
        return PreparedDiscoveryReader(self.fixture.root, project, mission, canonical_root=self.fixture.source)

    def test_scoped_feed_resume_and_authenticated_record(self):
        with self.assertRaisesRegex(ValueError, "operator's selected index"):
            advance_feed(self.reader, state_path=self.cursor, sink=self.sink, expected_index_id="b" * 64)
        self.assertFalse(self.cursor.exists())
        self.assertFalse(self.sink.sources)
        def step():
            return advance_feed(self.reader, state_path=self.cursor, sink=self.sink, page_size=1)

        self.sink.fail_next_ingest = True
        with self.assertRaises(ConnectionError):
            step()
        while not step()["complete"]:
            pass
        observed = step()
        self.assertEqual((observed["state"], observed["source_binding"]["project_commit"]), ("current", 0))
        self.assertEqual(len(self.sink.sources), 5)
        target = next(v for v in self.sink.sources.values() if v["metadata"]["canonical_record"]["family"] == "target")
        self.assertEqual(json.loads(target["passages"][0]["text"])["id"], "claim.BSD-RANK")
        declaration = next(r["coverage"] for r in self.sink.requests if r["operation"] == "set_coverage")
        self.assertEqual(declaration["included_source_families"], ["authenticated_canonical_state_records"])
        self.assertEqual(declaration["root_identity"], observed["source_binding"]["root_identity"])

        request = {"mode": "source_read", "purpose": "Inspect target mathematics",
                   "handle": "rd1:" + "0"*64 + ":unit-0-part-0", "representation": "original_info"}
        with patch("research_core.mission_discovery._request", return_value={
            "status": "ok", "source": target, "handle": request["handle"], "snapshot": 5, "index_id": self.sink.index_id,
        }):
            page = self.reader.read(request)["result"]
            self.assertEqual(page["state"], "present")
            self.assertEqual(json.loads(page["items"][0]["authenticated_record"]["readable_content"])["id"],
                             "claim.BSD-RANK")
        with self.reader._store.direct_recovery_read_scope():
            for field, foreign in (("mission_id", "mission.example.rh.fixture6"), ("root_identity", "f"*64)):
                source = copy.deepcopy(target)
                (source if field == "mission_id" else source["metadata"])[field] = foreign
                self.assertFalse(_source_authorized(self.reader, source, 0))
            owner = copy.deepcopy(target)
            del owner["metadata"]["canonical_record"]
            owner["metadata"]["source_handle"] = "candidate:fake@1"
            self.assertFalse(_source_authorized(self.reader, owner, 0))
            with self.assertRaisesRegex(ValueError, "genesis"):
                self.reader._store.read_observation_cut(cut_project_commit=1)
        self.assertEqual(self.fixture.prepare()["writer_epoch"], None)

    def test_wrong_project_mission_commit_or_scientific_file_is_rejected(self):
        with self.assertRaises(WorkspaceIntegrityError):
            self.open_reader(project="project.riemann_hypothesis")
        with self.assertRaises(WorkspaceIntegrityError):
            self.open_reader(mission="mission.example.rh.fixture6")
        with self.assertRaises(WorkspaceIntegrityError):
            PreparedDiscoveryReader(self.fixture.root, PROJECT_ID, MISSION_ID, canonical_root=self.fixture.source,
                                    expected_commit="1"*40)
        path = self.fixture.source / BSD_STATE_PATH
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "differs from its named Git commit"):
            self.open_reader()


if __name__ == "__main__":
    unittest.main()
