"""Stopped model/reasoning ownership on a real native schema13 research fixture.

The model names are authored fixture data, not available/qualified providers.
No Host, model call, production Store or future model selection is exercised.
"""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

TEST_ROOT = Path(__file__).resolve().parent
for root in (TEST_ROOT, TEST_ROOT.parent):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core.mission_interface import MissionInterface
from research_core.mission_evidence import read_raw_capture, read_raw_capture_artifact
from research_core.evidence_store import EvidenceCAS
from research_core.research_model import deep_thaw
from research_core.workspace_paths import attest_current_principal, stable_principal_owner_binding
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from research_core.workspace_store import (
    CommandConflictError, CommittedCommandAcknowledgementError, MissionHostStoreCutStaleError,
    StaleCommandError, StaleWriterError, WorkspaceIntegrityError,
)
from test_workspace_organization_store import organization_store_fixture
from test_workspace_schema13_native_transition import Schema13NativeTransitionTests


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class StoppedModelPolicyTransitionTests(unittest.TestCase):
    def setUp(self):
        self.h = organization_store_fixture(self, quiesced=True)
        self.store = self.h.store
        self.interface = self._interface()
        self.interface.admit_participant_runtime()
        self.h.lease = self.store.reissue_writer_lease(attest_current_principal())
        self.h.role1 = self.h.bootstrap()
        self.h.save_context(self.h.role1, context_id="context.model-switch.retained",
                            purpose="Keep the exact useful research account through a model switch.",
                            operation_id="model-switch.original-context")
        captured = self.interface.capture_participant_material_observation({
            "observation_id": "model-switch.original-output", "material_kind": "output",
            "content": "An exact retained calculation and its unresolved qualification.\n",
        }, binding=self.h.role1)
        self.capture_id = captured["material_id"].removeprefix("capture:")
        self._release()
        self.mission = self.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, self.h.mission_id))
        self.arguments = self._arguments("fixture-qualified-next-model")

    def _interface(self):
        return MissionInterface(store=self.store, cas=EvidenceCAS(self.store.paths),
                                expected_mission_id=self.h.mission_id)

    def _cut(self):
        row = self.store.read_metadata()
        return {"project_commit": row["current_project_commit"], "current_root_digest": row["current_root_digest"],
                "transition_head_digest": row["transition_head_digest"], "canonical_authority_digest": row["canonical_authority_digest"]}

    def _release(self):
        cut = self._cut()
        self.store.release_writer(self.store.reissue_writer_lease(attest_current_principal()),
            expected_project_commit=cut["project_commit"], expected_root_digest=cut["current_root_digest"],
            expected_canonical_authority_digest=cut["canonical_authority_digest"])

    def _arguments(self, model):
        mission = self.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, self.h.mission_id))
        return {"expected_mission_revision": mission.reference.revision,
                "expected_mission_payload_sha256": mission.payload_digest,
                "expected_canonical_authority_digest": self._cut()["canonical_authority_digest"],
                "expected_store_cut": self._cut(),
                "target_selection": {"model": model, "reasoning_effort": mission.payload["execution_policy"]["reasoning_effort"]}}

    def _tables(self):
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {name: tuple(connection.execute(f'SELECT * FROM "{name}"')) for name in tables}

    def _transition(self, **overrides):
        return self.interface.transition_model_policy_from_owner(**{**self.arguments, **overrides})

    def test_model_only_effect_preserves_research_and_releases_atomic_writer(self):
        self.maxDiff = None
        before = self._tables()
        validation = self.interface.validate_model_policy_transition_from_owner(**self.arguments)
        self.assertEqual(validation["status"], "eligible")
        self.assertFalse(validation["writes"])
        self.assertEqual(self._tables(), before)
        result = self._transition()
        after = self._tables()
        self.assertEqual(result["command_id"], validation["command_id"])
        self.assertFalse(result["replayed"])
        target = self.store.get_head(self.mission.reference.object_id)
        expected = deep_thaw(self.mission.payload)
        expected["execution_policy"].update(schema_version=2, **self.arguments["target_selection"])
        expected["control_revision"] += 1
        # New successors explicitly retain an unbound scientific Context;
        # the historical seed omits this field and is never rewritten.
        expected.setdefault("scientific_context_id", None)
        self.assertEqual(deep_thaw(target.payload), expected)
        self.assertEqual(self.store.get_revision(self.mission.reference), self.mission)
        for name, rows in before.items():
            if name.startswith(("context_", "strategy_", "branch_", "candidate_", "evidence_", "raw_capture",
                                "capture_", "session_", "executive_epoch", "mission_organization")):
                self.assertEqual(after[name], rows, name)
        self.assertEqual(len(after["writer_epoch"]), len(before["writer_epoch"]) + 1)
        metadata = self.store.read_metadata()
        self.assertEqual(metadata["lifecycle"], "quiesced")
        self.assertIsNone(metadata["current_writer_epoch"])
        self.assertEqual(result["committed_store_cut"], self._cut())
        raw = read_raw_capture_artifact(self.store, cas=self.interface._cas, mission_id=self.h.mission_id,
                                        capture_id=self.capture_id, artifact_ordinal=0)
        self.assertEqual(raw.content_bytes, b"An exact retained calculation and its unresolved qualification.\n")
        self.assertIsNone(self.store.read_active_executive_epoch(self.h.mission_id))

        # Reopening runtime custody alone is insufficient: the same retained
        # participant must still be able to contribute under the new Mission.
        context_id = TypedWorkspaceId(IdentityKind.CONTEXT, "context.model-switch.retained")
        original_context = self.store.get_head(context_id)
        original_capture = read_raw_capture(self.store, capture_id=self.capture_id)
        retained_binding = deep_thaw(self.h.role1)
        participant = self.store.read_mission_organization_record(
            self.h.mission_id, "participant", retained_binding["participant_id"])
        self.interface.admit_participant_runtime()
        self.h.lease = self.store.reissue_writer_lease(attest_current_principal())
        continued = self.h.save_context(self.h.role1, context_id=context_id.value,
            purpose="Retain the original calculation and explicitly investigate its unresolved qualification next.",
            operation_id="model-switch.continued-context")
        next_context = self.store.get_head(context_id)
        self.assertEqual(next_context.reference.revision, original_context.reference.revision + 1)
        self.assertEqual(next_context.payload["purpose"],
                         "Retain the original calculation and explicitly investigate its unresolved qualification next.")
        self.assertEqual(deep_thaw(continued.result["result"]["participant_operation"]["binding"]), retained_binding)
        self.assertEqual(self.store.get_revision(original_context.reference), original_context)
        next_capture = self.interface.capture_participant_material_observation({
            "observation_id": "model-switch.continued-output", "material_kind": "output",
            "content": "The retained participant continues checking the original qualification.\n",
        }, binding=self.h.role1)
        next_capture_id = next_capture["material_id"].removeprefix("capture:")
        captured = read_raw_capture(self.store, capture_id=next_capture_id)
        self.assertNotEqual(next_capture_id, self.capture_id)
        self.assertEqual({key: captured.provenance[key] for key in retained_binding}, retained_binding)
        continued_raw = read_raw_capture_artifact(self.store, cas=self.interface._cas,
            mission_id=self.h.mission_id, capture_id=next_capture_id, artifact_ordinal=0)
        self.assertEqual(continued_raw.content_bytes,
                         b"The retained participant continues checking the original qualification.\n")
        self.assertEqual(read_raw_capture(self.store, capture_id=self.capture_id), original_capture)
        self.assertEqual(read_raw_capture_artifact(self.store, cas=self.interface._cas,
            mission_id=self.h.mission_id, capture_id=self.capture_id, artifact_ordinal=0), raw)
        self.assertEqual(self.store.read_mission_organization_record(
            self.h.mission_id, "participant", retained_binding["participant_id"]), participant)
        for name, rows in self._tables().items():
            if name.startswith("session_"):
                self.assertEqual(rows, before[name], name)
        self.assertEqual(self.store.get_head(self.mission.reference.object_id), target)
        self._release()
        self.assertIsNone(self.store.read_metadata()["current_writer_epoch"])
        self.assertIsNone(self.store.read_active_executive_epoch(self.h.mission_id))
        self.store.verify_integrity()

    def test_exact_replay_after_later_switch_is_not_current_selection(self):
        first = self._transition()
        later = self._arguments("fixture-qualified-later-model")
        self.interface.transition_model_policy_from_owner(**later)
        before = self._tables()
        replay = self._transition()
        self.assertEqual(replay, {**first, "replayed": True})
        with self.assertRaises((StaleCommandError, MissionHostStoreCutStaleError)):
            self.interface.verify_model_policy_transition_from_owner(**self.arguments)
        self.assertEqual(self._tables(), before)
        self.store.verify_integrity()

    def test_explicit_helper_then_root_policy_preserves_science_and_original_replay(self):
        original = self._tables()
        first_args = self._arguments(self.mission.payload["execution_policy"]["model"])
        first_args["target_selection"]["helper_reasoning_effort"] = "max"
        validation = self.interface.validate_model_policy_transition_from_owner(**first_args)
        self.assertEqual(validation["schema_version"],
                         "mathematical_research.mission_model_policy_transition_validation.v2")
        self.assertEqual(self._tables(), original)
        with mock.patch.object(self.store, "_after_commit", side_effect=RuntimeError("lost reasoning acknowledgement")):
            with self.assertRaises(CommittedCommandAcknowledgementError):
                self.interface.transition_model_policy_from_owner(**first_args)
        committed = self._tables()
        cold = self._interface()
        first = cold.transition_model_policy_from_owner(**first_args)
        self.assertTrue(first["replayed"])
        self.assertEqual(first["schema_version"],
                         "mathematical_research.mission_model_policy_transition_result.v2")
        self.assertEqual(first["source_selection"], {"model": self.mission.payload["execution_policy"]["model"],
            "reasoning_effort": "ultra", "helper_reasoning_effort": "ultra"})
        self.assertEqual(first["target_selection"], first_args["target_selection"])
        self.assertEqual(self._tables(), committed)
        self.assertIsNone(self.store.read_metadata()["current_writer_epoch"])
        verified = cold.verify_model_policy_transition_from_owner(**first_args)
        self.assertEqual(verified["schema_version"],
                         "mathematical_research.mission_model_policy_transition_verification.v2")
        self.assertTrue(verified["current_target_verified"])
        self.assertEqual(self._tables(), committed)

        later = self._arguments(self.mission.payload["execution_policy"]["model"])
        later["target_selection"].update(reasoning_effort="max", helper_reasoning_effort="max")
        second = cold.transition_model_policy_from_owner(**later)
        target = self.store.get_head(self.mission.reference.object_id)
        expected = deep_thaw(self.mission.payload)
        expected["execution_policy"].update(schema_version=3, **later["target_selection"])
        expected["control_revision"] += 2
        expected.setdefault("scientific_context_id", None)
        self.assertEqual(deep_thaw(target.payload), expected)
        self.assertNotEqual(second["command_id"], first["command_id"])
        after = self._tables()
        self.assertEqual(cold.transition_model_policy_from_owner(**first_args), first)
        with self.assertRaises((StaleCommandError, MissionHostStoreCutStaleError)):
            cold.verify_model_policy_transition_from_owner(**first_args)
        self.assertEqual(self._tables(), after)
        for name, rows in original.items():
            if name.startswith(("context_", "strategy_", "branch_", "candidate_", "evidence_", "raw_capture",
                                "capture_", "session_", "executive_epoch", "mission_organization")):
                self.assertEqual(after[name], rows, name)
        self.assertEqual(len(after["writer_epoch"]), len(original["writer_epoch"]) + 2)
        self.assertEqual(self.store.get_revision(self.mission.reference), self.mission)
        self.assertIsNone(self.store.read_active_executive_epoch(self.h.mission_id))
        self.assertIsNone(self.store.read_metadata()["current_writer_epoch"])
        raw = read_raw_capture_artifact(self.store, cas=cold._cas, mission_id=self.h.mission_id,
                                        capture_id=self.capture_id, artifact_ordinal=0)
        self.assertEqual(raw.content_bytes, b"An exact retained calculation and its unresolved qualification.\n")
        self.store.verify_integrity()

    def test_model_only_request_after_explicit_helpers_keeps_helper_policy_and_v1_reply(self):
        selected = self._arguments(self.mission.payload["execution_policy"]["model"])
        selected["target_selection"]["helper_reasoning_effort"] = "max"
        self.interface.transition_model_policy_from_owner(**selected)
        later = self._arguments("fixture-next-model-preserving-helpers")
        result = self.interface.transition_model_policy_from_owner(**later)
        self.assertEqual(result["schema_version"],
                         "mathematical_research.mission_model_policy_transition_result.v1")
        policy = self.store.get_head(self.mission.reference.object_id).payload["execution_policy"]
        self.assertEqual(policy["schema_version"], 3)
        self.assertEqual(policy["helper_reasoning_effort"], "max")
        self.assertEqual(policy["reasoning_effort"], "ultra")
        self.assertEqual(policy["model"], later["target_selection"]["model"])
        self.assertTrue(self.interface.verify_model_policy_transition_from_owner(**later)["current_target_verified"])
        self.store.verify_integrity()

    def test_verify_is_read_only_and_rejects_missing_or_later_writer(self):
        before = self._tables()
        with self.assertRaises(StaleCommandError):
            self.interface.verify_model_policy_transition_from_owner(**self.arguments)
        self.assertEqual(self._tables(), before)
        result = self._transition()
        committed = self._tables()
        with mock.patch.object(self.store, "_claim_writer_in_transaction", side_effect=AssertionError("verify claimed a writer")):
            verified = self.interface.verify_model_policy_transition_from_owner(**self.arguments)
        self.assertTrue(verified["current_target_verified"])
        self.assertEqual(verified["committed_store_cut"], result["committed_store_cut"])
        self.assertEqual(self._tables(), committed)
        self._interface().admit_participant_runtime()
        active = self._tables()
        with self.assertRaises(StaleWriterError):
            self.interface.verify_model_policy_transition_from_owner(**self.arguments)
        self.assertEqual(self._tables(), active)
        self._release()
        released = self._tables()
        with self.assertRaises(StaleWriterError):
            self.interface.verify_model_policy_transition_from_owner(**self.arguments)
        self.assertEqual(self._tables(), released)
        self.assertTrue(self._transition()["replayed"])
        self.assertEqual(self._tables(), released)

    def test_stale_or_unselected_semantics_never_claim_a_writer(self):
        bad = (
            {"expected_mission_payload_sha256": "f" * 64},
            {"expected_canonical_authority_digest": "f" * 64},
            {"expected_store_cut": {**self._cut(), "project_commit": self._cut()["project_commit"] + 1}},
            {"target_selection": {"model": "fixture-qualified-next-model", "reasoning_effort": "high"}},
            {"target_selection": {"model": self.mission.payload["execution_policy"]["model"], "reasoning_effort": "ultra"}},
            {"target_selection": {**self.arguments["target_selection"], "provider": "other"}},
        )
        for override in bad:
            with self.subTest(override=override):
                before = self._tables()
                with self.assertRaises((ValueError, StaleCommandError, StaleWriterError, WorkspaceIntegrityError)):
                    self._transition(**override)
                self.assertEqual(self._tables(), before)

    def test_foreign_principal_and_active_writer_are_rejected(self):
        before = self._tables()
        with mock.patch("research_core.workspace_store.stable_principal_owner_binding", return_value="os-principal:foreign"):
            with self.assertRaises(StaleWriterError):
                self._transition()
        self.assertEqual(self._tables(), before)
        self._interface().admit_participant_runtime()
        active = self._tables()
        with self.assertRaises(StaleWriterError):
            self._transition()
        self.assertEqual(self._tables(), active)
        self._release()

    def test_release_failure_rolls_back_and_lost_ack_replays_one_claim(self):
        before = self._tables()
        with mock.patch.object(self.store, "_release_writer_in_transaction", side_effect=RuntimeError("release interruption")):
            with self.assertRaisesRegex(RuntimeError, "release interruption"):
                self._transition()
        self.assertEqual(self._tables(), before)
        with mock.patch.object(self.store, "_after_commit", side_effect=RuntimeError("lost acknowledgement")):
            with self.assertRaises(CommittedCommandAcknowledgementError):
                self._transition()
        committed = self._tables()
        self.assertIsNone(self.store.read_metadata()["current_writer_epoch"])
        self.assertTrue(self._transition()["replayed"])
        verified = self.interface.verify_model_policy_transition_from_owner(**self.arguments)
        self.assertTrue(verified["current_target_verified"])
        self.assertEqual(self._tables(), committed)

    def test_changed_request_cannot_reuse_original_command(self):
        arguments = self.interface._model_policy_transition_arguments(**self.arguments)
        self.store.transition_mission_model_policy(**arguments, actor="fixture-owner")
        before = self._tables()
        with self.assertRaises(CommandConflictError):
            self.store.transition_mission_model_policy(**{**arguments,
                "target_selection": {"model": "fixture-different-selection", "reasoning_effort": "ultra"}}, actor="fixture-owner")
        self.assertEqual(self._tables(), before)


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class ModelPolicyLegacyEpochExclusionTests(unittest.TestCase):
    def test_actual_unreconciled_epoch_blocks_stopped_policy_change(self):
        helper = Schema13NativeTransitionTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        _native, fixture, _introduced = helper._fixture()
        metadata = fixture.store.read_metadata()
        owner = stable_principal_owner_binding(attest_current_principal())
        lease = fixture.store.claim_writer(owner=owner, creation_basis="model-switch legacy stopped fixture",
            expected_project_commit=metadata["current_project_commit"], expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        fixture.store.release_writer(lease, expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"], expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        interface = MissionInterface.open(fixture.store.paths.root, expected_project_id=fixture.store.project_id,
                                         expected_mission_id=fixture.mission_id)
        mission = fixture.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, fixture.mission_id))
        with self.assertRaisesRegex(StaleCommandError, "authorized or bound"):
            interface.transition_model_policy_from_owner(expected_mission_revision=mission.reference.revision,
                expected_mission_payload_sha256=mission.payload_digest,
                expected_canonical_authority_digest=metadata["canonical_authority_digest"],
                expected_store_cut={"project_commit": metadata["current_project_commit"], "current_root_digest": metadata["current_root_digest"],
                    "transition_head_digest": metadata["transition_head_digest"], "canonical_authority_digest": metadata["canonical_authority_digest"]},
                target_selection={"model": "fixture-qualified-next-model", "reasoning_effort": "ultra"})
        self.assertIsNone(fixture.store.read_metadata()["current_writer_epoch"])
        self.assertEqual(fixture.store.read_metadata()["current_project_commit"], metadata["current_project_commit"])


if __name__ == "__main__":
    unittest.main()
