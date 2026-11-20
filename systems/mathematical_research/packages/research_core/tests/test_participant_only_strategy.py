"""Exercise the first Strategy edit in a Mission launched only through participant hosting."""
from types import SimpleNamespace
import unittest

import test_bsd_opening_science as opening
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.research_model import deep_thaw
from test_workspace_organization_store import StoreOrganizationHarness


class ParticipantOnlyStrategyTests(unittest.TestCase):
    setUp = opening.BSDOpeningScienceTests.setUp
    run_genesis = opening.BSDOpeningScienceTests.run_genesis
    initialize = opening.BSDOpeningScienceTests.initialize

    def test_role1_records_checked_multi_bet_change_without_a_legacy_epoch(self):
        self.assertEqual(self.run_genesis()[0], 0)
        self.initialize()
        tool = opening.genesis.TOOL
        interface = tool.MissionInterface.open(self.workspace, tool.BSD_PROJECT_ID, tool.BSD_MISSION_ID,
                                               canonical_repo_root=opening.genesis.REPO_ROOT)
        interface.admit_participant_runtime()
        store = interface._store
        metadata = store.read_metadata()
        h = StoreOrganizationHarness(SimpleNamespace(
            store=store, mission_id=tool.BSD_MISSION_ID, lease=interface._writer_lease(),
            authority_digest=metadata["canonical_authority_digest"],
        ))
        h.apply("bootstrap", {"participant_id": "p.role1", "launch_id": "l.role1",
                              "mandate": "Resolve the rank conjecture.", "maintenance_scopes": []}, host=True)
        role1 = h.materialize("l.role1")
        original = interface.participant_orientation(binding=role1)["scientific_inheritance"]["current_strategy"]
        context = {"id": "context:context.bsd.scientific"}
        decision = "Compare an exact descent bound with an independent analytic certificate."
        request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_strategy",
                   "input": {"base_strategy": original["handle"], "mission_continuation": "continue",
                             "integrated_comparison": decision,
                             "bet_edits": [{"at": 0, "set": {"discriminator": "Certify the second derivative."}},
                                           {"add": {"bet": "Construct independent rational points."}}],
                             "causal_inputs": [{"source": context, "decision_consequence": decision}],
                             "context_treatment": [{"context": context, "treatment": "Keep the exact curve and rank bounds."}]}}
        outcome = interface.execute_participant_semantic_operation(
            request, binding=role1, operation_id="role1-first-strategy")
        self.assertEqual(outcome["status"], "completed", outcome)
        current = deep_thaw(store.read_mission_strategy_head(tool.BSD_MISSION_ID))
        self.assertEqual((current["predecessor_revision"], current["revision"]), (1, 2))
        self.assertEqual({bet["bet"] for bet in current["payload"]["selected_bets"]},
                         {original["selected_bets"][0]["bet"], "Construct independent rational points."})
        self.assertEqual(current["payload"]["causal_inputs"][0]["source_ref"]["identity"], "context.bsd.scientific")
        self.assertEqual(interface.original_participant_operation("role1-first-strategy", binding=role1)["state"],
                         "effects_recorded")
        self.assertEqual(interface.current_epoch()["state"], "not_opened")
        store.verify_integrity()
