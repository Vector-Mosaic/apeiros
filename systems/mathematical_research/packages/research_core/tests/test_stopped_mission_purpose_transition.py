"""Historical and current scientific-purpose reads on a stopped native Mission."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

TEST_ROOT = Path(__file__).resolve().parent
for root in (TEST_ROOT, TEST_ROOT.parent):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core.canonical_items import canonical_item_read
from research_core.canonical_snapshot import load_canonical_snapshot
from research_core.evidence_store import EvidenceCAS
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.mission_owner import (
    BSD_EXHIBITED_CURVE_MISSION_PURPOSE, BSD_MISSION_PURPOSE, CURRENT_MISSION_PURPOSE,
    FINITE_EVIDENCE_MISSION_PURPOSE, LEGACY_MISSION_PURPOSE,
)
from research_core.research_model import deep_thaw
from research_core.scientific_target import BSD, RH
from research_core.workspace_paths import attest_current_principal
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from research_core.workspace_store import MissionHostStoreCutStaleError, StaleWriterError
from test_workspace_organization_store import StoreOrganizationHarness, organization_store_fixture
from test_workspace_store_successor_writes import REPO_ROOT, _direct_genesis_fixture


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class StoppedMissionPurposeTransitionTests(unittest.TestCase):
    def test_original_and_current_mission_purposes_survive_resume_and_later_activity(self):
        # The archived organization fixture already has the modern RH purpose.
        # Commit the historical purpose as a real first revision on a native test Store.
        mission = "mission.1"
        seed = _direct_genesis_fixture(project_id=RH.project_id, mission_id=mission)
        seed["mission"]["purpose"] = deep_thaw(LEGACY_MISSION_PURPOSE)
        source = load_canonical_snapshot(REPO_ROOT, project_id=RH.project_id, source_commit="a" * 40)
        self.assertTrue(source.ok, source.failure)
        parent = self.enterContext(TemporaryDirectory())
        owner = MissionInterface.initialize_from_owner(Path(parent) / "workspace", project_id=RH.project_id,
            mission_id=mission, canonical_snapshot=source.value, genesis_seed=seed, owner_command_id="historical-rh.genesis")
        store = owner._store
        metadata = store.read_metadata()
        lease = store.reissue_writer_lease(attest_current_principal())
        store.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        harness = StoreOrganizationHarness(SimpleNamespace(store=store, lease=lease, mission_id=mission,
            canonical_snapshot=source.value, authority_digest=metadata["canonical_authority_digest"]))
        self.check_transitions(harness, LEGACY_MISSION_PURPOSE, (
            (FINITE_EVIDENCE_MISSION_PURPOSE, "purpose-transition.finite-evidence"),
            (CURRENT_MISSION_PURPOSE, "purpose-transition.priority"),
        ))

    def test_bsd_existing_mission_transition_preserves_role1_strategy_and_history(self):
        harness = organization_store_fixture(self, quiesced=True, commissioning_project_id=BSD.project_id)
        interface, historical_cuts = self.check_transitions(harness, BSD_EXHIBITED_CURVE_MISSION_PURPOSE, (
            (BSD_MISSION_PURPOSE, "purpose-transition.bsd-existence"),
        ))
        charter_reads = []
        with harness.store.direct_recovery_read_scope():
            for revision, project_commit in historical_cuts:
                handle = f"canonical:claims/{BSD.claim_id}@0"
                item = canonical_item_read(interface, handle, cut=project_commit)
                self.assertEqual(item["status"], "readable")
                charter = json.loads(item["readable_content"])
                self.assertEqual(charter["project_commit_cut"], project_commit)
                self.assertEqual(charter["revision"], 0)
                standard = charter["mission_proof_standard"]
                self.assertEqual(standard["proof_standard"], revision.payload["purpose"]["proof_standard"])
                self.assertEqual(standard["mission_revision"], {
                    "kind": "mission", "identity": harness.mission_id,
                    "revision": revision.reference.revision, "payload_sha256": revision.payload_digest,
                })
                charter_reads.append((charter["document"], charter["payload_sha256"]))
        self.assertEqual(charter_reads[0], charter_reads[1])

    def check_transitions(self, harness, initial_purpose, transitions):
        store = harness.store
        interface = MissionInterface(store=store, cas=EvidenceCAS(store.paths),
                                     expected_mission_id=harness.mission_id,
                                     canonical_snapshot=harness.fixture.canonical_snapshot)
        interface.admit_participant_runtime()
        harness.lease = store.reissue_writer_lease(attest_current_principal())
        original_role1 = harness.bootstrap()
        initial = store.get_head(TypedWorkspaceId(IdentityKind.MISSION, harness.mission_id))
        original = interface.host_snapshot()
        self.assertEqual(original["executive_orientation"]["mission"]["purpose"], deep_thaw(initial_purpose))
        cut = original["authorization_cut"]
        def stopped_command(head, source_cut, command_id):
            return {
                "mission_id": harness.mission_id, "command_id": command_id,
                "expected_head_revision": head.reference.revision, "expected_head_payload_digest": head.payload_digest,
                "expected_canonical_authority_digest": source_cut["canonical_authority_digest"],
                "expected_store_cut": source_cut, "principal_attestation": attest_current_principal(),
            }

        with self.assertRaises(StaleWriterError):
            store.transition_mission_purpose(**stopped_command(initial, cut, "purpose-transition.active"),
                                             actor="fixture-owner")
        store.release_writer(harness.lease, expected_project_commit=cut["project_commit"],
            expected_root_digest=cut["current_root_digest"], expected_canonical_authority_digest=cut["canonical_authority_digest"])
        revisions = [initial]
        commands = []
        for expected_purpose, command_id in transitions:
            previous = revisions[-1]
            command = stopped_command(previous, cut, command_id)
            eligibility = store.validate_mission_purpose_transition(**command)
            self.assertFalse(eligibility["writes"])
            self.assertEqual(eligibility["schema_version"], "mathematical_research.mission_purpose_transition_validation.v1")
            result = store.transition_mission_purpose(**command, actor="fixture-owner")
            self.assertFalse(result.replayed)
            verified = store.verify_mission_purpose_transition(**command, actor="fixture-owner")
            self.assertEqual(verified.project_commit, result.project_commit)
            current = store.get_head(previous.reference.object_id)
            self.assertEqual(result.changed_heads, (current.reference,))
            expected = deep_thaw(previous.payload)
            expected.update(purpose=deep_thaw(expected_purpose), control_revision=expected["control_revision"] + 1)
            self.assertEqual(deep_thaw(current.payload), expected)
            self.assertEqual(store.get_revision(previous.reference), previous)
            self.assertEqual(store.read_metadata()["lifecycle"], "quiesced")
            snapshot = interface.host_snapshot()
            self.assertEqual(snapshot["executive_orientation"]["mission"]["purpose"], expected["purpose"])
            self.assertEqual(snapshot["current_state"]["strategy"], original["current_state"]["strategy"])
            new_cut = snapshot["authorization_cut"]
            self.assertEqual(new_cut["canonical_authority_digest"], cut["canonical_authority_digest"])
            self.assertEqual(new_cut["project_commit"], cut["project_commit"] + 1)
            revisions.append(current)
            commands.append((command, result.project_commit))
            cut = new_cut

        interface.admit_participant_runtime()
        harness.lease = store.reissue_writer_lease(attest_current_principal())
        handles = [item.reference.key for item in revisions]
        science = interface.execute_participant_research_read({
            "mode": "retrieve", "selection": {"mode": "read",
                "purpose": "Compare the original and current Mission proof standards.",
                "ids": handles[:-1] + [initial.reference.object_id.key]},
        }, binding=original_role1, participant_query_context={"cursor_mac_key": "de" * 32})
        items = science["result"]["items"]
        self.assertEqual([item["id"] for item in items], handles)
        self.assertEqual([json.loads(item["readable_content"])["purpose"] for item in items],
                         [deep_thaw(revision.payload["purpose"]) for revision in revisions])
        continued = interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate",
            "input": {"candidate_id": "candidate:purpose-transition-after", "proposal_kind": "mathematical_statement",
                      "exact_statement": "A bounded fixture for continued research under the same Role1.",
                      "standing": {"status": "open", "basis": "Pending a separate check."}}},
            binding=original_role1, operation_id="purpose-transition.after")
        self.assertEqual(continued["status"], "completed", continued)
        for command, committed_cut in commands:
            replay = store.transition_mission_purpose(**command, actor="fixture-owner")
            self.assertTrue(replay.replayed)
            self.assertEqual(replay.project_commit, committed_cut)
            with self.assertRaises(MissionHostStoreCutStaleError):
                store.verify_mission_purpose_transition(**command, actor="fixture-owner")
        self.assertEqual(store.get_revision(initial.reference), initial)
        store.verify_integrity()
        return interface, ((initial, original["authorization_cut"]["project_commit"]),
                           (revisions[-1], commands[-1][1]))
