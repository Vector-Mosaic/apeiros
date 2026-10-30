"""Continuing Mission authority through the real native Store; staging only.

These cases reuse the tiny actual schema12/native publication and registered
schema13 migration. Logical participant/native IDs are authored fixture inputs;
no model, Host process, production corpus, or extra retained DB is created.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any, Mapping
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core import workspace_schema as schema
from research_core import workspace_store as store
from research_core.context_revision import issue_context_revision, _context_store_dependency_heads
from research_core.mission_executive import prepare_direct_executive_epoch_failed_before_checkpoint_event
from research_core.mission_organization import (
    OrganizationError, OrganizationState, authorize_participant, role1_responsibility_id,
)
from research_core.participant_authority import issue_participant_authority, authority_actor
from research_core.participant_operations import participant_operation_scope
from research_core.research_model import deep_freeze, deep_thaw
from test_mission_organization import OrganizationHarness
from test_workspace_schema13_native_transition import Schema13NativeTransitionTests


@dataclass(frozen=True)
class PreparedContextSave:
    operation_id: str
    binding: Mapping[str, Any]
    request: Mapping[str, Any]
    arguments: Mapping[str, Any]


class StoreOrganizationHarness(OrganizationHarness):
    """Reuse domain request shapes while all effects and reads go through Store."""
    def __init__(self, fixture):
        super().__init__()
        self.fixture = fixture
        self.store = fixture.store
        self.mission_id = fixture.mission_id
        self.lease = fixture.lease
        self.role1 = None
        self.last_request = None
        self.last_outcome = None

    @property
    def state(self):
        # Pure inspection helpers receive a detached real readback. Store never
        # authorizes from this view: its committing transaction resolves again.
        values = self.store.read_mission_organization_records(self.mission_id)
        return OrganizationState(self.mission_id,
            {(row["record_kind"], row["record_id"]): row for row in values})

    def expected(self, kind, identity):
        row = self.store.read_mission_organization_record(self.mission_id, kind, identity)
        if row is None:
            raise AssertionError("fixture expected an existing organization record")
        return {"expected_revision": row["revision"], "expected_payload_digest": row["payload_digest"]}

    def commit_request(self, request, binding=None, *, host=False):
        actor = ("organization-test-host" if host else
                 "mission-participant:" + binding["participant_id"] + ":" + binding["execution_id"])
        return self.store.commit_mission_organization_operation(
            mission_id=self.mission_id, request=request, binding=binding, host_action=host,
            lease=self.lease, actor=actor,
            expected_canonical_authority_digest=self.fixture.authority_digest)

    def apply(self, operation, value, binding=None, *, host=False):
        self.serial += 1
        request = {"operation_id": f"organization-store.operation.{self.serial}",
                   "operation": operation, "input": value}
        outcome = self.commit_request(request, binding, host=host)
        self.last_request, self.last_outcome = deep_freeze(request), outcome
        return deep_thaw(outcome.result["result"]["organization"]["result"])

    def authority(self, binding):
        with self.store.direct_recovery_read_scope():
            state = self.store.read_mission_organization_state(self.mission_id)
            facts = authorize_participant(state, binding)
            metadata = self.store.read_metadata()
            return issue_participant_authority(project_id=self.store.project_id,
                root_identity=self.store.paths.root_identity,
                canonical_authority_digest=str(metadata["canonical_authority_digest"]),
                mission_id=self.mission_id, binding=binding, authorization=facts)

    def prepare_context(self, binding, *, context_id, purpose, operation_id):
        authority = self.authority(binding)
        try:
            previous = self.store.read_context_revision(context_id)
        except store.StaleCommandError:
            previous = None
        preserved = self.store.read_context_revision("context.schema13.preserved")
        reference = {"kind": "context", "identity": "context.schema13.preserved",
                     "revision": preserved["revision"], "payload_sha256": preserved["payload_digest"]}
        record = issue_context_revision(
            authority=authority, context_id=context_id, purpose=purpose,
            question="What justified understanding does this continuing investigation retain?",
            indispensable_ground=[{"reference": reference, "why": "Exact retained fixture Context."}],
            owner_source_references=[{"reference": reference,
                "retrieval": "Exact revision read through the native Store.",
                "provenance": "An actual historical Context in this same Mission."}],
            known_omissions=[], restricted_uses=[], restrictions=[],
            independence_treatment={
                "status": "not_independent",
                "treatment": "Reuses the exact retained fixture Context; no independent mathematical derivation or review is claimed.",
            },
            invalidation_conditions=[],
        )
        payload = deep_thaw(record.document)
        request = {"operation": "record_context", "input": {
            "context_id": context_id, "payload": payload,
            "expected_revision": None if previous is None else previous["revision"],
            "expected_payload_digest": None if previous is None else previous["payload_digest"]}}
        arguments = {
            "executive_epoch_id": None, "context_id": context_id, "payload": payload,
            "expected_head_revision": None if previous is None else previous["revision"],
            "expected_head_payload_digest": None if previous is None else previous["payload_digest"],
            "dependency_heads": _context_store_dependency_heads(record),
            "lease": self.lease, "command_id": "context-effect:" + operation_id,
            "actor": authority_actor(authority),
            "expected_canonical_authority_digest": self.fixture.authority_digest,
            "participant_authority": authority.to_mapping(),
        }
        return PreparedContextSave(operation_id, deep_freeze(binding), deep_freeze(request), arguments)

    def commit_prepared_context(self, prepared):
        # This tests the actual Store boundary and operation attribution, not a
        # facade re-execution. The prepared expectations and actor stay exact.
        with participant_operation_scope(mission_id=self.mission_id,
                operation_id=prepared.operation_id, binding=prepared.binding,
                request=prepared.request):
            return self.store.commit_context_revision(**prepared.arguments)

    def save_context(self, binding, *, context_id, purpose, operation_id):
        return self.commit_prepared_context(self.prepare_context(binding,
            context_id=context_id, purpose=purpose, operation_id=operation_id))


def organization_store_fixture(testcase, *, maintenance_scopes=()):
    """Real migrated small Store plus current Role1, reusable by source tests.

    The original fixture's legacy context ended without a checkpoint; record
    that exact terminal through its genuine owner before organization bootstrap.
    No old epoch is relabelled as a new participant or new scientific result.
    """
    migration = Schema13NativeTransitionTests(methodName="runTest")
    def cleanup_migration():
        testcase.assertTrue(migration.doCleanups(), "native migration fixture cleanup failed")
    testcase.addCleanup(cleanup_migration)
    def close_legacy_context(fixture):
        chain = fixture.store.read_executive_epoch_events(
            executive_epoch_id=fixture.executive_epoch_id, mission_id=fixture.mission_id)
        event = prepare_direct_executive_epoch_failed_before_checkpoint_event(
            executive_epoch_id=fixture.executive_epoch_id, mission_id=fixture.mission_id,
            reconciliation={"stage": "goal_runtime",
                            "failure_reason": "The historical fixture context ended without a checkpoint."})
        fixture.store.fail_executive_epoch_before_checkpoint(
            mission_id=fixture.mission_id, executive_epoch_id=fixture.executive_epoch_id,
            event=event, expected_event_ordinal=int(chain[-1]["event_ordinal"]),
            expected_event_digest=str(chain[-1]["event_digest"]), lease=fixture.lease,
            command_id="organization-fixture.close-original-epoch", actor="organization-test-host",
            expected_canonical_authority_digest=fixture.authority_digest)
    _helper, fixture, _introduction = migration._fixture(before_quiesce=close_legacy_context)
    request = fixture.store.prepare_stopped_schema13_transition(
        mission_id=fixture.mission_id, operation_id="organization-fixture.schema13",
        attempt_id="organization-fixture.schema13.attempt")
    outcome = fixture.store.transition_stopped_schema13(request=request)
    testcase.assertEqual(fixture.store.transition_stopped_schema13(request=request, mode="verify"), outcome)
    fixture.store = store.WorkspaceStore.open(fixture.store.paths)
    metadata = fixture.store.read_metadata()
    fixture.lease = fixture.store.claim_writer(owner="organization-test-host",
        creation_basis="continuing organization fixture",
        expected_project_commit=int(metadata["current_project_commit"]),
        expected_root_digest=str(metadata["current_root_digest"]),
        expected_canonical_authority_digest=fixture.authority_digest)
    harness = StoreOrganizationHarness(fixture)
    def release():
        current = harness.store.read_metadata()
        if current["current_writer_epoch"] is not None:
            harness.store.release_writer(harness.lease,
                expected_project_commit=int(current["current_project_commit"]),
                expected_root_digest=str(current["current_root_digest"]),
                expected_canonical_authority_digest=fixture.authority_digest)
    testcase.addCleanup(release)
    harness.role1 = harness.bootstrap(scopes=maintenance_scopes)
    return harness


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class WorkspaceOrganizationStoreTests(unittest.TestCase):
    def test_materialized_role1_commits_attributed_context_on_real_native_store(self):
        h = organization_store_fixture(self)
        responsibility = h.store.read_mission_organization_record(
            h.mission_id, "responsibility", role1_responsibility_id(h.mission_id))
        participant = h.store.read_mission_organization_record(
            h.mission_id, "participant", h.role1["participant_id"])
        self.assertEqual(responsibility["document"]["current_holder_participant_id"], h.role1["participant_id"])
        self.assertEqual(participant["document"]["execution_state"], "running")
        self.assertEqual(participant["document"]["execution_id"], h.role1["execution_id"])
        self.assertIsNone(h.store.read_active_executive_epoch(h.mission_id))
        outcome = h.save_context(h.role1, context_id="context.organization.real",
            purpose="Preserved reasoning from the actual continuing Role1.", operation_id="science.first")
        self.assertFalse(outcome.replayed)
        read = h.store.read_context_revision("context.organization.real")
        self.assertEqual(read["payload"]["purpose"], "Preserved reasoning from the actual continuing Role1.")
        receipt = h.store.read_mission_participant_operation(
            mission_id=h.mission_id, operation_id="science.first", binding=h.role1)
        self.assertEqual(receipt["state"], "effects_recorded")
        self.assertEqual(receipt["original_binding"], h.role1)
        self.assertEqual(len(receipt["effects"]), 1)
        self.assertEqual(receipt["effects"][0]["command_id"], outcome.command_id)
        self.assertFalse(receipt["may_reexecute_original_request"])
        with h.store.direct_recovery_read_scope():
            observed = h.store.read_indexed_observation_owner(mission_id=h.mission_id,
                kind="context", identity="context.organization.real",
                source_project_commit=outcome.project_commit)
        self.assertEqual(observed["payload_digest"], read["payload_digest"])

    def test_transfer_fences_prepared_effect_but_preserves_original_replay_and_recovery(self):
        h = organization_store_fixture(self)
        original = h.prepare_context(h.role1, context_id="context.organization.before",
            purpose="A sound contribution before succession.", operation_id="science.before")
        committed = h.commit_prepared_context(original)
        stale = h.prepare_context(h.role1, context_id="context.organization.late",
            purpose="Prepared before transfer but not committed.", operation_id="science.late")
        h.investigation(h.role1)
        old_operation, old_outcome = h.last_request, h.last_outcome
        successor = h.successor(h.role1, "responsibility", role1_responsibility_id(h.mission_id), suffix="role1.next")
        before = dict(h.store.read_metadata())
        with self.assertRaises(OrganizationError) as rejected:
            h.commit_prepared_context(stale)
        self.assertEqual(rejected.exception.code, "mission_participant_inactive")
        self.assertEqual(dict(h.store.read_metadata()), before)
        replay = h.commit_prepared_context(original)
        self.assertTrue(replay.replayed)
        self.assertEqual((replay.command_id, replay.project_commit, replay.root_digest, replay.result),
                         (committed.command_id, committed.project_commit, committed.root_digest, committed.result))
        self.assertEqual(dict(h.store.read_metadata()), before)
        recovered = h.store.read_mission_participant_operation(
            mission_id=h.mission_id, operation_id="science.before", binding=successor)
        self.assertEqual(recovered["original_binding"], h.role1)
        self.assertEqual(recovered["effects"][0]["project_commit"], committed.project_commit)
        former_reader = h.store.read_mission_participant_operation(
            mission_id=h.mission_id, operation_id="science.before", binding=h.role1)
        host_reader = h.store.read_mission_participant_operation(
            mission_id=h.mission_id, operation_id="science.before", binding=None, host_action=True)
        self.assertEqual(former_reader, recovered)
        self.assertEqual(host_reader, recovered)
        retained = h.store.read_context_revision("context.organization.before", revision=1)
        self.assertEqual(recovered["effects"][0]["changed_heads"],
                         ("context:context.organization.before@1",))
        self.assertEqual(recovered["effects"][0]["participant_operation"]["owner_references"], ({
            "kind": "context", "identity": "context.organization.before", "revision": 1,
            "payload_sha256": retained["payload_digest"],
        },))
        # Control entrustment is recorded separately from scientific owner
        # references; it neither invents a scientific source nor changes author.
        entrustment = recovered["effects"][0]["original_command_result"]["result"]["organization_entrustment"]
        self.assertEqual(entrustment["result"]["entrusted_contexts"], ("context.organization.before",))
        self.assertEqual(entrustment["writes"][0]["document"]["current_holder_participant_id"],
                         h.role1["participant_id"])
        # The retained Host report also keeps its exact original outcome after
        # unrelated responsibility changes; it does not authorize another launch.
        replay_operation = h.commit_request(old_operation, host=True)
        self.assertTrue(replay_operation.replayed)
        self.assertEqual(replay_operation.result, old_outcome.result)
        h.save_context(successor, context_id="context.organization.after",
            purpose="A contribution by the effective successor.", operation_id="science.after")
        self.assertEqual(h.store.read_context_revision("context.organization.before")["payload_digest"],
                         h.store.read_context_revision("context.organization.before", revision=1)["payload_digest"])

    def test_changed_original_operation_and_control_head_corruption_are_rejected(self):
        h = organization_store_fixture(self)
        h.investigation(h.role1)
        original, outcome = h.last_request, h.last_outcome
        changed = deep_thaw(original)
        changed["input"]["execution_state"] = "stopped"
        before = dict(h.store.read_metadata())
        with self.assertRaises(store.CommandConflictError):
            h.commit_request(changed, host=True)
        self.assertEqual(dict(h.store.read_metadata()), before)
        self.assertEqual(h.commit_request(original, host=True).project_commit, outcome.project_commit)
        identity = h.role1["participant_id"]
        selected = h.store.read_mission_organization_record(h.mission_id, "participant", identity)
        self.assertGreater(selected["revision"], 1)
        previous = h.store.read_mission_organization_record(h.mission_id, "participant", identity,
                                                          revision=selected["revision"] - 1)
        key = (h.mission_id, "participant", identity)
        for mode in ("rollback", "delete"):
            with self.subTest(mode=mode):
                with closing(schema._connect_workspace(h.store.paths.database)) as connection:
                    if mode == "rollback":
                        connection.execute("UPDATE mission_organization_head SET revision=?,payload_digest=?,project_commit_no=? "
                            "WHERE mission_id=? AND record_kind=? AND record_id=?",
                            (previous["revision"], previous["payload_digest"], previous["project_commit_no"], *key))
                    else:
                        connection.execute("DELETE FROM mission_organization_head WHERE mission_id=? AND record_kind=? AND record_id=?", key)
                try:
                    with self.assertRaises(store.WorkspaceIntegrityError):
                        h.store.read_mission_organization_record(h.mission_id, "participant", identity)
                finally:
                    with closing(schema._connect_workspace(h.store.paths.database)) as connection:
                        connection.execute("INSERT OR REPLACE INTO mission_organization_head "
                            "(mission_id,record_kind,record_id,revision,payload_digest,project_commit_no) VALUES(?,?,?,?,?,?)",
                            (*key, selected["revision"], selected["payload_digest"], selected["project_commit_no"]))
                self.assertEqual(h.store.read_mission_organization_record(h.mission_id, "participant", identity), selected)


if __name__ == "__main__":
    unittest.main()
