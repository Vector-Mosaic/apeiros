from __future__ import annotations

import base64
import hashlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_mission_interface_direct as fixtures
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import (
    commit_capture_scope_annotation,
    prepare_capture_scope_annotation,
    read_capture_scope_annotation,
)
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import (
    CHECKPOINT, INTERPRET_MATERIAL, ORIENT, RECORD_BRANCH, RECORD_CANDIDATE,
    RECORD_CONTEXT,
    RECORD_STRATEGY, RETRIEVE, ROOT_RETRIEVE_MODES,
    MissionOperationContractError, project_model_usage, validate_historical_read_request,
    validate_semantic_request, validate_semantic_result,
)
from research_core.research_model import deep_thaw
from research_core.workspace_store import RawCaptureArtifactUnavailableError, WorkspaceIntegrityError


class RootRetrievalTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = fixtures.DirectMissionInterfaceTests.setUp
    _request = staticmethod(fixtures.DirectMissionInterfaceTests._request)
    _authorize = fixtures.DirectMissionInterfaceTests._authorize
    _bind = fixtures.DirectMissionInterfaceTests._bind
    _execute = fixtures.DirectMissionInterfaceTests._execute
    _prepare_exact_retrieval_fixture = fixtures.DirectMissionInterfaceTests._prepare_exact_retrieval_fixture
    _capture_pending_material = fixtures.DirectMissionInterfaceTests._capture_pending_material
    key = {"cursor_mac_key": "cd" * 32}

    def _start(self) -> str:
        epoch = self._authorize()
        self._bind(epoch)
        return epoch

    def _query(self, epoch: str, mode: str, *, service=None, **selection):
        response = (service or self.interface).execute_semantic_operation(
            self._request(RETRIEVE, {"mode": mode, "purpose": "Deliberate test selection.", **selection}),
            executive_epoch_id=epoch, root_query_context=self.key,
        )
        self.assertEqual(response["status"], "completed", response)
        validate_semantic_result(RETRIEVE, response)
        return deep_thaw(response["result"])

    def _capture(self, epoch: str, name: str, *, root: str | None = None, kind: str = "output") -> str:
        result = self.interface.capture_native_material_observation({
            "observationId": f"observation:{name}", "materialKind": kind,
            "content": f"Exact output for {name}. Quoted proof: {{\"closure\":\"δ😀\"}}",
            "rootThreadId": root or self.goal_thread_id, "parentThreadId": root or self.goal_thread_id,
            "childThreadId": f"child:{name}",
        }, executive_epoch_id=epoch)
        return str(result["material_id"])

    def _fail(self, epoch: str):
        result = self.interface.record_direct_failed_executive_epoch_from_owner({"executiveEpochId": epoch, "reconciliation": {"stage": "goal_runtime", "failure_reason": "goal_terminal_without_checkpoint"}})
        self.assertEqual(result["state"], "failed_before_checkpoint")

    def _successor(self, name: str) -> str:
        self.goal_thread_id = f"goal-thread:{name}"
        return self._start()

    def test_all_eight_modes_use_owner_dispatch_without_panorama_or_writes(self):
        epoch = self._start()
        before = deep_thaw(self.store.read_metadata())
        cases = {
            "read": {"ids": ["mission:mission.1", "strategy:strategy.theta.1"]},
            "search": {"query": "theta"}, "inventory": {},
            "checkpoint": {"section": "summary"}, "changes_since_checkpoint": {},
            "hooks": {}, "captures": {}, "proof_attention": {},
        }
        self.assertFalse(hasattr(self.interface, "_direct_frontier_panorama_items"))
        with mock.patch.object(self.interface, "_direct_frontier_panorama_items", side_effect=AssertionError("old panorama called"), create=True), mock.patch.object(self.interface, "reconstruct", side_effect=AssertionError("reconstruction called")):
            for mode, selection in cases.items():
                with self.subTest(mode=mode):
                    result = self._query(epoch, mode, **selection)
                    self.assertEqual(result["mode"], mode)
                    self.assertIsNone(result["next_cursor"])
                    if mode in {"checkpoint", "changes_since_checkpoint"}:
                        self.assertEqual(result["state"], "no_checkpoint")
            oriented = self.interface.execute_semantic_operation(self._request(ORIENT, {}), executive_epoch_id=epoch)
            self.assertEqual(oriented["status"], "completed", oriented)
            self.assertEqual(set(oriented["result"]), {"orientation"})
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_inventory_continues_across_fresh_facade_and_interleaved_capture_commits(self):
        epoch = self._start()
        expected = self._query(epoch, "inventory")["items"]
        result = self._query(epoch, "inventory", page_size=1)
        observed = list(result["items"])
        count = 0
        while result["next_cursor"] is not None:
            count += 1
            self._capture(epoch, f"concurrent-{count}")
            fresh = MissionInterface(store=self.store, cas=EvidenceCAS(self.store.paths), expected_mission_id="mission.1", canonical_snapshot=self.canonical)
            result = self._query(epoch, "inventory", page_size=1, cursor=result["next_cursor"], service=fresh)
            observed.extend(result["items"])
            self.assertLess(count, 10)
        self.assertEqual(observed, expected)
        self.assertEqual(result["completeness"], "exhausted")

    def test_native_cursor_seals_owner_population_and_old_cut_across_later_writes(self):
        epoch = self._start()
        expected = self._query(epoch, "inventory")["items"]
        result = self._query(epoch, "inventory", page_size=1)
        observed = list(result["items"])

        for candidate_id in ("candidate:aaa-after-cut", "candidate:zzz-after-cut"):
            recorded = self._execute(
                RECORD_CANDIDATE,
                {
                    "candidate_id": candidate_id,
                    "proposal_kind": "lemma",
                    "exact_statement": f"Later owner {candidate_id} is outside the cursor cut.",
                    "standing": {
                        "status": "open",
                        "basis": "This fixture is created after the first retrieval page.",
                    },
                },
                executive_epoch_id=epoch,
            )
            self.assertEqual(recorded["status"], "completed", recorded)
        advanced = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": "Advance Strategy after the retrieval cut.",
                "reconsideration_conditions": [
                    {"condition": "Reconsider only on exact later evidence."}
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(advanced["status"], "completed", advanced)

        while result["next_cursor"] is not None:
            result = self._query(
                epoch,
                "inventory",
                page_size=1,
                cursor=result["next_cursor"],
            )
            observed.extend(result["items"])
        self.assertEqual(observed, expected)
        self.assertNotIn(
            "candidate:candidate.aaa-after-cut",
            {item["id"] for item in observed},
        )
        self.assertNotIn(
            "candidate:candidate.zzz-after-cut",
            {item["id"] for item in observed},
        )

    def test_sparse_native_search_pages_count_returned_records_without_terminal_empty_page(self):
        epoch = self._start()
        expected_ids = []
        for number in range(3):
            recorded = self._execute(
                RECORD_CANDIDATE,
                {
                    "candidate_id": f"candidate:candidate.sparse.{number}",
                    "proposal_kind": "lemma",
                    "exact_statement": f"sparse-page-needle-{number}",
                    "standing": {
                        "status": "open",
                        "basis": "Exercise sparse returned-record paging.",
                    },
                },
                executive_epoch_id=epoch,
            )
            self.assertEqual(recorded["status"], "completed", recorded)
            expected_ids.append(f"candidate:candidate.sparse.{number}@1")

        exact = self._query(
            epoch,
            "search",
            query="sparse-page-needle",
            page_size=3,
        )
        self.assertEqual([item["id"] for item in exact["items"]], expected_ids)
        self.assertIsNone(exact["next_cursor"])

        observed = []
        page = self._query(
            epoch,
            "search",
            query="sparse-page-needle",
            page_size=1,
        )
        while True:
            self.assertEqual(len(page["items"]), 1)
            observed.extend(item["id"] for item in page["items"])
            if page["next_cursor"] is None:
                break
            page = self._query(
                epoch,
                "search",
                query="sparse-page-needle",
                page_size=1,
                cursor=page["next_cursor"],
            )
        self.assertEqual(observed, expected_ids)

    def test_capture_pagination_pins_first_page_even_when_more_matching_captures_arrive(self):
        epoch = self._start()
        expected = {self._capture(epoch, f"initial-{n}") for n in range(3)}
        first = self._query(epoch, "captures", page_size=1)
        result = first
        actual = []
        while True:
            actual.extend(item["id"] for item in result["items"])
            if result["next_cursor"] is None:
                break
            self._capture(epoch, f"arrived-{len(actual)}")
            result = self._query(epoch, "captures", page_size=1, cursor=result["next_cursor"])
        self.assertEqual(set(actual), expected)
        self.assertEqual(len(actual), 3)
        self.assertTrue(all(item["pending_state"] == "current_pending" for item in first["items"]))
        self.assertGreater(len(self._query(epoch, "captures")["items"]), 3)

    def test_scope_tamper_filter_page_size_key_and_authority_changes_reject_without_writes(self):
        epoch = self._start()
        first = self._query(epoch, "inventory", page_size=1)
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        decoded = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        decoded["cut"] -= 1
        tampered = base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip("=")

        def tamper_native_position(*, field: str) -> str:
            outer = json.loads(
                base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            )
            opaque = str(outer["token"])
            sealed = base64.urlsafe_b64decode(
                opaque + "=" * (-len(opaque) % 4)
            )
            payload, tag = sealed[:-32], sealed[-32:]
            document = json.loads(payload)
            position = json.loads(document["position"])
            if field == "last_key":
                position["seek"]["after"]["rowid"] += 1
            else:
                position["horizon"]["candidate"] += 1
            document["position"] = canonical_json_bytes(position).decode("utf-8")
            altered_opaque = base64.urlsafe_b64encode(
                canonical_json_bytes(document) + tag
            ).decode("ascii").rstrip("=")
            outer["token"] = altered_opaque
            return base64.urlsafe_b64encode(
                canonical_json_bytes(outer)
            ).decode("ascii").rstrip("=")

        tampered_last_key = tamper_native_position(field="last_key")
        tampered_horizon = tamper_native_position(field="horizon")
        before = deep_thaw(self.store.read_metadata())
        for altered, key in [
            ({"page_size": 2, "cursor": cursor}, self.key),
            ({"page_size": 1, "cursor": cursor, "kinds": ["branch"]}, self.key),
            ({"page_size": 1, "cursor": tampered}, self.key),
            ({"page_size": 1, "cursor": tampered_last_key}, self.key),
            ({"page_size": 1, "cursor": tampered_horizon}, self.key),
            ({"page_size": 1, "cursor": cursor}, {"cursor_mac_key": "ef" * 32}),
        ]:
            response = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Deliberate test selection.", **altered}), executive_epoch_id=epoch, root_query_context=key)
            self.assertEqual(response["status"], "rejected", response)
            self.assertEqual(response["error"]["code"], "mission_retrieval_cursor_invalid")
            self.assertNotIn(key["cursor_mac_key"], json.dumps(deep_thaw(response)))
        with mock.patch.object(self.interface, "_direct_epoch_authority", return_value=None):
            denied = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Deliberate test selection.", "page_size": 1, "cursor": cursor}), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(denied["status"], "rejected", denied)
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_search_scans_one_semantic_body_at_a_time_and_exact_child_lineage_not_raw_content(self):
        epoch = self._start()
        capture = self._capture(epoch, "needle-child")
        self.assertFalse(hasattr(self.interface, "_direct_frontier_panorama_items"))
        with mock.patch.object(self.interface, "_direct_frontier_panorama_items", side_effect=AssertionError("panorama"), create=True), mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("body search")):
            match = self._query(epoch, "search", query="child:needle-child")
            self.assertEqual([row["id"] for row in match["items"]], [capture])
            self.assertTrue(match["items"][0]["artifacts"])
            self.assertEqual(self._query(epoch, "search", query="Quoted proof")["items"], [])
            page = self._query(epoch, "search", query="theta", page_size=1)
            self.assertEqual(len(page["items"]), 1)
            self.assertNotIn("readable_content", page["items"][0])

    def test_exact_read_outcomes_preserve_order_and_local_unavailability(self):
        epoch, _, _, capture = self._prepare_exact_retrieval_fixture()
        artifact = f"capture-artifact:{capture.capture_id}#0"
        original = self.store.read_raw_capture_artifact_bytes
        def selected_unavailable(**kwargs):
            if kwargs["artifact_ordinal"] == 0:
                raise RawCaptureArtifactUnavailableError(capture_id=capture.capture_id, artifact_ordinal=0, disposition="quarantined")
            return original(**kwargs)
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=selected_unavailable):
            result = self._query(epoch, "read", ids=["mission:mission.1", artifact, "branch:absent", f"capture-artifact:{capture.capture_id}#1"])
        self.assertEqual([item["status"] for item in result["items"]], ["readable", "unavailable", "not_found", "readable"])
        self.assertEqual(result["items"][1]["requested_id"], artifact)
        self.assertNotIn("readable_content", result["items"][1])
        self.assertEqual(json.loads(result["items"][0]["readable_content"])["purpose"], self.genesis_seed["mission"]["purpose"])

    def test_native_inventory_avoids_recovery_materialization_and_reports_native_failure(self):
        epoch = self._start()
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=WorkspaceIntegrityError("fixture integrity failure")):
            response = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Read actual owners."}), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(response["status"], "completed", response)
        self.assertEqual(response["result"]["scope"]["route"], "native_root6_indexed")
        with mock.patch.object(self.store, "read_root_owner_page", side_effect=WorkspaceIntegrityError("fixture native integrity failure")):
            response = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Read actual owners."}), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"]["code"], "mission_operation_unavailable")
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_all_native_collection_modes_reject_exhaustive_reconstruction_fallbacks(self):
        first = self._start()
        self._capture(first, "native-no-fallback")
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=first)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        epoch = self._successor("native-no-fallback-successor")

        forbidden = AssertionError("ordinary native retrieval reconstructed history")
        with (
            mock.patch.object(
                self.store,
                "read_direct_recovery_facts",
                side_effect=forbidden,
            ),
            mock.patch(
                "research_core.workspace_store._validated_journal_index",
                side_effect=forbidden,
            ),
            mock.patch(
                "research_core.workspace_store._direct_recovery_facts_from_connection",
                side_effect=forbidden,
            ),
        ):
            cases = (
                ("inventory", {}),
                ("search", {"query": "theta"}),
                (
                    "changes_since_checkpoint",
                    {"checkpoint_id": checkpoint["result"]["checkpoint_id"]},
                ),
                ("hooks", {}),
                ("captures", {}),
            )
            for mode, selection in cases:
                with self.subTest(mode=mode):
                    result = self._query(epoch, mode, **selection)
                    self.assertEqual(result["scope"]["route"], "native_root6_indexed")

    def test_checkpoint_sections_pin_exact_cut_and_changes_preserve_advanced_identity(self):
        epoch = self._start()
        unresolved = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": "candidate:candidate.explicit-unresolved",
                "proposal_kind": "lemma",
                "exact_statement": "One exact obstruction remains unresolved.",
                "standing": {
                    "status": "open",
                    "basis": "The stated objection remains to be discharged.",
                },
                "objections": ["The boundary term has no established sign."],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(unresolved["status"], "completed", unresolved)
        plain_open = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": "candidate:candidate.plain-open",
                "proposal_kind": "lemma",
                "exact_statement": "Further work is pending on this open route.",
                "standing": {
                    "status": "open",
                    "basis": "No accepted resolution has been recorded.",
                },
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(plain_open["status"], "completed", plain_open)
        context = self._execute(
            RECORD_CONTEXT,
            {
                "context_id": "context:context.explicit-unresolved",
                "subject": "Exact unresolved-context fixture",
                "question": "Which named omission still needs attention?",
                "material": [
                    {
                        "id": "candidate:candidate.explicit-unresolved",
                        "why": "The current Candidate owns the exact unresolved objection.",
                    }
                ],
                "known_omissions": ["The endpoint estimate has not been established."],
                "restricted_uses": [],
                "restrictions": [],
                "dependencies": [],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(context["status"], "completed", context)
        branch = self._execute(
            RECORD_BRANCH,
            {
                "branch_id": "branch:branch.revival-only",
                "question": "Could a later estimate revive this route?",
                "leverage_fingerprint": "revival-is-not-unresolved",
                "target_hook": "Retain the explicit revival condition only.",
                "revival_conditions": [
                    {
                        "condition": "Revive only if the missing estimate is proved.",
                        "owner_refs": [],
                    }
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(branch["status"], "completed", branch)
        strategy = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": (
                    "Keep the explicit objection separate from lifecycle hooks."
                ),
                "reconsideration_conditions": [
                    {"condition": "Reconsider if a sharper bound is established."}
                ],
                "revival_conditions": [
                    {"condition": "Revive the discarded route only on exact evidence."}
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)
        self._capture_pending_material(epoch)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        reopened = MissionInterface.open(
            self.store.paths.root,
            "project.rh",
            "mission.1",
            canonical_snapshot=self.canonical,
        )
        self.interface = reopened
        self.store = reopened._store
        reconstruction = reopened.reconstruct()
        reconstructed_unresolved = {
            (item["retrieval_handle"], item["json_pointer"])
            for item in reconstruction["recovery_opening"]["hooks"]["unresolved"]
        }
        self.assertIn(
            (
                "candidate:candidate.explicit-unresolved@1",
                "/objections/0",
            ),
            reconstructed_unresolved,
        )
        self.assertIn(
            (
                "context:context.explicit-unresolved@1",
                "/known_omissions/0",
            ),
            reconstructed_unresolved,
        )
        epoch2 = self._authorize()
        self.goal_thread_id = "goal-thread:successor"
        self._bind(epoch2)
        baseline = checkpoint["result"]["checkpoint_id"]
        for section in ("summary", "transitive_owner_refs", "causal_pointers", "unresolved_pointers", "pending_capture_locators"):
            result = self._query(epoch2, "checkpoint", checkpoint_id=baseline, section=section)
            self.assertEqual(result["scope"]["checkpoint_id"], baseline)
        with mock.patch.object(
            self.store,
            "read_direct_recovery_facts",
            side_effect=AssertionError(
                "compact unresolved checkpoint retrieval reconstructed history"
            ),
        ):
            unresolved = self._query(
                epoch2,
                "checkpoint",
                checkpoint_id=baseline,
                section="unresolved_pointers",
            )
        expected_unresolved = [
                {
                    "owner_handle": "candidate:candidate.explicit-unresolved@1",
                    "json_pointer": "/objections/0",
                },
                {
                    "owner_handle": "context:context.explicit-unresolved@1",
                    "json_pointer": "/known_omissions/0",
                },
            ]
        self.assertEqual(
            unresolved["items"],
            sorted(expected_unresolved, key=canonical_json_bytes),
        )
        self.assertNotIn(
            "candidate:candidate.plain-open@1",
            {item["owner_handle"] for item in unresolved["items"]},
        )
        self.assertTrue(
            all(
                not item["owner_handle"].startswith(("branch:", "strategy:"))
                for item in unresolved["items"]
            )
        )
        result = self._query(epoch2, "checkpoint", section="transitive_owner_refs", page_size=1)
        self._capture(epoch2, "checkpoint-concurrent")
        if result["next_cursor"] is not None:
            next_page = self._query(epoch2, "checkpoint", section="transitive_owner_refs", page_size=1, cursor=result["next_cursor"])
            self.assertEqual(next_page["scope"]["checkpoint_id"], baseline)
        updated = self._execute(RECORD_STRATEGY, {"mission_continuation": "continue", "integrated_comparison": "Preserve the checkpoint while advancing exact Strategy meaning.", "reconsideration_conditions": [{"condition": "Reconsider upon exact new mathematical evidence."}]}, executive_epoch_id=epoch2)
        self.assertEqual(updated["status"], "completed", updated)
        changes = self._query(epoch2, "changes_since_checkpoint")
        strategy = next(item for item in changes["items"] if item["kind"] == "strategy")
        self.assertEqual(strategy["changes"], ["advanced"])
        self.assertNotEqual(strategy["before_handle"], strategy["current_handle"])

    def test_failed_interval_keeps_earlier_output_when_latest_failure_has_none(self):
        first = self._start()
        self._capture_pending_material(first)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=first)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        earlier = self._successor("earlier-failed")
        output = self._capture(earlier, "earlier-output")
        self._fail(earlier)
        later = self._successor("later-failed")
        self._fail(later)
        active = self._successor("active-after-failures")
        result = self._query(active, "captures", view="failed_interval_or_late_output")
        self.assertEqual([item["id"] for item in result["items"]], [output])
        self.assertEqual(result["items"][0]["origin_epoch_id"], earlier)
        self.assertEqual(result["items"][0]["late_classification"], "at_or_before_terminal")

    def test_late_old_failed_output_is_selected_but_assignments_and_covered_material_are_not(self):
        old = self._start()
        old_root = self.goal_thread_id
        old_output = self._capture(old, "old-pending")
        self._fail(old)
        checkpoint_epoch = self._successor("checkpoint-after-old-failure")
        self._capture_pending_material(checkpoint_epoch)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=checkpoint_epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        active = self._successor("active-after-cut")
        late = self._capture(old, "late-output", root=old_root)
        self._capture(old, "late-assignment", root=old_root, kind="assignment")
        self.assertEqual([item["id"] for item in self._query(active, "captures", view="failed_interval_or_late_output")["items"]], [late])
        narrow = self._query(active, "captures", thread_ids=["child:late-output"], origin_epoch_states=["failed_before_checkpoint"], late_classifications=["after_failed_terminal"], cut_relation="after_latest_checkpoint")
        self.assertEqual([item["id"] for item in narrow["items"]], [late])
        covered = self._execute(INTERPRET_MATERIAL, {"judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:late-reviewed", "captured_material_id": late, "artifact_ordinal": 0, "exact_scope": "Complete artifact reviewed without new mathematical claim.", "coverage": "complete_artifact", "lifecycle": "active"}, executive_epoch_id=active)
        self.assertEqual(covered["status"], "completed", covered)
        self.assertEqual(self._query(active, "captures", view="failed_interval_or_late_output")["items"], [])
        self.assertIn(old_output, {item["id"] for item in self._query(active, "captures", pending_state="current_pending")["items"]})
        annotation = self._query(active, "read", ids=["capture-annotation:late-reviewed@1"])
        self.assertEqual(annotation["items"][0]["status"], "readable")

    def test_hook_values_resolve_exact_semantic_pointers_and_strategy_relation(self):
        epoch = self._start()
        hooks = self._query(epoch, "hooks")["items"]
        self.assertTrue(hooks)
        for item in hooks:
            selected = self._query(epoch, "read", ids=[item["owner_handle"]])["items"][0]
            value = json.loads(selected["readable_content"])
            for encoded in item["json_pointer"][1:].split("/"):
                token = encoded.replace("~1", "/").replace("~0", "~")
                value = value[int(token)] if isinstance(value, list) else value[token]
            self.assertEqual(value, item["value"])
        direct = self._query(epoch, "hooks", strategy_relation="directly_referenced")["items"]
        other = self._query(epoch, "hooks", strategy_relation="not_directly_referenced")["items"]
        self.assertTrue(all(item["strategy_connections"] for item in direct))
        self.assertTrue(all(not item["strategy_connections"] for item in other))
        self.assertEqual(len(hooks), len(direct) + len(other))

    def test_capture_continuation_preserves_as_of_pending_coverage(self):
        epoch = self._start()
        captures = sorted(self._capture(epoch, f"coverage-{number}") for number in range(2))
        first = self._query(epoch, "captures", page_size=1)
        covered = self._execute(INTERPRET_MATERIAL, {"judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:later-coverage", "captured_material_id": captures[1], "artifact_ordinal": 0, "exact_scope": "The exact complete artifact.", "coverage": "complete_artifact", "lifecycle": "active"}, executive_epoch_id=epoch)
        self.assertEqual(covered["status"], "completed", covered)
        second = self._query(epoch, "captures", page_size=1, cursor=first["next_cursor"])
        self.assertEqual(second["items"][0]["id"], captures[1])
        self.assertEqual(second["items"][0]["pending_state"], "current_pending")
        refreshed = self._query(epoch, "captures", pending_state="fully_covered")
        self.assertEqual([item["id"] for item in refreshed["items"]], [captures[1]])

    def test_capture_continuation_preserves_as_of_coverage_after_last_coverer_removed(self):
        epoch = self._start()
        captures = [self._capture(epoch, f"covered-cut-{number}") for number in range(2)]
        authority = self.interface._direct_epoch_authority(epoch)
        self.assertIsNotNone(authority)
        assert authority is not None
        annotations = []
        for number, capture_handle in enumerate(captures):
            annotation = prepare_capture_scope_annotation(
                authority=authority,
                annotation_id=f"capture-annotation.covered-cut.{number}",
                capture_id=capture_handle.removeprefix("capture:"),
                exact_scope={
                    "artifact_ordinal": 0,
                    "coverage": "complete artifact",
                },
                lifecycle="active",
            )
            commit_capture_scope_annotation(
                self.store,
                record=annotation,
                lease=self.interface._writer_lease(),
                actor="coordinating-codex",
            )
            annotations.append(
                read_capture_scope_annotation(
                    self.store,
                    annotation_id=annotation.annotation_id,
                )
            )

        first = self._query(
            epoch,
            "captures",
            pending_state="fully_covered",
            page_size=1,
        )
        self.assertEqual([item["id"] for item in first["items"]], captures[:1])
        self.assertIsNotNone(first["next_cursor"])

        target = annotations[1]
        removed = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id=target.annotation_id,
            capture_id=captures[1].removeprefix("capture:"),
            exact_scope={
                "artifact_ordinal": 0,
                "coverage": "complete artifact",
            },
            lifecycle="removed",
            expected_head_revision=target.revision,
            expected_head_payload_digest=target.payload_digest,
        )
        commit_capture_scope_annotation(
            self.store,
            record=removed,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
        )

        second = self._query(
            epoch,
            "captures",
            pending_state="fully_covered",
            page_size=1,
            cursor=first["next_cursor"],
        )
        self.assertEqual([item["id"] for item in second["items"]], captures[1:])
        self.assertEqual(second["items"][0]["pending_state"], "fully_covered")
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(
            [
                item["id"]
                for item in self._query(
                    epoch,
                    "captures",
                    pending_state="fully_covered",
                )["items"]
            ],
            captures[:1],
        )
        self.assertIn(
            captures[1],
            {
                item["id"]
                for item in self._query(
                    epoch,
                    "captures",
                    pending_state="current_pending",
                )["items"]
            },
        )

    def test_proof_projection_cursor_ignores_unrelated_writes_but_rejects_changed_attention(self):
        epoch = self._start()
        # This test isolates cursor behavior; actual A1 lifecycle/owner binding
        # fixtures are exercised in test_executive_orientation.py.
        proof = {"open_candidate_a1": [{"candidate_ref": {"id": f"candidate:cursor-{number}", "revision": 1, "payload_sha256": "ab" * 32}, "retrieval_handle": f"candidate:cursor-{number}@1", "claim_disposition": "proof", "stage": "awaiting_a1_review", "triage": None, "admission": None} for number in range(2)], "admitted_result": None}
        with (
            mock.patch(
                "research_core.executive_orientation.proof_attention_in_snapshot",
                return_value=proof,
            ),
            mock.patch.object(
                self.store,
                "read_direct_recovery_facts",
                side_effect=AssertionError(
                    "proof-attention retrieval reconstructed retained history"
                ),
            ),
        ):
            first = self._query(epoch, "proof_attention", page_size=1)
            self._capture(epoch, "proof-unrelated")
            second = self._query(epoch, "proof_attention", page_size=1, cursor=first["next_cursor"])
            self.assertEqual(second["scope"]["basis"], "live_proof_attention")
            self.assertEqual(second["items"], proof["open_candidate_a1"][1:])
            proof["open_candidate_a1"] = proof["open_candidate_a1"][1:]
            rejected = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "proof_attention", "purpose": "Deliberate test selection.", "page_size": 1, "cursor": first["next_cursor"]}), executive_epoch_id=epoch, root_query_context=self.key)
            self.assertEqual(rejected["error"]["code"], "mission_retrieval_cursor_invalid")


