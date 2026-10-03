"""Small-fixture shared Mission research-read regressions for the RH test owner."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from systems.mathematical_research.packages.research_core.tests import test_mission_interface_direct as fixtures
from research_core.mission_interface import MissionInterfaceError
from research_core.mission_operation_contract import RECORD_CANDIDATE, RECORD_CONTEXT, RECORD_STRATEGY
from research_core.research_model import deep_thaw
from research_core.workspace_store import StaleCommandError


class ResearchReadTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = fixtures.DirectMissionInterfaceTests.setUp
    _request = staticmethod(fixtures.DirectMissionInterfaceTests._request)
    _execute = fixtures.DirectMissionInterfaceTests._execute
    _authorize = fixtures.DirectMissionInterfaceTests._authorize
    _bind = fixtures.DirectMissionInterfaceTests._bind
    key = {"cursor_mac_key": "de" * 32}

    def _start(self):
        self.epoch = self._authorize()
        self._bind(self.epoch)
        self.binding = {
            "project_id": "project.rh", "mission_id": "mission.1", "executive_epoch_id": self.epoch,
            "root_thread_id": self.goal_thread_id, "actual_child_thread_id": "child:research",
            "actual_parent_thread_id": self.goal_thread_id, "actual_depth": 1,
        }

    def _read(self, mode, *, key=None, binding=None, **selection):
        return deep_thaw(self.interface.execute_research_read({
            "mode": "retrieve", "selection": {"mode": mode, "purpose": "Resolve the assigned question.", **selection},
        }, binding=binding or self.binding, research_query_context=key or self.key))

    def _candidate(self, identity):
        result = self._execute(RECORD_CANDIDATE, {
            "candidate_id": "candidate:" + identity, "proposal_kind": "lemma",
            "exact_statement": "research-read-page-marker: finite diagnostic " + identity,
            "standing": {"status": "open", "basis": "An unverified finite fixture."},
        }, executive_epoch_id=self.epoch)
        self.assertEqual(result["status"], "completed", result)

    def test_all_workers_and_helpers_read_without_grants_or_writers(self):
        self._start()
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(self.interface, "_writer_lease", side_effect=AssertionError("research read acquired writer")), \
             mock.patch.object(self.interface, "execute_semantic_operation", side_effect=AssertionError("researcher impersonated root")):
            usage = self.interface.execute_research_read({"mode": "usage", "topics": ["sources"]},
                binding=self.binding, research_query_context=self.key)
            self.assertEqual(set(usage["result"]["topics"]), {"sources"})
            self.assertNotIn("raw_body_policy", usage)
            self.assertNotIn("raw_body_policy", usage["result"])
            for worker, depth in (("researcher", 1), ("helper", 2), ("scout", 1),
                                  ("historian", 1), ("a1-reviewer", 1),
                                  ("admission-reviewer", 1)):
                binding = {**self.binding, "actual_child_thread_id": "child:" + worker,
                           "actual_parent_thread_id": self.goal_thread_id if depth == 1 else "child:researcher",
                           "actual_depth": depth}
                with self.subTest(worker=worker):
                    result = self._read("read", binding=binding, ids=["strategy:strategy.theta.1"])
                    self.assertEqual(result["result"]["items"][0]["status"], "readable")
                    self.assertEqual(result["child_thread_id"], binding["actual_child_thread_id"])
                    self.assertEqual(result["project_id"], "project.rh")
                    self.assertEqual(result["mission_id"], "mission.1")
                    self.assertEqual(result["executive_epoch_id"], self.epoch)
                    self.assertNotIn("grant_id", result)
                    self.assertNotIn("assignment_id", result)
            history = self._read("history_inventory", source_families=["branches"], page_size=1)
            self.assertEqual(history["result"]["project_commit_cut"], history["project_commit_cut"])
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_new_queries_advance_but_search_continuation_keeps_original_cut(self):
        self._start()
        self._candidate("read-a")
        self._candidate("read-b")
        first = self._read("search", query="research-read-page-marker", page_size=1)
        cursor = first["result"]["next_cursor"]
        self.assertIsNotNone(cursor)
        self._candidate("read-c")
        second = self._read("search", query="research-read-page-marker", page_size=3,
                            purpose="Continue this same evidence search.", cursor=cursor)
        self.assertEqual(first["project_commit_cut"], second["project_commit_cut"])
        self.assertIsNone(second["result"]["next_cursor"])
        self.assertNotIn("candidate:read-c@1", [item["id"] for item in second["result"]["items"]])
        fresh = self._read("search", query="research-read-page-marker", page_size=50)
        self.assertGreater(fresh["project_commit_cut"], first["project_commit_cut"])
        self.assertEqual(len(fresh["result"]["items"]), 3)
        with self.assertRaisesRegex(MissionInterfaceError, "continuation"):
            self._read("search", query="research-read-page-marker", page_size=1, cursor=cursor,
                       key={"cursor_mac_key": "ab" * 32})
        with self.assertRaises(MissionInterfaceError):
            self._read("search", query="different question", page_size=1, cursor=cursor)
        for changes, error in (({"actual_child_thread_id": "child:sibling"}, MissionInterfaceError),
                               ({"executive_epoch_id": "epoch:another"}, StaleCommandError)):
            with self.subTest(cursor_binding=changes), self.assertRaises(error):
                self._read("search", query="research-read-page-marker", page_size=1, cursor=cursor,
                           binding={**self.binding, **changes})

    def test_exact_historical_revision_does_not_float_with_new_strategy(self):
        self._start()
        original = self._read("read", ids=["strategy:strategy.theta.1@1"])
        response = self._execute(RECORD_STRATEGY, {
            "mission_continuation": "continue", "integrated_comparison": "A later exact fixture decision.",
            "reconsideration_conditions": [{"condition": "Reconsider on new mathematical evidence."}],
        }, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        later = self._read("read", ids=["strategy:strategy.theta.1@1"])
        self.assertEqual(original["result"]["items"], later["result"]["items"])
        self.assertGreater(later["project_commit_cut"], original["project_commit_cut"])
        current = self._read("read", ids=["strategy:strategy.theta.1"])
        self.assertNotEqual(current["result"]["items"][0]["id"], later["result"]["items"][0]["id"])

    def test_shared_reads_do_not_add_write_power_or_accept_wrong_mission_binding(self):
        self._start()
        for request in ({"mode": "record_strategy"}, {"operation": "record_strategy", "input": {}},
                        {"mode": "retrieve", "selection": {"mode": "proof_attention", "purpose": "not a shared read"}}):
            with self.subTest(request=request), self.assertRaises(MissionInterfaceError):
                self.interface.execute_research_read(request, binding=self.binding, research_query_context=self.key)
        for changes in ({"project_id": "project.other"}, {"mission_id": "mission.other"},
                        {"root_thread_id": "thread:other-root"}, {"actual_depth": 0},
                        {"actual_child_thread_id": self.goal_thread_id},
                        {"actual_parent_thread_id": "thread:other-parent"}):
            with self.subTest(changes=changes), self.assertRaises(MissionInterfaceError):
                self.interface.execute_research_read({"mode": "usage"},
                    binding={**self.binding, **changes}, research_query_context=self.key)
        with mock.patch.object(self.interface, "_direct_epoch_authority", return_value=None), self.assertRaises(MissionInterfaceError):
            self._read("history_inventory", source_families=["branches"])

    def test_selected_context_preserves_qualifications_and_rejects_missing_treatment(self):
        self._start()
        def treatment(account):
            return {"question": "Does this finite interface transfer?", "account": account,
                    "qualifications": ["Finite scope only."], "sources": []}
        document = {
            "schema_version": 3, "kind": "first_class_context", "project_id": "project.rh", "mission_id": "mission.1",
            "context_id": "research-selection", "purpose": "Qualified finite source.", "question": "What transfers?",
            "treatments": {"used": treatment("Exact used mathematics."), "unrelated": treatment("UNRELATED-BODY")},
            "exposed_treatments": [], "known_omissions": ["Uniform control is missing."], "restricted_uses": [],
            "restrictions": ["Assume n >= N."], "independence_treatment": {"treatment": "ordinary integrated judgment"},
        }
        result = self._execute(RECORD_CONTEXT, {"mode": "scientific", "updates": [{
            "context_id": "context:research-selection", "expected_head": None, "create": document, "patch": None,
        }], "exposure_required": []}, executive_epoch_id=self.epoch)
        self.assertEqual(result["status"], "completed", result)
        selected = self._read("selected_context", id="context:research-selection@1",
                              selection={"mode": "treatments", "treatment_ids": ["used"]})
        content = json.loads(selected["result"]["items"][0]["readable_content"])
        self.assertEqual(content["treatments"], {"used": document["treatments"]["used"]})
        self.assertEqual(content["context_qualifications"]["restrictions"], ["Assume n >= N."])
        self.assertNotIn("UNRELATED-BODY", json.dumps(content))
        with self.assertRaises(MissionInterfaceError):
            self._read("selected_context", id="context:research-selection@1",
                       selection={"mode": "treatments", "treatment_ids": ["absent"]})


if __name__ == "__main__":
    unittest.main()
