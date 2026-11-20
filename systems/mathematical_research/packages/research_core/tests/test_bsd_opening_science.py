"""Read the fresh scientific Context and exact target through native Core and Host guidance."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import test_bsd_mission_genesis_cli as genesis
from research_core.canonical_items import canonical_item_read
from research_core.executive_orientation import executive_orientation_in_snapshot
from research_core.mission_operation_contract import project_mission_host_model_projection
from research_core.research_model import deep_thaw
from research_core.scientific_target import BSD, RH


class BSDOpeningScienceTests(unittest.TestCase):
    setUp = genesis.BSDMissionGenesisCliTests.setUp
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis

    def initialize(self):
        tool = genesis.TOOL
        path = self.directory / "opening.json"
        path.write_text(json.dumps({
            "schema_version": "mathematical_research.fresh_opening_science_request.v1",
            "project_id": BSD.project_id, "mission_id": tool.BSD_MISSION_ID,
            "workspace_root": str(self.workspace), "source_commit": self.release,
        }))
        output = io.StringIO()
        with patch.object(tool, "MISSION_RELEASE_RECORD_PATH", self.release_record), redirect_stdout(output):
            code = tool.main(["owner-initialize-scientific-context", "--request", str(path),
                              "--workspace-root", str(self.workspace), "--project-id", BSD.project_id,
                              "--mission-id", tool.BSD_MISSION_ID, "--format", "json"])
        data = json.loads(output.getvalue())
        self.assertEqual(code, 0, data)
        return data

    def test_scientific_opening_replay_and_first_host_admission(self):
        code, data = self.run_genesis()
        self.assertEqual(code, 0, data)
        self.initialize()
        self.initialize()
        owner = genesis.TOOL.MissionInterface.open(self.workspace, BSD.project_id, genesis.TOOL.BSD_MISSION_ID,
                                                   canonical_repo_root=genesis.REPO_ROOT)
        with owner._store.direct_recovery_read_scope():
            metadata = owner._store.read_metadata()
            self.assertEqual((metadata["current_project_commit"], metadata["lifecycle"], metadata["current_writer_epoch"]),
                             (2, "quiesced", None))
            orientation = executive_orientation_in_snapshot(owner)
            self.assertEqual(orientation["target"], {"target": BSD.selector, "statement": BSD.statement, "canonical_status": "open"})
            self.assertEqual(orientation["scientific_context"]["state"], "available")
            self.assertEqual(orientation["mission"]["scientific_context_id"], "context.bsd.scientific")
            self.assertIn("higher-rank-opening", [x["treatment_id"] for x in orientation["scientific_context"]["treatments"]])
            exact = canonical_item_read(owner, f"canonical:claims/{BSD.claim_id}@0", cut=2)
            document = json.loads(exact["readable_content"])["document"]
            self.assertEqual(document["id"], BSD.claim_id)
            self.assertIn("disjoint bounds", document["counterexample_criterion"])
            foreign = canonical_item_read(owner, f"canonical:claims/{RH.claim_id}@0", cut=2)
            self.assertEqual(foreign["status"], "not_found")
        self.assertEqual(owner.admit_participant_runtime()["runtime_kind"], "research")
        self.initialize()
        self.assertIsNotNone(owner._store.read_metadata()["current_writer_epoch"])

    def test_project_specific_host_projections(self):
        for target in (BSD, RH):
            bundle = deep_thaw(project_mission_host_model_projection(project_id=target.project_id))
            root = bundle["root_tool"]["model_projection"]
            guide = root["usage"]["operation_guides"]["record_candidate"]
            complete = guide["input_schema"]["properties"]["complete_target_claim"]
            self.assertEqual(complete["properties"]["target"], {"const": target.selector})
            example = guide["examples"][-1]["call"]["input"]
            self.assertEqual(example["complete_target_claim"]["target"], target.selector)
            self.assertEqual(example["exact_statement"], target.statement)
            if target == BSD:
                self.assertNotIn("Riemann", json.dumps(root))
                self.assertNotIn("claim.T-001", json.dumps(root))
