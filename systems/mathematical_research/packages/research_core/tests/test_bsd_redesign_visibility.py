"""Focused visibility tests for Strategy freshness, scientific Context activity, and organization summaries."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from current_participant_admission_fixture import _assign_formal, _evidence_ref
import test_bsd_mission_genesis_cli as bsd_genesis
import test_bsd_opening_science as bsd_opening
from test_mission_organization import OrganizationHarness
from research_core.executive_orientation import strategy_field_last_changed_revisions
from research_core.json_support import canonical_json_bytes
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import (
    MissionOperationContractError,
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    RECORD_STRATEGY,
    RETRIEVE,
    project_model_usage,
    validate_semantic_request,
    validate_semantic_result,
)
from research_core.mission_retrieval import _exact_read
from research_core.participant_authority import issue_participant_authority
from research_core.participant_interface import ParticipantMissionInterfaceMixin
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


class _OrgSummaryFacade(ParticipantMissionInterfaceMixin):
    def __init__(self, mission_id: str, connection: sqlite3.Connection) -> None:
        self._mission_id = mission_id
        self._store = _SqliteSnapshotStore(connection)


class _StrategyReadFacade:
    def __init__(self, mission_id: str, strategy_id: str, revision: int, document: dict) -> None:
        self._mission_id = mission_id
        self._strategy_id = strategy_id
        self._revision = revision
        self._document = document
        self._store = SimpleNamespace()

    def _parse_retrieval_id(self, requested: str):
        kind, rest = requested.split(":", 1)
        identity, rev_text = rest.split("@", 1)
        return kind, identity, int(rev_text)

    def _read_historical_strategy(self, identity: str, revision: int | None):
        assert identity == self._strategy_id
        assert revision in (None, self._revision)
        return self._document, self._revision, json.dumps({"formal_requests": []})

    def _historical_strategy_scientific_document(self, identity: str, document, indexed_content: str):
        return MissionInterface._historical_strategy_scientific_document(
            self, identity, document, indexed_content
        )

    def _record_id(self, kind: str, identity: str) -> str:
        return f"{kind}:{identity}"


class AuditRemediationPurePythonTests(unittest.TestCase):
    def _wrap_strategy_result(
        self,
        *,
        revision: int,
        committed_changes: list[str],
        selected_bets_changes: dict,
        carried_forward_revisions: dict,
        summary: str,
    ) -> dict:
        payload = {
            "schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": RECORD_STRATEGY,
            "status": "completed",
            "result": {
                "record_id": "strategy:strategy.bsd",
                "revision": revision,
                "semantic_summary": summary,
                "committed_changes": committed_changes,
                "selected_bets_changes": selected_bets_changes,
                "carried_forward_revisions": carried_forward_revisions,
                "formal_requests": [],
            },
            "error": None,
        }
        validate_semantic_result(RECORD_STRATEGY, payload)
        return payload

    def test_selected_bets_changes_selective_edit_noop_and_whole_list_replacement(self) -> None:
        ref = {
            "kind": "context",
            "identity": "context.bsd.scientific",
            "revision": 1,
            "payload_sha256": "a" * 64,
        }
        base_bets = [
            {"bet": "Bet 0", "discriminator": "Disc 0", "owner_refs": [ref]},
            {"bet": "Bet 1", "discriminator": "Disc 1", "owner_refs": []},
            {"bet": "Bet 2", "discriminator": "Disc 2", "owner_refs": []},
            {"bet": "Bet 3", "discriminator": "Disc 3", "owner_refs": []},
        ]
        # 1. Selective edit: remove row 2, update row 0 discriminator, add Bet 4.
        # Untouched shifted row (base 3 -> committed 2) must NOT appear in updated!
        committed_selective = [
            {"bet": "Bet 0", "discriminator": "Disc 0 updated", "owner_refs": [ref]},
            {"bet": "Bet 1", "discriminator": "Disc 1", "owner_refs": []},
            {"bet": "Bet 3", "discriminator": "Disc 3", "owner_refs": []},
            {"bet": "Bet 4", "owner_refs": []},
        ]
        selective = MissionInterface._compute_selected_bets_changes(
            changed_heads=True,
            revision=3,
            base_bets=base_bets,
            committed_bets=committed_selective,
            semantic_input={
                "base_strategy": "strategy:strategy.bsd@2",
                "bet_edits": [
                    {"remove_at": 2},
                    {"at": 0, "set": {"discriminator": "Disc 0 updated"}},
                    {"add": {"bet": "Bet 4"}},
                ],
            },
        )
        self.assertEqual(
            selective,
            {
                "mode": "selective_edit",
                "removed_base_indices": [2],
                "added_committed_indices": [3],
                "updated": [
                    {
                        "base_index": 0,
                        "committed_index": 0,
                        "changed_fields": ["discriminator"],
                    }
                ],
            },
        )
        cf = {
            "integrated_comparison": {"revision": 2, "carried_forward": True},
            "serious_opportunities": {"revision": 2, "carried_forward": True},
            "reconsideration_conditions": {"revision": 2, "carried_forward": True},
        }
        self._wrap_strategy_result(
            revision=3,
            committed_changes=["selected_bets"],
            selected_bets_changes=selective,
            carried_forward_revisions=cf,
            summary="Committed Strategy revision 3 (updated: selected_bets (updated 1, added 1, removed 1)).",
        )

        # 2. Semantic no-op and identical selected_bets return {"mode": "unchanged"}.
        noop = MissionInterface._compute_selected_bets_changes(
            changed_heads=False,
            revision=3,
            base_bets=base_bets,
            committed_bets=committed_selective,
            semantic_input={"base_strategy": "strategy:strategy.bsd@3"},
        )
        self.assertEqual(noop, {"mode": "unchanged"})
        self._wrap_strategy_result(
            revision=3,
            committed_changes=[],
            selected_bets_changes=noop,
            carried_forward_revisions=cf,
            summary="Strategy revision 3 unchanged.",
        )
        rev1_empty = MissionInterface._compute_selected_bets_changes(
            changed_heads=True,
            revision=1,
            base_bets=None,
            committed_bets=[],
            semantic_input={"selected_bets": []},
        )
        self.assertEqual(rev1_empty, {"mode": "unchanged"})

        # 3. Whole-list replacement compares positionally without fabricating identities
        # across reordered or duplicate rows.
        reordered_with_duplicate = [
            {"bet": "Bet 1", "discriminator": "Disc 1", "owner_refs": []},
            {"bet": "Bet 1", "discriminator": "Disc 1", "owner_refs": []},
        ]
        replaced = MissionInterface._compute_selected_bets_changes(
            changed_heads=True,
            revision=4,
            base_bets=base_bets,
            committed_bets=reordered_with_duplicate,
            semantic_input={"selected_bets": reordered_with_duplicate},
        )
        self.assertEqual(
            replaced,
            {
                "mode": "whole_list_replacement",
                "base_count": 4,
                "committed_count": 2,
                "updated_positions": [
                    {"index": 0, "changed_fields": ["bet", "discriminator", "owner_refs"]},
                ],
                "added_positions": [],
                "removed_positions": [2, 3],
            },
        )
        self._wrap_strategy_result(
            revision=4,
            committed_changes=["selected_bets"],
            selected_bets_changes=replaced,
            carried_forward_revisions=cf,
            summary="Committed Strategy revision 4 (updated: selected_bets (replaced 4->2)).",
        )

        rev1_nonempty = MissionInterface._compute_selected_bets_changes(
            changed_heads=True,
            revision=1,
            base_bets=None,
            committed_bets=base_bets[:2],
            semantic_input={"selected_bets": base_bets[:2]},
        )
        self.assertEqual(
            rev1_nonempty,
            {
                "mode": "whole_list_replacement",
                "base_count": 0,
                "committed_count": 2,
                "updated_positions": [],
                "added_positions": [0, 1],
                "removed_positions": [],
            },
        )

    def test_selective_bet_edits_exact_under_canonical_resort(self) -> None:
        from research_core.mission_frontier import _selected_bets

        ref = {
            "kind": "context",
            "identity": "context.bsd.scientific",
            "revision": 1,
            "payload_sha256": "a" * 64,
        }
        base_bets = list(
            _selected_bets(
                [
                    {"bet": "Bet 1", "discriminator": "Disc 1", "owner_refs": [ref]},
                    {"bet": "Bet 2", "discriminator": "Disc 2", "owner_refs": []},
                    {"bet": "Bet 3", "discriminator": "Disc 3", "owner_refs": []},
                    {"bet": "Bet 4", "discriminator": "Disc 4", "owner_refs": []},
                    {"bet": "Bet 5", "discriminator": "Disc 5", "owner_refs": []},
                ]
            )
        )
        self.assertEqual(
            [row["bet"] for row in base_bets],
            ["Bet 1", "Bet 2", "Bet 3", "Bet 4", "Bet 5"],
        )

        # Simultaneous selective bet_edits:
        # - add "Alpha bet" (sorts ahead of every existing bet to committed_index 0)
        # - add "Mid bet" (sorts between "Bet 5" and "Zeta bet" to committed_index 4)
        # - remove_at 2 ("Bet 3")
        # - edit base 0 ("Bet 1" -> "Zeta bet", moving forward from 0 to 5)
        # - edit base 3 ("Bet 4" -> "Apex bet", moving backward from 3 to 1)
        # - no-op edit on base 1 ("Bet 2", shifted from 1 to 2, must NOT appear in updated)
        # - untouched base 4 ("Bet 5", shifted from 4 to 3, must NOT appear in updated)
        edited_base0 = _selected_bets(
            [{"bet": "Zeta bet", "discriminator": "Disc 1", "owner_refs": [ref]}]
        )[0]
        edited_base1_noop = _selected_bets(
            [{"bet": "Bet 2", "discriminator": "Disc 2", "owner_refs": []}]
        )[0]
        edited_base3 = _selected_bets(
            [
                {
                    "bet": "Apex bet",
                    "discriminator": "Moves ahead of Bet 2.",
                    "owner_refs": [],
                }
            ]
        )[0]
        added_alpha = _selected_bets(
            [
                {
                    "bet": "Alpha bet",
                    "discriminator": "Sorts first.",
                    "owner_refs": [],
                }
            ]
        )[0]
        added_mid = _selected_bets(
            [
                {
                    "bet": "Mid bet",
                    "discriminator": "Sorts between Bet 5 and Zeta.",
                    "owner_refs": [],
                }
            ]
        )[0]
        committed_bets = list(
            _selected_bets(
                [
                    edited_base0,
                    edited_base1_noop,
                    edited_base3,
                    base_bets[4],
                    added_alpha,
                    added_mid,
                ]
            )
        )
        self.assertEqual(
            [row["bet"] for row in committed_bets],
            ["Alpha bet", "Apex bet", "Bet 2", "Bet 5", "Mid bet", "Zeta bet"],
        )

        semantic_input = {
            "base_strategy": "strategy:strategy.bsd@2",
            "bet_edits": [
                {"add": {"bet": "Alpha bet", "discriminator": "Sorts first."}},
                {"add": {"bet": "Mid bet", "discriminator": "Sorts between Bet 5 and Zeta."}},
                {"remove_at": 2},
                {"at": 0, "set": {"bet": "Zeta bet"}},
                {"at": 3, "set": {"bet": "Apex bet", "discriminator": "Moves ahead of Bet 2."}},
                {"at": 1, "set": {"discriminator": "Disc 2"}},
            ],
        }
        trace = {
            "removed_base_indices": [2],
            "edited_survivors": {
                0: (base_bets[0], edited_base0),
                1: (base_bets[1], edited_base1_noop),
                3: (base_bets[3], edited_base3),
            },
            "added_rows": [added_alpha, added_mid],
        }
        expected = {
            "mode": "selective_edit",
            "removed_base_indices": [2],
            "added_committed_indices": [0, 4],
            "updated": [
                {
                    "base_index": 0,
                    "committed_index": 5,
                    "changed_fields": ["bet"],
                },
                {
                    "base_index": 3,
                    "committed_index": 1,
                    "changed_fields": ["bet", "discriminator"],
                },
            ],
        }

        with_trace = MissionInterface._compute_selected_bets_changes(
            changed_heads=True,
            revision=3,
            base_bets=base_bets,
            committed_bets=committed_bets,
            semantic_input=semantic_input,
            bet_edit_trace=trace,
        )
        self.assertEqual(with_trace, expected)

        without_trace = MissionInterface._compute_selected_bets_changes(
            changed_heads=True,
            revision=3,
            base_bets=base_bets,
            committed_bets=committed_bets,
            semantic_input=semantic_input,
        )
        self.assertEqual(without_trace, expected)

        cf = {
            "integrated_comparison": {"revision": 2, "carried_forward": True},
            "serious_opportunities": {"revision": 2, "carried_forward": True},
            "reconsideration_conditions": {"revision": 2, "carried_forward": True},
        }
        self._wrap_strategy_result(
            revision=3,
            committed_changes=["selected_bets"],
            selected_bets_changes=with_trace,
            carried_forward_revisions=cf,
            summary="Committed Strategy revision 3 (updated: selected_bets (updated 2, added 2, removed 1)).",
        )

    def test_strategy_retrieve_portfolio_metrics_and_usage_discovery(self) -> None:
        top_ref = {
            "kind": "context",
            "identity": "context.bsd.scientific",
            "revision": 1,
            "payload_sha256": "a" * 64,
        }
        bet16_refs = [
            {
                "kind": "evidence",
                "identity": f"evidence.fixture.{i:03d}",
                "revision": 1,
                "payload_sha256": hashlib.sha256(f"ref-{i}".encode("utf-8")).hexdigest(),
            }
            for i in range(296)
        ]
        selected_bets = [
            {"bet": f"Bet {i}", "discriminator": f"Check {i}.", "owner_refs": []}
            for i in range(16)
        ] + [
            {"bet": "Bet 16 dense anchor row", "discriminator": "Dense check.", "owner_refs": bet16_refs}
        ]
        document = {
            "schema_version": 2,
            "kind": "mission_strategy",
            "project_id": BSD.project_id,
            "mission_id": "mission.bsd.fixture",
            "strategy_id": "strategy.bsd",
            "mission_continuation": "continue",
            "integrated_comparison": "Fixture comparison.",
            "causal_inputs": [
                {"source_ref": top_ref, "decision_consequence": "Ground the current Strategy."}
            ],
            "serious_opportunities": [],
            "selected_bets": selected_bets,
            "attention_actions": [],
            "context_treatment": [],
            "creativity_treatment": [],
            "reconsideration_conditions": [{"condition": "Reconsider if falsified.", "owner_refs": []}],
            "reversal_conditions": [],
            "revival_conditions": [],
            "owner_refs": [top_ref],
        }
        facade = _StrategyReadFacade("mission.bsd.fixture", "strategy.bsd", 2, document)
        exact = _exact_read(facade, "strategy:strategy.bsd@2")
        self.assertEqual(exact["status"], "readable")
        parsed = json.loads(exact["readable_content"])
        metrics = parsed["portfolio_metrics"]
        self.assertEqual(metrics["top_level_owner_refs"], 1)
        self.assertEqual(metrics["causal_inputs"], 1)
        self.assertEqual(metrics["selected_bet_count"], 17)
        self.assertEqual(metrics["total_bet_owner_refs"], 296)
        self.assertEqual(len(metrics["selected_bets"]), 17)
        self.assertEqual(metrics["selected_bets"][16]["index"], 16)
        self.assertEqual(metrics["selected_bets"][16]["owner_refs"], 296)
        self.assertEqual(
            metrics["selected_bets"][16]["utf8_bytes"],
            len(canonical_json_bytes(parsed["selected_bets"][16])),
        )
        for idx, bet_metric in enumerate(metrics["selected_bets"]):
            self.assertEqual(bet_metric["index"], idx)
            self.assertEqual(
                bet_metric["utf8_bytes"],
                len(canonical_json_bytes(parsed["selected_bets"][idx])),
            )

        # Verify retrieve usage explicitly documents reading a Strategy for portfolio_metrics.
        usage = project_model_usage(for_operation=RETRIEVE)
        matching = [
            ex
            for ex in usage["examples"]
            if "portfolio_metrics" in ex["label"]
            and ex["call"]["input"]["mode"] == "read"
            and any(item.startswith("strategy:") for item in ex["call"]["input"]["ids"])
        ]
        self.assertEqual(len(matching), 1)
        validate_semantic_request(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                **matching[0]["call"],
            }
        )

    def test_organization_summary_governed_researchers_marked_moduli_shape(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.executescript(
            """
            CREATE TABLE mission_organization_head (
                mission_id TEXT NOT NULL,
                record_kind TEXT NOT NULL,
                record_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                PRIMARY KEY (mission_id, record_kind, record_id)
            );
            CREATE TABLE mission_organization_revision (
                mission_id TEXT NOT NULL,
                record_kind TEXT NOT NULL,
                record_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                document_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (mission_id, record_kind, record_id, revision)
            );
            """
        )
        mission_id = "mission.bsd.marked-moduli"

        # Include the genuine binding, status and authority-bearing instructions for the
        # bounded work previews. The legacy count projection needs only the head index.
        harness = OrganizationHarness()
        harness.mission_id = mission_id
        binding = harness.bootstrap()
        rid = "investigation.marked-moduli"
        executive = harness.investigation(binding, identity=rid)
        for idx in range(4):
            harness.assignment(executive, responsibility_id=rid, identity=f"asgn.mm.researcher.{idx}")
        harness.assignment(executive, responsibility_id=rid, identity="asgn.mm.helper.0", role="helper")
        for (kind, identity), row in harness.records.items():
            connection.execute(
                "INSERT INTO mission_organization_head VALUES (?, ?, ?, ?)",
                (mission_id, kind, identity, row["revision"]),
            )
            connection.execute(
                "INSERT INTO mission_organization_revision VALUES (?, ?, ?, ?, ?, ?)",
                (mission_id, kind, identity, row["revision"], json.dumps(deep_thaw(row["document"])),
                 "2026-12-01T00:02:00Z"),
            )

        facade = _OrgSummaryFacade(mission_id, connection)
        facade._organization_state = lambda: harness.state
        role1_auth = issue_participant_authority(
            project_id=BSD.project_id, root_identity="root.1", canonical_authority_digest="a" * 64,
            mission_id=mission_id, binding=binding,
            authorization={"role": "role1", "responsibility_id": mission_id + ".role1", "assignment_id": None},
        )
        summary = facade._organization_summary_in_snapshot(role1_auth, {})
        self.assertEqual(summary["research_coverage"]["investigations"][0]["running_researchers"], 4)
        self.assertEqual(summary["research_coverage"]["counts_by_role"]["helper"]["running"], 1)
        self.assertIsNotNone(summary)
        by_resp = {row["responsibility_id"]: row for row in summary["responsibilities"]}
        mm = by_resp["investigation.marked-moduli"]
        self.assertEqual(
            mm["governed_assignments"],
            {
                "active_by_holder_state": {"running": 5, "suspended": 0, "stopped": 0, "other": 0},
                "suspended": 0,
                "completed": 0,
                "withdrawn": 0,
            },
        )
        self.assertEqual(
            mm["governed_researchers"],
            {
                "active_by_holder_state": {"running": 4, "suspended": 0, "stopped": 0, "other": 0},
                "suspended": 0,
                "completed": 0,
                "withdrawn": 0,
            },
        )
        self.assertEqual(summary["assignments_by_role"]["researcher"]["active_by_holder_state"]["running"], 4)
        self.assertEqual(summary["assignments_by_role"]["helper"]["active_by_holder_state"]["running"], 1)

    def test_r5_organization_lifecycle_set_work_state_vs_revise_and_succession(self) -> None:
        harness = OrganizationHarness()
        role1 = harness.bootstrap()
        exec_holder = harness.investigation(role1, identity="investigation.r5")
        harness.apply("report_execution", {**exec_holder, "execution_state": "stopped"}, host=True)

        # revise_investigation only updates mandate text; lifecycle stays active.
        harness.apply(
            "revise_investigation",
            {
                "investigation_id": "investigation.r5",
                **harness.expected("responsibility", "investigation.r5"),
                "mandate": "Updated mandate text only.",
                "reason": "Clarify investigative scope.",
            },
            role1,
        )
        after_revise = harness.state.read("responsibility", "investigation.r5")["document"]
        self.assertEqual(after_revise["lifecycle"], "active")
        self.assertEqual(after_revise["mandate"], "Updated mandate text only.")
        self.assertEqual(after_revise["holder_generation"], 1)

        # set_work_state transitions lifecycle to suspended and flags execution reconciliation.
        suspended_result = harness.change_state(role1, "responsibility", "investigation.r5", "suspended")
        self.assertEqual(suspended_result["state"], "suspended")
        self.assertTrue(suspended_result["execution_reconciliation_required"])
        after_suspend = harness.state.read("responsibility", "investigation.r5")["document"]
        self.assertEqual(after_suspend["lifecycle"], "suspended")

        # Re-activate and hand off via prepare_successor -> transfer_responsibility.
        harness.change_state(role1, "responsibility", "investigation.r5", "active")
        successor = harness.successor(role1, "responsibility", "investigation.r5", suffix="r5.gen2", transfer=True)
        after_transfer = harness.state.read("responsibility", "investigation.r5")["document"]
        self.assertEqual(after_transfer["lifecycle"], "active")
        self.assertEqual(after_transfer["holder_generation"], 2)
        self.assertEqual(after_transfer["current_holder_participant_id"], successor["participant_id"])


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
        bsd_opening.BSDOpeningScienceTests.initialize(self)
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
                    {"bet": "Bet 0", "discriminator": "Bet 0 check.", "owner_refs": [context]},
                    {"bet": "Bet 1", "discriminator": "Bet 1 check."},
                    {"bet": "Bet 2", "discriminator": "Bet 2 check."},
                    {"bet": "Bet 3", "discriminator": "Bet 3 check."},
                ],
                "reconsideration_conditions": [
                    {"condition": "Reconsider if Bet 0 check fails.", "owner_refs": [context]}
                ],
                "owner_refs": [context],
            },
        )
        self.assertEqual(rev2["revision"], 2)
        self.assertIn("integrated_comparison", rev2["committed_changes"])
        self.assertIn("serious_opportunities", rev2["committed_changes"])
        self.assertIn("reconsideration_conditions", rev2["committed_changes"])
        self.assertIn("selected_bets", rev2["committed_changes"])
        self.assertEqual(rev2["selected_bets_changes"]["mode"], "whole_list_replacement")
        self.assertEqual(rev2["selected_bets_changes"]["committed_count"], 4)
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
            {"selected_bets": 4, "causal_inputs": 1, "owner_refs": 1},
        )

        # Selective bet_edits at rev 3 deletes row 2, updates row 0, and adds Bet 4,
        # carrying forward integrated_comparison, serious_opportunities, and
        # reconsideration_conditions from rev 2. Shifted untouched row (base 3 -> committed 2)
        # must NOT appear in updated.
        rev3 = self._record_strategy(
            "vis-strategy-rev3-bet-edits",
            {
                "base_strategy": orient2["handle"],
                "bet_edits": [
                    {"remove_at": 2},
                    {"at": 0, "set": {"discriminator": "Sharper Bet 0 check."}},
                    {"add": {"bet": "Bet 4"}},
                ],
            },
        )
        self.assertEqual(rev3["revision"], 3)
        self.assertEqual(rev3["committed_changes"], ["selected_bets"])
        self.assertEqual(
            rev3["selected_bets_changes"],
            {
                "mode": "selective_edit",
                "removed_base_indices": [2],
                "added_committed_indices": [3],
                "updated": [
                    {
                        "base_index": 0,
                        "committed_index": 0,
                        "changed_fields": ["discriminator"],
                    }
                ],
            },
        )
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
            "Committed Strategy revision 3 (updated: selected_bets (updated 1, added 1, removed 1); carried forward: "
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
            {"selected_bets": 4, "causal_inputs": 1, "owner_refs": 1},
        )

        # Partial update of integrated_comparison only at rev 4 leaves selected_bets unchanged.
        rev4 = self._record_strategy(
            "vis-strategy-rev4-partial-ic",
            {
                "base_strategy": orient3["handle"],
                "integrated_comparison": "Updated comparison at rev 4 without changing opportunities.",
            },
        )
        self.assertEqual(rev4["revision"], 4)
        self.assertEqual(rev4["committed_changes"], ["integrated_comparison"])
        self.assertEqual(rev4["selected_bets_changes"], {"mode": "unchanged"})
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
        self.assertEqual(noop["selected_bets_changes"], {"mode": "unchanged"})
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

        # Whole-list replacement at rev 5 reports exact positional changes without fabricated identity matching.
        rev5 = self._record_strategy(
            "vis-strategy-rev5-whole-replace",
            {
                "base_strategy": orient4["handle"],
                "selected_bets": [
                    {"bet": "Bet 1", "discriminator": "Bet 1 check."},
                    {"bet": "Bet 3", "discriminator": "Bet 3 check."},
                ],
            },
        )
        self.assertEqual(rev5["revision"], 5)
        self.assertEqual(rev5["committed_changes"], ["selected_bets"])
        self.assertEqual(
            rev5["selected_bets_changes"],
            {
                "mode": "whole_list_replacement",
                "base_count": 4,
                "committed_count": 2,
                "updated_positions": [
                    {"index": 0, "changed_fields": ["bet", "discriminator", "owner_refs"]},
                    {"index": 1, "changed_fields": ["bet", "discriminator"]},
                ],
                "added_positions": [],
                "removed_positions": [2, 3],
            },
        )

        # On-demand retrieve(mode="read") on Strategy exposes portfolio_metrics.
        retrieved = self.interface.execute_participant_semantic_operation(
            {
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                "operation": "retrieve",
                "input": {
                    "mode": "read",
                    "purpose": "Inspect live Strategy portfolio_metrics.",
                    "ids": [orient4["handle"]],
                },
            },
            binding=self.role1,
            participant_query_context={"cursor_mac_key": "cd" * 32},
        )
        self.assertEqual(retrieved["status"], "completed", retrieved)
        validate_semantic_result(RETRIEVE, retrieved)
        read_doc = json.loads(retrieved["result"]["items"][0]["readable_content"])
        self.assertEqual(read_doc["portfolio_metrics"]["top_level_owner_refs"], 1)
        self.assertEqual(read_doc["portfolio_metrics"]["causal_inputs"], 1)
        self.assertEqual(read_doc["portfolio_metrics"]["selected_bet_count"], 4)
        self.assertEqual(read_doc["portfolio_metrics"]["total_bet_owner_refs"], 1)
        self.assertEqual(read_doc["portfolio_metrics"]["selected_bets"][0]["owner_refs"], 1)
        self.assertEqual(
            read_doc["portfolio_metrics"]["selected_bets"][0]["utf8_bytes"],
            len(canonical_json_bytes(read_doc["selected_bets"][0])),
        )

    def test_record_strategy_selective_bet_edits_exact_under_canonical_resort(self) -> None:
        initial = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        context = {"id": "context:context.bsd.scientific"}
        rev2 = self._record_strategy(
            "vis-resort-strategy-rev2",
            {
                "base_strategy": initial["handle"],
                "integrated_comparison": "Base portfolio for canonical re-sort selective bet_edits check.",
                "causal_inputs": [
                    {"source": context, "decision_consequence": "Anchor Strategy to the scientific Context."}
                ],
                "serious_opportunities": [
                    {
                        "relationship": "alternative",
                        "opportunity": context,
                        "qualitative_opportunity_cost": "Deferring direct comparison slows pruning.",
                    }
                ],
                "selected_bets": [
                    {"bet": "Bet 1", "discriminator": "Bet 1 check.", "owner_refs": [context]},
                    {"bet": "Bet 2", "discriminator": "Bet 2 check."},
                    {"bet": "Bet 3", "discriminator": "Bet 3 check."},
                    {"bet": "Bet 4", "discriminator": "Bet 4 check."},
                    {"bet": "Bet 5", "discriminator": "Bet 5 check."},
                ],
                "reconsideration_conditions": [
                    {"condition": "Reconsider if Bet 1 check fails.", "owner_refs": [context]}
                ],
                "owner_refs": [context],
            },
        )
        self.assertEqual(rev2["revision"], 2)
        orient2 = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        self.assertEqual(
            [row["bet"] for row in orient2["selected_bets"]],
            ["Bet 1", "Bet 2", "Bet 3", "Bet 4", "Bet 5"],
        )

        # Simultaneous bet_edits that trigger canonical re-sorting:
        # - add "Alpha bet" -> sorts to committed_index 0 ahead of every surviving bet
        # - remove_at 2 ("Bet 3")
        # - update base 0 ("Bet 1" -> "Zeta bet") -> moves forward from 0 to 4
        # - update base 3 ("Bet 4" -> "Apex bet") -> moves backward from 3 to 1
        # - no-op update on base 1 ("Bet 2", shifted 1 -> 2) -> must NOT appear in updated
        # - untouched survivor base 4 ("Bet 5", shifted 4 -> 3) -> must NOT appear in updated
        rev3 = self._record_strategy(
            "vis-resort-strategy-rev3",
            {
                "base_strategy": orient2["handle"],
                "bet_edits": [
                    {"add": {"bet": "Alpha bet", "discriminator": "Sorts first."}},
                    {"remove_at": 2},
                    {"at": 0, "set": {"bet": "Zeta bet"}},
                    {"at": 3, "set": {"bet": "Apex bet", "discriminator": "Moves ahead of Bet 2."}},
                    {"at": 1, "set": {"discriminator": "Bet 2 check."}},
                ],
            },
        )
        self.assertEqual(rev3["revision"], 3)
        self.assertEqual(rev3["committed_changes"], ["selected_bets"])
        self.assertEqual(
            rev3["selected_bets_changes"],
            {
                "mode": "selective_edit",
                "removed_base_indices": [2],
                "added_committed_indices": [0],
                "updated": [
                    {
                        "base_index": 0,
                        "committed_index": 4,
                        "changed_fields": ["bet"],
                    },
                    {
                        "base_index": 3,
                        "committed_index": 1,
                        "changed_fields": ["bet", "discriminator"],
                    },
                ],
            },
        )
        self.assertEqual(
            rev3["semantic_summary"],
            "Committed Strategy revision 3 (updated: selected_bets (updated 2, added 1, removed 1); "
            "carried forward: integrated_comparison@2, serious_opportunities@2, "
            "reconsideration_conditions@2).",
        )
        orient3 = self._orient(self.role1)["scientific_inheritance"]["current_strategy"]
        self.assertEqual(
            [row["bet"] for row in orient3["selected_bets"]],
            ["Alpha bet", "Apex bet", "Bet 2", "Bet 5", "Zeta bet"],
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

        # Entrusted but unexposed treatments stay out of the preview.
        hidden = self._orient(self.role1)["organization_summary"]["research_coverage"]["investigations"]
        self.assertEqual((hidden[0]["treatment_count"], hidden[0]["treatment_indices"]), (0, []))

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

        exposed = self._orient(self.role1)
        science2 = exposed["scientific_inheritance"]["scientific_context"]
        lead = exposed["organization_summary"]["research_coverage"]["investigations"][0]
        self.assertEqual(lead["treatment_count"], 1)
        self.assertEqual([science2["treatments"][i]["treatment_id"] for i in lead["treatment_indices"]],
                         ["child-alpha"])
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

        # A real, exposed entrusted treatment connects a prospect to an investigation,
        # without claiming that the investigator or any researcher is pursuing that bet.
        child = {"id": "context:" + child_id, "revision": 1}
        self._record_strategy("vis-link-exposed-treatment", {
            "base_strategy": self._orient(self.role1)["scientific_inheritance"]["current_strategy"]["handle"],
            "selected_bets": [{"bet": "Can the exposed argument eliminate this obstruction?", "owner_refs": [child]}],
            "serious_opportunities": [{"relationship": "alternative", "opportunity": child,
                                        "qualitative_opportunity_cost": "Another proof could bypass this claim."}],
        })
        orient = self._orient(self.role1)
        coverage = orient["organization_summary"]["research_coverage"]
        matches = coverage["strategy_links"]["matches"]
        self.assertEqual({item["field"] for item in matches}, {"selected_bets", "serious_opportunities"})
        self.assertEqual(len(matches), 2)
        for link in matches:
            self.assertEqual(link["investigation_id"], "investigation.admission-fixture")
            self.assertEqual(link["reference"], child["id"] + "@1")
            treatment = orient["scientific_inheritance"]["scientific_context"]["treatments"][link["treatment_index"]]
            self.assertEqual(treatment["treatment_id"], "child-alpha")
            self.assertEqual(treatment["content"]["qualifications"], ["Scoped to this line."])
        self.assertEqual(coverage["limits"]["bet_staffing"], "unknown")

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

        refreshed = self._orient(self.role1)
        science3 = refreshed["scientific_inheritance"]["scientific_context"]
        current = refreshed["organization_summary"]["research_coverage"]
        self.assertEqual(current["strategy_links"]["matches"], [])
        # The old bet no longer matches, but the current scientific account is still reachable.
        indices = current["investigations"][0]["treatment_indices"]
        self.assertEqual([science3["treatments"][i]["content"]["account"] for i in indices],
                         ["Revised child alpha account."])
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
            resps["investigation.alpha"]["governed_researchers"],
            {
                "active_by_holder_state": {"running": 1, "suspended": 1, "stopped": 1, "other": 0},
                "suspended": 1,
                "completed": 1,
                "withdrawn": 0,
            },
        )
        self.assertEqual(
            resps["investigation.beta"]["governed_researchers"],
            {
                "active_by_holder_state": {"running": 1, "suspended": 0, "stopped": 0, "other": 0},
                "suspended": 0,
                "completed": 0,
                "withdrawn": 0,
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

        coverage = role1_summary["research_coverage"]
        self.assertEqual(coverage["counts_by_role"]["researcher"],
                         {"running": 2, "not_running": 2, "blocked": 1, "ended": 1})
        self.assertEqual(coverage["counts_by_role"]["investigation"],
                         {"running": 1, "not_running": 1, "blocked": 0, "ended": 0})
        self.assertEqual({row["id"] for row in coverage["running_researchers"]},
                         {"asgn.alpha.running", "asgn.beta.running"})
        self.assertEqual({row["id"] for row in coverage["recent_inactive"]},
                         {"asgn.alpha.suspended-holder", "asgn.alpha.stopped-holder", "asgn.alpha.lifecycle-suspended"})
        beta = next(row for row in coverage["investigations"] if row["id"] == "investigation.beta")
        self.assertEqual((beta["holder_execution_state"], beta["running_researchers"]), ("stopped", 1))
        other = exec_summary["research_coverage"]
        self.assertEqual([row["id"] for row in other["running_researchers"]], ["asgn.alpha.running"])
        self.assertNotIn("investigation.beta", json.dumps(deep_thaw(other)))
        guide = self.interface.read_organization({"mode": "usage", "for_operation": "list"}, binding=self.role1)
        self.assertEqual(guide["research_coverage"]["call"], coverage["details_call"])
        request = {"mode": "list", **coverage["details_call"]["input"]}
        page = self.interface.read_organization(request, binding=exec_alpha)
        self.assertEqual(page["scope"], "responsibility")
        self.assertEqual(len(page["records"]), 6)
        self.assertTrue(all(row["responsibility_id"] == "investigation.alpha" for row in page["records"]))
        with self.assertRaises(PermissionError):
            self.interface.read_organization(request, binding=a_running)
        with self.assertRaises(PermissionError):
            self.interface.read_organization(request)
        for invalid in ({"id": "investigation.beta"}, {"revision": 1}, {"after": ["assignment", "stale"]},
                        {"page_size": True}, {"page_size": 201}, {"mode": "read"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.interface.read_organization({**request, **invalid}, binding=exec_alpha)

    def test_effective_coverage_paging_ancestry_and_manuscript(self):
        executive = self.h.investigation(self.role1)
        manuscript = self.h.assignment(executive, identity="assignment.proof-development")
        long_brief = "Edit the manuscript and check the bibliography. " + "α" * 320 + " end of full text."
        self.h.apply("revise_assignment", {"assignment_id": "assignment.proof-development",
            **self.h.expected("assignment", "assignment.proof-development"),
            "instructions": long_brief, "reason": "The proof requires an additional lemma."}, executive)
        self.h.assignment(executive, identity="assigned.advisory", role="advisory")
        self.h.assignment(executive, identity="finished")
        self.h.change_state(executive, "assignment", "finished", "completed")
        self.h.assignment(executive, identity="pending", materialize=False)
        failed = self.h.assignment(executive, identity="failed")
        self.h.apply("report_execution", {**failed, "execution_state": "failed"}, host=True)
        parent = self.h.assignment(executive, identity="parent")
        self.h.assignment(parent, parent="parent", identity="under-parent", role="helper")
        self.h.change_state(executive, "assignment", "parent", "suspended")
        initial_commit = self.h.store.read_metadata()["current_project_commit"]

        orient = self._orient(self.role1)
        self.assertEqual(orient["scientific_inheritance"]["schema_version"],
                         "mathematical_research.executive_orientation.v3")
        coverage = orient["organization_summary"]["research_coverage"]
        self.assertEqual(coverage["limits"]["proof_development"], "unknown")
        self.assertEqual(coverage["limits"]["scientific_progress"], "unknown")
        self.assertEqual(coverage["counts_by_role"]["researcher"],
                         {"running": 1, "not_running": 2, "blocked": 1, "ended": 1})
        self.assertEqual(coverage["counts_by_role"]["helper"]["blocked"], 1)
        self.assertEqual(coverage["recent_inactive"][0]["id"], "parent")
        self.assertEqual(len(coverage["running_researchers"]), 1)
        row = coverage["running_researchers"][0]
        self.assertEqual(row["holder_participant_id"], manuscript["participant_id"])
        self.assertTrue(row["purpose"].startswith("Edit the manuscript"))
        self.assertTrue(row["purpose"].endswith("…"))
        self.assertEqual(row["reason"], "The proof requires an additional lemma.")
        self.assertNotIn("end of full text.", row["purpose"])
        read = self.interface.read_organization({"mode": "read", **{
            key: row[key] for key in ("kind", "id", "revision")}}, binding=self.role1)
        self.assertEqual(read["records"][0]["document"]["instructions"], long_brief)
        bad = deep_thaw(orient)
        bad["organization_summary"]["research_coverage"]["limits"]["proof_development"] = "confirmed"
        with self.assertRaises(MissionOperationContractError):
            validate_semantic_result("orient", {"schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
                "operation": "orient", "status": "completed", "error": None, "result": {"orientation": bad}})

        request = {"mode": "list", "kind": "research_coverage", "page_size": 2}
        items = []
        for _ in range(5):
            page = self.interface.read_organization(request, binding=self.role1)
            self.assertEqual(page["project_commit_cut"], initial_commit)
            items.extend(page["records"])
            if page["next_after"] is None:
                break
            request["after"] = page["next_after"]
        self.assertIsNone(page["next_after"])
        self.assertEqual(len(items), 7)
        by_id = {x["id"]: x for x in items}
        self.assertEqual(set(by_id), {"assignment.proof-development", "parent", "under-parent",
                                      "pending", "failed", "finished", "investigation.a"})
        self.assertEqual(items[-1]["id"], "finished")
        self.assertEqual(by_id["pending"]["holder_execution_state"], "not_started")
        self.assertEqual(by_id["failed"]["holder_execution_state"], "failed")
        child = by_id["under-parent"]
        self.assertEqual((child["work_disposition"], child["holder_execution_state"]), ("suspend", "running"))
        self.assertEqual(child["blocked_by"], {"kind": "assignment", "id": "parent",
                                               "revision": 2, "lifecycle": "suspended"})
        self.assertEqual(self.h.store.read_metadata()["current_project_commit"], initial_commit)

        # A terminal ancestor overrides a suspension even if the child process still reports running.
        self.h.change_state(self.role1, "responsibility", "investigation.a", "closed")
        stopped = self.interface.read_organization({"mode": "list", "kind": "research_coverage"}, binding=self.role1)
        child = next(row for row in stopped["records"] if row["id"] == "under-parent")
        self.assertEqual(child["work_disposition"], "stop")
        self.assertEqual(child["blocked_by"]["id"], "investigation.a")
        self.assertFalse(self._orient(self.role1)["organization_summary"]["research_coverage"]["running_researchers"])


if __name__ == "__main__":
    unittest.main()
