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
from contextvars import Context
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core import workspace_schema as schema
from research_core import workspace_store as store
from research_core.context_revision import issue_context_revision, read_context_revision, _context_store_dependency_heads
from research_core.mission_executive import prepare_direct_executive_epoch_failed_before_checkpoint_event
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, project_model_usage
from research_core.mission_evidence import read_raw_capture, read_raw_capture_artifact
from research_core.mission_organization import (
    OrganizationError, OrganizationState, authorize_participant, role1_responsibility_id,
)
from research_core.participant_authority import issue_participant_authority, authority_actor
from research_core.participant_operations import participant_operation_scope
from research_core.research_model import deep_freeze, deep_thaw
from research_core.workspace_paths import (
    WorkspacePathError, attest_current_principal, stable_principal_owner_binding,
)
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


def organization_store_fixture(testcase, *, maintenance_scopes=(), quiesced=False,
                               commissioning_parent=None, commissioning_source_commit=None,
                               commissioning_project_id=None):
    """Real migrated small Store, normally with a current Role1.

    The original fixture's legacy context ended without a checkpoint; record
    that exact terminal through its genuine owner before organization bootstrap.
    No old epoch is relabelled as a new participant or new scientific result.
    ``quiesced=True`` leaves authentic Host custody stopped after migration,
    with no active writer or organization, for actual runtime admission tests.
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
    _helper, fixture, _introduction = migration._fixture(before_quiesce=close_legacy_context,
        commissioning_parent=commissioning_parent,
        commissioning_source_commit=commissioning_source_commit,
        commissioning_project_id=commissioning_project_id)
    if quiesced:
        # Native introduction has its own closed publication writer. Establish
        # the real Host principal after that publication and before schema13,
        # so the migration's immediate predecessor has actual stopped custody.
        # No writer row, migration record, or process-local lease is fabricated;
        # no writer is preclaimed after the migration under test.
        metadata = fixture.store.read_metadata()
        testcase.assertEqual(metadata["lifecycle"], "quiesced")
        testcase.assertIsNone(metadata["current_writer_epoch"])
        fixture.lease = fixture.store.claim_writer(
            owner=stable_principal_owner_binding(attest_current_principal()),
            creation_basis="continuing organization Host predecessor",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=fixture.authority_digest)
        fixture.store.release_writer(fixture.lease,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=fixture.authority_digest)
    request = fixture.store.prepare_stopped_schema13_transition(
        mission_id=fixture.mission_id, operation_id="organization-fixture.schema13",
        attempt_id="organization-fixture.schema13.attempt")
    outcome = fixture.store.transition_stopped_schema13(request=request)
    testcase.assertEqual(fixture.store.transition_stopped_schema13(request=request, mode="verify"), outcome)
    fixture.store = store.WorkspaceStore.open(fixture.store.paths)
    if not quiesced:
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
            lease = (harness.store.reissue_writer_lease(attest_current_principal())
                     if quiesced else harness.lease)
            harness.store.release_writer(lease,
                expected_project_commit=int(current["current_project_commit"]),
                expected_root_digest=str(current["current_root_digest"]),
                expected_canonical_authority_digest=fixture.authority_digest)
    testcase.addCleanup(release)
    if not quiesced:
        harness.role1 = harness.bootstrap(scopes=maintenance_scopes)
    return harness


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class WorkspaceOrganizationStoreTests(unittest.TestCase):
    def _ordinary_context_writer(self):
        h = organization_store_fixture(self, quiesced=True)
        interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
                                         canonical_snapshot=h.fixture.canonical_snapshot)
        interface.admit_participant_runtime()
        h.lease = interface._writer_lease()
        h.role1 = h.bootstrap()
        serial = 0

        def save(fields):
            nonlocal serial
            serial += 1
            request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                       "operation": "record_context", "input": fields}
            return interface.execute_participant_semantic_operation(
                request, binding=h.role1, operation_id=f"context-fixture.edit.{serial}"
            )

        return h, save

    def test_adoption_rechecks_an_introduction_changed_during_its_cut_verification(self):
        from research_core import native_store_profile as profile

        harness = organization_store_fixture(self, quiesced=True)
        with closing(schema._connect_workspace(harness.store.paths.database)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            introduction = profile.witness(connection)
            verify_cut = profile._authenticated_native_cut

            def corrupt_before_cut(current, **kwargs):
                self.assertIs(current, connection)
                current.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1", ("0" * 64,))
                return verify_cut(current, **kwargs)

            with patch.object(profile, "_authenticated_native_cut", side_effect=corrupt_before_cut):
                with self.assertRaises(store.WorkspaceIntegrityError):
                    profile._authenticated_adoption(connection)
            connection.execute("ROLLBACK")
            self.assertEqual(profile.witness(connection), introduction)

    def test_ordinary_context_edits_preserve_qualifications_and_reject_stale_bases(self):
        h, save = self._ordinary_context_writer()
        request = {
            "context_id": "context:squarefree-fixture", "subject": "Finite squarefree tests.",
            "question": "Does the bound transfer to actual squarefree integers?",
            "material": [{"id": "mission:" + h.mission_id, "why": "Original arithmetic target."}],
        }

        def write(**fields):
            return save({**request, **fields})

        def stored(revision=None):
            return read_context_revision(h.store, context_id="squarefree-fixture", revision=revision)

        qualifications = {
            "known_omissions": ["The long interval is open."],
            "restricted_uses": ["The witness uses a different binary sequence."],
            "restrictions": ["Use the original normalization."],
            "independence": {"purpose": "Compare the derivations.", "temporarily_withheld": [],
                             "collision_condition": "Reconcile after independent reconstruction."},
            "dependencies": [{"id": "mission:" + h.mission_id, "change_that_matters": "The target changes.",
                              "dependent_judgment": "Reconsider the scope of the witness."}],
        }
        created = write(**qualifications)
        self.assertEqual(created["status"], "completed", created)
        first = stored()
        source_id = "context:new-comparison"
        source = save({**request, "context_id": source_id})
        self.assertEqual(source["status"], "completed", source)
        new_material = [{"id": source_id, "why": "A new comparison."}]
        updated = write(base_revision=first.revision, material=new_material)
        self.assertEqual(updated["status"], "completed", updated)
        second = stored()
        self.assertEqual(updated["result"]["revision"], second.revision)
        for field in ("known_omissions", "restricted_uses", "restrictions", "independence_treatment",
                      "invalidation_conditions"):
            self.assertEqual(first.record.document[field], second.record.document[field], field)
        self.assertIn(first.record.document["owner_source_references"][0],
                      second.record.document["owner_source_references"])
        for stale in ({}, {"base_revision": first.revision}):
            rejected = write(restricted_uses=[], **stale)
            self.assertNotEqual(rejected["status"], "completed", rejected)
            self.assertIn("base_revision", rejected["error"]["message"])
            self.assertEqual(stored().revision, second.revision)

        withdrawn = write(base_revision=second.revision, restricted_uses=[], dependencies=[],
                          known_omissions=["The revised estimate still leaves a gap."])
        self.assertEqual(withdrawn["status"], "completed", withdrawn)
        third = stored().record.document
        self.assertEqual(list(third["restricted_uses"]), [])
        self.assertEqual(list(third["invalidation_conditions"]), [])
        self.assertEqual(list(third["known_omissions"]), ["The revised estimate still leaves a gap."])
        self.assertEqual(third["restrictions"], first.record.document["restrictions"])
        self.assertEqual(stored(first.revision).record.document, first.record.document)

    def test_ordinary_context_edit_preserves_advisory_scope_until_withdrawn(self):
        h, save = self._ordinary_context_writer()
        request = {"context_id": "context:advisory-fixture", "subject": "Historical comparison.",
                   "question": "Which older witness applies?",
                   "material": [{"id": "mission:" + h.mission_id, "why": "Original target."}]}
        scope = {"assignment_mode": "historical_opportunity_scout", "search_lens": "Signed witnesses.",
                 "source_families": ["evidence"], "historical_references": [], "untrusted_material_locators": [],
                 "known_omissions": [], "coverage_limits": ["Only the original sign convention."]}
        first = save({**request, "historical_advisory": scope})
        self.assertEqual(first["status"], "completed", first)
        second = save({**request, "base_revision": first["result"]["revision"]})
        self.assertEqual(second["status"], "completed", second)
        record = read_context_revision(h.store, context_id="advisory-fixture")
        self.assertEqual(second["result"]["revision"], first["result"]["revision"])
        self.assertEqual(record.revision, second["result"]["revision"])
        self.assertEqual(list(record.record.document["historical_advisory_scope"]["coverage_limits"]),
                         scope["coverage_limits"])
        third = save({**request, "base_revision": record.revision, "historical_advisory": None})
        self.assertEqual(third["status"], "completed", third)
        self.assertEqual(read_context_revision(h.store, context_id="advisory-fixture").record.document["schema_version"], 1)

        # Two writers prepare identical new content from one base. The second
        # request is a distinct operation, and must see the intervening commit.
        first_edit, concurrent_edit = [
            h.prepare_context(h.role1, context_id="advisory-fixture", purpose="Revised scope.",
                              operation_id=operation_id)
            for operation_id in ("context-fixture.concurrent-first", "context-fixture.concurrent-second")
        ]
        accepted = h.commit_prepared_context(first_edit)
        with self.assertRaisesRegex(store.StaleCommandError, "target head is stale"):
            h.commit_prepared_context(concurrent_edit)
        self.assertEqual(read_context_revision(h.store, context_id="advisory-fixture").revision,
                         accepted.changed_heads[0].revision)

    def test_ordinary_context_edit_cannot_refresh_an_inherited_dependency_implicitly(self):
        h, write = self._ordinary_context_writer()
        material = [{"id": "mission:" + h.mission_id, "why": "Fixture scope."}]
        source = {"context_id": "context:source-fixture", "subject": "Source for an estimate.",
                  "question": "What bound is known?", "material": material}
        consumer = {**source, "context_id": "context:consumer-fixture"}

        first = write(source)
        self.assertEqual(first["status"], "completed", first)
        dependency = {"id": source["context_id"], "change_that_matters": "A revised bound.",
                      "dependent_judgment": "The estimate would need reconsideration."}
        original = write({**consumer, "dependencies": [dependency]})
        self.assertEqual(original["status"], "completed", original)
        advanced = write({**source, "base_revision": first["result"]["revision"], "subject": "A revised bound."})
        self.assertEqual(advanced["status"], "completed", advanced)
        edit = {**consumer, "base_revision": original["result"]["revision"],
                "material": [{"id": source["context_id"], "why": "Updated bound."}]}
        stale = write(edit)
        self.assertNotEqual(stale["status"], "completed", stale)
        self.assertIn("conflicting current revisions", stale["error"]["message"])
        reconciled = write({**edit, "dependencies": [dependency]})
        self.assertEqual(reconciled["status"], "completed", reconciled)

    def test_role1_edits_exact_strategy_without_republishing_other_bets(self):
        h = organization_store_fixture(self, quiesced=True)
        interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
                                         canonical_snapshot=h.fixture.canonical_snapshot)
        interface.admit_participant_runtime()
        h.lease = interface._writer_lease()
        role1 = h.bootstrap()

        def write(operation_id, fields):
            request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                       "operation": "record_strategy", "input": {"mission_continuation": "continue", **fields}}
            return interface.execute_participant_semantic_operation(request, binding=role1, operation_id=operation_id)

        def head():
            return deep_thaw(h.store.read_mission_strategy_head(h.mission_id))

        original_epoch = h.store.read_latest_executive_epoch_events(h.mission_id)
        self.assertTrue(original_epoch)
        context_id = "context.portfolio-comparison"
        h.save_context(role1, context_id=context_id, purpose="Distinguish the three portfolio questions.",
                       operation_id="strategy-test-context")
        context = {"id": "context:" + context_id}
        full = {
            "integrated_comparison": "Compare the two independent questions.",
            "causal_inputs": [{"source": context, "decision_consequence": "Use the exact inherited result."}],
            "reconsideration_conditions": [{"condition": "A normalized test fails.", "owner_refs": [context]}],
            "selected_bets": [
                {"bet": "A", "discriminator": "A test.", "owner_refs": [context],
                 "formal_request": {"purpose": "targeted_verification", "context": context}},
                {"bet": "B", "discriminator": "B test."}, {"bet": "C", "discriminator": "C test."},
            ],
        }
        # Every input, including the formal request and reconsideration condition,
        # must be resolved against the same live read transaction.
        read_connections = []
        resolve = interface._resolve_owner_selector
        def trace_selector(*args, **kwargs):
            connection = interface._store._direct_recovery_read_connection.get()
            self.assertIsNotNone(connection)
            self.assertTrue(connection.in_transaction)
            read_connections.append(connection)
            return resolve(*args, **kwargs)
        with patch.object(interface, "_resolve_owner_selector", side_effect=trace_selector):
            saved = write("strategy-initial", full)
        self.assertGreater(len(read_connections), 1)
        self.assertTrue(all(connection is read_connections[0] for connection in read_connections))
        self.assertEqual(saved["status"], "completed", saved)
        initial = head()
        orientation = interface.participant_orientation(binding=role1)["scientific_inheritance"]["current_strategy"]
        base = orientation["handle"]
        rows = {row["bet"]: i for i, row in enumerate(orientation["selected_bets"])}
        exploratory = "Which mixed statistic distinguishes constructions with equal marginals?"
        edited = write("strategy-selective", {"base_strategy": base, "bet_edits": [
            {"remove_at": rows["B"]}, {"at": rows["A"], "set": {"discriminator": "A sharper test."}},
            {"add": {"bet": exploratory}},
        ]})
        self.assertEqual(edited["status"], "completed", edited)
        updated = head()
        before = {row["bet"]: row for row in initial["payload"]["selected_bets"]}
        after = {row["bet"]: row for row in updated["payload"]["selected_bets"]}
        self.assertEqual(set(after), {"A", "C", exploratory})
        self.assertNotIn("discriminator", after[exploratory])
        self.assertEqual(after["A"], {**before["A"], "discriminator": "A sharper test."})
        self.assertEqual(after["C"], before["C"])
        for key, value in initial["payload"].items():
            if key != "selected_bets":
                self.assertEqual(updated["payload"][key], value, key)
        self.assertEqual(len(edited["result"]["formal_requests"]), 1)
        self.assertEqual(edited["result"]["formal_requests"][0]["bet"], "A")
        original = interface.original_participant_operation("strategy-selective", binding=role1)
        self.assertEqual(original["state"], "effects_recorded")
        self.assertEqual(updated["predecessor_revision"], initial["revision"])
        current = f"strategy:{updated['strategy_id']}@{updated['revision']}"
        oriented = interface.participant_orientation(binding=role1)["scientific_inheritance"]["current_strategy"]
        rows_now = {row["bet"]: i for i, row in enumerate(oriented["selected_bets"])}
        self.assertNotIn("discriminator", oriented["selected_bets"][rows_now[exploratory]])

        unsafe_full = {key: value for key, value in full.items() if key != "selected_bets"}
        for operation_id, fields in (
            ("formal-exploratory", {"base_strategy": current, "bet_edits": [{"at": rows_now[exploratory],
                "set": {"formal_request": {"purpose": "targeted_verification", "context": context}}}]}),
            ("clear-formal-test", {"base_strategy": current, "bet_edits": [{"at": rows_now["A"],
                "set": {"discriminator": None}}]}),
            ("stale", {"base_strategy": base, "bet_edits": [{"remove_at": rows["C"]}]}),
            ("bare", {"base_strategy": current}),
            ("ambiguous", {"base_strategy": current, "bet_edits": [{"at": 0, "set": {"bet": "E"}}, {"remove_at": 0}]}),
            ("missing", {"base_strategy": current, "bet_edits": [{"remove_at": 3}]}),
            ("mixed", {"base_strategy": current, "selected_bets": [], "bet_edits": [{"remove_at": 0}]}),
            ("omitted", unsafe_full),
        ):
            with self.subTest(operation_id=operation_id):
                response = write("strategy-reject-" + operation_id, fields)
                self.assertEqual(response["status"], "rejected", response)
                self.assertEqual(head(), updated)

        guide = project_model_usage(for_operation="record_strategy")
        example = deep_thaw(guide["examples"][0]["call"]["input"])
        example["base_strategy"] = current
        index_a = next(i for i, row in enumerate(updated["payload"]["selected_bets"]) if row["bet"] == "A")
        example["bet_edits"] = [
            {"at": index_a, "set": {"formal_request": None, "discriminator": None, "owner_refs": []}},
            {"at": rows_now[exploratory], "set": {"discriminator": "Compare their first mixed moment."}},
        ]
        cleared = write("strategy-clear-one-formal-request", example)
        self.assertEqual(cleared["status"], "completed", cleared)
        self.assertFalse(cleared["result"]["formal_requests"])
        after_clear = head()
        self.assertEqual(len(after_clear["payload"]["selected_bets"]), 3)
        self.assertFalse(next(row for row in after_clear["payload"]["selected_bets"] if row["bet"] == "A")["owner_refs"])
        after_formation = {row["bet"]: row for row in after_clear["payload"]["selected_bets"]}
        self.assertNotIn("discriminator", after_formation["A"])
        self.assertEqual(after_formation[exploratory]["discriminator"], "Compare their first mixed moment.")

        # The loser has already resolved its base and prepared the materialized
        # payload when a different authenticated operation wins the Store CAS.
        race_base = f"strategy:{after_clear['strategy_id']}@{after_clear['revision']}"
        actual_commit = interface._store.commit_strategy_revision
        def interleave(*args, **kwargs):
            with patch.object(interface._store, "commit_strategy_revision", actual_commit):
                winner = Context().run(write, "strategy-race-winner",
                                       {"base_strategy": race_base, "integrated_comparison": "A new comparison."})
                self.assertEqual(winner["status"], "completed", winner)
                return actual_commit(*args, **kwargs)
        with patch.object(interface._store, "commit_strategy_revision", side_effect=interleave):
            loser = write("strategy-race-loser", {"base_strategy": race_base, "bet_edits": [{"remove_at": 0}]})
        self.assertNotEqual(loser["status"], "completed", loser)
        winner_head = head()
        self.assertEqual(winner_head["revision"], after_clear["revision"] + 1)
        self.assertEqual(winner_head["payload"]["selected_bets"], after_clear["payload"]["selected_bets"])
        self.assertEqual(winner_head["payload"]["integrated_comparison"], "A new comparison.")
        formed_row = next(i for i, row in enumerate(winner_head["payload"]["selected_bets"]) if row["bet"] == exploratory)
        targeted = write("strategy-formalize-exploration", {
            "base_strategy": f"strategy:{winner_head['strategy_id']}@{winner_head['revision']}",
            "bet_edits": [{"at": formed_row, "set": {"formal_request": {
                "purpose": "targeted_verification", "context": context,
            }}}],
        })
        self.assertEqual(targeted["status"], "completed", targeted)
        self.assertEqual([r["discriminator"] for r in targeted["result"]["formal_requests"]],
                         ["Compare their first mixed moment."])
        unselected = write("strategy-clear-selected-bets", {**unsafe_full, "selected_bets": []})
        self.assertEqual(unselected["status"], "completed", unselected)
        self.assertFalse(head()["payload"]["selected_bets"])

        # The Context is current during preparation and advances before the write.
        # An unqualified reference must fail CAS. The exact older revision can
        # still be selected as historical input in a subsequent operation.
        historical = h.store.read_context_revision(context_id)["revision"]
        strategy_before_race = head()
        source_race_base = f"strategy:{strategy_before_race['strategy_id']}@{strategy_before_race['revision']}"
        def advance_dependency(*args, **kwargs):
            self.assertIsNone(interface._store._direct_recovery_read_connection.get())
            Context().run(h.save_context, role1, context_id=context_id,
                          purpose="The source has changed.", operation_id="strategy-source-race")
            return actual_commit(*args, **kwargs)
        with patch.object(interface._store, "commit_strategy_revision", side_effect=advance_dependency):
            stale = write("strategy-stale-source", {"base_strategy": source_race_base, "causal_inputs": [
                {"source": context, "decision_consequence": "Depends on the current source."}]})
        self.assertEqual(stale["error"]["code"], "mission_operation_state_conflict", stale)
        self.assertEqual(h.store.read_context_revision(context_id)["revision"], historical + 1)
        self.assertEqual(head(), strategy_before_race)
        historical_write = write("strategy-historical-source", {"base_strategy": source_race_base, "causal_inputs": [
            {"source": {**context, "revision": historical},
             "decision_consequence": "Depends on the exact earlier source."}]})
        self.assertEqual(historical_write["status"], "completed", historical_write)
        self.assertEqual(head()["payload"]["causal_inputs"][0]["source_ref"]["revision"], historical)
        self.assertEqual(h.store.read_latest_executive_epoch_events(h.mission_id), original_epoch)
        h.store.verify_integrity()

    def test_organization_targeted_usage_authenticates_original_role1_without_writing(self):
        h = organization_store_fixture(self)
        interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
                                          canonical_snapshot=h.fixture.canonical_snapshot)
        original_cut = h.store.read_metadata()

        def guide(name, binding=h.role1):
            return interface.read_organization({"mode": "usage", "for_operation": name}, binding=binding)

        full = interface.read_organization({"mode": "usage"}, binding=h.role1)
        self.assertEqual(set(full), {"operations", "binding", "authority"})
        target = guide("assign_work")
        self.assertEqual(target["operation"], "assign_work")
        self.assertEqual(target["required_inputs"], full["operations"]["assign_work"])
        self.assertIn("parent_assignment_id", target["required_inputs"])
        self.assertEqual(target["optional_inputs"], ["formal_scope"])
        self.assertEqual(target["assignment_roles"]["ordinary"], ["advisory", "helper", "researcher"])
        self.assertIn("admitter", target["assignment_roles"]["formal"])
        self.assertNotIn("closeout", str(target["assignment_roles"]))
        self.assertEqual(guide("read")["required_inputs"], ["id", "kind"])
        self.assertIn("after", guide("list")["optional_inputs"])
        self.assertEqual(guide("usage")["optional_inputs"], ["for_operation"])
        hidden = guide("reconcile_role1_mandate")
        self.assertEqual(hidden, guide("nonexistent_operation"))
        self.assertEqual(hidden["error"]["code"], "mission_usage_target_unavailable")
        self.assertEqual(hidden["correction"], {"operation": "usage", "input": {}})
        self.assertNotIn("reconcile_role1_mandate", full["operations"])
        self.assertIn("expected_revision", guide("reconcile_role1_mandate", None)["required_inputs"])
        stale = {**h.role1, "execution_id": h.role1["execution_id"] + ".stale"}
        with self.assertRaises(OrganizationError):
            guide("assign_work", stale)
        self.assertEqual(h.store.read_metadata(), original_cut)

    def test_candidate_preparation_freezes_references_then_rechecks_current_sources(self):
        h = organization_store_fixture(self, quiesced=True)
        interface = MissionInterface.open(h.store.paths.root, h.store.project_id, h.mission_id,
                                          canonical_snapshot=h.fixture.canonical_snapshot)
        interface.admit_participant_runtime()
        h.lease = interface._writer_lease()
        role = h.bootstrap()
        context_id = "context.candidate-read-cut"
        h.save_context(role, context_id=context_id, purpose="Original source.", operation_id="source-first")
        original_revision = h.store.read_context_revision(context_id)["revision"]
        selector = {"id": "context:" + context_id}
        identity = "candidate.single-read-cut"

        def write(operation_id, source):
            request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                       "operation": "record_candidate", "input": {
                           "candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
                           "exact_statement": "The cited Context has the stated purpose.",
                           "standing": {"status": "open", "basis": "Scoped staging claim."},
                           "supporting_refs": [source],
                       }}
            return interface.execute_participant_semantic_operation(request, binding=role, operation_id=operation_id)

        read = interface._resolve_owner_selector
        def require_snapshot(*args, **kwargs):
            self.assertIsNotNone(interface._store._direct_recovery_read_connection.get())
            return read(*args, **kwargs)

        commit = interface._store.commit_candidate_revision
        def advance_source(*args, **kwargs):
            self.assertIsNone(interface._store._direct_recovery_read_connection.get())
            Context().run(h.save_context, role, context_id=context_id,
                          purpose="Updated source.", operation_id="source-second")
            return commit(*args, **kwargs)

        with patch.object(interface, "_resolve_owner_selector", side_effect=require_snapshot):
            with patch.object(interface._store, "commit_candidate_revision", side_effect=advance_source):
                stale = write("candidate-stale-source", selector)
            self.assertEqual(stale["error"]["code"], "mission_operation_state_conflict", stale)
            prior = write("candidate-historical-source", {**selector, "revision": original_revision})
        self.assertEqual(prior["status"], "completed", prior)
        saved = h.store.read_candidate_revision(mission_id=h.mission_id, candidate_id=identity)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["payload"]["supporting_refs"][0]["revision"], original_revision)

    @staticmethod
    def _interface(harness):
        return MissionInterface.open(harness.store.paths.root,
            expected_project_id=harness.store.project_id,
            expected_mission_id=harness.mission_id)

    @staticmethod
    def _writer_state(harness):
        with harness.store.snapshot_connection() as connection:
            writers = tuple(tuple(row) for row in connection.execute(
                "SELECT * FROM writer_epoch ORDER BY epoch"))
        return dict(harness.store.read_metadata()), writers

    def test_generated_role1_mandate_follows_current_mission_on_original_organization(self):
        from research_core.mission_organization import GENERATED_ROLE1_MANDATES, ROLE1_MISSION_MANDATE, role1_responsibility_id
        h = organization_store_fixture(self, quiesced=True)
        interface = self._interface(h)
        self.assertNotIn("role1_mandate_transition", interface.admit_participant_runtime())
        original = next(value for value in GENERATED_ROLE1_MANDATES if "Continuation Checkpoint" in value)
        interface.execute_organization_operation({"operation_id": "former-host-bootstrap", "operation": "bootstrap",
            "input": {"participant_id": "original-role1", "launch_id": "original-launch",
                      "mandate": original, "maintenance_scopes": []}}, host_action=True)
        identity = role1_responsibility_id(h.mission_id)
        read = lambda revision=None: h.store.read_mission_organization_record(h.mission_id, "responsibility", identity, revision)
        before = read()
        transition = interface.admit_participant_runtime()["role1_mandate_transition"]
        self.assertEqual(transition, {"responsibility_id": identity, "original": original, "current": ROLE1_MISSION_MANDATE,
            "expected": {"expected_revision": before["revision"], "expected_payload_digest": before["payload_digest"]}})
        request = {"operation_id": "adopt-original-mission-owned-purpose", "operation": "reconcile_role1_mandate",
                   "input": transition["expected"]}
        first = interface.execute_organization_operation(request, host_action=True)
        self.assertFalse(first["replayed"])
        self.assertTrue(interface.execute_organization_operation(request, host_action=True)["replayed"])
        after = read()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(dict(after["document"]), {**dict(before["document"]), "mandate": ROLE1_MISSION_MANDATE})
        self.assertEqual(read(before["revision"]), before)
        self.assertEqual(interface.admit_participant_runtime()["role1_mandate_transition"], {**transition, "expected": None})

    def test_quiesced_participant_admission_precedes_real_interface_bootstrap(self):
        h = organization_store_fixture(self, quiesced=True)
        before, writers = self._writer_state(h)
        self.assertEqual(before["lifecycle"], "quiesced")
        self.assertIsNone(before["current_writer_epoch"])
        self.assertIsNone(h.store.read_active_executive_epoch(h.mission_id))
        interface = self._interface(h)
        admitted = interface.admit_participant_runtime()
        h.lease = h.store.reissue_writer_lease(attest_current_principal())
        self.assertEqual(dict(admitted), {
            "status": "admitted", "mission_id": h.mission_id,
            "runtime_kind": "research", "admitted_result_digest": None,
            "writer_epoch": h.lease.epoch,
            "writer_owner": stable_principal_owner_binding(attest_current_principal()),
            "writer_creation_basis": "participant-runtime:" + h.mission_id,
            "project_commit": before["current_project_commit"],
            "current_root_digest": before["current_root_digest"],
            "canonical_authority_digest": before["canonical_authority_digest"],
        })
        after, admitted_writers = self._writer_state(h)
        self.assertEqual(len(admitted_writers), len(writers) + 1)
        self.assertEqual(after["current_writer_epoch"], h.lease.epoch)
        self.assertEqual(after["lifecycle"], "active")
        for key in ("current_project_commit", "current_root_digest", "canonical_authority_digest"):
            self.assertEqual(after[key], before[key])
        # A lost admission reply is recovered from the same durable writer.
        self.assertEqual(self._interface(h).admit_participant_runtime(), admitted)
        self.assertEqual(self._writer_state(h), (after, admitted_writers))
        request = {"operation_id": "runtime-admission.bootstrap", "operation": "bootstrap",
            "input": {"participant_id": "p.runtime.role1", "launch_id": "l.runtime.role1",
                "mandate": "Resolve RH through sustained scientific work.", "maintenance_scopes": []}}
        first = interface.execute_organization_operation(request, host_action=True)
        self.assertEqual(first["status"], "completed")
        self.assertFalse(first["replayed"])
        responsibility = h.store.read_mission_organization_record(
            h.mission_id, "responsibility", role1_responsibility_id(h.mission_id))
        self.assertEqual(responsibility["document"]["current_holder_participant_id"], "p.runtime.role1")
        committed = self._writer_state(h)
        replay = self._interface(h).execute_organization_operation(request, host_action=True)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["result"], first["result"])
        self.assertEqual(replay["changes"], first["changes"])
        self.assertEqual(self._writer_state(h), committed)
        self.assertIsNone(h.store.read_active_executive_epoch(h.mission_id))

    def test_stopped_participant_restart_preserves_organization_and_admits_next_effect(self):
        h = organization_store_fixture(self, quiesced=True)
        first = self._interface(h).admit_participant_runtime()
        h.lease = h.store.reissue_writer_lease(attest_current_principal())
        h.role1 = h.bootstrap()
        records = h.store.read_mission_organization_records(h.mission_id)
        current = h.store.read_metadata()
        h.store.release_writer(h.lease,
            expected_project_commit=int(current["current_project_commit"]),
            expected_root_digest=str(current["current_root_digest"]),
            expected_canonical_authority_digest=h.fixture.authority_digest)
        stopped, writers = self._writer_state(h)
        self.assertEqual(stopped["lifecycle"], "quiesced")
        interface = self._interface(h)
        resumed = interface.admit_participant_runtime()
        h.lease = h.store.reissue_writer_lease(attest_current_principal())
        self.assertEqual(resumed["writer_epoch"], first["writer_epoch"] + 1)
        self.assertEqual(resumed["project_commit"], stopped["current_project_commit"])
        self.assertEqual(resumed["current_root_digest"], stopped["current_root_digest"])
        self.assertEqual(h.store.read_mission_organization_records(h.mission_id), records)
        self.assertEqual(len(self._writer_state(h)[1]), len(writers) + 1)
        admitted_state = self._writer_state(h)
        for key in ("current_project_commit", "current_root_digest", "canonical_authority_digest"):
            self.assertEqual(admitted_state[0][key], stopped[key])
        self.assertEqual(self._interface(h).admit_participant_runtime(), resumed)
        self.assertEqual(self._writer_state(h), admitted_state)
        observation = {"observation_id": "runtime-admission.retained-output",
            "material_kind": "output", "content": "Retained participant output after restart.\n"}
        captured = interface.capture_participant_material_observation(observation, binding=h.role1)
        capture_id = captured["material_id"].removeprefix("capture:")
        self.assertEqual(dict(captured), {"material_id": "capture:" + capture_id,
            "revision": 1, "custody_status": "store_cas_verified", "canonical_effect": "none"})
        record = read_raw_capture(h.store, capture_id=capture_id)
        artifact = read_raw_capture_artifact(h.store, cas=interface._cas,
            mission_id=h.mission_id, capture_id=capture_id, artifact_ordinal=0)
        self.assertEqual(artifact.content_bytes, observation["content"].encode("utf-8"))
        self.assertEqual((record.project_id, record.mission_id, record.observation_id),
            (h.store.project_id, h.mission_id, observation["observation_id"]))
        self.assertIsNone(record.executive_epoch_id)
        self.assertEqual(record.assignment_id, h.role1["native_thread_id"])
        self.assertEqual(deep_thaw(record.provenance), {
            "bridge": "managed_participant_observation", **h.role1,
            "responsibility_id": role1_responsibility_id(h.mission_id), "assignment_id": None,
            "observation_id": observation["observation_id"], "material_kind": "output"})
        captured_state = self._writer_state(h)
        self.assertEqual(captured_state[0]["current_project_commit"],
            admitted_state[0]["current_project_commit"] + 1)
        self.assertEqual(captured_state[1], admitted_state[1])
        self.assertEqual(captured_state[0]["canonical_authority_digest"],
            admitted_state[0]["canonical_authority_digest"])
        self.assertEqual(h.store.read_mission_organization_records(h.mission_id), records)
        self.assertEqual(interface.capture_participant_material_observation(
            observation, binding=h.role1), captured)
        self.assertEqual(self._writer_state(h), captured_state)
        result = interface.execute_organization_operation({
            "operation_id": "runtime-admission.retained-report", "operation": "report_execution",
            "input": {**h.role1, "execution_state": "stopped"}}, host_action=True)
        self.assertEqual(result["status"], "completed")
        participant = h.store.read_mission_organization_record(
            h.mission_id, "participant", h.role1["participant_id"])
        self.assertEqual(participant["document"]["execution_state"], "stopped")
        self.assertEqual(participant["document"]["execution_id"], h.role1["execution_id"])
        self.assertIsNone(h.store.read_active_executive_epoch(h.mission_id))

    def test_parent_owned_native_helper_capture_preserves_real_store_lineage_and_replay(self):
        h = organization_store_fixture(self, quiesced=True)
        interface = self._interface(h)
        # Facade capture reissues the writer to the real Host principal; use
        # runtime admission rather than the direct Store fixture's test owner.
        interface.admit_participant_runtime()
        h.lease = h.store.reissue_writer_lease(attest_current_principal())
        h.role1 = h.bootstrap()
        before = self._writer_state(h)
        organization = h.store.read_mission_organization_records(h.mission_id)
        lineage = {"root_thread_id": h.role1["native_thread_id"],
            "parent_thread_id": h.role1["native_thread_id"], "child_thread_id": "native.internal-helper"}
        observation = {"observation_id": "native-helper.retained-output", "material_kind": "output",
            "content": "An attributed helper result, conditional on its stated assumptions.\n",
            "native_lineage": lineage}
        receipt = interface.capture_participant_material_observation(observation, binding=h.role1)
        capture_id = receipt["material_id"].removeprefix("capture:")
        capture = read_raw_capture(h.store, capture_id=capture_id)
        artifact = read_raw_capture_artifact(h.store, cas=interface._cas,
            mission_id=h.mission_id, capture_id=capture_id, artifact_ordinal=0)
        self.assertEqual(artifact.content_bytes, observation["content"].encode("utf-8"))
        self.assertEqual(deep_thaw(capture.provenance)["native_lineage"], lineage)
        self.assertEqual(capture.provenance["native_thread_id"], h.role1["native_thread_id"])
        self.assertEqual(capture.assignment_id, h.role1["native_thread_id"])
        self.assertEqual(h.store.read_mission_organization_records(h.mission_id), organization)
        captured = self._writer_state(h)
        self.assertEqual(captured[1], before[1])
        self.assertEqual(captured[0]["current_project_commit"], before[0]["current_project_commit"] + 1)
        self.assertEqual(interface.capture_participant_material_observation(observation, binding=h.role1), receipt)
        self.assertEqual(self._writer_state(h), captured)
        for invalid in [
                {**lineage, "root_thread_id": "other.native.root"},
                {**lineage, "parent_thread_id": lineage["child_thread_id"]}]:
            with self.assertRaisesRegex(ValueError, "native lineage"):
                interface.capture_participant_material_observation({**observation,
                    "observation_id": "native-helper.invalid-output", "native_lineage": invalid}, binding=h.role1)
            self.assertEqual(self._writer_state(h), captured)

    def test_invalid_admission_and_ordinary_participant_operation_do_not_claim_writer(self):
        h = organization_store_fixture(self, quiesced=True)
        before = self._writer_state(h)
        principal = attest_current_principal()
        for label, values, error in (
            ("absent Mission", {"mission_id": "mission.absent", "principal_attestation": principal,
                "expected_canonical_authority_digest": h.fixture.authority_digest}, store.StaleCommandError),
            ("changed authority", {"mission_id": h.mission_id, "principal_attestation": principal,
                "expected_canonical_authority_digest": "0" * 64}, store.StaleCommandError),
            ("caller-authored principal", {"mission_id": h.mission_id,
                "principal_attestation": principal.to_safe_mapping(),
                "expected_canonical_authority_digest": h.fixture.authority_digest}, WorkspacePathError),
        ):
            with self.subTest(case=label):
                with self.assertRaises(error):
                    h.store.admit_mission_participant_writer(**values)
                self.assertEqual(self._writer_state(h), before)
        with self.assertRaises(store.StaleWriterError):
            self._interface(h).execute_organization_operation({
                "operation_id": "runtime-admission.unauthorized-bootstrap", "operation": "bootstrap",
                "input": {"participant_id": "p.unadmitted", "launch_id": "l.unadmitted",
                    "mandate": "Must not claim a writer through an ordinary operation.", "maintenance_scopes": []}},
                binding={"participant_id": "p.unadmitted", "execution_id": "execution.unadmitted",
                         "native_thread_id": "native.unadmitted"})
        self.assertEqual(self._writer_state(h), before)
        original_claim = h.store._claim_writer_in_transaction
        def interrupt_after_claim(*args, **kwargs):
            original_claim(*args, **kwargs)
            raise RuntimeError("interrupted after the real writer claim")
        with patch.object(h.store, "_claim_writer_in_transaction", side_effect=interrupt_after_claim) as claimed:
            with self.assertRaisesRegex(RuntimeError, "after the real writer claim"):
                h.store.admit_mission_participant_writer(mission_id=h.mission_id,
                    principal_attestation=attest_current_principal(),
                    expected_canonical_authority_digest=h.fixture.authority_digest)
            claimed.assert_called_once()
        self.assertEqual(self._writer_state(h), before)
        # Genuine, but differently owned, stopped custody is not an admission
        # grant for the current OS principal merely because no writer is active.
        metadata = h.store.read_metadata()
        other = h.store.claim_writer(owner="organization-other-host",
            creation_basis="different stopped fixture custodian",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=h.fixture.authority_digest)
        h.store.release_writer(other,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=h.fixture.authority_digest)
        different_custody = self._writer_state(h)
        with self.assertRaises(store.StaleWriterError):
            self._interface(h).admit_participant_runtime()
        self.assertEqual(self._writer_state(h), different_custody)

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
