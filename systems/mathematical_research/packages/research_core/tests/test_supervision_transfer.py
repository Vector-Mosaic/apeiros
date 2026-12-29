"""Ordinary supervision is separate from the assignment holder and its native history."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

for root in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from research_core.mission_interface import MissionInterface
from research_core.mission_organization import (
    OrganizationError, OrganizationState, authorize_communication, authorize_execution_control,
    authorize_inspection, authorize_participant, authorize_participant_custody,
    authorize_scientific_effect, derive_organization_operation, organization_document_digest,
    organization_usage, role1_responsibility_id,
)
from research_core.research_model import deep_thaw
from research_core.workspace_store import CommandConflictError
from test_mission_organization import CompleteOrganizationRecords, OrganizationHarness, effect


class FamilyRecords(CompleteOrganizationRecords):
    """This in-memory fixture has the complete graph, not a permission-filtered page."""

    def supervision_members(self, *, assignment_id):
        family = {assignment_id}
        while True:
            before = len(family)
            family.update(key for (kind, key), row in self.items()
                          if kind == "assignment" and row["document"]["parent_assignment_id"] in family)
            if before == len(family):
                break
        return tuple(sorted((kind, key) for (kind, key), row in self.items()
                            if (kind == "assignment" and key in family)
                            or (kind == "participant" and row["document"]["assignment_id"] in family)))


def move_input(h, assignment="root", source="a", destination="b"):
    fields = {"assignment_id": assignment, **h.expected("assignment", assignment),
              "reason": "The recipient now directs the two dependent arguments.",
              "obligations": "Carry the correction on the second implication and ask for a fresh check.",
              "shared_work": "The two investigations both still need the running calculation."}
    for label, identity in (("source", source), ("destination", destination)):
        values = h.expected("responsibility", identity)
        fields[label + "_responsibility_id"] = identity
        fields["expected_" + label + "_revision"] = values["expected_revision"]
        fields["expected_" + label + "_payload_digest"] = values["expected_payload_digest"]
    return fields


class SupervisionTests(unittest.TestCase):
    def setUp(self):
        h = self.h = OrganizationHarness()
        h.records = FamilyRecords()
        self.role1 = h.bootstrap()
        self.a, self.b = h.investigation(self.role1, "a"), h.investigation(self.role1, "b")
        self.worker = h.assignment(self.a, "a", "root")
        self.helper = h.assignment(self.worker, "a", "nested", parent="root", role="helper")
        self.neighbor = h.assignment(self.a, "a", "other")

    def move(self, request=None, *, actor=None):
        return self.h.apply("transfer_supervision", request or move_input(self.h),
                            self.role1 if actor is None else actor)

    def denied(self, fn, code="mission_organization_permission_denied"):
        with self.assertRaises(OrganizationError) as found:
            fn()
        self.assertEqual(found.exception.code, code)

    def test_ordinary_move_preserves_all_native_bindings_and_authority_follows_the_work(self):
        h = self.h
        h.assignment(self.a, "a", "nested.child", parent="nested", role="advisory")
        h.change_state(self.a, "assignment", "nested", "suspended")
        h.apply("report_execution", {**self.helper, "execution_state": "suspended"}, host=True)
        before = dict(h.records)
        result = self.move()
        self.assertFalse(result["holder_changed"])
        self.assertEqual(result["delivery"], "not_established")
        self.assertEqual(result["assignment_ids"], ["nested", "nested.child", "root"])
        moved = {("assignment", key) for key in result["assignment_ids"]}
        moved.update(("participant", key) for key in result["participant_ids"])
        self.assertEqual(len(moved), 6)
        for key, prior in before.items():
            now = h.records[key]
            if key not in moved:
                self.assertEqual(now, prior)
                continue
            self.assertEqual(now["revision"], prior["revision"] + 1)
            after = {**deep_thaw(prior["document"]), "responsibility_id": "b"}
            if key == ("assignment", "root"):
                handoff = result["supervision"]
                self.assertEqual(handoff["assignment_payload_digest"], prior["payload_digest"])
                self.assertEqual(handoff["assignment_revision"], prior["revision"])
                self.assertEqual(handoff["source_participant_id"], self.a["participant_id"])
                self.assertEqual(handoff["destination_participant_id"], self.b["participant_id"])
                after.update(supervision=handoff, last_direction_by=self.role1["participant_id"], reason=handoff["reason"])
            self.assertEqual(deep_thaw(now["document"]), after)

        self.assertEqual(authorize_participant(h.state, self.helper)["work_disposition"], "suspend")
        self.assertEqual(authorize_participant(h.state, self.helper)["execution_state"], "suspended")
        self.assertEqual(authorize_participant(h.state, self.worker)["responsibility_id"], "b")
        self.assertEqual(authorize_participant(h.state, self.neighbor)["responsibility_id"], "a")
        authorize_inspection(h.state, self.role1, "participant", self.helper["participant_id"])
        authorize_inspection(h.state, self.b, "assignment", "nested.child")
        authorize_execution_control(h.state, self.b, self.worker["participant_id"], "interrupt")
        authorize_execution_control(h.state, self.worker, self.helper["participant_id"], "poll")
        authorize_communication(h.state, self.a, "assignment", "root", "communicate")
        self.denied(lambda: authorize_communication(h.state, self.a, "assignment", "root", "attention"))
        self.denied(lambda: authorize_execution_control(h.state, self.a, self.worker["participant_id"], "interrupt"))
        self.denied(lambda: authorize_inspection(h.state, self.a, "assignment", "root"))
        self.denied(lambda: h.change_state(self.a, "assignment", "root", "completed"))
        self.denied(lambda: h.change_state(self.role1, "assignment", "root", "completed"))
        self.denied(lambda: h.assignment(self.a, "a", "stale", parent="root", role="helper"))
        h.assignment(self.worker, "b", "new", parent="root", role="helper")
        h.change_state(self.b, "assignment", "root", "completed")

    def test_successor_history_and_previous_handoff_remain_available_without_restoring_authority(self):
        h = self.h
        current = h.successor(self.a, "assignment", "root")
        self.move()
        prior = h.state.read("assignment", "root")
        authorize_inspection(h.state, self.b, "participant", self.worker["participant_id"])
        self.assertEqual(authorize_participant_custody(h.state, self.worker)["status"], "retired")
        self.denied(lambda: authorize_participant(h.state, self.worker), "mission_participant_inactive")
        self.assertEqual(authorize_participant(h.state, current)["responsibility_id"], "b")
        role1_id = role1_responsibility_id(h.mission_id)
        later = self.move(move_input(h, source="b", destination=role1_id))
        self.assertEqual(later["supervision"]["assignment_payload_digest"], prior["payload_digest"])
        self.assertEqual(authorize_participant(h.state, current)["responsibility_id"], role1_id)
        self.move(move_input(h, source=role1_id))
        self.assertEqual(authorize_participant(h.state, current)["responsibility_id"], "b")
        self.assertEqual(h.state.read("assignment", "root")["document"]["holder_generation"], 2)

    def test_maintenance_remains_attached_to_the_actual_grantee(self):
        h = self.h
        for kind, grantee in [("assignment", "root"), ("participant", self.worker["participant_id"]),
                              ("responsibility", "a"), ("responsibility", "b")]:
            h.apply("grant_maintenance", {"grant_id": "grant." + grantee, "grantee_kind": kind, "grantee_id": grantee,
                    "scope": {"owner_kind": "context", "owner_id": "context:" + grantee, "treatment_ids": None},
                    "reason": "Maintain the scoped statement."}, self.role1)

        def authorize(binding, grantee):
            return authorize_scientific_effect(h.state, binding, "commit_context_revision",
                                               effect("context", "context:" + grantee))

        self.denied(lambda: authorize(self.worker, "b"), "mission_scientific_permission_denied")
        authorize(self.worker, "a")
        self.move()
        for subject in ("root", self.worker["participant_id"], "b"):
            authorize(self.worker, subject)
        self.denied(lambda: authorize(self.worker, "a"), "mission_scientific_permission_denied")
        self.denied(lambda: authorize(self.b, "root"), "mission_scientific_permission_denied")
        self.denied(lambda: authorize(self.b, self.worker["participant_id"]), "mission_scientific_permission_denied")

    def test_only_role1_can_move_the_exact_active_family_to_an_available_executive(self):
        h = self.h
        original = dict(h.records)
        fields = move_input(h)
        guide = organization_usage(participant=True, for_operation="transfer_supervision")
        self.assertEqual(set(guide["required_inputs"]), set(fields))
        for actor in (self.a, self.b, self.worker, self.helper):
            self.denied(lambda: self.move(actor=actor))
        self.denied(lambda: h.apply("transfer_supervision", fields, host=True))
        self.denied(lambda: self.move(move_input(h, "nested")))
        self.denied(lambda: self.move(move_input(h, source="b", destination="a")), "mission_organization_invalid")
        self.denied(lambda: self.move(move_input(h, destination="a")), "mission_organization_invalid")
        for stem in ("expected_", "expected_source_", "expected_destination_"):
            for suffix, bad in (("revision", 1234), ("payload_digest", "0" * 64)):
                self.denied(lambda: self.move({**fields, stem + suffix: bad}), "mission_organization_conflict")
            self.denied(lambda: self.move({**fields, stem + "revision": True}), "mission_organization_invalid")
        for key in ("reason", "shared_work", "obligations"):
            self.denied(lambda: self.move({**fields, key: ""}), "mission_organization_invalid")
        self.denied(lambda: self.move({**fields, "holder_generation": 2}), "mission_organization_invalid")
        self.assertEqual(dict(h.records), original)
        h.apply("report_execution", {**self.b, "execution_state": "stopped"}, host=True)
        self.denied(lambda: self.move(fields))
        h.apply("report_execution", {**self.b, "execution_state": "running"}, host=True)
        h.change_state(self.role1, "responsibility", "a", "suspended")
        self.denied(lambda: self.move())
        h.change_state(self.role1, "responsibility", "a", "active")
        h.change_state(self.a, "assignment", "root", "suspended")
        self.denied(lambda: self.move())

    def test_pending_or_preparing_and_mixed_formal_work_are_never_moved(self):
        h = self.h
        fields = move_input(h)
        pending = h.assignment(self.worker, "a", "fresh", role="helper", parent="root", materialize=False)
        self.denied(lambda: self.move(fields))
        h.materialize(pending["launch_id"])
        h.successor(self.a, "assignment", "nested", transfer=False)
        self.denied(lambda: self.move(fields))
        h.apply("transfer_responsibility", {"target_kind": "assignment", "target_id": "nested",
            **h.expected("assignment", "nested"), "expected_holder_participant_id": self.helper["participant_id"],
            "successor_participant_id": "p.next"}, self.a)
        scope = {"role": "candidate_a1_reviewer",
                 "target": {"kind": "candidate", "identity": "candidate:a", "revision": 1, "payload_sha256": "a" * 64},
                 "context": {"id": "context:review", "revision": 1, "payload_sha256": "b" * 64}}
        h.assignment(self.role1, "a", "review", role=scope["role"], formal_scope=scope, parent="root")
        self.denied(lambda: self.move(fields))
        self.denied(lambda: self.move(move_input(h, "review")))
        self.assertEqual(authorize_participant(h.state, self.worker)["responsibility_id"], "a")

    def test_malformed_family_and_partial_authority_cannot_confer_supervision(self):
        h = self.h
        request = {"operation_id": "check", "operation": "transfer_supervision", "input": move_input(h)}
        self.denied(lambda: derive_organization_operation(
            OrganizationState(h.mission_id, dict(h.records)), request, self.role1), "mission_organization_integrity")
        self.denied(lambda: derive_organization_operation(
            h.state, request, self.role1, admitted_result={"admitted": True}))
        self.move()
        doc = deep_thaw(h.state.read("assignment", "root")["document"])
        for override in ({"source_responsibility_id": "b"}, {"operation_id": ""},
                         {"assignment_revision": False}, {"assignment_payload_digest": "X" * 64},
                         {"arbitrary_extension": "extra"}):
            self.denied(lambda: organization_document_digest({**doc, "supervision": {**doc["supervision"], **override}}),
                        "mission_organization_invalid")