class RootRetrievalContractTests(unittest.TestCase):
    def test_exhaustive_compatibility_changes_include_capture_and_annotation(self):
        from research_core.mission_retrieval import change_descriptors_in_snapshot

        facts = {
            "observed_project_commit": 6,
            "head_history": [],
            "retained_history": [
                {
                    "source_family": "capture_annotations",
                    "identity": "annotation.legacy",
                    "revision": 1,
                    "project_commit": 3,
                },
                {
                    "source_family": "capture_annotations",
                    "identity": "annotation.legacy",
                    "revision": 2,
                    "project_commit": 5,
                },
            ],
            "raw_capture_origins": [
                {
                    "capture_id": "capture.legacy",
                    "mission_id": "mission.1",
                    "project_commit": 4,
                },
                {
                    "capture_id": "capture.foreign",
                    "mission_id": "mission.other",
                    "project_commit": 4,
                },
            ],
            "post_cut_transitions": [],
        }
        service = SimpleNamespace(_mission_id="mission.1")
        with mock.patch(
            "research_core.mission_retrieval._owner",
            return_value={"document": {}, "reference": {}},
        ):
            changes = change_descriptors_in_snapshot(
                service,
                facts,
                baseline=2,
                cut=6,
            )
        self.assertEqual(
            changes,
            [
                {
                    "kind": "capture",
                    "id": "capture:capture.legacy",
                    "before_handle": None,
                    "current_handle": "capture:capture.legacy",
                    "changes": ["new"],
                },
                {
                    "kind": "capture-annotation",
                    "id": "capture-annotation:annotation.legacy",
                    "before_handle": None,
                    "current_handle": "capture-annotation:annotation.legacy@2",
                    "changes": ["new", "advanced"],
                },
            ],
        )

    def test_validated_fact_classification_keeps_created_then_retired_identity(self):
        from research_core.mission_retrieval import _owners, change_descriptors_in_snapshot
        facts = {"observed_project_commit": 4, "head_history": [], "retained_history": [
            {"source_family": "branches", "identity": "gone", "revision": 1, "project_commit": 2},
            {"source_family": "branches", "identity": "gone", "revision": 2, "project_commit": 3},
        ], "post_cut_transitions": [
            {"project_commit": 2, "head_changes": [{"kind": "branch", "identity": "gone", "revision": 1}], "evidence_head_advances": [], "retired_heads": []},
            {"project_commit": 3, "head_changes": [{"kind": "branch", "identity": "gone", "revision": 2}], "evidence_head_advances": [], "retired_heads": []},
            {"project_commit": 4, "head_changes": [], "evidence_head_advances": [], "retired_heads": [{"kind": "branch", "object_id": "gone", "revision": 2}]},
        ]}
        # This supplies the already-validated Store fact interface; it does not
        # fabricate a writable Mission retirement command or claim migration
        # qualification. Existing Store journal validation remains authoritative.
        with mock.patch("research_core.mission_retrieval._owner", return_value={"mission_id": "mission.1"}):
            result = change_descriptors_in_snapshot(object(), facts, baseline=1, cut=4)
        self.assertEqual(result, [{"kind": "branch", "id": "branch:gone", "before_handle": None, "current_handle": None, "changes": ["new", "advanced", "retired"]}])
        # Internal preservation records remain outside ordinary discovery and
        # change counts, just as in the existing public reconstruction.
        internal = {"mission_id": "mission.1", "recovery_internal": "candidate_a1_preservation"}
        with mock.patch("research_core.mission_retrieval._owner", return_value=internal):
            self.assertEqual(change_descriptors_in_snapshot(object(), facts, baseline=1, cut=4), [])
            self.assertEqual(list(_owners(object(), facts, 3, {"branch"})), [])

    def test_all_usage_examples_validate_and_specialist_request_modes_do_not_expand(self):
        guide = deep_thaw(project_model_usage(for_operation=RETRIEVE))
        modes = {item["properties"]["mode"]["const"] for item in guide["input_schema"]["oneOf"]}
        self.assertEqual(modes, set(ROOT_RETRIEVE_MODES))
        # Existing owner projects validated call examples; validate them again
        # here through the actual model request parser, not JSON-schema alone.
        for example in guide["examples"]:
            call = example["call"]
            validate_semantic_request(fixtures.DirectMissionInterfaceTests._request(call["operation"], call["input"]))
        for mode in set(ROOT_RETRIEVE_MODES) - {"read", "search"}:
            selection = {"mode": mode, "purpose": "Root-only bounded discovery."}
            if mode == "checkpoint":
                selection["section"] = "summary"
            with self.assertRaises(MissionOperationContractError):
                validate_historical_read_request(fixtures.DirectMissionInterfaceTests._request(RETRIEVE, selection))


if __name__ == "__main__":
    unittest.main()
