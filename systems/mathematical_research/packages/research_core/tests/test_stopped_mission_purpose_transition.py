"""Historical and current scientific-purpose reads on a stopped native Mission."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TEST_ROOT = Path(__file__).resolve().parent
for root in (TEST_ROOT, TEST_ROOT.parent):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core.evidence_store import EvidenceCAS
from research_core.mission_interface import MissionInterface
from research_core.mission_owner import CURRENT_MISSION_PURPOSE, LEGACY_MISSION_PURPOSE
from research_core.research_model import deep_thaw
from research_core.workspace_paths import attest_current_principal
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from research_core.workspace_store import MissionHostStoreCutStaleError, StaleWriterError
from test_workspace_organization_store import organization_store_fixture
import test_workspace_store_successor_writes as genesis_fixture


@contextmanager
def legacy_mission_genesis():
    """Author the original Mission purpose before the real fixture Store commits genesis."""
    factory = genesis_fixture._direct_genesis_fixture

    def original_seed(**arguments):
        seed = factory(**arguments)
        seed["mission"]["purpose"] = deep_thaw(LEGACY_MISSION_PURPOSE)
        return seed

    with patch.object(genesis_fixture, "_direct_genesis_fixture", original_seed):
        yield


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class StoppedMissionPurposeTransitionTests(unittest.TestCase):
    def test_original_and_current_mission_purposes_survive_resume_and_later_activity(self):
        with legacy_mission_genesis():
            harness = organization_store_fixture(self, quiesced=True)
        store = harness.store
        interface = MissionInterface(store=store, cas=EvidenceCAS(store.paths),
                                     expected_mission_id=harness.mission_id)
        interface.admit_participant_runtime()
        harness.lease = store.reissue_writer_lease(attest_current_principal())
        original_role1 = harness.bootstrap()
        previous = store.get_head(TypedWorkspaceId(IdentityKind.MISSION, harness.mission_id))
        original = interface.host_snapshot()
        self.assertEqual(original["executive_orientation"]["mission"]["purpose"], deep_thaw(LEGACY_MISSION_PURPOSE))
        cut = original["authorization_cut"]
        command = {
            "mission_id": harness.mission_id, "command_id": "purpose-transition.fixture",
            "expected_head_revision": previous.reference.revision, "expected_head_payload_digest": previous.payload_digest,
            "expected_canonical_authority_digest": cut["canonical_authority_digest"],
            "expected_store_cut": cut, "principal_attestation": attest_current_principal(),
        }
        with self.assertRaises(StaleWriterError):
            store.transition_mission_purpose(**command, actor="fixture-owner")
        store.release_writer(harness.lease, expected_project_commit=cut["project_commit"],
            expected_root_digest=cut["current_root_digest"], expected_canonical_authority_digest=cut["canonical_authority_digest"])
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
        expected.update(purpose=deep_thaw(CURRENT_MISSION_PURPOSE), control_revision=expected["control_revision"] + 1)
        self.assertEqual(deep_thaw(current.payload), expected)
        self.assertEqual(store.get_revision(previous.reference), previous)
        self.assertEqual(store.read_metadata()["lifecycle"], "quiesced")
        resumed = interface.host_snapshot()
        self.assertEqual(resumed["executive_orientation"]["mission"]["purpose"], deep_thaw(CURRENT_MISSION_PURPOSE))
        self.assertEqual(resumed["current_state"]["strategy"], original["current_state"]["strategy"])
        self.assertEqual(resumed["authorization_cut"]["canonical_authority_digest"], cut["canonical_authority_digest"])
        self.assertEqual(resumed["authorization_cut"]["project_commit"], cut["project_commit"] + 1)

        interface.admit_participant_runtime()
        harness.lease = store.reissue_writer_lease(attest_current_principal())
        handle = current.reference.object_id.key
        science = interface.execute_participant_research_read({
            "mode": "retrieve", "selection": {"mode": "read",
                "purpose": "Compare the original and current Mission proof standards.",
                "ids": [previous.reference.key, handle]},
        }, binding=original_role1, participant_query_context={"cursor_mac_key": "de" * 32})
        items = science["result"]["items"]
        self.assertEqual([item["id"] for item in items], [previous.reference.key, current.reference.key])
        self.assertEqual([json.loads(item["readable_content"])["purpose"] for item in items],
                         [deep_thaw(LEGACY_MISSION_PURPOSE), deep_thaw(CURRENT_MISSION_PURPOSE)])
        harness.save_context(original_role1, context_id="context.purpose-transition.after",
            purpose="Continue the same scientific investigation.", operation_id="purpose-transition.after")
        replay = store.transition_mission_purpose(**command, actor="fixture-owner")
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.project_commit, result.project_commit)
        with self.assertRaises(MissionHostStoreCutStaleError):
            store.verify_mission_purpose_transition(**command, actor="fixture-owner")
        self.assertEqual(store.get_revision(previous.reference), previous)
        store.verify_integrity()
