from __future__ import annotations

import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from jsonschema import Draft7Validator
import test_mission_interface_direct as fixtures
import test_mission_retrieval as retrieval_fixtures
from research_core import mission_observation
from research_core.mission_evidence import CaptureScope
from research_core.mission_operation_contract import CHECKPOINT, RECORD_STRATEGY, mission_host_snapshot_schema
from research_core.research_model import deep_thaw
from research_core.workspace_store import RawCaptureArtifactUnavailableError, WorkspaceIntegrityError

REPO_ROOT = PACKAGE_ROOT.parents[3]
SCHEMA_PATH = REPO_ROOT / "systems/mathematical_research/contracts/schemas/mission_observation.v1.schema.json"


class MissionObservationTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = fixtures.DirectMissionInterfaceTests.setUp
    _request = staticmethod(fixtures.DirectMissionInterfaceTests._request)
    _authorize = fixtures.DirectMissionInterfaceTests._authorize
    _bind = fixtures.DirectMissionInterfaceTests._bind
    _execute = fixtures.DirectMissionInterfaceTests._execute
    _prepare_exact_retrieval_fixture = fixtures.DirectMissionInterfaceTests._prepare_exact_retrieval_fixture
    _source_evidence = retrieval_fixtures.RootRetrievalTests._source_evidence
    key = "ad" * 32

    def _observe(self, operation, **selection):
        if operation == "exact_record" and "source_binding" not in selection:
            selection["source_binding"] = self._observe("current_decision")["source_binding"]
        value = deep_thaw(self.interface.observe_mission({"operation": operation, **selection}, cursor_mac_key=self.key))
        Draft7Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))).validate(value)
        self.assertNotIn(self.key, json.dumps(value))
        return value

    def _strategy(self, epoch, name):
        result = self._execute(RECORD_STRATEGY, {
            "mission_continuation": "continue", "integrated_comparison": name,
            "reconsideration_conditions": [{"condition": "Only the exact new finding changes this decision."}],
        }, executive_epoch_id=epoch)
        self.assertEqual(result["status"], "completed", result)

    def test_current_catalog_and_exported_contract_are_owner_derived_without_writes(self):
        for request in ({"operation": []}, {"operation": {}}, {"operation": "catalog", "collection": []},
                        {"operation": "current_decision", "source_binding": None},
                        {"operation": "exact_record", "handle": "mission:mission.1@1"}):
            with self.assertRaises(ValueError):
                mission_observation.validate_observation_request(request)
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(self.store, "claim_writer", side_effect=AssertionError("observer acquired writer")), \
             mock.patch.object(self.interface, "execute_semantic_operation", side_effect=AssertionError("observer borrowed executive")), \
             mock.patch.object(self.interface, "reconstruct", side_effect=AssertionError("observer built panorama")), \
             mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("catalog read raw body")):
            current = self._observe("current_decision")
            self.assertEqual(current["state"], "present")
            decision = current["items"][0]
            self.assertEqual(decision["mission"]["handle"], "mission:mission.1@1")
            self.assertEqual(decision["strategy"]["handle"], "strategy:strategy.theta.1@1")
            self.assertNotIn("execution_policy", decision["mission"]["semantic"])
            self.assertEqual(decision["strategy"]["semantic"]["integrated_comparison"], self.genesis_seed["strategy"]["integrated_comparison"])
            for collection in sorted(mission_observation.COLLECTIONS):
                result = self._observe("catalog", collection=collection, page_size=1)
                self.assertEqual(result["source_binding"], current["source_binding"])
                self.assertEqual(result["coverage"]["collection"], collection)
            schema = json.loads((REPO_ROOT / "systems/mathematical_research/contracts/mission_host_snapshot.v4.schema.json").read_text(encoding="utf-8"))
            # Artifact metadata may add $schema/$id; owner properties must match.
            authored = deep_thaw(mission_host_snapshot_schema())
            self.assertEqual({key: schema[key] for key in authored}, authored)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_fixed_cut_strategy_pages_and_exact_reads_survive_unrelated_writes(self):
        epoch = self._authorize()
        self._bind(epoch)
        self._strategy(epoch, "Second authored decision.")
        first = self._observe("decision_history", collection="strategies", page_size=1)
        self.assertIsNotNone(first["next_cursor"])
        self._strategy(epoch, "Third authored decision must not splice into the fixed cut.")
        before = deep_thaw(self.store.read_metadata())
        second = self._observe("decision_history", collection="strategies", page_size=1,
                               source_binding=first["source_binding"], cursor=first["next_cursor"])
        self.assertIsNone(second["next_cursor"])
        self.assertEqual([first["items"][0]["after"]["revision"], second["items"][0]["after"]["revision"]], [1, 2])
        self.assertEqual(second["items"][0]["before"], first["items"][0]["after"])
        self.assertEqual(second["items"][0]["temporal_status"], "current_at_cut")
        exact = self._observe("exact_record", handle="strategy:strategy.theta.1@2", source_binding=first["source_binding"])
        self.assertEqual(json.loads(base64.b64decode(exact["items"][0]["content_base64"]))["integrated_comparison"], "Second authored decision.")
        later = self._observe("exact_record", handle="strategy:strategy.theta.1@3", source_binding=first["source_binding"])
        self.assertEqual(later["state"], "unavailable")
        for binding in ({**first["source_binding"], "root_identity": "another-incarnation"},
                        {**first["source_binding"], "mission_id": "another-mission"}):
            self.assertEqual(self._observe("exact_record", handle="strategy:strategy.theta.1@2", source_binding=binding)["state"], "expired")
        changed = self._observe("decision_history", collection="strategies", page_size=2,
                                source_binding=first["source_binding"], cursor=first["next_cursor"])
        self.assertEqual(changed["state"], "expired")
        corrupted = self._observe("decision_history", collection="strategies", page_size=1,
                                  source_binding=first["source_binding"], cursor="broken")
        self.assertEqual(corrupted["state"], "expired")
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_checkpoint_history_uses_exact_predecessors_and_bounded_scan_pages(self):
        first_epoch = self._authorize()
        self._bind(first_epoch)
        self._strategy(first_epoch, "First checkpoint ground.")
        first = self._execute(CHECKPOINT, {}, executive_epoch_id=first_epoch)
        self.assertEqual(first["status"], "completed", first)
        fixed = self._observe("current_decision")["source_binding"]
        self.goal_thread_id = "goal-thread:observation-successor"
        second_epoch = self._authorize()
        self._bind(second_epoch)
        self._strategy(second_epoch, "Second checkpoint ground.")
        second = self._execute(CHECKPOINT, {}, executive_epoch_id=second_epoch)
        self.assertEqual(second["status"], "completed", second)
        history = self._observe("decision_history", collection="checkpoints", page_size=1)
        self.assertEqual(history["items"][0]["after"]["checkpoint_id"], second["result"]["checkpoint_id"])
        self.assertEqual(history["items"][0]["before"]["checkpoint_id"], first["result"]["checkpoint_id"])
        older = self._observe("decision_history", collection="checkpoints", page_size=1,
                              source_binding=history["source_binding"], cursor=history["next_cursor"])
        self.assertEqual(older["items"][0]["temporal_status"], "historical_at_cut")
        self.assertIsNone(older["next_cursor"])
        empty = self._observe("decision_history", collection="checkpoints", page_size=1, source_binding=fixed)
        self.assertEqual(empty["state"], "empty")
        self.assertEqual(empty["completeness"], "page")
        self.assertIsNotNone(empty["next_cursor"])
        selected = self._observe("decision_history", collection="checkpoints", page_size=1, source_binding=fixed, cursor=empty["next_cursor"])
        self.assertEqual(selected["items"][0]["after"]["checkpoint_id"], first["result"]["checkpoint_id"])
        self.assertEqual(selected["items"][0]["temporal_status"], "current_at_cut")

    def test_exact_source_pages_preserve_revision_scope_bytes_and_denials(self):
        epoch, text, binary, capture = self._prepare_exact_retrieval_fixture()
        scopes = (CaptureScope(capture.capture_id, 1, {"description": "  binary finite case only\n", "excluded": "uniform statement"}),
                  CaptureScope(capture.capture_id, 0, {"description": "δ😀 exact text"}))
        first = self._source_evidence(epoch, "evidence.observation", sources=scopes)
        first_handle = f"evidence:{first.evidence_id}@1"
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("navigation loaded raw bytes")):
            read = self._observe("exact_record", handle=first_handle)
        document = json.loads(base64.b64decode(read["items"][0]["content_base64"]))
        self.assertEqual(document["source_navigation"]["items"][0]["exact_scope"], deep_thaw(scopes[0].exact_scope))
        self._source_evidence(epoch, first.evidence_id, sources=(scopes[1],), previous=first)
        before = deep_thaw(self.store.read_metadata())
        for ordinal, expected in ((0, binary), (1, text)):
            handle = document["source_navigation"]["items"][ordinal]["handle"]
            offset, pieces = 0, []
            while offset is not None:
                result = self._observe("exact_record", handle=handle, source_evidence=first_handle, source_ordinal=ordinal,
                                       source_binding=read["source_binding"], offset_bytes=offset, max_bytes=7)
                page = result["items"][0]
                chunk = base64.b64decode(page["content_base64"], validate=True)
                self.assertEqual(hashlib.sha256(chunk).hexdigest(), page["page_sha256"])
                self.assertEqual(page["sha256"], hashlib.sha256(expected).hexdigest())
                self.assertEqual(page["source_relation"]["exact_scope"], deep_thaw(scopes[ordinal].exact_scope))
                self.assertEqual(page["trust_class"], "untrusted_raw_material")
                pieces.append(chunk)
                offset = page["next_offset_bytes"]
            self.assertEqual(b"".join(pieces), expected)
        artifact = document["source_navigation"]["items"][0]["handle"]
        self.assertEqual(self._observe("exact_record", handle=artifact)["state"], "denied")
        self.assertEqual(self._observe("exact_record", handle=artifact, source_evidence=f"evidence:{first.evidence_id}@2", source_ordinal=0)["state"], "denied")
        for handle in ("session:private@1", "capture-annotation:private@1", f"capture:{capture.capture_id}"):
            self.assertEqual(self._observe("exact_record", handle=handle)["state"], "denied")
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=RawCaptureArtifactUnavailableError(
            capture_id=capture.capture_id, artifact_ordinal=1, disposition="quarantined")):
            unavailable = self._observe("exact_record", handle=artifact, source_evidence=first_handle, source_ordinal=0)
            self.assertEqual(unavailable["state"], "unavailable")
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=WorkspaceIntegrityError("fixture integrity failure")):
            with self.assertRaises(WorkspaceIntegrityError):
                self._observe("exact_record", handle=artifact, source_evidence=first_handle, source_ordinal=0)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_output_catalog_scans_one_bounded_page_and_response_extent_is_explicit(self):
        epoch = self._authorize()
        self._bind(epoch)
        capture_id = retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-assignment", kind="assignment")
        retrieval_fixtures.RootRetrievalTests._capture(self, epoch, "observation-output")
        with mock.patch.object(self.store, "read_root_capture_page", wraps=self.store.read_root_capture_page) as pages:
            first = self._observe("catalog", collection="latest_outputs", page_size=1)
            self.assertEqual(pages.call_count, 1)
            self.assertEqual(first["state"], "empty")
            self.assertEqual(first["completeness"], "page")
            second = self._observe("catalog", collection="latest_outputs", page_size=1,
                                   source_binding=first["source_binding"], cursor=first["next_cursor"])
            self.assertEqual(len(second["items"]), 1)
            self.assertNotEqual(second["items"][0]["value"]["handle"], capture_id)
            self.assertEqual(pages.call_count, 2)
        with mock.patch.object(mission_observation, "_current", return_value={"oversized": "x" * (1024 * 1024)}):
            result = self._observe("current_decision")
            self.assertEqual(result["reason"], "observation_response_extent_exceeded")
            self.assertEqual(result["items"], [])


