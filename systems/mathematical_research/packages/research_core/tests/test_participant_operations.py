"""Focused original-invocation tests; actual Store authority tests live with Store.

These exercise the failure boundary before mutable preparation and exact
multi-effect identity/projection. They do not claim a synthetic receipt is
evidence of a real database commit.
"""
from concurrent.futures import ThreadPoolExecutor
import unittest

from research_core.participant_operations import (
    OriginalParticipantOperationAlreadyEffective,
    bind_participant_effect,
    execute_original_participant_operation,
    participant_command_id,
    participant_operation_scope,
    recover_participant_effects,
    select_participant_operation_unit,
)
from research_core.research_model import deep_thaw


MISSION = "mission-test"
BINDING = {"participant_id": "researcher-a", "execution_id": "execution-a", "native_thread_id": "thread-a"}
AUTHORITY = {"mission_id": MISSION, "binding": BINDING}
REQUEST = {"operation": "interpret_material", "input": {"evidence_id": "evidence:one"}}


def effect_entry(command_id, receipt, commit=41):
    return {"command_id": command_id, "project_commit": commit,
            "participant_operation": deep_thaw(receipt),
            "original_command_result": {"original": True, "project_commit": commit}}


class _OriginalStore:
    def __init__(self, original):
        self.original = original
        self.reads = []

    def read_mission_participant_operation(self, **selection):
        self.reads.append(selection)
        return self.original


