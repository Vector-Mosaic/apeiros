"""Owner cases and indexed delegation scope. Persistence and replay have separate Store tests."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import mission_organization  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_organization import (  # noqa: E402
    OrganizationError, OrganizationState, authorize_communication, authorize_execution_control, authorize_inspection,
    authorize_participant, authorize_participant_custody,
    authorize_scientific_effect, derive_organization_operation,
    bootstrap_context_scopes, derive_context_entrustment,
    organization_document_digest, organization_operation_optional_inputs, organization_usage,
    personal_message_disposition, role1_responsibility_id,
)
from research_core.research_model import deep_thaw  # noqa: E402


class CompleteOrganizationRecords(dict):
    def assignment_subtree_candidates(self, *, assignment_id, responsibility_id):
        # This fixture owns the entire graph. The domain checks actual ancestry.
        return tuple(identity for kind, identity in self if kind == "assignment")


class OrganizationHarness:
    def __init__(self):
        self.records = CompleteOrganizationRecords()
        self.serial = 0
        self.mission_id = "mission.organization-test"

    @property
    def state(self):
        return OrganizationState(self.mission_id, self.records)

    def expected(self, kind, identity):
        item = self.state.read(kind, identity)
        return {"expected_revision": item["revision"], "expected_payload_digest": item["payload_digest"]}

    def apply(self, operation, value, binding=None, *, host=False):
        self.serial += 1
        request = {"operation_id": f"operation.{self.serial}", "operation": operation, "input": value}
        change = derive_organization_operation(self.state, request, binding, host)
        for write in change.writes:
            prior = self.records.get((write.record_kind, write.record_id))
            assert write.expected_revision == (None if prior is None else prior["revision"])
            assert write.expected_payload_digest == (None if prior is None else prior["payload_digest"])
        for write in change.writes:
            self.records[(write.record_kind, write.record_id)] = {
                "revision": 1 if write.expected_revision is None else write.expected_revision + 1,
                "payload_digest": organization_document_digest(write.document),
                "document": write.document,
            }
        return deep_thaw(change.result)

    def materialize(self, launch_id):
        dispatch = f"dispatch.{launch_id}"
        self.apply("authorize_dispatch", {"launch_id": launch_id, **self.expected("launch", launch_id), "dispatch_id": dispatch}, host=True)
        result = self.apply("bind_materialization", {
            "launch_id": launch_id, "dispatch_id": dispatch,
            "execution_id": f"execution.{launch_id}", "native_thread_id": f"native.{launch_id}",
        }, host=True)
        binding = {key: result[key] for key in ("participant_id", "execution_id", "native_thread_id")}
        self.apply("report_execution", {**binding, "execution_state": "running"}, host=True)
        return binding

    def bootstrap(self, scopes=()):
        self.apply("bootstrap", {"participant_id": "p.role1", "launch_id": "l.role1", "mandate": "Resolve RH through sustained scientific work.", "maintenance_scopes": list(scopes)}, host=True)
        return self.materialize("l.role1")

    def investigation(self, role1, identity="investigation.a", scopes=()):
        self.apply("establish_investigation", {
            "investigation_id": identity, "mandate": "Investigate a mathematical obstruction.",
            "participant_id": "p." + identity, "launch_id": "l." + identity,
            "maintenance_scopes": list(scopes), "routine_succession": True,
        }, role1)
        return self.materialize("l." + identity)

    def assignment(self, actor, responsibility_id="investigation.a", identity="assignment.a", *, parent=None, role="researcher", formal_scope=None, materialize=True):
        value = {
            "assignment_id": identity, "responsibility_id": responsibility_id,
            "parent_assignment_id": parent, "role": role, "instructions": "Examine the stated question and preserve the actual result.",
            "participant_id": "p." + identity, "launch_id": "l." + identity, "routine_succession": True,
        }
        if formal_scope is not None:
            value["formal_scope"] = formal_scope
        self.apply("assign_work", value, actor)
        return self.materialize("l." + identity) if materialize else value

    def successor(self, actor, kind, identity, suffix="next", *, transfer=True):
        old_holder = self.state.read(kind, identity)["document"]["current_holder_participant_id"]
        self.apply("prepare_successor", {
            "target_kind": kind, "target_id": identity, **self.expected(kind, identity),
            "participant_id": "p." + suffix, "launch_id": "l." + suffix,
        }, actor)
        successor = self.materialize("l." + suffix)
        if transfer:
            self.apply("transfer_responsibility", {
                "target_kind": kind, "target_id": identity, **self.expected(kind, identity),
                "expected_holder_participant_id": old_holder, "successor_participant_id": successor["participant_id"],
            }, actor)
        return successor

    def change_state(self, actor, kind, identity, state):
        return self.apply("set_work_state", {"target_kind": kind, "target_id": identity,
                          **self.expected(kind, identity), "state": state, "reason": "Consequential revised direction."}, actor)


def effect(kind, identity, *, creation=False, treatments=None):
    return {"organization_effects": [{"owner_kind": kind, "owner_id": identity,
            "treatment_ids": treatments, "creation": creation}]}


def first_investigation(identity):
    return {"investigation_id": identity, "mandate": "Form your own account of what prevents a solution.",
            "maintenance_scopes": [], "participant_id": "p." + identity, "launch_id": "l." + identity,
            "routine_succession": True, "initial_context": "formulate_first"}


def first_researcher(identity, responsibility_id="investigation.a"):
    return {"assignment_id": identity, "responsibility_id": responsibility_id, "parent_assignment_id": None,
            "role": "researcher", "instructions": "Decide which mathematical question to pursue.",
            "participant_id": "p." + identity, "launch_id": "l." + identity,
            "routine_succession": True, "initial_context": "formulate_first"}


def context_shape(mission_id, identity, treatments=(), version=3):
    document = {"schema_version": version, "kind": "first_class_context", "mission_id": mission_id, "context_id": identity}
    if version == 3:
        document["treatments"] = {key: {} for key in treatments}
    return document


def apply_entrustment(harness, change):
    for write in change.writes:
        prior = harness.state.read(write.record_kind, write.record_id)
        assert write.expected_revision == prior["revision"]
        harness.records[(write.record_kind, write.record_id)] = {
            "revision": prior["revision"] + 1, "payload_digest": organization_document_digest(write.document), "document": write.document,
        }


class MissionOrganizationTests(unittest.TestCase):
    def setUp(self):
        self.h = OrganizationHarness()
        self.role1 = self.h.bootstrap()
        self.executive = self.h.investigation(self.role1)

    def denied(self, callable_, code=None):
        with self.assertRaises(OrganizationError) as caught:
            callable_()
        if code:
            self.assertEqual(code, caught.exception.code)

    def test_actual_native_identity_not_claimed_role_authorizes(self):
        forged = {**self.executive, "native_thread_id": self.role1["native_thread_id"]}
        self.denied(lambda: authorize_participant(self.h.state, forged), "mission_participant_binding_mismatch")
        self.denied(lambda: authorize_participant(self.h.state, {**self.executive, "role": "role1"}), "mission_organization_invalid")

    def test_bootstrap_uses_current_mission_and_protects_independent_mandates(self):
        from research_core.mission_organization import ROLE1_MISSION_MANDATE, organization_operation_inputs
        fresh = OrganizationHarness()
        fresh.apply("bootstrap", {"participant_id": "p", "launch_id": "l", "maintenance_scopes": []}, host=True)
        identity = role1_responsibility_id(fresh.mission_id)
        self.assertEqual(fresh.state.read("responsibility", identity)["document"]["mandate"], ROLE1_MISSION_MANDATE)
        self.assertNotIn("reconcile_role1_mandate", organization_operation_inputs(participant=True))
        expected = self.h.expected("responsibility", identity)
        self.denied(lambda: self.h.apply("reconcile_role1_mandate", expected, self.role1),
                    "mission_organization_permission_denied")
        self.denied(lambda: self.h.apply("reconcile_role1_mandate", expected, host=True),
                    "mission_organization_conflict")

    def test_native_creation_does_not_claim_goal_running(self):
        value = self.h.assignment(self.executive, materialize=False)
        self.h.apply("authorize_dispatch", {"launch_id": value["launch_id"], **self.h.expected("launch", value["launch_id"]), "dispatch_id": "d"}, host=True)
        result = self.h.apply("bind_materialization", {"launch_id": value["launch_id"], "dispatch_id": "d", "execution_id": "e", "native_thread_id": "t"}, host=True)
        self.assertEqual("continue", result["disposition"])
        self.assertEqual("not_started", self.h.state.read("participant", value["participant_id"])["document"]["execution_state"])

    def test_unmaterialized_holder_has_no_native_authority(self):
        value = self.h.assignment(self.executive, materialize=False)
        self.denied(lambda: authorize_participant(self.h.state, {"participant_id": value["participant_id"], "execution_id": "invented", "native_thread_id": "invented"}))

    def test_separate_investigations_do_not_share_direction_authority(self):
        other = self.h.investigation(self.role1, "investigation.b")
        self.denied(lambda: self.h.assignment(other, identity="assignment.cross"), "mission_organization_permission_denied")
        self.h.assignment(other, responsibility_id="investigation.b", identity="assignment.b")
        self.denied(lambda: authorize_inspection(self.h.state, self.executive, "responsibility", "investigation.b"))
        self.assertEqual("role1", authorize_inspection(self.h.state, self.role1, "responsibility", "investigation.b")["role"])

    def test_initial_context_is_creation_only_and_does_not_change_old_launches(self):
        h = self.h
        for operation, fields in organization_operation_optional_inputs().items():
            if operation in {"assign_work", "establish_investigation"}:
                self.assertTrue({"initial_context", "opening_preview_sha256"} <= set(fields))
                guide = organization_usage(participant=True, for_operation=operation)
                self.assertEqual(guide["initial_context"]["default"], "inherited")
                self.assertEqual(guide["initial_context"]["choices"], ["formulate_first", "inherited"])
            else:
                self.assertFalse({"initial_context", "opening_preview_sha256"}.intersection(fields))
        self.assertEqual(organization_usage(participant=True, for_operation="preview_opening")["required_inputs"],
                         ["operation", "input"])
        self.assertNotIn("preview_opening", organization_usage(participant=True)["operations"])
        old = h.state.read("launch", "l.investigation.a")
        self.assertNotIn("initial_context", old["document"])
        self.assertNotIn("opening_preview_sha256", old["document"])
        self.assertNotEqual(old["payload_digest"], organization_document_digest({**old["document"], "initial_context": "inherited"}))
        self.denied(lambda: organization_document_digest({**h.state.read("launch", "l.role1")["document"],
                                                         "initial_context": "formulate_first"}))
        worker = first_researcher("fresh")
        for bad in (None, True, 1, "first", [], {}):
            with self.subTest(initial_context=bad):
                self.denied(lambda: h.apply("assign_work", {**worker, "initial_context": bad}, self.executive),
                            "mission_organization_invalid")
        for bad in (None, 0, "a" * 63, "A" * 64, "x" * 64):
            with self.subTest(preview=bad):
                self.denied(lambda: h.apply("assign_work", {**worker, "opening_preview_sha256": bad}, self.executive),
                            "mission_organization_invalid")
        result = h.apply("assign_work", {**worker, "initial_context": "inherited"}, self.executive)
        self.assertEqual("inherited", result["initial_context"])
        self.assertEqual("inherited", h.state.read("launch", worker["launch_id"])["document"]["initial_context"])
        h.materialize(worker["launch_id"])
        self.denied(lambda: h.apply("revise_assignment", {"assignment_id": "fresh", **h.expected("assignment", "fresh"),
            "instructions": "Changed", "reason": "Reframe", "initial_context": "formulate_first"}, self.executive))
        self.denied(lambda: h.apply("prepare_successor", {"target_kind": "assignment", "target_id": "fresh",
            **h.expected("assignment", "fresh"), "participant_id": "next", "launch_id": "new",
            "initial_context": "formulate_first"}, self.role1), "mission_organization_invalid")
        h.successor(self.role1, "assignment", "fresh")
        successor = h.state.read("launch", "l.next")["document"]
        self.assertNotIn("initial_context", successor)
        self.denied(lambda: organization_document_digest({**successor, "initial_context": "formulate_first"}))

    def test_initial_context_does_not_defer_existing_duties_or_protected_work(self):
        h = self.h
        scope = {"owner_kind": "context", "owner_id": "context:prior", "treatment_ids": None}
        investigation = {**first_investigation("line.new"), "maintenance_scopes": [scope]}
        self.denied(lambda: h.apply("establish_investigation", investigation, self.role1), "mission_organization_invalid")
        h.assignment(self.executive, identity="parent")
        request = first_researcher("unstarted")
        formal = {"role": "candidate_a1_reviewer",
                  "target": {"kind": "candidate", "identity": "candidate:a", "revision": 1, "payload_sha256": "a" * 64},
                  "context": {"id": "context:review", "revision": 1, "payload_sha256": "b" * 64}}
        for override in ({"role": "helper"}, {"role": "advisory"}, {"parent_assignment_id": "parent"},
                         {"role": formal["role"], "formal_scope": formal}):
            with self.subTest(override=override):
                self.denied(lambda: h.apply("assign_work", {**request, **override}, self.role1),
                            "mission_organization_invalid")
        h.apply("grant_maintenance", {"grant_id": "standing", "grantee_kind": "responsibility",
                "grantee_id": "investigation.a", "scope": scope, "reason": "Carry a correction."}, self.role1)
        self.denied(lambda: h.apply("assign_work", request, self.executive), "mission_organization_invalid")
        self.assertIsNone(h.state.read("participant", request["participant_id"], optional=True))
        h.apply("revoke_maintenance", {"grant_id": "standing", **h.expected("maintenance_grant", "standing"),
                "reason": "The correction was handled elsewhere."}, self.role1)
        h.apply("assign_work", request, self.executive)
        launch = request["launch_id"]
        dispatch = h.apply("authorize_dispatch", {"launch_id": launch, **h.expected("launch", launch),
                           "dispatch_id": "dispatch"}, host=True)
        self.assertEqual(dispatch["initial_context"], "formulate_first")
        h.apply("grant_maintenance", {"grant_id": "late", "grantee_kind": "participant",
                "grantee_id": request["participant_id"], "scope": scope, "reason": "Take up existing work."}, self.role1)
        result = h.apply("bind_materialization", {"launch_id": launch, "dispatch_id": "dispatch",
                         "execution_id": "execution", "native_thread_id": "thread"}, host=True)
        self.assertEqual(result["initial_context"], "inherited")
        self.assertEqual(h.state.read("launch", launch)["document"]["initial_context"], "formulate_first")

    def test_opening_is_bound_to_the_authorized_target_revision_and_original_launch(self):
        h = self.h
        request = {**first_researcher("new"), "opening_preview_sha256": "a" * 64}
        h.apply("assign_work", request, self.executive)
        launch = request["launch_id"]
        self.assertNotIn("initial_context", h.state.read("assignment", "new")["document"])
        self.assertNotIn("initial_context", h.state.read("participant", "p.new")["document"])
        self.denied(lambda: h.apply("assign_work", {**request, "initial_context": "inherited"},
                    self.executive), "mission_organization_conflict")
        h.apply("revise_assignment", {"assignment_id": "new", **h.expected("assignment", "new"),
                "instructions": "Finish a prior proof.", "reason": "Existing obligations."}, self.executive)
        dispatch = h.apply("authorize_dispatch", {"launch_id": launch, **h.expected("launch", launch),
                           "dispatch_id": "dispatch"}, host=True)
        self.assertEqual((dispatch["initial_context"], dispatch["current_target_revision"]), ("inherited", 2))
        self.assertEqual(dispatch["opening_preview_sha256"], request["opening_preview_sha256"])
        result = h.apply("bind_materialization", {"launch_id": launch, "dispatch_id": "dispatch",
                         "execution_id": "execution", "native_thread_id": "thread"}, host=True)
        self.assertEqual(result["initial_context"], "inherited")
        self.assertEqual(h.state.read("launch", launch)["document"]["initial_context"], "formulate_first")

    def test_sibling_leads_can_staff_disagree_and_entrust_without_governing_each_other(self):
        h = self.h
        leads = {}
        for line in ("north", "south"):
            request = first_investigation(line)
            h.apply("establish_investigation", request, self.role1)
            lead = leads[line] = h.materialize(request["launch_id"])
            worker = first_researcher("worker." + line, line)
            h.apply("assign_work", worker, lead)
            h.materialize(worker["launch_id"])
            context = "context." + line
            claim = effect("context", context, creation=True)
            authority = authorize_scientific_effect(h.state, lead, "commit_context_revision", claim)
            self.assertEqual((authority["responsibility_id"], authority["participant_id"]), (line, lead["participant_id"]))
            change = derive_context_entrustment(h.state, lead, [{"context_id": context, "before": None,
                "after": context_shape(h.mission_id, context, ["own-proposal"])}])
            apply_entrustment(h, change)
        for line, other in (("north", "south"), ("south", "north")):
            lead = leads[line]
            for recipient in (leads[other], self.role1):
                authorize_communication(h.state, lead, "participant", recipient["participant_id"])
            self.denied(lambda: h.change_state(lead, "assignment", "worker." + other, "withdrawn"),
                        "mission_organization_permission_denied")
            self.denied(lambda: h.apply("commission_a1_review", {"candidate_id": "c", "revisions": [1]}, lead),
                        "mission_organization_permission_denied")
            self.denied(lambda: authorize_scientific_effect(h.state, lead, "commit_strategy_revision",
                        effect("strategy", "current")), "mission_scientific_permission_denied")
            self.denied(lambda: authorize_scientific_effect(h.state, lead, "commit_scientific_context_publication",
                        effect("context", "context." + other, treatments=["own-proposal"])),
                        "mission_scientific_permission_denied")
        revision = {"investigation_id": "north", **h.expected("responsibility", "north"),
                    "mandate": "Test a particular objection.", "reason": "Competing accounts differ."}
        self.denied(lambda: h.apply("revise_investigation", revision, leads["north"]),
                    "mission_organization_permission_denied")
        h.apply("revise_investigation", revision, self.role1)
        self.denied(lambda: h.apply("revise_investigation", revision, self.role1), "mission_organization_conflict")
        successor = h.successor(self.role1, "responsibility", "north")
        self.assertNotIn("initial_context", h.state.read("launch", "l.next")["document"])
        authorize_scientific_effect(h.state, successor, "commit_scientific_context_publication",
                                    effect("context", "context.north", treatments=["own-proposal"]))
        self.denied(lambda: authorize_scientific_effect(h.state, leads["north"], "commit_scientific_context_publication",
                    effect("context", "context.north", treatments=["own-proposal"])), "mission_participant_inactive")
        self.assertEqual(h.state.read("assignment", "worker.south")["revision"], 1)

    def test_successor_opening_note_belongs_only_to_its_authenticated_launch(self):
        h = self.h
        target = role1_responsibility_id(h.mission_id)
        before = h.expected("responsibility", target)
        request = {"target_kind": "responsibility", "target_id": target, **before,
                   "participant_id": "p.next", "launch_id": "l.next"}
        usage = organization_usage(participant=True, for_operation="prepare_successor")
        self.assertIn("opening_note", usage["optional_inputs"])
        for invalid in (None, "  ", 1):
            with self.subTest(invalid=invalid), self.assertRaises(OrganizationError):
                h.apply("prepare_successor", {**request, "opening_note": invalid}, self.role1)
        note = "Begin with the referee’s open question.\nRead the preserved argument first."
        h.apply("prepare_successor", {**request, "opening_note": note}, self.role1)
        launch = h.state.read("launch", "l.next")
        self.assertEqual(launch["document"]["opening_note"], note)
        self.assertNotEqual(launch["payload_digest"], organization_document_digest({**launch["document"], "opening_note": "different"}))
        h.materialize("l.next")
        self.assertEqual(h.state.read("launch", "l.next")["document"]["opening_note"], note)
        self.assertNotIn("opening_note", h.state.read("participant", "p.next")["document"])
        self.assertEqual(h.expected("responsibility", target), before)
        self.assertNotIn("opening_note", h.state.read("launch", "l.role1")["document"])
        with self.assertRaises(OrganizationError):
            organization_document_digest({**h.state.read("launch", "l.role1")["document"], "opening_note": note})
        h.apply("prepare_successor", {**request, "participant_id": "p.without", "launch_id": "l.without"}, self.role1)
        self.assertNotIn("opening_note", h.state.read("launch", "l.without")["document"])

    def test_preparing_successor_can_inspect_but_not_direct(self):
        successor = self.h.successor(self.role1, "responsibility", "investigation.a", transfer=False)
        self.assertTrue(authorize_inspection(self.h.state, successor, "responsibility", "investigation.a")["preparing"])
        self.denied(lambda: self.h.assignment(successor, identity="assignment.early"), "mission_organization_permission_denied")
        authorize_scientific_effect(self.h.state, successor, "commit_mission_evidence", effect("evidence", "e.preparation", creation=True))

    def test_assignment_and_original_launch_survive_executive_succession(self):
        pending = self.h.assignment(self.executive, materialize=False)
        original = self.h.state.read("assignment", pending["assignment_id"])
        successor = self.h.successor(self.role1, "responsibility", "investigation.a")
        researcher = self.h.materialize(pending["launch_id"])
        self.assertEqual(original, self.h.state.read("assignment", pending["assignment_id"]))
        self.assertTrue(authorize_participant(self.h.state, researcher)["current_holder"])
        self.denied(lambda: self.h.assignment(self.executive, identity="assignment.stale"), "mission_participant_inactive")
        self.h.assignment(successor, identity="assignment.successor")

    def test_retired_original_identity_retains_custody_not_maintenance(self):
        self.h.successor(self.role1, "responsibility", "investigation.a")
        custody = authorize_participant_custody(self.h.state, self.executive)
        self.assertEqual("retired", custody["status"])
        self.denied(lambda: authorize_scientific_effect(self.h.state, self.executive, "commit_mission_evidence", effect("evidence", "e.late", creation=True)))
        self.denied(lambda: authorize_participant_custody(self.h.state, {**self.executive, "execution_id": "replacement"}))

    def test_withdraw_before_dispatch_preserves_unlaunched_original(self):
        pending = self.h.assignment(self.executive, materialize=False)
        self.h.change_state(self.role1, "assignment", pending["assignment_id"], "withdrawn")
        result = self.h.apply("authorize_dispatch", {"launch_id": pending["launch_id"], **self.h.expected("launch", pending["launch_id"]), "dispatch_id": "d"}, host=True)
        self.assertEqual(("withheld", "stop"), (result["disposition"], result["work_disposition"]))
        self.assertEqual("authorized", self.h.state.read("launch", pending["launch_id"])["document"]["state"])

    def test_late_materialization_after_withdraw_is_custodied_and_stopped(self):
        pending = self.h.assignment(self.executive, materialize=False)
        self.h.apply("authorize_dispatch", {"launch_id": pending["launch_id"], **self.h.expected("launch", pending["launch_id"]), "dispatch_id": "d"}, host=True)
        self.h.change_state(self.role1, "assignment", pending["assignment_id"], "withdrawn")
        value = {"launch_id": pending["launch_id"], "dispatch_id": "d", "execution_id": "e", "native_thread_id": "t"}
        result = self.h.apply("bind_materialization", value, host=True)
        self.assertEqual("stop", result["disposition"])
        before = self.h.state.read("launch", pending["launch_id"])
        self.h.apply("bind_materialization", value, host=True)
        self.assertEqual(before, self.h.state.read("launch", pending["launch_id"]))
        self.denied(lambda: self.h.apply("bind_materialization", {**value, "execution_id": "duplicate"}, host=True), "mission_launch_binding_mismatch")

    def test_withdrawal_does_not_claim_physical_execution_stopped(self):
        worker = self.h.assignment(self.executive)
        outcome = self.h.change_state(self.role1, "assignment", "assignment.a", "withdrawn")
        self.assertEqual("not_established", outcome["execution_effect"])
        self.assertEqual("running", self.h.state.read("participant", worker["participant_id"])["document"]["execution_state"])
        self.assertEqual("stop", authorize_participant(self.h.state, worker)["work_disposition"])

    def test_local_redirection_and_temporary_suspension_do_not_grant_retirement(self):
        h = self.h
        worker = h.assignment(self.executive)
        target = {"target_kind": "assignment", "target_id": "assignment.a"}
        original = h.expected("assignment", "assignment.a")
        h.apply("revise_assignment", {"assignment_id": "assignment.a", **original,
                "instructions": "Find another approach.", "reason": "The old argument is exhausted."}, self.executive)
        # A real approval must apply to the current brief, from the current Role1.
        decision = {**target, **original, "state": "completed", "reason": "The original question was answered."}
        self.denied(lambda: h.apply("set_work_state", decision, self.role1), "mission_organization_conflict")
        preparing = h.successor(self.role1, "responsibility", role1_responsibility_id(h.mission_id), transfer=False)
        for disposition in ("continue", "suspend"):
            if disposition == "suspend":
                h.apply("set_work_state", {**target, **h.expected("assignment", "assignment.a"), "state": "suspended",
                        "reason": "Suspend the mandate until the independent check is complete."}, self.executive)
            current = h.expected("assignment", "assignment.a")
            for actor in (worker, self.executive, preparing):
                for state in ("withdrawn", "completed"):
                    self.denied(lambda: h.apply("set_work_state", {**decision, **current, "state": state,
                                "reason": "Role1 approved."}, actor), "mission_organization_permission_denied")
            self.assertEqual(current, h.expected("assignment", "assignment.a"))
            self.assertEqual(disposition, authorize_participant(h.state, worker)["work_disposition"])
        h.change_state(self.executive, "assignment", "assignment.a", "active")
        self.assertEqual("continue", authorize_participant(h.state, worker)["work_disposition"])
        decision.update(h.expected("assignment", "assignment.a"), state="withdrawn",
                        reason="Reviewed the proposed withdrawal and preserved the independent check.")
        h.apply("set_work_state", decision, self.role1)
        record = h.state.read("assignment", "assignment.a")["document"]
        self.assertEqual((self.role1["participant_id"], decision["reason"]),
                         (record["last_direction_by"], record["reason"]))
        self.assertEqual("stop", authorize_participant(h.state, worker)["work_disposition"])
        retired = h.expected("assignment", "assignment.a")
        for state in ("active", "suspended"):
            self.denied(lambda: h.change_state(self.executive, "assignment", "assignment.a", state),
                        "mission_organization_permission_denied")
        self.assertEqual(retired, h.expected("assignment", "assignment.a"))
        h.change_state(self.role1, "assignment", "assignment.a", "active")
        self.assertEqual("continue", authorize_participant(h.state, worker)["work_disposition"])

    def test_stopped_researcher_needs_role1_for_replacement_but_support_remains_local(self):
        h = self.h
        worker = h.assignment(self.executive)
        support = h.assignment(worker, parent="assignment.a", identity="support", role="helper")
        h.apply("report_execution", {**worker, "execution_state": "stopped"}, host=True)
        self.denied(lambda: h.successor(self.executive, "assignment", "assignment.a", transfer=False),
                    "mission_organization_permission_denied")
        successor = h.successor(self.role1, "assignment", "assignment.a")
        self.assertEqual("continue", authorize_participant(h.state, support)["work_disposition"])
        new_support = h.successor(successor, "assignment", "support", suffix="new.support")
        self.assertEqual("retired", authorize_participant_custody(h.state, support)["status"])
        h.change_state(self.executive, "assignment", "support", "completed")
        self.assertEqual("stop", authorize_participant(h.state, new_support)["work_disposition"])
        self.assertEqual("continue", authorize_participant(h.state, successor)["work_disposition"])

    def test_usage_reserves_discontinuation_for_role1_without_changing_assignments(self):
        for operation in ("assign_work", "set_work_state", "prepare_successor",
                          "transfer_responsibility", "transfer_supervision"):
            usage = organization_usage(participant=True, for_operation=operation)
            self.assertIn("Only current Role1", usage["researcher_authority"])
            self.assertIn("redirect", usage["researcher_authority"])
            if operation == "assign_work":
                self.assertIn("require current Role1", usage["routine_succession"]["guidance"])

    def test_exact_bind_reconciliation_after_transfer_reports_current_disposition(self):
        successor = self.h.successor(self.role1, "responsibility", "investigation.a")
        launch = self.h.state.read("launch", "l.next")["document"]
        value = {key: launch[key] for key in ("dispatch_id", "execution_id", "native_thread_id")}
        result = self.h.apply("bind_materialization", {"launch_id": "l.next", **value}, host=True)
        self.assertEqual("continue", result["disposition"])
        self.h.successor(self.role1, "responsibility", "investigation.a", suffix="later")
        result = self.h.apply("bind_materialization", {"launch_id": "l.next", **value}, host=True)
        self.assertEqual("stop", result["disposition"])
        self.assertEqual("retired", authorize_participant_custody(self.h.state, successor)["status"])

    def test_late_initial_materialization_does_not_resurrect_replaced_holder(self):
        pending = self.h.assignment(self.executive, materialize=False)
        self.h.apply("authorize_dispatch", {"launch_id": pending["launch_id"], **self.h.expected("launch", pending["launch_id"]), "dispatch_id": "old-dispatch"}, host=True)
        self.h.successor(self.role1, "assignment", "assignment.a", suffix="replacement")
        result = self.h.apply("bind_materialization", {"launch_id": pending["launch_id"], "dispatch_id": "old-dispatch", "execution_id": "old-execution", "native_thread_id": "old-thread"}, host=True)
        self.assertEqual("stop", result["disposition"])
        self.assertEqual("retired", self.h.state.read("participant", pending["participant_id"])["document"]["status"])

    def test_one_native_thread_cannot_impersonate_two_participants(self):
        pending = self.h.assignment(self.executive, materialize=False)
        self.h.apply("authorize_dispatch", {"launch_id": pending["launch_id"], **self.h.expected("launch", pending["launch_id"]), "dispatch_id": "d"}, host=True)
        self.denied(lambda: self.h.apply("bind_materialization", {"launch_id": pending["launch_id"], "dispatch_id": "d", "execution_id": "another-execution", "native_thread_id": self.executive["native_thread_id"]}, host=True), "mission_launch_binding_mismatch")

    def test_researcher_succession_requires_current_role1_at_both_steps(self):
        h = self.h
        worker = h.assignment(self.executive)
        other = h.investigation(self.role1, "investigation.b")
        self.assertTrue(h.state.read("assignment", "assignment.a")["document"]["routine_succession"])
        for caller in (worker, other, self.executive):
            self.denied(lambda: h.successor(caller, "assignment", "assignment.a", suffix="denied", transfer=False),
                        "mission_organization_permission_denied")
        self.assertIsNone(h.state.read("launch", "l.denied", optional=True))
        successor = h.successor(self.role1, "assignment", "assignment.a", transfer=False)
        transfer = {"target_kind": "assignment", "target_id": "assignment.a", **h.expected("assignment", "assignment.a"),
                    "expected_holder_participant_id": worker["participant_id"],
                    "successor_participant_id": successor["participant_id"]}
        for caller in (worker, other, self.executive, successor):
            self.denied(lambda: h.apply("transfer_responsibility", transfer, caller),
                        "mission_organization_permission_denied")
        self.assertTrue(authorize_participant(h.state, worker)["current_holder"])
        new_lead = h.successor(self.role1, "responsibility", "investigation.a", suffix="new.lead")
        self.denied(lambda: h.apply("transfer_responsibility", transfer, self.executive), "mission_participant_inactive")
        self.denied(lambda: h.apply("transfer_responsibility", transfer, new_lead), "mission_organization_permission_denied")
        new_role1 = h.successor(self.role1, "responsibility", role1_responsibility_id(h.mission_id), suffix="new.role1")
        self.denied(lambda: h.apply("transfer_responsibility", transfer, self.role1), "mission_participant_inactive")
        h.apply("transfer_responsibility", transfer, new_role1)
        self.assertEqual("retired", authorize_participant_custody(h.state, worker)["status"])
        self.assertTrue(authorize_participant(h.state, successor)["current_holder"])

    def test_role1_can_replace_a_stopped_direct_researcher_without_reissuing_work(self):
        h = self.h
        worker = h.assignment(self.role1, responsibility_id=role1_responsibility_id(h.mission_id))
        h.apply("report_execution", {**worker, "execution_state": "stopped"}, host=True)
        before = h.state.read("assignment", "assignment.a")["document"]
        successor = h.successor(self.role1, "assignment", "assignment.a")
        after = h.state.read("assignment", "assignment.a")["document"]
        self.assertEqual("active", after["lifecycle"])
        self.assertEqual(before["instructions"], after["instructions"])
        self.assertEqual(before["holder_generation"] + 1, after["holder_generation"])
        self.assertEqual(successor["participant_id"], after["current_holder_participant_id"])
        self.assertEqual("retired", authorize_participant_custody(h.state, worker)["status"])
        h.change_state(self.role1, "assignment", "assignment.a", "completed")
        self.assertEqual("stop", authorize_participant(h.state, successor)["work_disposition"])

    def test_only_role1_can_end_nested_research_but_parent_keeps_helper_control(self):
        h = self.h
        parent = h.assignment(self.executive)
        child = h.assignment(self.executive, identity="nested", parent="assignment.a")
        helper = h.assignment(parent, identity="support", parent="assignment.a", role="helper")
        for caller in (child, parent, self.executive):
            for state in ("withdrawn", "completed"):
                self.denied(lambda: h.change_state(caller, "assignment", "nested", state),
                            "mission_organization_permission_denied")
        self.assertEqual("continue", authorize_participant(h.state, child)["work_disposition"])
        h.change_state(parent, "assignment", "support", "withdrawn")
        self.assertEqual("stop", authorize_participant(h.state, helper)["work_disposition"])
        h.change_state(self.role1, "assignment", "nested", "completed")
        self.assertEqual("stop", authorize_participant(h.state, child)["work_disposition"])
        self.assertEqual("continue", authorize_participant(h.state, parent)["work_disposition"])

    def test_only_leadership_can_suspend_nested_research_directly_or_through_helpers(self):
        h = self.h
        parent = h.assignment(self.executive)
        branch = h.assignment(parent, identity="branch", parent="assignment.a", role="helper")
        h.assignment(parent, identity="middle", parent="branch", role="helper")
        nested = h.assignment(self.executive, identity="nested", parent="middle")
        support = h.assignment(parent, identity="support", parent="assignment.a", role="helper")
        other = h.investigation(self.role1, "investigation.b")
        for target in ("nested", "middle", "branch"):
            before = h.expected("assignment", target)
            for caller in (parent, other):
                self.denied(lambda: h.change_state(caller, "assignment", target, "suspended"),
                            "mission_organization_permission_denied")
            self.assertEqual(before, h.expected("assignment", target))
        h.change_state(parent, "assignment", "support", "suspended")
        self.assertEqual("suspend", authorize_participant(h.state, support)["work_disposition"])
        self.assertEqual("continue", authorize_participant(h.state, nested)["work_disposition"])
        h.change_state(parent, "assignment", "support", "active")
        self.assertEqual("continue", authorize_participant(h.state, support)["work_disposition"])

        h.change_state(self.executive, "assignment", "nested", "suspended")
        self.assertEqual("suspend", authorize_participant(h.state, nested)["work_disposition"])
        self.assertEqual("continue", authorize_participant(h.state, branch)["work_disposition"])
        self.denied(lambda: h.change_state(parent, "assignment", "nested", "active"),
                    "mission_organization_permission_denied")
        h.change_state(self.role1, "assignment", "nested", "active")
        self.assertEqual("continue", authorize_participant(h.state, nested)["work_disposition"])
        h.change_state(self.role1, "assignment", "branch", "suspended")
        self.assertEqual("suspend", authorize_participant(h.state, nested)["work_disposition"])
        self.denied(lambda: h.change_state(parent, "assignment", "branch", "active"),
                    "mission_organization_permission_denied")
        current = h.successor(self.role1, "responsibility", "investigation.a", suffix="new.lead")
        self.denied(lambda: h.change_state(self.executive, "assignment", "branch", "active"),
                    "mission_participant_inactive")
        h.change_state(current, "assignment", "branch", "active")
        self.assertEqual("continue", authorize_participant(h.state, nested)["work_disposition"])

    def test_only_role1_can_retire_nested_research_through_helper_ancestor(self):
        h = self.h
        parent = h.assignment(self.executive)
        h.assignment(parent, identity="branch", parent="assignment.a", role="helper")
        h.assignment(parent, identity="middle", parent="branch", role="helper")
        nested = h.assignment(self.executive, identity="nested", parent="middle")
        h.change_state(self.executive, "assignment", "nested", "suspended")
        for caller in (parent, self.executive):
            for state in ("withdrawn", "completed"):
                self.denied(lambda: h.change_state(caller, "assignment", "branch", state),
                            "mission_organization_permission_denied")
        self.assertEqual("suspend", authorize_participant(h.state, nested)["work_disposition"])
        h.change_state(self.role1, "assignment", "branch", "withdrawn")
        self.assertEqual("stop", authorize_participant(h.state, nested)["work_disposition"])
        for caller in (parent, self.executive):
            for state in ("active", "suspended"):
                self.denied(lambda: h.change_state(caller, "assignment", "branch", state),
                            "mission_organization_permission_denied")
        h.change_state(self.role1, "assignment", "branch", "active")
        self.assertEqual("suspend", authorize_participant(h.state, nested)["work_disposition"])
        h.change_state(self.executive, "assignment", "nested", "active")
        self.assertEqual("continue", authorize_participant(h.state, nested)["work_disposition"])
        # Once Role1 ends the dependent work directly, closing or reopening
        # its helper ancestor can no longer restore that researcher.
        h.change_state(self.role1, "assignment", "nested", "completed")
        h.change_state(parent, "assignment", "branch", "completed")
        h.change_state(parent, "assignment", "branch", "active")
        self.assertEqual("stop", authorize_participant(h.state, nested)["work_disposition"])

    def test_delegated_retirement_requires_a_complete_subtree_lookup(self):
        h = self.h
        parent = h.assignment(self.executive)
        h.assignment(parent, identity="branch", parent="assignment.a", role="helper")
        partial = dict(h.records)
        h.assignment(self.executive, identity="nested", parent="branch")
        request = {"operation_id": "retire", "operation": "set_work_state", "input": {
            "target_kind": "assignment", "target_id": "branch", **h.expected("assignment", "branch"),
            "state": "completed", "reason": "The delegated work is complete."}}
        state = OrganizationState(h.mission_id, partial)
        self.denied(lambda: derive_organization_operation(state, request, parent), "mission_organization_integrity")
        self.denied(lambda: derive_organization_operation(state, request, self.executive), "mission_organization_integrity")
        request["input"].update(state="suspended", reason="Suspend the delegated work.")
        self.denied(lambda: derive_organization_operation(state, request, parent), "mission_organization_integrity")

    def test_parent_withdrawal_reaches_helper_dispatch(self):
        worker = self.h.assignment(self.executive)
        helper = self.h.assignment(worker, identity="assignment.helper", parent="assignment.a", role="helper", materialize=False)
        self.h.change_state(self.role1, "assignment", "assignment.a", "withdrawn")
        result = self.h.apply("authorize_dispatch", {"launch_id": helper["launch_id"], **self.h.expected("launch", helper["launch_id"]), "dispatch_id": "d"}, host=True)
        self.assertEqual("stop", result["work_disposition"])

    def test_unknown_creation_cannot_become_failed_noncreation(self):
        pending = self.h.assignment(self.executive, materialize=False)
        self.denied(lambda: self.h.apply("report_launch_failure", {
            "launch_id": pending["launch_id"], **self.h.expected("launch", pending["launch_id"]),
            "noncreation_established": False, "failure": "Reply missing.",
        }, host=True), "mission_launch_outcome_unresolved")

    def test_proven_noncreation_can_retry_same_logical_launch_with_fresh_dispatch(self):
        pending = self.h.assignment(self.executive, materialize=False)
        launch_id = pending["launch_id"]
        self.h.apply("authorize_dispatch", {"launch_id": launch_id, **self.h.expected("launch", launch_id), "dispatch_id": "d.original"}, host=True)
        self.h.apply("report_launch_failure", {"launch_id": launch_id, **self.h.expected("launch", launch_id), "noncreation_established": True, "failure": "Native owner established no participant was created."}, host=True)
        self.denied(lambda: self.h.apply("authorize_dispatch", {"launch_id": launch_id, **self.h.expected("launch", launch_id), "dispatch_id": "d.original"}, host=True))
        result = self.h.apply("authorize_dispatch", {"launch_id": launch_id, **self.h.expected("launch", launch_id), "dispatch_id": "d.retry"}, host=True)
        self.assertEqual("dispatch", result["disposition"])
        self.assertEqual(pending["participant_id"], result["participant_id"])

    def test_changed_work_does_not_inherit_failed_launch_retry_authority(self):
        pending = self.h.assignment(self.executive, materialize=False)
        launch_id = pending["launch_id"]
        self.h.apply("report_launch_failure", {"launch_id": launch_id, **self.h.expected("launch", launch_id), "noncreation_established": True, "failure": "No native creation attempted."}, host=True)
        self.h.apply("revise_assignment", {"assignment_id": "assignment.a", **self.h.expected("assignment", "assignment.a"), "instructions": "A different consequential question.", "reason": "New mathematical grounds."}, self.executive)
        self.denied(lambda: self.h.apply("authorize_dispatch", {"launch_id": launch_id, **self.h.expected("launch", launch_id), "dispatch_id": "d.retry"}, host=True), "mission_launch_reauthorization_required")

    def test_store_grant_lookup_does_not_enumerate_organization(self):
        worker = self.h.assignment(self.executive)
        self.h.apply("grant_maintenance", {"grant_id": "grant.a", "grantee_kind": "assignment", "grantee_id": "assignment.a",
            "scope": {"owner_kind": "context", "owner_id": "context:shared", "treatment_ids": ["treatment.a"]}, "reason": "Maintain this treatment."}, self.role1)
        from collections.abc import Mapping

        class IndexedRecords(Mapping):
            def __getitem__(inner, key):
                return self.h.records[key]

            def __len__(inner):
                return len(self.h.records)

            def __iter__(inner):
                raise AssertionError("scientific permission scanned all organization heads")

            def maintenance_grant_ids(inner, **scope):
                self.assertEqual(worker["participant_id"], scope["participant_id"])
                self.assertEqual("assignment.a", scope["assignment_id"])
                return ("grant.a",)

        state = OrganizationState(self.h.mission_id, IndexedRecords())
        authorize_scientific_effect(state, worker, "commit_context_revision", effect("context", "context:shared", treatments=["treatment.a"]))

    def test_revised_assignment_rejects_stale_decision(self):
        self.h.assignment(self.executive)
        expected = self.h.expected("assignment", "assignment.a")
        value = {"assignment_id": "assignment.a", **expected, "instructions": "Investigate the revised question.", "reason": "A finding changed the question."}
        self.h.apply("revise_assignment", value, self.executive)
        self.denied(lambda: self.h.apply("revise_assignment", value, self.executive), "mission_organization_conflict")

    def test_exact_grant_is_found_without_agent_selecting_grant_id(self):
        worker = self.h.assignment(self.executive)
        self.h.apply("grant_maintenance", {"grant_id": "grant.a", "grantee_kind": "assignment", "grantee_id": "assignment.a",
            "scope": {"owner_kind": "context", "owner_id": "context:shared", "treatment_ids": ["treatment.a"]}, "reason": "Maintain this treatment."}, self.role1)
        authorize_scientific_effect(self.h.state, worker, "commit_context_revision", effect("context", "context:shared", treatments=["treatment.a"]))
        self.denied(lambda: authorize_scientific_effect(self.h.state, worker, "commit_context_revision", effect("context", "context:shared")))
        self.denied(lambda: authorize_scientific_effect(self.h.state, worker, "commit_context_revision", effect("context", "context:shared", treatments=["treatment.b"])))
        self.h.successor(self.role1, "responsibility", "investigation.a")
        authorize_scientific_effect(self.h.state, worker, "commit_context_revision", effect("context", "context:shared", treatments=["treatment.a"]))

    def test_personal_grant_not_inherited_by_assignment_successor(self):
        worker = self.h.assignment(self.executive)
        self.h.apply("grant_maintenance", {"grant_id": "grant.personal", "grantee_kind": "participant", "grantee_id": worker["participant_id"],
            "scope": {"owner_kind": "context", "owner_id": "context:private", "treatment_ids": None}, "reason": "Personal maintained scope."}, self.role1)
        successor = self.h.successor(self.role1, "assignment", "assignment.a")
        self.denied(lambda: authorize_scientific_effect(self.h.state, successor, "commit_context_revision", effect("context", "context:private")))

    def test_direct_contribution_does_not_grant_revision_or_strategy(self):
        worker = self.h.assignment(self.executive)
        authorize_scientific_effect(self.h.state, worker, "commit_mission_evidence", effect("evidence", "e.new", creation=True))
        self.denied(lambda: authorize_scientific_effect(self.h.state, worker, "commit_mission_evidence", effect("evidence", "e.new")))
        self.denied(lambda: authorize_scientific_effect(self.h.state, self.executive, "commit_strategy_revision", effect("strategy", "s.current")))
        authorize_scientific_effect(self.h.state, self.role1, "commit_strategy_revision", effect("strategy", "s.current"))

    def test_context_creation_does_not_implicitly_grant_maintenance(self):
        authorize_scientific_effect(self.h.state, self.executive, "commit_context_revision", effect("context", "context:new", creation=True))
        self.denied(lambda: authorize_scientific_effect(self.h.state, self.executive, "commit_context_revision", effect("context", "context:new")))

    def test_created_scientific_account_entrusts_exact_content_across_succession(self):
        after = context_shape(self.h.mission_id, "created-context", ["authored"])
        change = derive_context_entrustment(self.h.state, self.executive, [{"context_id": "created-context", "before": None, "after": after}])
        self.assertEqual(1, len(change.writes))
        old = self.h.state.read("responsibility", "investigation.a")["document"]
        self.assertEqual(old["holder_generation"], change.writes[0].document["holder_generation"])
        self.assertEqual(old["mandate"], change.writes[0].document["mandate"])
        apply_entrustment(self.h, change)
        successor = self.h.successor(self.role1, "responsibility", "investigation.a")
        authorize_scientific_effect(self.h.state, successor, "commit_scientific_context_publication", effect("context_account", "created-context"))
        authorize_scientific_effect(self.h.state, successor, "commit_scientific_context_publication", effect("context", "created-context", treatments=["authored"]))
        self.denied(lambda: authorize_scientific_effect(self.h.state, successor, "commit_scientific_context_publication", effect("context", "created-context", treatments=["someone-elses-treatment"])))
        self.denied(lambda: authorize_scientific_effect(self.h.state, successor, "commit_scientific_context_publication", effect("context_account", "another-context")))

    def test_intrinsic_account_new_treatment_does_not_acquire_existing_shared_section(self):
        initial = context_shape(self.h.mission_id, "c", ["own"])
        apply_entrustment(self.h, derive_context_entrustment(self.h.state, self.executive, [{"context_id": "c", "before": None, "after": initial}]))
        before = context_shape(self.h.mission_id, "c", ["own", "shared-other"])
        after = context_shape(self.h.mission_id, "c", ["own", "shared-other", "new-authored"])
        apply_entrustment(self.h, derive_context_entrustment(self.h.state, self.executive, [{"context_id": "c", "before": before, "after": after}]))
        authorize_scientific_effect(self.h.state, self.executive, "commit_scientific_context_publication", effect("context", "c", treatments=["new-authored"]))
        self.denied(lambda: authorize_scientific_effect(self.h.state, self.executive, "commit_scientific_context_publication", effect("context", "c", treatments=["shared-other"])))

    def test_revocable_account_delegation_does_not_become_intrinsic_ownership(self):
        self.h.apply("grant_maintenance", {"grant_id": "temporary-account", "grantee_kind": "participant", "grantee_id": self.executive["participant_id"],
            "scope": {"owner_kind": "context_account", "owner_id": "c", "treatment_ids": None}, "reason": "Temporary account review."}, self.role1)
        before = context_shape(self.h.mission_id, "c", ["other"])
        after = context_shape(self.h.mission_id, "c", ["other", "new"])
        change = derive_context_entrustment(self.h.state, self.executive, [{"context_id": "c", "before": before, "after": after}])
        self.assertEqual((), change.writes)
        authorize_scientific_effect(self.h.state, self.executive, "commit_scientific_context_publication", effect("context_account", "c"))
        self.denied(lambda: authorize_scientific_effect(self.h.state, self.executive, "commit_scientific_context_publication", effect("context", "c", creation=True, treatments=["new"])))

    def test_bootstrap_scopes_do_not_follow_exposed_contexts(self):
        root = context_shape(self.h.mission_id, "root-context", ["root-treatment"])
        root["exposed_treatments"] = [{"context_id": "other-context", "treatment_id": "outside"}]
        scopes = bootstrap_context_scopes(self.h.mission_id, [root])
        self.assertEqual({"root-context"}, {scope["owner_id"] for scope in scopes})
        self.assertEqual({"context", "context_account"}, {scope["owner_kind"] for scope in scopes})

    def test_legacy_context_creation_entrusts_exact_discrete_owner(self):
        for version in (1, 2):
            identity = f"legacy-{version}"
            after = context_shape(self.h.mission_id, identity, version=version)
            apply_entrustment(self.h, derive_context_entrustment(self.h.state, self.executive, [{"context_id": identity, "before": None, "after": after}]))
            authorize_scientific_effect(self.h.state, self.executive, "commit_context_revision", effect("context", identity))
        self.denied(lambda: authorize_scientific_effect(self.h.state, self.executive, "commit_context_revision", effect("context", "unrelated-legacy")))

    def test_helper_cannot_delegate_even_by_forging_direct_operation(self):
        researcher = self.h.assignment(self.executive)
        helper = self.h.assignment(researcher, identity="assignment.helper", parent="assignment.a", role="helper")
        self.denied(lambda: self.h.assignment(helper, identity="assignment.illegal-child", parent="assignment.helper", role="helper"), "mission_organization_permission_denied")

    def test_actual_semantic_noop_acknowledgement_needs_no_invented_scope(self):
        worker = self.h.assignment(self.executive)
        authorize_scientific_effect(self.h.state, worker, "commit_scientific_context_publication", {"organization_effects": [], "semantic_noop": True})
        self.denied(lambda: authorize_scientific_effect(self.h.state, worker, "commit_scientific_context_publication", {"organization_effects": []}))
        self.denied(lambda: authorize_scientific_effect(self.h.state, worker, "commit_context_revision", {"organization_effects": [], "semantic_noop": True}))

    def test_direct_exchange_crosses_investigations_without_direction_authority(self):
        other = self.h.investigation(self.role1, "investigation.b")
        facts = authorize_communication(self.h.state, self.executive, "participant", other["participant_id"])
        self.assertEqual(self.executive["participant_id"], facts["participant_id"])
        self.denied(lambda: authorize_communication(self.h.state, self.executive, "participant", other["participant_id"], "attention"))
        self.denied(lambda: authorize_communication(self.h.state, self.executive, "participant", other["participant_id"], "inspect"))

    def test_personal_message_route_reports_only_current_available_holders(self):
        worker = self.h.assignment(self.executive)
        identity = worker["participant_id"]
        def route():
            return personal_message_disposition(self.h.state, identity)
        self.assertIsNone(route())
        self.h.apply("report_execution", {**worker, "execution_state": "suspended"}, host=True)
        self.assertIsNone(route())
        self.h.apply("report_execution", {**worker, "execution_state": "stopped"}, host=True)
        executive = {"basis": "responsible_executive", "holder_participant_id": self.executive["participant_id"],
                     "target": {"kind": "responsibility", "id": "investigation.a"}}
        self.assertEqual(route(), {"reason": "execution_stopped", "alternative": executive})
        successor = self.h.successor(self.role1, "assignment", "assignment.a")
        self.assertEqual(route(), {"reason": "recipient_retired", "alternative": {
            "basis": "current_assignment_holder", "holder_participant_id": successor["participant_id"],
            "target": {"kind": "participant", "id": successor["participant_id"]}}})
        self.h.change_state(self.role1, "assignment", "assignment.a", "completed")
        self.assertEqual(route(), {"reason": "recipient_retired", "alternative": executive})
        self.h.change_state(self.role1, "responsibility", "investigation.a", "closed")
        self.assertEqual(route(), {"reason": "recipient_retired"})

    def test_preparing_successor_can_ask_but_cannot_dispose_attention(self):
        successor = self.h.successor(self.role1, "responsibility", "investigation.a", transfer=False)
        authorize_communication(self.h.state, successor, "responsibility", "investigation.a")
        self.denied(lambda: authorize_communication(self.h.state, successor, "responsibility", "investigation.a", "attention"))
        authorize_communication(self.h.state, self.executive, "responsibility", "investigation.a", "attention")

    def test_execution_inspection_does_not_grant_preparing_successor_control(self):
        worker = self.h.assignment(self.executive)
        successor = self.h.successor(self.role1, "responsibility", "investigation.a", transfer=False)
        for action in ("poll", "readOperation"):
            result = authorize_execution_control(self.h.state, successor, worker["participant_id"], action)
            self.assertEqual(worker["execution_id"], result["target_execution_id"])
        for action in ("write", "interrupt", "terminate"):
            self.denied(lambda: authorize_execution_control(self.h.state, successor, worker["participant_id"], action))
            authorize_execution_control(self.h.state, successor, successor["participant_id"], action)
        self.denied(lambda: self.h.assignment(successor, identity="preparation-cannot-direct"))

    def test_current_holder_controls_predecessor_execution_and_inherited_worker(self):
        worker = self.h.assignment(self.executive)
        successor = self.h.successor(self.role1, "responsibility", "investigation.a")
        for target in (worker, self.executive):
            result = authorize_execution_control(self.h.state, successor, target["participant_id"], "interrupt")
            self.assertEqual(target["native_thread_id"], result["target_native_thread_id"])
        self.denied(lambda: authorize_execution_control(self.h.state, self.executive, worker["participant_id"], "terminate"), "mission_participant_inactive")

    def test_execution_controller_cannot_forge_role_or_cross_investigation(self):
        other = self.h.investigation(self.role1, "investigation.b")
        self.denied(lambda: authorize_execution_control(self.h.state, self.executive, other["participant_id"], "write"))
        self.denied(lambda: authorize_execution_control(self.h.state, {**self.executive, "role": "role1"}, other["participant_id"], "write"), "mission_organization_invalid")
        result = authorize_execution_control(self.h.state, other, other["participant_id"], "terminate")
        self.assertEqual(other["participant_id"], result["participant_id"])

    def test_researcher_controls_inherited_helpers_but_not_its_executive(self):
        researcher = self.h.assignment(self.executive)
        helper = self.h.assignment(researcher, identity="assignment.helper", parent="assignment.a", role="helper")
        successor = self.h.successor(self.role1, "assignment", "assignment.a")
        authorize_execution_control(self.h.state, successor, helper["participant_id"], "terminate")
        self.denied(lambda: authorize_execution_control(self.h.state, successor, self.executive["participant_id"], "interrupt"))

    def test_capture_annotation_follows_current_investigation_not_creator(self):
        worker = self.h.assignment(self.executive)
        payload = {"organization_capture_source": {"participant_id": worker["participant_id"]}}
        self.denied(lambda: authorize_scientific_effect(self.h.state, worker, "commit_capture_scope_annotation_revision", payload))
        successor = self.h.successor(self.role1, "responsibility", "investigation.a")
        authorize_scientific_effect(self.h.state, successor, "commit_capture_scope_annotation_revision", payload)
        other = self.h.investigation(self.role1, "investigation.b")
        self.denied(lambda: authorize_scientific_effect(self.h.state, other, "commit_capture_scope_annotation_revision", payload))
        self.denied(lambda: authorize_scientific_effect(self.h.state, successor, "commit_capture_scope_annotation_revision", {"organization_capture_source": {"participant_id": None}}))
        authorize_scientific_effect(self.h.state, self.role1, "commit_capture_scope_annotation_revision", {"organization_capture_source": {"participant_id": None}})

    def test_no_role_or_scope_fields_can_be_smuggled_into_operation(self):
        self.denied(lambda: self.h.apply("revise_investigation", {
            "investigation_id": "investigation.a", **self.h.expected("responsibility", "investigation.a"),
            "mandate": "Different mandate", "reason": "Untrusted assertion", "role": "role1",
        }, self.executive), "mission_organization_invalid")

    def test_formal_assignment_only_role1_and_scope_survives_supervisor_change(self):
        scope = {"role": "candidate_a1_reviewer", "target": {"kind": "candidate", "identity": "candidate:a", "revision": 2, "payload_sha256": "a" * 64},
                 "context": {"id": "context:review", "revision": 3, "payload_sha256": "b" * 64}}
        self.denied(lambda: self.h.assignment(self.executive, identity="assignment.forbidden-review", role="candidate_a1_reviewer", formal_scope=scope))
        reviewer = self.h.assignment(self.role1, identity="assignment.review", role="candidate_a1_reviewer", formal_scope=scope)
        before = authorize_participant(self.h.state, reviewer)
        self.h.successor(self.role1, "responsibility", "investigation.a")
        after = authorize_participant(self.h.state, reviewer)
        self.assertEqual(before["assignment_revision"], after["assignment_revision"])
        self.assertEqual(scope, deep_thaw(after["formal_scope"]))
        authorize_scientific_effect(self.h.state, reviewer, "commit_candidate_a1_triage_revision", {})
        self.denied(lambda: authorize_scientific_effect(self.h.state, reviewer, "commit_complete_claim_admission_decision", {}))


class CollatzCoordinationTests(unittest.TestCase):
    def setUp(self):
        h = self.h = OrganizationHarness()
        h.records.project_id = "project.collatz"
        h.mission_id = "mission.collatz.autonomous.1"
        self.role1 = h.bootstrap()
        self.lead = h.investigation(self.role1)
        self.worker = h.assignment(self.lead)
        held = h.assignment(self.role1, role1_responsibility_id(h.mission_id), "held")
        h.change_state(self.role1, "assignment", "held", "suspended")
        for binding in (self.role1, self.lead, self.worker, held):
            h.apply("report_execution", {**binding, "execution_state": "suspended"}, host=True)
        self.approved = {"project_id": h.records.project_id, "mission_id": h.mission_id, "entries": [
            self.entry("responsibility", "investigation.a"),
            self.entry("assignment", "assignment.a"), self.entry("assignment", "held")]}

    def entry(self, kind, identity):
        h = self.h
        doc = h.state.read(kind, identity)["document"]
        field = "instructions" if kind == "assignment" else "mandate"
        previous = doc[field]
        if kind == "assignment":
            edits = [{"old": "preserve the actual result.", "new": "inform the responsible executive."}]
            replacement = "Examine the stated question and inform the responsible executive."
        else:
            edits = [{"old": previous, "new": previous + " Direct the investigation."}]
            replacement = edits[0]["new"]
        corrected = {**doc, field: replacement, "last_direction_by": "host",
                     "reason": doc["reason"] + "\n" + mission_organization._COLLATZ_COORDINATION_REASON}
        return {"target_kind": kind, "target_id": identity, **h.expected(kind, identity),
                "expected_holder_participant_id": doc["current_holder_participant_id"],
                "edits": edits, "new_payload_digest": organization_document_digest(corrected)}

    def derive(self, *, value=None, approved=None, binding=None, host=True, **kwargs):
        # Supply a synthetic authorization only for this call. No test brief or
        # replacement text is accepted by the shipped operator path.
        digest = hashlib.sha256(canonical_json_bytes(self.approved if approved is None else approved)).hexdigest()
        request = {"operation_id": kwargs.pop("operation_id", "operator.collatz.coordination.1"),
                   "operation": "reconcile_collatz_coordination", "input": self.approved if value is None else value}
        with patch.object(mission_organization, "_COLLATZ_COORDINATION_SHA256", digest):
            return derive_organization_operation(self.h.state, request, binding, host, **kwargs)

    def test_exact_ordinary_batch_preserves_authorship_and_suspension(self):
        change = self.derive()
        self.assertEqual(change.result, {"updated_count": 3,
                         "manifest_sha256": hashlib.sha256(canonical_json_bytes(self.approved)).hexdigest()})
        self.assertEqual(len(change.writes), 3)
        for entry, write in zip(self.approved["entries"], change.writes):
            self.assertEqual((write.record_kind, write.record_id), (entry["target_kind"], entry["target_id"]))
            self.assertEqual((write.expected_revision, write.expected_payload_digest),
                             (entry["expected_revision"], entry["expected_payload_digest"]))
            before = self.h.state.read(write.record_kind, write.record_id)["document"]
            field = "instructions" if write.record_kind == "assignment" else "mandate"
            self.assertEqual({key for key in before if before[key] != write.document[key]},
                             {field, "last_direction_by", "reason"})
            self.assertEqual(write.document["last_direction_by"], "host")
            self.assertEqual(write.document["reason"], before["reason"] + "\n" + mission_organization._COLLATZ_COORDINATION_REASON)
            self.assertEqual(organization_document_digest(write.document), entry["new_payload_digest"])
        self.assertEqual(change.writes[-1].document["lifecycle"], "suspended")

    def test_only_exact_private_operation_in_selected_store_is_eligible(self):
        name = "reconcile_collatz_coordination"
        self.assertNotIn(name, mission_organization.organization_operation_inputs(participant=True))
        self.assertNotIn(name, mission_organization.HOST_SUPERVISION_OPERATIONS)
        altered = deep_thaw(self.approved)
        altered["entries"][1]["edits"][0]["new"] = "Change the question."
        for options in ({"binding": self.role1, "host": False}, {"binding": self.role1}, {"host": False},
                        {"operation_id": "other"}, {"value": altered}, {"admitted_result": {"id": "complete"}}):
            with self.subTest(fields=tuple(options)), self.assertRaises(OrganizationError) as error:
                self.derive(**options)
            self.assertEqual(error.exception.code, "mission_organization_permission_denied")
        for key, wrong in (("project_id", "project.bsd"), ("mission_id", "mission.bsd.autonomous.1")):
            value = {**self.approved, key: wrong}
            with self.assertRaises(OrganizationError):
                self.derive(approved=value, value=value)
        for state in ("running", "failed", "stopped"):
            self.h.apply("report_execution", {**self.worker, "execution_state": state}, host=True)
            with self.subTest(state=state), self.assertRaises(OrganizationError) as error:
                self.derive()
            self.assertEqual(error.exception.code, "mission_organization_permission_denied")
        self.h.apply("report_execution", {**self.worker, "execution_state": "suspended"}, host=True)
        self.h.records.project_id = "project.bsd"
        with self.assertRaises(OrganizationError):
            self.derive()
        del self.h.records.project_id
        with self.assertRaises(OrganizationError):
            self.derive()

    def test_entry_guards_and_fragments_apply_to_original_bytes(self):
        original = self.approved["entries"][-1]
        for change in ({"expected_revision": original["expected_revision"] - 1},
                       {"expected_payload_digest": "f" * 64}, {"new_payload_digest": "0" * 64},
                       {"expected_holder_participant_id": self.worker["participant_id"]},
                       {"instructions": "unreviewed"}, {"edits": []},
                       {"edits": [{"old": "absent", "new": "x"}]},
                       {"edits": [{"old": "the", "new": "x"}]},
                       {"edits": [{"old": "question", "new": "q"}, {"old": "the stated question", "new": ""}]},
                       {"edits": [{"old": "question", "new": "question"}]}):
            value = deep_thaw(self.approved)
            value["entries"][-1].update(change)
            with self.subTest(change=change), self.assertRaises(OrganizationError):
                self.derive(approved=value, value=value)
        for entries in ([], [original, original]):
            value = {**self.approved, "entries": entries}
            with self.assertRaises(OrganizationError):
                self.derive(approved=value, value=value)
        self.assertEqual(mission_organization._correct_collatz_direction(
            "Report A. Check π. Report B.", [{"old": " Report B.", "new": ""},
                                             {"old": "Report A.", "new": "Report B."}]), "Report B. Check π.")
        with self.assertRaises(OrganizationError):
            mission_organization._correct_collatz_direction("aaa", [{"old": "aa", "new": ""}])
        with self.assertRaises(OrganizationError):
            mission_organization._correct_collatz_direction("Report A.", [{"old": "Report A.", "new": ""}])

    def test_roles_and_ended_branches_remain_outside_operator_correction(self):
        h = self.h
        h.assignment(self.lead, identity="support", role="helper")
        h.assignment(self.lead, identity="pending", materialize=False)
        pending = {**self.approved, "entries": [self.entry("assignment", "pending")]}
        with self.assertRaises(OrganizationError) as pending_error:
            self.derive(approved=pending, value=pending)
        self.assertEqual(pending_error.exception.code, "mission_organization_integrity")
        h.assignment(self.lead, identity="nested", parent="assignment.a")
        h.change_state(self.role1, "assignment", "assignment.a", "withdrawn")
        scope = {"role": "candidate_a1_reviewer",
                 "target": {"kind": "candidate", "identity": "candidate:a", "revision": 2, "payload_sha256": "a" * 64},
                 "context": {"id": "context:review", "revision": 3, "payload_sha256": "b" * 64}}
        h.assignment(self.role1, identity="review", role="candidate_a1_reviewer", formal_scope=scope)
        h.investigation(self.role1, identity="inactive")
        h.change_state(self.role1, "responsibility", "inactive", "suspended")
        for kind, identity in (("responsibility", role1_responsibility_id(h.mission_id)),
                               ("responsibility", "inactive"), ("assignment", "review"), ("assignment", "support"),
                               ("assignment", "nested"), ("assignment", "assignment.a")):
            value = {**self.approved, "entries": [self.entry(kind, identity)]}
            with self.subTest(identity=identity), self.assertRaises(OrganizationError) as error:
                self.derive(approved=value, value=value)
            self.assertEqual(error.exception.code, "mission_organization_permission_denied")


if __name__ == "__main__":
    unittest.main()
