"""The end-stage assignment cannot become a continuing research role."""
from __future__ import annotations

import unittest

from test_mission_organization import OrganizationHarness, effect
from research_core.mission_organization import (
    OrganizationError, authorize_closeout, authorize_scientific_effect, authorize_communication, authorize_execution_control,
    closeout_admitted_result_digest, closeout_assignment_id, derive_organization_operation,
    organization_document_digest,
)
from research_core.research_model import deep_thaw


class CloseoutAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.h = OrganizationHarness()
        self.role1 = self.h.bootstrap()
        # Pure owner receives an already-authenticated Store fact. Real Decision,
        # canonical rebind and principal custody are exercised by Store fixtures.
        self.admitted = {"target": "riemann_hypothesis", "disposition": "proved",
            "theorem_or_counterexample_claim": "Synthetic exact target claim",
            "candidate_ref": {"candidate_id": "candidate.fixture"},
            "admission_decision_ref": {"decision_id": "decision.fixture", "digest_sha256": "a" * 64}}

    def apply(self, operation, value, binding=None, *, admitted=True, host=True):
        self.h.serial += 1
        change = derive_organization_operation(self.h.state,
            {"operation_id": f"closeout.{self.h.serial}", "operation": operation, "input": value},
            binding, host, admitted_result=self.admitted if admitted else None)
        for write in change.writes:
            self.h.records[(write.record_kind, write.record_id)] = {
                "revision": 1 if write.expected_revision is None else write.expected_revision + 1,
                "payload_digest": organization_document_digest(write.document), "document": write.document}
        return deep_thaw(change.result)

    def establish(self):
        return self.apply("establish_closeout", {"participant_id": "p.closeout", "launch_id": "l.closeout",
            "admitted_result_digest": closeout_admitted_result_digest(self.admitted)})

    def materialize(self):
        self.establish()
        self.apply("authorize_dispatch", {"launch_id": "l.closeout", **self.h.expected("launch", "l.closeout"), "dispatch_id": "dispatch.closeout"})
        binding = {"participant_id": "p.closeout", "execution_id": "execution.closeout", "native_thread_id": "native.closeout"}
        self.apply("bind_materialization", {"launch_id": "l.closeout", "dispatch_id": "dispatch.closeout",
            **{key: binding[key] for key in ("execution_id", "native_thread_id")}})
        self.apply("report_execution", {**binding, "execution_state": "running"})
        return binding

    def test_exact_assignment_does_not_replace_role1_or_start_native_execution(self):
        old = self.h.state.read("responsibility", self.h.mission_id + ".role1")
        result = self.establish()
        self.assertEqual(old, self.h.state.read("responsibility", self.h.mission_id + ".role1"))
        self.assertEqual(result["assignment_id"], closeout_assignment_id(self.h.mission_id, self.admitted))
        assignment = self.h.state.read("assignment", result["assignment_id"])["document"]
        self.assertFalse(assignment["routine_succession"])
        self.assertIsNone(assignment["parent_assignment_id"])
        self.assertIn("Native subagents remain available within this assignment", assignment["instructions"])
        self.assertIn("the parent's existing permissions", assignment["instructions"])
        self.assertIn("The parent retains responsibility for the integrated result", assignment["instructions"])
        self.assertIn("No further ordinary research, independent assignments, succession", assignment["instructions"])
        self.assertEqual(result["execution_state"], "not_started")
        self.assertEqual(self.h.state.read("participant", "p.closeout")["document"]["status"], "pending")
        with self.assertRaises(OrganizationError):
            self.establish()

    def test_missing_wrong_or_model_supplied_result_cannot_establish_closeout(self):
        value = {"participant_id": "p.closeout", "launch_id": "l.closeout",
            "admitted_result_digest": closeout_admitted_result_digest(self.admitted)}
        for options, selected in (({"admitted": False}, value), ({}, {**value, "admitted_result_digest": "0" * 64}),
                ({"binding": self.role1, "host": False}, value), ({}, {**value, "admitted_result": self.admitted})):
            with self.subTest(options=options, selected=selected), self.assertRaises(OrganizationError):
                self.apply("establish_closeout", selected, **options)

    def test_only_exact_native_assignee_can_author_final_strategy(self):
        binding = self.materialize()
        payload = {**effect("strategy", "strategy.mission"), "mission_continuation": "closeout"}
        facts = authorize_scientific_effect(self.h.state, binding, "commit_strategy_revision", payload, admitted_result=self.admitted)
        self.assertEqual(facts["role"], "closeout")
        for actor in (self.role1, {**binding, "native_thread_id": "different"}):
            with self.assertRaises(OrganizationError):
                authorize_closeout(self.h.state, actor, self.admitted)
        for result in (None, {**self.admitted, "disposition": "disproved"}):
            with self.assertRaises(OrganizationError):
                authorize_scientific_effect(self.h.state, binding, "commit_strategy_revision", payload, admitted_result=result)

    def test_closeout_cannot_continue_contribute_or_bundle_other_effects(self):
        binding = self.materialize()
        cases = [("commit_strategy_revision", {**effect("strategy", "s"), "mission_continuation": "continue"}),
                 ("commit_candidate_revision", effect("candidate", "c", creation=True)),
                 ("commit_formal_session_revision", {}),
                 ("commit_complete_claim_admission_decision", {}),
                 ("commit_strategy_revision", {"mission_continuation": "closeout", "organization_effects":
                    effect("strategy", "s")["organization_effects"] + effect("evidence", "e", creation=True)["organization_effects"]})]
        for command, payload in cases:
            with self.subTest(command=command, payload=payload), self.assertRaises(OrganizationError):
                authorize_scientific_effect(self.h.state, binding, command, payload, admitted_result=self.admitted)

    def test_no_ordinary_dispatch_or_implicit_closeout_without_current_result(self):
        self.h.assignment(self.role1, responsibility_id=self.h.mission_id + ".role1", materialize=False)
        with self.assertRaises(OrganizationError):
            self.apply("authorize_dispatch", {"launch_id": "l.assignment.a", **self.h.expected("launch", "l.assignment.a"), "dispatch_id": "ordinary"})
        self.establish()
        with self.assertRaises(OrganizationError):
            self.apply("authorize_dispatch", {"launch_id": "l.closeout", **self.h.expected("launch", "l.closeout"), "dispatch_id": "closeout"}, admitted=False)

    def test_closeout_cannot_be_delegated_or_succeeded(self):
        with self.assertRaises(OrganizationError):
            self.h.assignment(self.role1, responsibility_id=self.h.mission_id + ".role1", role="closeout", materialize=False)
        binding = self.materialize()
        identity = closeout_assignment_id(self.h.mission_id, self.admitted)
        value = {"target_kind": "assignment", "target_id": identity, **self.h.expected("assignment", identity),
                 "participant_id": "p.next", "launch_id": "l.next"}
        for actor in (self.role1, binding):
            with self.assertRaises(OrganizationError):
                self.apply("prepare_successor", value, actor, host=False)

    def test_unprojected_private_calls_cannot_gain_input_or_attention_control(self):
        binding = self.materialize()
        for effect in ("communicate", "attention"):
            with self.subTest(effect=effect), self.assertRaises(OrganizationError):
                authorize_communication(self.h.state, binding, "participant", "p.closeout", effect)
        for action in ("write", "interrupt", "terminate"):
            with self.subTest(action=action), self.assertRaises(OrganizationError):
                authorize_execution_control(self.h.state, binding, "p.closeout", action)
        self.assertEqual(authorize_execution_control(self.h.state, binding, "p.closeout", "readOperation")["role"], "closeout")


if __name__ == "__main__":
    unittest.main()
