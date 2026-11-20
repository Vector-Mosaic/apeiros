"""Installed owner entrypoint for the first independent BSD Mission."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_rh_mission_cli import REPO_ROOT, TOOL
from research_core.mission_owner import BSD_MISSION_PURPOSE
from research_core.project_preparation import BSD_STATE_PATH
from research_core.research_model import deep_thaw


class BSDMissionGenesisCliTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.workspace = self.directory / TOOL.BSD_MISSION_ID
        self.release = "a" * 40
        self.release_record = self.directory / "release.json"
        self.release_record.write_text(json.dumps({
            "schema_version": TOOL.MISSION_RELEASE_RECORD_SCHEMA_VERSION,
            "release_sha": self.release,
        }))

    def run_genesis(self, project=TOOL.BSD_PROJECT_ID, mission=TOOL.BSD_MISSION_ID):
        request = self.directory / "request.json"
        request.write_text(json.dumps({
            "schema_version": TOOL.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION,
            "mission_id": mission, "workspace_root": str(self.workspace),
            "source_commit": self.release,
        }))
        output = io.StringIO()
        with patch.object(TOOL, "MISSION_RELEASE_RECORD_PATH", self.release_record), redirect_stdout(output):
            code = TOOL.main([
                "owner-genesis", "--project-id", project, "--mission-id", mission,
                "--workspace-root", str(self.workspace), "--request", str(request), "--format", "json",
            ])
        return code, json.loads(output.getvalue())

    def test_installed_genesis_replay_and_first_role1_authority(self):
        code, first = self.run_genesis()
        self.assertEqual(code, 0, first)
        self.assertEqual(self.run_genesis(), (code, first))
        owner = TOOL.MissionInterface.open(self.workspace, TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID,
                                           canonical_repo_root=REPO_ROOT)
        snapshot = owner.host_snapshot()
        mission = snapshot["current_state"]["mission"]["summary"]
        self.assertEqual(deep_thaw(mission["purpose"]), deep_thaw(BSD_MISSION_PURPOSE))
        policy = mission["execution_policy"]
        self.assertEqual((policy["model"], policy["reasoning_effort"], policy["helper_reasoning_effort"]),
                         ("gpt-6.2-astra", "ultra", "ultra"))
        self.assertEqual(owner.current_epoch()["state"], "not_opened")
        with owner._store.direct_recovery_read_scope():
            metadata = owner._store.read_metadata()
            self.assertEqual((metadata["project_id"], metadata["current_project_commit"]),
                             (TOOL.BSD_PROJECT_ID, 1))
            authority = json.loads(metadata["canonical_authority_json"])
            self.assertEqual((authority["source_commit"], authority["canonical_state_path"]),
                             (self.release, BSD_STATE_PATH))
            cut = owner._store.read_observation_cut()
            self.assertEqual(cut["route"], "schema12_owner_content")
        self.assertEqual(owner.read_organization({"mode": "list"})["records"], [])
        store = owner._store
        store.release_writer(store.reissue_writer_lease(TOOL.attest_current_principal()),
                             expected_project_commit=metadata["current_project_commit"],
                             expected_root_digest=metadata["current_root_digest"],
                             expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        admission = owner.admit_participant_runtime()
        self.assertEqual(admission["runtime_kind"], "research")
        self.assertGreater(admission["writer_epoch"], metadata["current_writer_epoch"])
        operation = {"operation_id": "first-role1", "operation": "bootstrap", "input": {
            "participant_id": "participant-first-role1", "launch_id": "launch-first-role1",
            "maintenance_scopes": [],
        }}
        boot = owner.execute_organization_operation(operation, host_action=True)
        self.assertEqual(boot["result"]["responsibility_id"], TOOL.BSD_MISSION_ID + ".role1")
        self.assertEqual(boot["result"]["execution_state"], "not_started")

    def test_cross_project_mission_selector_fails_before_creating_workspace(self):
        code, reply = self.run_genesis(project=TOOL.DOT6_PROJECT_ID)
        self.assertNotEqual(code, 0, reply)
        self.assertIn("no owner genesis seed", reply["errors"][0]["message"])
        self.assertFalse(self.workspace.exists())

    def test_evidence_revision_reports_missing_maintenance_scope_and_keeps_capture(self):
        from types import SimpleNamespace
        from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
        from test_workspace_organization_store import StoreOrganizationHarness

        code, reply = self.run_genesis()
        self.assertEqual(code, 0, reply)
        mission = TOOL.MissionInterface.open(self.workspace, TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID,
                                              canonical_repo_root=REPO_ROOT)
        store = mission._store
        organization = StoreOrganizationHarness(SimpleNamespace(
            store=store, mission_id=TOOL.BSD_MISSION_ID,
            lease=store.reissue_writer_lease(TOOL.attest_current_principal()),
            authority_digest=store.read_metadata()["canonical_authority_digest"],
        ))
        executive = organization.bootstrap()
        worker = organization.assignment(executive, responsibility_id=TOOL.BSD_MISSION_ID + ".role1")
        captured = mission.capture_participant_material_observation({
            "observation_id": "worker-calculation", "material_kind": "output",
            "content": "This test records an initial calculation and a stronger consequence.",
        }, binding=worker)
        def interpret(name, statement, operation):
            request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                       "operation": "interpret_material", "input": {
                           "evidence_id": "evidence:" + name,
                           "capture_scopes": [{"captured_material_id": captured["material_id"],
                                               "artifact_ordinal": 0, "exact_scope": "Entire calculation.",
                                               "coverage": "complete_artifact"}],
                           "interpretation": statement, "scope": "Fixture only.", "strength": "heuristic",
                           "limitations": ["Further justification required."], "significance": "Direct next test.",
                       }}
            return mission.execute_participant_semantic_operation(request, binding=worker, operation_id=operation)

        self.assertEqual(interpret("calculation", "Initial calculation.", "initial")["status"], "completed")
        denied = interpret("calculation", "Stronger consequence.", "attempt-revision")
        self.assertEqual(denied["error"]["code"], "mission_operation_not_allowed", denied)
        self.assertIn("maintenance scope", denied["error"]["message"])
        self.assertIn("new Evidence", denied["error"]["message"])
        self.assertEqual(interpret("stronger-result", "Stronger consequence.", "new-evidence")["status"], "completed")
        organization.apply("grant_maintenance", {
            "grant_id": "grant-calculation", "grantee_kind": "participant", "grantee_id": worker["participant_id"],
            "scope": {"owner_kind": "evidence", "owner_id": "calculation", "treatment_ids": None},
            "reason": "Maintain the original calculation.",
        }, executive)
        self.assertEqual(interpret("calculation", "Updated calculation.", "granted-revision")["status"], "completed")

    def test_offline_usage_respects_project_selector(self):
        for project, mission in ((TOOL.BSD_PROJECT_ID, TOOL.BSD_MISSION_ID),
                                 (TOOL.DOT6_PROJECT_ID, TOOL.DOT6_MISSION_ID)):
            output = io.StringIO()
            with self.subTest(project=project), redirect_stdout(output):
                self.assertEqual(TOOL.main(["usage", "--project-id", project, "--format", "json"]), 0)
                usage = json.loads(output.getvalue())
                self.assertEqual(usage["model_projection_project_id"], project)
                self.assertEqual(usage["model_projection"], deep_thaw(TOOL.project_model_operations(project_id=project)))
                for example in usage["examples"]:
                    self.assertIn(f"--project-id {project} --mission-id {mission}", example["cmd"])
