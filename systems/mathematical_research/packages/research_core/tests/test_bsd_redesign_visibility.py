"""Focused visibility tests for Strategy freshness, scientific Context activity, and organization summaries."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from current_participant_admission_fixture import _assign_formal, _evidence_ref
import test_bsd_mission_genesis_cli as bsd_genesis
from test_bsd_opening_science import BSDOpeningScienceTests
from research_core.executive_orientation import strategy_field_last_changed_revisions
from research_core.mission_operation_contract import (
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    validate_semantic_result,
)
from research_core.research_model import deep_thaw
from research_core.scientific_target import BSD


class _SqliteSnapshotStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def snapshot_connection(self):
        yield self._connection


class StrategyFieldFreshnessNormalizationTests(unittest.TestCase):
    def test_json_formatting_differences_do_not_create_false_mismatches(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute(
            "CREATE TABLE strategy_revision ("
            "object_id TEXT NOT NULL, "
            "revision INTEGER NOT NULL, "
            "payload_json TEXT NOT NULL, "
            "PRIMARY KEY (object_id, revision))"
        )
        rev1 = json.dumps(
            {
                "integrated_comparison": "Keep line A ahead of line B.",
                "serious_opportunities": [{"opportunity": "Line B", "why": "Independent test"}],
                "reconsideration_conditions": [{"condition": "Bound fails", "owner_refs": []}],
            },
            indent=2,
            sort_keys=False,
        )
        # Same semantic values for serious_opportunities and reconsideration_conditions,
        # with different key order and compact formatting; integrated_comparison changed at rev 2.
        rev2 = (
            '{"integrated_comparison":"Updated at revision 2.",'
            '"serious_opportunities":[{"why":"Independent test","opportunity":"Line B"}],'
            '"reconsideration_conditions":[{"owner_refs":[],"condition":"Bound fails"}]}'
        )
        # Unchanged at rev 3 except unrelated field.
        rev3 = (
            '{"integrated_comparison":"Updated at revision 2.",'
            '"serious_opportunities":[  {"opportunity": "Line B", "why": "Independent test"} ],'
            '"reconsideration_conditions":[{"condition":"Bound fails","owner_refs":[]}]}'
        )
        connection.executemany(
            "INSERT INTO strategy_revision(object_id, revision, payload_json) VALUES (?, ?, ?)",
            [("strategy.1", 1, rev1), ("strategy.1", 2, rev2), ("strategy.1", 3, rev3)],
        )
        store = _SqliteSnapshotStore(connection)
        self.assertEqual(
            strategy_field_last_changed_revisions(store, strategy_id="strategy.1", up_to_revision=1),
            {
                "integrated_comparison": 1,
                "serious_opportunities": 1,
                "reconsideration_conditions": 1,
            },
        )
        self.assertEqual(
            strategy_field_last_changed_revisions(store, strategy_id="strategy.1", up_to_revision=3),
            {
                "integrated_comparison": 2,
                "serious_opportunities": 1,
                "reconsideration_conditions": 1,
            },
        )


@unittest.skipUnless(
    os.name == "posix"
    and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
    and os.environ.get("RH_NATIVE_INDEX_SHA256"),
    "requires the Linux staging-admitted native library",
)
class BsdRedesignVisibilityTests(unittest.TestCase):
    run_genesis = bsd_genesis.BSDMissionGenesisCliTests.run_genesis

    def setUp(self) -> None:
        bsd_genesis.BSDMissionGenesisCliTests.setUp(self)
        self.interface, self.h = bsd_genesis.BSDMissionGenesisCliTests.open_organization(self)
        BSDOpeningScienceTests.initialize(self)
        self.interface.admit_participant_runtime()
        self.h.lease = self.interface._writer_lease()
        self.role1 = self.h.bootstrap(
            scopes=(
                {
                    "owner_kind": "context",
                    "owner_id": "context.bsd.scientific",
                    "treatment_ids": None,
                },
            )
        )
        self.h.role1 = self.role1

    def _orient(self, binding):
        response = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "orient",
                "input": {},
            },
            binding=binding,
        )
        self.assertEqual(response["status"], "completed", response)
        validate_semantic_result("orient", response)
        return response["result"]["orientation"]

    def _record_strategy(self, operation_id: str, strategy_input: dict):
        response = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "record_strategy",
                "input": {"mission_continuation": "continue", **strategy_input},
            },
            binding=self.role1,
            operation_id=operation_id,
        )
        self.assertEqual(response["status"], "completed", response)
        validate_semantic_result("record_strategy", response)
        return response["result"]

    def _publish_bsd_claim(
        self,
        *,
        author,
        context_ref,
        label: str,
        claim_id: str,
        statement: str,
        expected_head=None,
    ):
        cand_id = f"candidate.vis-{label}"
        recorded = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "record_candidate",
                "input": {
                    "candidate_id": "candidate:" + cand_id,
                    "proposal_kind": "lemma",
                    "exact_statement": statement,
                    "mechanism": "Direct algebraic verification in the stated fixture domain.",
                    "scope_and_reach": "Bounded visibility fixture claim.",
                    "standing": {"status": "open", "basis": "Submitted for single-review publication."},
                    "non_inferences": ["No complete-target verdict."],
                },
            },
            binding=author,
            operation_id=f"vis.candidate.{label}",
        )
        self.assertEqual(recorded["status"], "completed", recorded)
        saved = self.h.store.read_candidate_revision(
            mission_id=self.h.mission_id, candidate_id=cand_id
        )
        candidate_ref = {
            "id": "candidate:" + cand_id,
            "revision": saved["revision"],
            "payload_sha256": saved["payload_digest"],
        }
        opened = self.interface.open_participant_admission_case(
            {
                "candidate_ref": candidate_ref,
                "intermediate": {
                    "claim_id": claim_id,
                    "expected_head": expected_head,
                    "dependencies": [],
                    "change_basis": f"Publish {claim_id} ({label}).",
                },
            },
            binding=self.role1,
            operation_id=f"vis.open.{label}",
        )
        case = _evidence_ref(opened["case_ref"])
        target = {
            "kind": "evidence",
            "identity": case.evidence_id,
            "revision": case.revision,
            "payload_sha256": case.payload_sha256,
        }
        reviewer, grant = _assign_formal(
            self.h,
            self.interface,
            context_ref,
            "admission_reviewer",
            target,
            name=f"vis-reviewer-{label}",
        )
        published = self.interface.execute_participant_formal(
            {
                "mode": "submit",
                "disposition": "no_material_objection",
                "review_finding": "Checked the exact claim on the specified domain.",
            },
            grant=grant,
            binding=reviewer,
            operation_id=f"vis.review.{label}",
        )
        self.assertEqual(published["canonical_effect"], "published_intermediate_claim")
        return deep_thaw(published["published_claim"])

    def test_record_strategy_honest_readback_and_orientation_field_revisions(self) -> None:
        initial = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        self.assertEqual(
            initial["field_revisions"],
            {
                "integrated_comparison": 1,
                "serious_opportunities": 1,
                "reconsideration_conditions": 1,
            },
        )
        self.assertEqual(
            initial["portfolio_counts"],
            {
                "selected_bets": len(initial["selected_bets"]),
                "causal_inputs": len(initial["causal_inputs"]),
                "owner_refs": len(initial["owner_refs"]),
            },
        )

        context = {"id": "context:context.bsd.scientific"}
        sentinel = "COMPARISON_REV_2_SENTINEL_PROSE"
        rev2 = self._record_strategy(
            "vis-strategy-rev2",
            {
                "base_strategy": initial["handle"],
                "integrated_comparison": sentinel,
                "causal_inputs": [
                    {"source": context, "decision_consequence": "Anchor Strategy to the scientific Context."}
                ],
                "serious_opportunities": [
                    {
                        "relationship": "alternative",
                        "opportunity": context,
                        "qualitative_opportunity_cost": "Deferring direct analytic certification delays independent L''(E,1) control.",
                    }
                ],
                "selected_bets": [
                    {"bet": "Bet Alpha", "discriminator": "Alpha check.", "owner_refs": [context]},
                    {"bet": "Bet Beta", "discriminator": "Beta check."},
                ],
                "reconsideration_conditions": [
                    {"condition": "Reconsider if Alpha check fails.", "owner_refs": [context]}
                ],
                "owner_refs": [context],
            },
        )
        self.assertEqual(rev2["revision"], 2)
        self.assertIn("integrated_comparison", rev2["committed_changes"])
        self.assertIn("serious_opportunities", rev2["committed_changes"])
        self.assertIn("reconsideration_conditions", rev2["committed_changes"])
        self.assertIn("selected_bets", rev2["committed_changes"])
        self.assertEqual(
            rev2["carried_forward_revisions"],
            {
                "integrated_comparison": {"revision": 2, "carried_forward": False},
                "serious_opportunities": {"revision": 2, "carried_forward": False},
                "reconsideration_conditions": {"revision": 2, "carried_forward": False},
            },
        )
        self.assertNotIn(sentinel, rev2["semantic_summary"])
        self.assertTrue(rev2["semantic_summary"].startswith("Committed Strategy revision 2 (updated: "))

        orient2 = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        self.assertEqual(
            orient2["field_revisions"],
            {
                "integrated_comparison": 2,
                "serious_opportunities": 2,
                "reconsideration_conditions": 2,
            },
        )
        self.assertEqual(
            orient2["portfolio_counts"],
            {"selected_bets": 2, "causal_inputs": 1, "owner_refs": 1},
        )

        # Selective bet_edits at rev 3 carries forward integrated_comparison,
        # serious_opportunities, and reconsideration_conditions from rev 2.
        rev3 = self._record_strategy(
            "vis-strategy-rev3-bet-edits",
            {
                "base_strategy": orient2["handle"],
                "bet_edits": [
                    {"at": 0, "set": {"discriminator": "Sharper Alpha check."}},
                    {"add": {"bet": "Bet Gamma"}},
                ],
            },
        )
        self.assertEqual(rev3["revision"], 3)
        self.assertEqual(rev3["committed_changes"], ["selected_bets"])
        self.assertEqual(
            rev3["carried_forward_revisions"],
            {
                "integrated_comparison": {"revision": 2, "carried_forward": True},
                "serious_opportunities": {"revision": 2, "carried_forward": True},
                "reconsideration_conditions": {"revision": 2, "carried_forward": True},
            },
        )
        self.assertEqual(
            rev3["semantic_summary"],
            "Committed Strategy revision 3 (updated: selected_bets; carried forward: "
            "integrated_comparison@2, serious_opportunities@2, reconsideration_conditions@2).",
        )
        self.assertNotIn(sentinel, rev3["semantic_summary"])

        orient3 = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        self.assertEqual(
            orient3["field_revisions"],
            {
                "integrated_comparison": 2,
                "serious_opportunities": 2,
                "reconsideration_conditions": 2,
            },
        )
        self.assertEqual(
            orient3["portfolio_counts"],
            {"selected_bets": 3, "causal_inputs": 1, "owner_refs": 1},
        )

        # Partial update of integrated_comparison only at rev 4.
        rev4 = self._record_strategy(
            "vis-strategy-rev4-partial-ic",
            {
                "base_strategy": orient3["handle"],
                "integrated_comparison": "Updated comparison at rev 4 without changing opportunities.",
            },
        )
        self.assertEqual(rev4["revision"], 4)
        self.assertEqual(rev4["committed_changes"], ["integrated_comparison"])
        self.assertEqual(
            rev4["carried_forward_revisions"],
            {
                "integrated_comparison": {"revision": 4, "carried_forward": False},
                "serious_opportunities": {"revision": 2, "carried_forward": True},
                "reconsideration_conditions": {"revision": 2, "carried_forward": True},
            },
        )
        self.assertEqual(
            rev4["semantic_summary"],
            "Committed Strategy revision 4 (updated: integrated_comparison; carried forward: "
            "serious_opportunities@2, reconsideration_conditions@2).",
        )
        self.assertNotIn("Updated comparison at rev 4", rev4["semantic_summary"])

        orient4 = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        self.assertEqual(
            orient4["field_revisions"],
            {
                "integrated_comparison": 4,
                "serious_opportunities": 2,
                "reconsideration_conditions": 2,
            },
        )

        # Semantic no-op against rev 4 reports unchanged and honest carry-forward.
        noop = self._record_strategy(
            "vis-strategy-rev4-noop",
            {
                "base_strategy": orient4["handle"],
                "integrated_comparison": "Updated comparison at rev 4 without changing opportunities.",
            },
        )
        self.assertEqual(noop["revision"], 4)
        self.assertEqual(noop["committed_changes"], [])
        self.assertEqual(
            noop["carried_forward_revisions"],
            {
                "integrated_comparison": {"revision": 4, "carried_forward": False},
                "serious_opportunities": {"revision": 2, "carried_forward": True},
                "reconsideration_conditions": {"revision": 2, "carried_forward": True},
            },
        )
        self.assertEqual(
            noop["semantic_summary"],
            "Strategy revision 4 unchanged (carried forward: "
            "serious_opportunities@2, reconsideration_conditions@2).",
        )

    def test_scientific_context_activity_since_root_and_exposed_child_heads(self) -> None:
        exec_binding = self.h.investigation(self.role1, identity="investigation.admission-fixture")
        author = self.h.assignment(
            self.role1,
            responsibility_id="investigation.admission-fixture",
            identity="assignment.science-author",
            role="researcher",
        )
        root_row = self.h.store.read_context_revision("context.bsd.scientific")
        context_ref = {
            "id": "context:context.bsd.scientific",
            "revision": root_row["revision"],
            "payload_sha256": root_row["payload_digest"],
        }

        science0 = self._orient(self.role1)["scientific_inheritance"]["scientific_context"]
        self.assertEqual(science0["state"], "available")
        self.assertIsInstance(science0["root_updated_at"], str)
        self.assertTrue(science0["root_updated_at"])
        self.assertEqual(
            science0["activity_since_root"],
            {
                "new_published_claim_identities": 0,
                "revised_published_claims": 0,
                "strategy_revisions": 0,
            },
        )
        self.assertEqual(science0["exposed_child_heads"], [])
        self.assertEqual(science0["source_changes"], [])

        # Publish two new claim identities and one revision to an existing claim,
        # plus one Strategy revision after root_updated_at.
        claim_a_v1 = self._publish_bsd_claim(
            author=author,
            context_ref=context_ref,
            label="alpha-v1",
            claim_id="claim.BSD-VIS-ALPHA",
            statement="For every positive integer n, n^2 >= n.",
        )
        self._publish_bsd_claim(
            author=author,
            context_ref=context_ref,
            label="alpha-v2",
            claim_id="claim.BSD-VIS-ALPHA",
            statement="For every integer n >= 1, n^2 >= n with equality iff n = 1.",
            expected_head=claim_a_v1,
        )
        self._publish_bsd_claim(
            author=author,
            context_ref=context_ref,
            label="beta-v1",
            claim_id="claim.BSD-VIS-BETA",
            statement="Every prime p >= 2 divides p!.",
        )
        strat_handle = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]["handle"]
        self._record_strategy(
            "vis-activity-strategy-rev2",
            {
                "base_strategy": strat_handle,
                "integrated_comparison": "Record one Strategy revision after root scientific Context.",
            },
        )

        science1 = self._orient(self.role1)["scientific_inheritance"]["scientific_context"]
        self.assertEqual(science1["root_updated_at"], science0["root_updated_at"])
        self.assertEqual(
            science1["activity_since_root"],
            {
                "new_published_claim_identities": 2,
                "revised_published_claims": 1,
                "strategy_revisions": 1,
            },
        )
        # source_changes remains strictly separate from activity_since_root.
        self.assertEqual(science1["source_changes"], [])

        # Investigation executive creates a v3 child Context and Role1 exposes one treatment from it.
        child_id = "context.bsd.child.line"
        created_child = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "record_context",
                "input": {
                    "mode": "scientific",
                    "updates": [
                        {
                            "context_id": "context:" + child_id,
                            "expected_head": None,
                            "create": {
                                "schema_version": 3,
                                "kind": "first_class_context",
                                "project_id": BSD.project_id,
                                "mission_id": self.h.mission_id,
                                "context_id": child_id,
                                "purpose": "Investigation-local scientific account.",
                                "question": "What does the local line currently establish?",
                                "treatments": {
                                    "child-alpha": {
                                        "question": "Local alpha question?",
                                        "account": "Initial child alpha account.",
                                        "qualifications": ["Scoped to this line."],
                                        "sources": [],
                                    },
                                    "child-beta": {
                                        "question": "Local beta question?",
                                        "account": "Unexposed sibling treatment.",
                                        "qualifications": ["Not exposed on root."],
                                        "sources": [],
                                    },
                                },
                                "exposed_treatments": [],
                                "known_omissions": [],
                                "restricted_uses": [],
                                "restrictions": ["Preserve exact local scope."],
                                "independence_treatment": {
                                    "approach": "Local scientific synthesis, not formal review."
                                },
                            },
                            "patch": None,
                        }
                    ],
                    "exposure_required": [],
                },
            },
            binding=exec_binding,
            operation_id="vis-create-child-context",
        )
        self.assertEqual(created_child["status"], "completed", created_child)

        patched_root = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "record_context",
                "input": {
                    "mode": "scientific",
                    "updates": [
                        {
                            "context_id": "context:context.bsd.scientific",
                            "expected_head": {
                                "kind": "context",
                                "identity": "context.bsd.scientific",
                                "revision": root_row["revision"],
                                "payload_sha256": root_row["payload_digest"],
                            },
                            "create": None,
                            "patch": {
                                "insert": {},
                                "replace": {},
                                "remove": [],
                                "exposure_add": [
                                    {"context_id": child_id, "treatment_id": "child-alpha"}
                                ],
                                "exposure_remove": [],
                                "metadata_replace": {},
                            },
                        }
                    ],
                    "exposure_required": [],
                },
            },
            binding=self.role1,
            operation_id="vis-expose-child-on-root",
        )
        self.assertEqual(patched_root["status"], "completed", patched_root)

        science2 = self._orient(self.role1)["scientific_inheritance"]["scientific_context"]
        self.assertGreater(science2["root_updated_at"], science0["root_updated_at"])
        self.assertEqual(
            science2["activity_since_root"],
            {
                "new_published_claim_identities": 0,
                "revised_published_claims": 0,
                "strategy_revisions": 0,
            },
        )
        self.assertEqual(len(science2["exposed_child_heads"]), 1)
        child_head1 = science2["exposed_child_heads"][0]
        self.assertEqual(child_head1["context_id"], child_id)
        self.assertEqual(child_head1["treatment_id"], "child-alpha")
        self.assertEqual(child_head1["head_revision"], 1)
        self.assertTrue(child_head1["updated_at"])

        # Updating the child advances exposed_child_heads while root stays at rev 2.
        child_row1 = self.h.store.read_context_revision(child_id)
        updated_child = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "record_context",
                "input": {
                    "mode": "scientific",
                    "updates": [
                        {
                            "context_id": "context:" + child_id,
                            "expected_head": {
                                "kind": "context",
                                "identity": child_id,
                                "revision": child_row1["revision"],
                                "payload_sha256": child_row1["payload_digest"],
                            },
                            "create": None,
                            "patch": {
                                "insert": {},
                                "replace": {
                                    "child-alpha": {
                                        "question": "Local alpha question?",
                                        "account": "Revised child alpha account.",
                                        "qualifications": ["Scoped to this line."],
                                        "sources": [],
                                    }
                                },
                                "remove": [],
                                "exposure_add": [],
                                "exposure_remove": [],
                                "metadata_replace": {},
                            },
                        }
                    ],
                    "exposure_required": [],
                },
            },
            binding=exec_binding,
            operation_id="vis-update-child-context",
        )
        self.assertEqual(updated_child["status"], "completed", updated_child)

        science3 = self._orient(self.role1)["scientific_inheritance"]["scientific_context"]
        self.assertEqual(science3["root_reference"]["revision"], 2)
        self.assertEqual(len(science3["exposed_child_heads"]), 1)
        child_head2 = science3["exposed_child_heads"][0]
        self.assertEqual(child_head2["head_revision"], 2)
        self.assertGreaterEqual(child_head2["updated_at"], child_head1["updated_at"])

    def test_participant_orientation_organization_summary_scopes_and_states(self) -> None:
        exec_alpha = self.h.investigation(self.role1, identity="investigation.alpha")
        exec_beta = self.h.investigation(self.role1, identity="investigation.beta")
        # Stop investigation.beta's holder while leaving investigation.beta lifecycle active.
        self.h.apply("report_execution", {**exec_beta, "execution_state": "stopped"}, host=True)

        # Assignments under investigation.alpha:
        a_running = self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.running",
            role="researcher",
        )
        a_susp_holder = self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.suspended-holder",
            role="researcher",
        )
        self.h.apply("report_execution", {**a_susp_holder, "execution_state": "suspended"}, host=True)
        a_stop_holder = self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.stopped-holder",
            role="researcher",
        )
        self.h.apply("report_execution", {**a_stop_holder, "execution_state": "stopped"}, host=True)
        # Unmaterialized assignment -> holder execution_state == "not_started" -> bucketed as "other".
        self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.not-started",
            role="advisory",
            materialize=False,
        )
        self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.lifecycle-suspended",
            role="researcher",
        )
        self.h.change_state(exec_alpha, "assignment", "asgn.alpha.lifecycle-suspended", "suspended")
        self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.lifecycle-completed",
            role="researcher",
        )
        self.h.change_state(exec_alpha, "assignment", "asgn.alpha.lifecycle-completed", "completed")
        self.h.assignment(
            exec_alpha,
            responsibility_id="investigation.alpha",
            identity="asgn.alpha.lifecycle-withdrawn",
            role="advisory",
        )
        self.h.change_state(exec_alpha, "assignment", "asgn.alpha.lifecycle-withdrawn", "withdrawn")

        # Assignments under investigation.beta (assigned by Role1 while beta holder is stopped):
        self.h.assignment(
            self.role1,
            responsibility_id="investigation.beta",
            identity="asgn.beta.running",
            role="researcher",
        )
        b_stopped = self.h.assignment(
            self.role1,
            responsibility_id="investigation.beta",
            identity="asgn.beta.stopped-holder",
            role="advisory",
        )
        self.h.apply("report_execution", {**b_stopped, "execution_state": "stopped"}, host=True)

        # 1. Role1 sees mission-wide summary.
        role1_summary = self._orient(self.role1)["organization_summary"]
        self.assertIsNotNone(role1_summary)
        self.assertEqual(role1_summary["scope"], "mission")
        resps = {item["responsibility_id"]: item for item in role1_summary["responsibilities"]}
        self.assertEqual(
            set(resps),
            {self.h.mission_id + ".role1", "investigation.alpha", "investigation.beta"},
        )
        # Active responsibility with stopped holder is explicitly surfaced.
        self.assertEqual(resps["investigation.beta"]["lifecycle"], "active")
        self.assertEqual(resps["investigation.beta"]["holder_execution_state"], "stopped")
        self.assertEqual(
            resps["investigation.alpha"]["governed_assignments"],
            {
                "active_by_holder_state": {"running": 1, "suspended": 1, "stopped": 1, "other": 1},
                "suspended": 1,
                "completed": 1,
                "withdrawn": 1,
            },
        )
        self.assertEqual(
            role1_summary["assignments_by_role"]["researcher"],
            {
                "active_by_holder_state": {"running": 2, "suspended": 1, "stopped": 1, "other": 0},
                "suspended": 1,
                "completed": 1,
                "withdrawn": 0,
            },
        )
        self.assertEqual(
            role1_summary["assignments_by_role"]["advisory"],
            {
                "active_by_holder_state": {"running": 0, "suspended": 0, "stopped": 1, "other": 1},
                "suspended": 0,
                "completed": 0,
                "withdrawn": 1,
            },
        )
        # Active+stopped assignments are compacted into count and excluded from active_non_stopped_assignments.
        self.assertEqual(role1_summary["active_stopped_assignment_count"], 2)
        non_stopped_ids = [item["assignment_id"] for item in role1_summary["active_non_stopped_assignments"]]
        self.assertEqual(
            set(non_stopped_ids),
            {
                "asgn.alpha.running",
                "asgn.alpha.suspended-holder",
                "asgn.alpha.not-started",
                "asgn.beta.running",
            },
        )
        self.assertEqual(
            non_stopped_ids,
            [
                item["assignment_id"]
                for item in sorted(
                    role1_summary["active_non_stopped_assignments"],
                    key=lambda row: (row["created_at"], row["assignment_id"]),
                )
            ],
        )

        # 2. Executive sees only its own responsibility scope.
        exec_summary = self._orient(exec_alpha)["organization_summary"]
        self.assertIsNotNone(exec_summary)
        self.assertEqual(exec_summary["scope"], "responsibility")
        self.assertEqual(
            [item["responsibility_id"] for item in exec_summary["responsibilities"]],
            ["investigation.alpha"],
        )
        self.assertEqual(exec_summary["active_stopped_assignment_count"], 1)
        self.assertEqual(
            {item["assignment_id"] for item in exec_summary["active_non_stopped_assignments"]},
            {
                "asgn.alpha.running",
                "asgn.alpha.suspended-holder",
                "asgn.alpha.not-started",
            },
        )

        # 3. Researcher gets organization_summary=None.
        researcher_orient = self._orient(a_running)
        self.assertIsNone(researcher_orient["organization_summary"])


if __name__ == "__main__":
    unittest.main()