def producer_observation_fixture():
    """Ephemeral real Core producer fixture for remote cross-language tests only."""
    fixture = MissionObservationTests(methodName="runTest")
    fixture.setUpClass()
    temporary = tempfile.TemporaryDirectory()
    fixture.addCleanup(temporary.cleanup)
    root = Path(temporary.name)
    fixture.genesis_seed = fixtures._direct_genesis_fixture(
        project_id="project.riemann_hypothesis", mission_id="mission.example.rh.fixture6")
    fixture.interface = fixtures.MissionInterface.initialize_from_owner(
        root / "mission", project_id="project.riemann_hypothesis", mission_id="mission.example.rh.fixture6",
        canonical_snapshot=fixture.canonical, genesis_seed=fixture.genesis_seed,
        owner_command_id="observer-fixed-mission-producer-fixture")
    fixture.store = fixture.interface._store
    fixture.cas = fixtures.EvidenceCAS(fixture.store.paths)
    fixture.goal_thread_id = "goal-thread:observer-fixed-producer"
    fixture.goal_workspace = root / "goal-workspaces" / "fixed-producer"
    fixture.goal_workspace.mkdir(parents=True)
    try:
        epoch = fixture._authorize()
        fixture._bind(epoch)
        capture_handle = retrieval_fixtures.RootRetrievalTests._capture(fixture, epoch, "fixed-producer-source")
        capture_id = capture_handle.removeprefix("capture:")
        evidence = fixture._source_evidence(epoch, "evidence.observer-boundary-fixture", sources=(
            CaptureScope(capture_id, 0, {"description": "Exact synthetic boundary fixture; no RH claim."}),
        ))
        evidence_handle = f"evidence:{evidence.evidence_id}@1"
        current = fixture._observe("current_decision")
        binding = current["source_binding"]
        return {
            "current_decision": current,
            "decision_history": fixture._observe("decision_history", collection="strategies"),
            "exact_evidence": fixture._observe("exact_record", handle=evidence_handle, source_binding=binding),
            "exact_source": fixture._observe("exact_record", handle=f"capture-artifact:{capture_id}#0",
                source_evidence=evidence_handle, source_ordinal=0, source_binding=binding),
            "catalog": {collection: fixture._observe("catalog", collection=collection) for collection in sorted(mission_observation.COLLECTIONS)},
        }
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    unittest.main()
