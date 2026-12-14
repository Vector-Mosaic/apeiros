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
from research_core.mission_retrieval import research_retrieve
from research_core.research_model import deep_thaw
from research_core.scientific_target import BSD, RH


class BSDOpeningScienceTests(unittest.TestCase):
    setUp = genesis.BSDMissionGenesisCliTests.setUp
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis

    def initialize(self, *, selection=None, expect_mismatch=False):
        tool = genesis.TOOL
        path = self.directory / "opening.json"
        path.write_text(json.dumps({
            "schema_version": "mathematical_research.fresh_opening_science_request.v1",
            "project_id": BSD.project_id, "mission_id": tool.BSD_MISSION_ID,
            "workspace_root": str(self.workspace), "source_commit": self.release,
            **({"execution_policy_selection": selection} if selection is not None else {}),
        }))
        output = io.StringIO()
        with patch.object(tool, "MISSION_RELEASE_RECORD_PATH", self.release_record), redirect_stdout(output):
            code = tool.main(["owner-initialize-scientific-context", "--request", str(path),
                              "--workspace-root", str(self.workspace), "--project-id", BSD.project_id,
                              "--mission-id", tool.BSD_MISSION_ID, "--format", "json"])
        data = json.loads(output.getvalue())
        if expect_mismatch:
            self.assertNotEqual(code, 0, data)
            self.assertIn("selected fresh Mission genesis", data["errors"][0]["message"])
        else:
            self.assertEqual(code, 0, data)
        return data

    def test_explicit_execution_selection_must_match_the_exact_opening(self):
        selection = {"provider": "openai", "model": "gpt-6.3-astra", "reasoning_effort": "persistent",
                     "helper_reasoning_effort": "persistent", "role1_collaboration": {"mode": "solo"}}
        code, data = self.run_genesis(selection=selection)
        self.assertEqual(code, 0, data)
        self.initialize(expect_mismatch=True)
        self.initialize(selection={**selection, "reasoning_effort": "ultra"}, expect_mismatch=True)
        self.initialize(selection=selection)
        self.initialize(selection=selection)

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
            read, cut = research_retrieve(owner, {
                "mode": "read", "purpose": "Check the exact conjecture and its source.",
                "ids": [f"canonical:claims/{BSD.claim_id}@0"],
            }, caller={"mission_id": owner.mission_id}, research_query_context={"cursor_mac_key": "a" * 64})
            self.assertEqual(cut, 2)
            exact, = read["items"]
            item = json.loads(exact["readable_content"])
            document = item["document"]
            self.assertEqual(document["id"], BSD.claim_id)
            self.assertIn("disjoint bounds", document["counterexample_criterion"])
            standard = item["mission_proof_standard"]
            self.assertEqual(standard["mission_revision"]["identity"], owner.mission_id)
            self.assertEqual(standard["mission_revision"]["revision"], 2)
            self.assertIn("leaves open which curve fails", standard["proof_standard"])
            treatment = next(x for x in orientation["scientific_context"]["treatments"]
                             if x["treatment_id"] == "rank-conjecture")
            self.assertIn(standard["proof_standard"], treatment["content"]["account"])
            self.assertEqual(item["cited_source"]["id"], document["source_ref"])
            self.assertEqual(item["cited_source"]["author"], "Andrew Wiles")
            self.assertIn("birchswin.pdf", item["cited_source"]["url"])
            self.assertIn("Page 2", item["cited_source"]["locator"])
            foreign = canonical_item_read(owner, f"canonical:claims/{RH.claim_id}@0", cut=2)
            self.assertEqual(foreign["status"], "not_found")
        self.assertEqual(owner.admit_participant_runtime()["runtime_kind"], "research")
        self.initialize()
        self.assertIsNotNone(owner._store.read_metadata()["current_writer_epoch"])

    def test_stopped_bsd_context_revision_and_legacy_storage_maintenance_refusal(self):
        tool = genesis.TOOL
        self.assertEqual(self.run_genesis()[0], 0)
        self.initialize()
        owner = tool.MissionInterface.open(self.workspace, BSD.project_id, tool.BSD_MISSION_ID)
        store = owner._store
        mission_id = tool.TypedWorkspaceId(tool.IdentityKind.MISSION, tool.BSD_MISSION_ID)
        mission = store.get_head(mission_id)
        context_id = tool.TypedWorkspaceId(tool.IdentityKind.CONTEXT, mission.payload["scientific_context_id"])
        context = store.get_head(context_id)
        metadata = store.read_metadata()
        cut = {"project_commit": metadata["current_project_commit"], **{
            k: metadata[k] for k in ("current_root_digest", "transition_head_digest", "canonical_authority_digest")}}
        base = {"workspace_root": str(self.workspace), "target_release_sha": self.release,
                "project_id": BSD.project_id, "mission_id": tool.BSD_MISSION_ID,
                "expected_canonical_authority_digest": cut["canonical_authority_digest"]}

        def invoke(verb, request, *, project=BSD.project_id):
            request_path = self.directory / "stopped.json"
            request_path.write_text(json.dumps({**base, **request, "project_id": project}))
            output = io.StringIO()
            with patch.object(tool, "MISSION_RELEASE_RECORD_PATH", self.release_record), redirect_stdout(output):
                code = tool.main([verb, "--request", str(request_path), "--workspace-root", str(self.workspace),
                                  "--project-id", project, "--mission-id", tool.BSD_MISSION_ID, "--format", "json"])
            return code, json.loads(output.getvalue())

        maintenance = {"schema_version": "mathematical_research.owner_content_storage_maintenance_request.v1",
                       "expected_project_commit": cut["project_commit"], "expected_root_digest": cut["current_root_digest"],
                       "compact": False}
        self.assertEqual(invoke("owner-maintain-owner-content-storage", maintenance, project=RH.project_id)[0], 2)
        code, refused = invoke("owner-maintain-owner-content-storage", maintenance)
        self.assertEqual(code, 1, refused)
        self.assertEqual(refused["errors"][0]["code"], "owner_content_storage_maintenance_failed")
        report = refused["data"]
        self.assertEqual((report["phase"], report["committed_batches"], report["converted_rows"]),
                         ("admission", 0, 0))
        self.assertEqual(store.read_metadata()["current_root_digest"], cut["current_root_digest"])
        self.assertEqual(store.read_metadata()["current_project_commit"], cut["project_commit"])
        treatment_id = "higher-rank-opening"
        treatment = deep_thaw(context.payload["treatments"][treatment_id])
        treatment["account"] += " A point of infinite order gives only a lower bound."
        patch_context = {"context_id": context_id.key, "create": None, "expected_head": {
            "kind": "context", "identity": context_id.value, "revision": context.reference.revision,
            "payload_sha256": context.payload_digest}, "patch": {"insert": {}, "replace": {treatment_id: treatment},
            "remove": [], "exposure_add": [], "exposure_remove": [], "metadata_replace": {}}}
        revision = {"schema_version": "mathematical_research.mission_scientific_context_revision_request.v1",
                    "expected_mission_revision": mission.reference.revision,
                    "expected_mission_payload_sha256": mission.payload_digest, "expected_store_cut": cut, "update": patch_context}
        self.assertEqual(invoke("owner-revise-scientific-context", revision, project=RH.project_id)[0], 2)
        code, revised = invoke("owner-revise-scientific-context", revision)
        self.assertEqual(code, 0, revised)
        self.assertEqual(store.get_head(context_id).payload["treatments"][treatment_id]["account"], treatment["account"])
        self.assertEqual(store.get_head(mission_id).payload_digest, mission.payload_digest)
        self.assertIsNone(store.read_metadata()["current_writer_epoch"])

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
                serialized = json.dumps(bundle)
                for foreign in ("Riemann", "claim.T-001", "obligation.stieltjes", "context.rh."):
                    self.assertNotIn(foreign, serialized)