class ParticipantOperationTests(unittest.TestCase):
    def _recorded(self, request=REQUEST, binding=BINDING):
        with participant_operation_scope(mission_id=MISSION, operation_id="original", binding=binding,
                                         request=request):
            identity, receipt = bind_participant_effect(command_id="evidence:one", command_kind="commit_evidence_revision",
                                                        participant_authority={"mission_id": MISSION, "binding": binding})
        return recover_participant_effects(mission_id=MISSION, operation_id="original",
                                           authenticated_effects=[effect_entry(identity, receipt)])

    def test_recovery_prevents_reauthoring_against_changed_heads(self):
        store = _OriginalStore(self._recorded())
        prepared = []
        with self.assertRaises(OriginalParticipantOperationAlreadyEffective) as raised:
            execute_original_participant_operation(store=store, mission_id=MISSION,
                operation_id="original", binding=BINDING, request=REQUEST,
                execute=lambda: prepared.append("resolved a newer current head"))
        self.assertEqual(prepared, [])
        self.assertEqual(raised.exception.recovery["effects"][0]["project_commit"], 41)
        self.assertIsNone(raised.exception.recovery["complete_semantic_response"])

    def test_committed_operation_identity_cannot_be_reused_for_changed_request_or_author(self):
        store = _OriginalStore(self._recorded())
        for binding, request in (
            (BINDING, {"operation": "interpret_material", "input": {"evidence_id": "evidence:other"}}),
            ({**BINDING, "participant_id": "successor"}, REQUEST),
        ):
            with self.subTest(binding=binding, request=request), self.assertRaisesRegex(ValueError, "different original"):
                execute_original_participant_operation(store=store, mission_id=MISSION,
                    operation_id="original", binding=binding, request=request,
                    execute=lambda: self.fail("must not prepare a new effect"))

    def test_independent_custody_and_atomic_pair_retain_distinct_effects(self):
        request = {"operation": "interpret_material", "input": {
            "evidence_id": "evidence:one", "scientific_continuation": {"updates": []}}}
        with participant_operation_scope(mission_id=MISSION, operation_id="original", binding=BINDING,
                                         request=request):
            capture_id, capture = bind_participant_effect(command_id="raw-capture:one", command_kind="commit_raw_capture",
                                                          participant_authority=AUTHORITY)
            pre_read_id = participant_command_id("scientific-publication:pair")
            pair_id, pair = bind_participant_effect(command_id=pre_read_id, command_kind="commit_scientific_context_publication",
                                                    participant_authority=AUTHORITY)
            self.assertEqual(pre_read_id, pair_id)
            self.assertEqual(participant_command_id(pair_id), pair_id)
        self.assertNotEqual(capture_id, pair_id)
        self.assertFalse(capture["atomic_owner_effect"])
        self.assertTrue(pair["atomic_owner_effect"])
        # A failed later pair contributes no synthetic Evidence or Context
        # success. Only independent custody is retained in this recovery.
        recovered = recover_participant_effects(mission_id=MISSION, operation_id="original",
            authenticated_effects=[effect_entry(capture_id, capture)])
        self.assertEqual(len(recovered["effects"]), 1)
        self.assertEqual(recovered["effects"][0]["participant_operation"]["command_kind"], "commit_raw_capture")
        self.assertFalse(recovered["may_reexecute_original_request"])

    def test_missing_synthesis_siblings_remain_unknown_not_claimed_rejected_or_unattempted(self):
        request = {"operation": "synthesize", "input": {"consequences": [
            {"kind": "evidence"}, {"kind": "candidate"},
            {"kind": "evidence", "scientific_continuation": {"updates": []}},
        ]}}
        with participant_operation_scope(mission_id=MISSION, operation_id="original", binding=BINDING,
                                         request=request):
            select_participant_operation_unit("consequence/0")
            identity, receipt = bind_participant_effect(command_id="synthesis:0", command_kind="commit_evidence_revision",
                                                        participant_authority=AUTHORITY)
        recovered = recover_participant_effects(mission_id=MISSION, operation_id="original",
            authenticated_effects=[effect_entry(identity, receipt)])
        self.assertEqual(recovered["units"][0]["disposition"], "committed_effects_recorded")
        self.assertEqual(recovered["units"][1]["disposition"], "no_committed_effect_recorded")
        self.assertTrue(recovered["units"][2]["atomic_scientific_publication"])
        self.assertIn("unknown", recovered["unrecorded_effect_disposition"])

    def test_active_scope_cannot_drop_or_substitute_effect_authority(self):
        with participant_operation_scope(mission_id=MISSION, operation_id="original", binding=BINDING, request=REQUEST):
            for authority in (None, {"mission_id": MISSION, "binding": {**BINDING, "native_thread_id": "other"}}):
                with self.subTest(authority=authority), self.assertRaises(ValueError):
                    bind_participant_effect(command_id="evidence:one", command_kind="commit_evidence_revision",
                                            participant_authority=authority)

    def test_scope_is_cleared_after_error_and_old_owner_ids_remain_unchanged_outside_it(self):
        with self.assertRaisesRegex(RuntimeError, "deliberate"):
            with participant_operation_scope(mission_id=MISSION, operation_id="original", binding=BINDING, request=REQUEST):
                self.assertNotEqual(participant_command_id("legacy-publication"), "legacy-publication")
                raise RuntimeError("deliberate")
        self.assertEqual(participant_command_id("legacy-publication"), "legacy-publication")
        self.assertEqual(bind_participant_effect(command_id="legacy", command_kind="commit_evidence_revision",
                                                 participant_authority=None), ("legacy", None))

    def test_independent_invocations_have_isolated_effect_context(self):
        def prepare(operation_id):
            with participant_operation_scope(mission_id=MISSION, operation_id=operation_id,
                                             binding=BINDING, request=REQUEST):
                return bind_participant_effect(command_id="same-owner-effect", command_kind="commit_evidence_revision",
                                               participant_authority=AUTHORITY)
        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = tuple(workers.map(prepare, ("first", "second")))
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[1]["effect_ordinal"], second[1]["effect_ordinal"])
        self.assertEqual(first[1]["operation_id"], "first")
        self.assertEqual(second[1]["operation_id"], "second")

    def test_corrupted_or_cross_operation_receipts_cannot_be_promoted_to_recovery(self):
        original = deep_thaw(self._recorded())
        first = original["effects"][0]
        for changed in (
            {**first, "command_id": "unrelated"},
            {**first, "participant_operation": {**first["participant_operation"], "operation_id": "other"}},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                recover_participant_effects(mission_id=MISSION, operation_id="original", authenticated_effects=[changed])

    def test_no_committed_effects_is_not_a_failed_operation_or_retry_instruction(self):
        original = recover_participant_effects(mission_id=MISSION, operation_id="original", authenticated_effects=[])
        self.assertEqual(original["state"], "no_committed_effects")
        self.assertFalse(original["may_reexecute_original_request"])
        self.assertIsNone(original["complete_semantic_response"])
        store = _OriginalStore(original)
        # Only the original dispatch authorized by Host reaches this entrypoint;
        # absence itself never initiates dispatch or recovery repetition.
        self.assertEqual(execute_original_participant_operation(store=store, mission_id=MISSION,
            operation_id="original", binding=BINDING, request=REQUEST, execute=lambda: "authorized first dispatch"),
            "authorized first dispatch")


if __name__ == "__main__":
    unittest.main()
