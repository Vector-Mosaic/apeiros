"""Participant facade boundaries; transaction and domain tests own permissions."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_core.participant_authority import issue_participant_authority
from research_core.participant_interface import ParticipantMissionInterfaceMixin
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import (
    MissionOperationContractError, validate_participant_research_read_result,
)
from research_core.mission_retrieval import root_retrieve


BINDING = {"participant_id": "executive.2", "execution_id": "execution.2", "native_thread_id": "native.2"}


def authority(binding=BINDING):
    return issue_participant_authority(project_id="project", root_identity="root",
        canonical_authority_digest="a" * 64, mission_id="mission", binding=binding,
        authorization={"role": "executive", "responsibility_id": "investigation.1", "assignment_id": None})


class Facade(ParticipantMissionInterfaceMixin):
    def __init__(self):
        self._mission_id = "mission"
        self._store = Mock()
        self._read_scope_active = False
        self._store.direct_recovery_read_scope.side_effect = self._read_scope
        self._store.snapshot_connection.side_effect = self._snapshot_connection
        self._store.read_metadata.return_value = {"root_identity": "root",
            "canonical_authority_digest": "a" * 64, "current_project_commit": 7}
        self._participant_authority = Mock(side_effect=self._standalone_authority)
        self._participant_authority_in_snapshot = Mock(side_effect=self._snapshot_authority)
        self._writer_lease = Mock(return_value="lease")
        self._cas = Mock()

    @contextmanager
    def _snapshot_connection(self):
        if not self._read_scope_active:
            raise AssertionError("snapshot connection needs its caller's held read snapshot")
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = []
        yield connection

    @contextmanager
    def _read_scope(self):
        if self._read_scope_active:
            raise AssertionError("direct read scopes must not nest")
        self._read_scope_active = True
        try:
            yield
        finally:
            self._read_scope_active = False

    def _snapshot_authority(self, binding, *, custody=False):
        if not self._read_scope_active:
            raise AssertionError("authority needs its caller's held read snapshot")
        return authority(binding)

    def _standalone_authority(self, binding, *, custody=False):
        with self._store.direct_recovery_read_scope():
            return self._snapshot_authority(binding, custody=custody)


class ParticipantInterfaceTests(unittest.TestCase):
    def test_execution_authority_selects_exact_ancestry_in_one_private_snapshot(self):
        mission = Facade()
        records = {("participant", "p"): {"assignment_id": "w", "responsibility_id": "exec"},
                   ("assignment", "w"): {"parent_assignment_id": "parent", "responsibility_id": "exec"},
                   ("assignment", "parent"): {"parent_assignment_id": None, "responsibility_id": "exec"},
                   ("responsibility", "exec"): {"parent_responsibility_id": "root"},
                   ("responsibility", "root"): {"parent_responsibility_id": None}}
        def read(kind, identity):
            self.assertTrue(mission._read_scope_active)
            return {"record_kind": kind, "record_id": identity, "document": records[kind, identity]}
        state = mission._store.read_mission_organization_state.return_value
        state.read.side_effect = read
        request = {"mode": "execution_authority", "id": "p"}
        response = mission.read_organization(request)
        self.assertEqual(response["mission_id"], "mission")
        self.assertEqual([(row["record_kind"], row["record_id"]) for row in response["records"]], list(records))
        self.assertEqual(mission._store.direct_recovery_read_scope.call_count, 1)
        for malformed in (dict(request, revision=1), dict(request, id="")):
            with self.assertRaises(ValueError):
                mission.read_organization(malformed)
        with self.assertRaises(ValueError):
            mission.read_organization(request, binding=BINDING)
        records["participant", "p"]["assignment_id"] = None
        self.assertEqual([r["record_id"] for r in mission.read_organization(request)["records"]], ["p", "exec", "root"])
        records["responsibility", "root"]["parent_responsibility_id"] = "exec"
        with self.assertRaisesRegex(ValueError, "cyclic"):
            mission.read_organization(request)

    def test_orientation_composes_authority_inheritance_and_organization_in_one_snapshot(self):
        facade = Facade()
        facade.executive_orientation = Mock(side_effect=AssertionError("orientation must reuse its held snapshot"))
        facade._organization_state = Mock(return_value=SimpleNamespace())
        row = {"record_kind": "responsibility", "record_id": "investigation.1", "revision": 3,
               "payload_digest": "d" * 64, "document": {"record_id": "investigation.1"}}
        facade._store.read_mission_organization_record.return_value = row
        def inheritance(service):
            self.assertIs(service, facade)
            self.assertTrue(facade._read_scope_active)
            return {"scientific_position": "retained exact account"}
        with patch("research_core.executive_orientation.executive_orientation_in_snapshot", side_effect=inheritance), \
             patch("research_core.mission_organization.authorize_inspection", return_value={"role": "executive"}):
            result = facade.participant_orientation(binding=BINDING)
        self.assertEqual(result["organization"]["records"], [row])
        summary = dict(result["organization_summary"])
        coverage = summary.pop("research_coverage")
        self.assertEqual(coverage["running_researchers"], [])
        self.assertEqual(coverage["recent_inactive"], [])
        self.assertEqual(coverage["investigations"], [])
        self.assertEqual(coverage["strategy_links"]["matches"], [])
        self.assertEqual(coverage["limits"]["bet_staffing"], "unknown")
        self.assertEqual(summary, {
            "scope": "responsibility",
            "responsibilities": [],
            "assignments_by_role": {},
            "active_non_stopped_assignments": [],
            "active_stopped_assignment_count": 0,
        })
        self.assertEqual(result["scientific_inheritance"], {"scientific_position": "retained exact account"})
        self.assertFalse(result["historical_checkpoint_is_current_authority"])
        facade._store.direct_recovery_read_scope.assert_called_once_with()
        facade._participant_authority.assert_not_called()
        self.assertEqual(facade._participant_authority_in_snapshot.call_count, 2)
        self.assertFalse(facade._read_scope_active)

    def test_organization_response_preserves_exact_original_changes_and_domain_result(self):
        facade = Facade()
        changes = [{"record_kind": "launch", "record_id": "launch.1", "revision": 2,
                    "payload_digest": "e" * 64, "document": {"state": "dispatched"}}]
        facade._store.commit_mission_organization_operation.return_value = SimpleNamespace(
            result={"result": {"organization": {"result": {"disposition": "dispatch"}, "changes": changes}}},
            replayed=True)
        result = facade.execute_organization_operation(
            {"operation_id": "dispatch.1", "operation": "authorize_dispatch", "input": {}}, host_action=True)
        self.assertEqual(result["result"], {"disposition": "dispatch"})
        self.assertEqual(result["changes"], changes)
        self.assertTrue(result["replayed"])
        facade._store.read_mission_organization_record.assert_not_called()

    def test_exact_participant_inspection_does_not_enumerate_organization(self):
        facade = Facade()
        state = SimpleNamespace(records=Mock())
        state.records.items.side_effect = AssertionError("exact inspection must not enumerate")
        facade._organization_state = Mock(return_value=state)
        row = {"record_kind": "participant", "record_id": "executive.2", "revision": 1,
               "payload_digest": "d" * 64, "document": {"record_id": "executive.2"}}
        facade._store.read_mission_organization_record.return_value = row
        with patch("research_core.mission_organization.authorize_inspection", return_value={"role": "executive"}):
            result = facade.read_organization({"mode": "inspect", "kind": "participant", "id": "executive.2"}, binding=BINDING)
        self.assertEqual(result["records"], [row])
        self.assertIsNone(result["next_after"])
        facade._store.read_mission_organization_page.assert_not_called()

    def test_list_passes_scope_and_keyset_to_bounded_store_reader(self):
        facade = Facade()
        facade._organization_state = Mock(return_value=SimpleNamespace(records=Mock()))
        facade._store.read_mission_organization_page.return_value = {"records": [], "next_after": ["participant", "p.50"]}
        result = facade.read_organization({"mode": "list", "kind": "participant", "page_size": 10,
                                          "after": ["participant", "p.40"]}, binding=BINDING)
        facade._store.read_mission_organization_page.assert_called_once_with(
            mission_id="mission", record_kind="participant", after=["participant", "p.40"], page_size=10,
            scope_kind="responsibility", scope_id="investigation.1")
        self.assertEqual(result["next_after"], ["participant", "p.50"])

    def test_exact_source_selector_enforces_target_membership_even_for_broad_reader(self):
        facade = Facade()
        target = {"record_kind": "responsibility", "record_id": "investigation.1",
                  "document": {"record_id": "investigation.1"}}
        participant = {"record_kind": "participant", "record_id": "researcher.2",
                       "document": {"record_id": "researcher.2", "responsibility_id": "investigation.1", "assignment_id": "assignment.2"}}
        state = SimpleNamespace(read=Mock(return_value=participant))
        facade._organization_state = Mock(return_value=state)
        facade._store.read_mission_organization_record.return_value = target
        request = {"mode": "inspect", "kind": "responsibility", "id": "investigation.1", "participant_id": "researcher.2"}
        with patch("research_core.mission_organization.authorize_inspection", return_value={"role": "role1"}):
            result = facade.read_organization(request, binding=BINDING)
            self.assertEqual(result["records"], [participant])
            participant["document"]["responsibility_id"] = "other.investigation"
            with self.assertRaisesRegex(PermissionError, "outside the actual inspection target"):
                facade.read_organization(request, binding=BINDING)
        facade._store.read_mission_organization_page.assert_not_called()

    def test_formal_effect_enters_original_scope_before_fresh_grant_validation(self):
        facade = Facade()
        request = {"mode": "submit", "input": {"finding": "original"}}
        grant = {"grant_id": "grant.original"}
        facade._store.read_mission_participant_operation.return_value = {"state": "no_committed_effects"}
        with patch("research_core.participant_formal.execute_participant_formal", return_value={"state": "completed"}) as execute:
            result = facade.execute_participant_formal(request, grant=grant, binding=BINDING, operation_id="original.formal")
        self.assertEqual(result, {"state": "completed"})
        execute.assert_called_once_with(facade, request, grant=grant, binding=BINDING)
        facade._store.read_mission_participant_operation.assert_called_once_with(
            mission_id="mission", operation_id="original.formal", binding=BINDING)

    def test_formal_read_does_not_require_effect_identity(self):
        facade = Facade()
        with patch("research_core.participant_formal.execute_participant_formal", return_value={"mode": "usage"}):
            self.assertEqual(facade.execute_participant_formal({"mode": "usage"}, grant={}, binding=BINDING), {"mode": "usage"})
        facade._store.read_mission_participant_operation.assert_not_called()

    def test_host_original_read_does_not_impersonate_current_holder(self):
        facade = Facade()
        facade._store.read_mission_participant_operation.return_value = {"state": "organization_operation_recorded"}
        result = facade.read_organization({"mode": "original_operation", "id": "original.transfer"})
        self.assertEqual(result["state"], "organization_operation_recorded")
        facade._participant_authority.assert_not_called()
        facade._store.read_mission_participant_operation.assert_called_once_with(
            mission_id="mission", operation_id="original.transfer", binding=None, host_action=True)
        with self.assertRaisesRegex(ValueError, "no participant impersonation"):
            facade.read_organization({"mode": "original_operation", "id": "original.transfer"}, binding=BINDING)

    def test_preflight_reports_proposed_change_without_committing_authority(self):
        facade = Facade()
        request = {"operation_id": "direction.1", "operation": "revise_assignment", "input": {}}
        proposed = SimpleNamespace(result={"target_kind": "assignment", "target_id": "assignment.1"},
            writes=(SimpleNamespace(record_kind="assignment", record_id="assignment.1", expected_revision=2,
                                    expected_payload_digest="e" * 64, document={"instructions": "revised"}),))
        facade._store.prepare_organization_operation.return_value = proposed
        result = facade.read_organization({"mode": "prepare_operation", "request": request}, binding=BINDING)
        facade._participant_authority_in_snapshot.assert_called_once_with(BINDING)
        facade._store.prepare_organization_operation.assert_called_once_with("mission", request, BINDING)
        self.assertEqual(result["proposed_changes"][0]["document"], {"instructions": "revised"})
        self.assertEqual(result["proposed_result"], proposed.result)
        self.assertEqual(result["state"], "proposed_only")
        self.assertEqual(result["permission_effect"], "none")
        self.assertTrue(result["commit_requires_fresh_authority"])
        facade._store.commit_mission_organization_operation.assert_not_called()

    def test_host_execution_read_uses_exact_current_owners_without_orientation(self):
        facade = Facade()
        facade._resolve_owner_selector = Mock(return_value=({"revision": 3, "identity": "mission"}, None))
        facade._read_recovery_owner_revision = Mock(return_value={"document": {"effective": True, "lifecycle": "active"}})
        facade.executive_orientation = Mock(side_effect=AssertionError("a control poll must not reconstruct scientific inheritance"))
        facade._store.read_admitted_result.return_value = None
        facade._store.read_participant_closeout.return_value = None
        strategy = SimpleNamespace(record=SimpleNamespace(document={"mission_continuation": "continue"}),
                                   to_reference=lambda: {"identity": "strategy", "revision": 4})
        with patch("research_core.executive_orientation.current_strategy_in_snapshot", return_value=strategy), \
                patch("research_core.proof_stage.host_proof_progress_in_snapshot", return_value={
                    "proof_progress_key": "1" * 64, "open_a1": []}) as proof:
            result = facade.read_organization({"mode": "mission_execution"})
        proof.assert_called_once_with(facade._store, "mission", facade._store.read_metadata.return_value, None)
        self.assertEqual(result["open_a1"], [])
        self.assertEqual(result["mission_continuation"], "continue")
        self.assertEqual(result["lifecycle"], "active")
        self.assertIsNone(result["admitted_result"])
        self.assertIsNone(result["admitted_result_digest"])
        self.assertFalse(result["closeout_terminal"])
        facade._store.read_participant_closeout.assert_called_once_with("mission")
        facade._participant_authority.assert_not_called()

    def test_material_binding_uses_actual_artifact_identity_not_declared_support(self):
        facade = Facade()
        facade._parse_raw_capture_artifact_identity = Mock(return_value=("capture.1", 0))
        descriptor = {"capture_id": "capture.1", "artifact_ordinal": 0, "blob_sha256": "d" * 64,
                      "byte_length": 5000000000, "custody": "verified_committed_available", "physical_content": "not_rehashed"}
        facade._store.read_raw_capture_artifact_binding.return_value = descriptor
        result = facade.read_organization({"mode": "calculation_materials", "materials": [
            {"reference": "capture-artifact:capture.1#0", "identity": "sha256:" + "d" * 64},
            {"reference": "capture-artifact:capture.1#0", "identity": "sha256:" + "e" * 64},
            {"reference": "/mutable/claimed-source.py", "identity": "claimed-good"},
        ]}, binding=BINDING)
        self.assertEqual([item["state"] for item in result["materials"]], ["bound", "identity_mismatch", "unsupported_reference"])
        self.assertEqual(result["materials"][0]["binding"]["physical_content"], "not_rehashed")
        self.assertNotIn("supported", result)
        facade._store.read_raw_capture_artifact_bytes.assert_not_called()

    def test_material_text_reads_are_explicit_and_share_one_inline_byte_budget(self):
        facade = Facade()
        facade._parse_raw_capture_artifact_identity = Mock(return_value=("capture.1", 0))
        descriptor = {"capture_id": "capture.1", "artifact_ordinal": 0, "blob_sha256": "d" * 64,
                      "byte_length": 40000, "custody": "verified_committed_available", "physical_content": "not_rehashed"}
        facade._store.read_raw_capture_artifact_binding.return_value = descriptor
        facade._store.read_raw_capture_artifact_bytes.return_value = ({"blob_sha256": "d" * 64}, b"x" * 40000)
        selection = {"reference": "capture-artifact:capture.1#0", "identity": "sha256:" + "d" * 64, "include_text": True}
        result = facade.read_organization({"mode": "calculation_materials", "materials": [selection, selection]}, binding=BINDING)
        self.assertTrue(result["materials"][0]["content_rehashed"])
        self.assertEqual(len(result["materials"][0]["text"]), 40000)
        self.assertEqual(result["materials"][1]["text_unavailable_reason"], "exceeds_inline_byte_budget")
        facade._store.read_raw_capture_artifact_bytes.assert_called_once()

    def test_original_outcome_does_not_require_former_actor_to_still_hold_work(self):
        facade = Facade()
        facade._participant_authority.side_effect = AssertionError("former authority must not be reissued")
        original = {"status": "committed", "original_participant_id": "executive.2"}
        facade._store.read_mission_participant_operation.return_value = original
        self.assertEqual(facade.original_participant_operation("original.1", binding=BINDING), original)
        facade._store.read_mission_participant_operation.assert_called_once_with(
            mission_id="mission", operation_id="original.1", binding=BINDING)

    def test_observation_preserves_retired_native_origin_without_invented_epoch(self):
        facade = Facade()
        record = SimpleNamespace(capture_id="retained")
        with patch("research_core.mission_evidence.prepare_raw_capture", return_value=record) as prepare, \
             patch("research_core.mission_evidence.commit_raw_capture") as commit:
            result = facade.capture_participant_material_observation(
                {"observation_id": "native-event.42", "material_kind": "output", "content": "unfinished result"}, binding=BINDING)
        facade._participant_authority.assert_called_once_with(BINDING, custody=True)
        payload = prepare.call_args.kwargs
        self.assertIsNone(payload["executive_epoch_id"])
        self.assertEqual(payload["assignment_id"], "native.2")
        self.assertIsNone(payload["provenance"]["assignment_id"])
        self.assertEqual(payload["provenance"]["responsibility_id"], "investigation.1")
        self.assertNotIn("parent_thread_id", payload["provenance"])
        self.assertEqual(result["material_id"], "capture:retained")
        self.assertEqual(commit.call_args.kwargs["participant_authority"].binding, BINDING)

    def test_native_helper_capture_keeps_parent_custody_and_distinct_lineage(self):
        facade = Facade()
        lineage = {"root_thread_id": "native.2", "parent_thread_id": "native.helper.1",
                   "child_thread_id": "native.helper.2"}
        with patch("research_core.mission_evidence.prepare_raw_capture",
                   return_value=SimpleNamespace(capture_id="helper-output")) as prepare, \
             patch("research_core.mission_evidence.commit_raw_capture") as commit:
            facade.capture_participant_material_observation({
                "observation_id": "native-helper-output.1", "material_kind": "output",
                "content": "Conditional partial result", "native_lineage": lineage}, binding=BINDING)
        payload = prepare.call_args.kwargs
        self.assertEqual(payload["provenance"]["native_lineage"], lineage)
        self.assertEqual(payload["provenance"]["native_thread_id"], BINDING["native_thread_id"])
        self.assertEqual(payload["assignment_id"], BINDING["native_thread_id"])
        self.assertEqual(commit.call_args.kwargs["participant_authority"].binding, BINDING)

    def test_native_capture_rejects_invalid_lineage_before_capture_preparation(self):
        for lineage in [None, {},
                {"root_thread_id": "different-root", "parent_thread_id": "native.2", "child_thread_id": "child"},
                {"root_thread_id": "native.2", "parent_thread_id": "child", "child_thread_id": "child"},
                {"root_thread_id": "native.2", "parent_thread_id": "child", "child_thread_id": "native.2"},
                {"root_thread_id": "native.2", "parent_thread_id": "native.2", "child_thread_id": " child"},
                {"root_thread_id": "native.2", "parent_thread_id": "native.2", "child_thread_id": "child", "role": "role1"}]:
            with self.subTest(lineage=lineage), patch("research_core.mission_evidence.prepare_raw_capture") as prepare:
                with self.assertRaisesRegex(ValueError, "native lineage"):
                    Facade().capture_participant_material_observation({
                        "observation_id": "invalid-lineage", "material_kind": "output", "content": "text",
                        "native_lineage": lineage}, binding=BINDING)
                prepare.assert_not_called()

    def test_participant_cannot_request_global_epoch_checkpoint(self):
        facade = Facade()
        facade.execute_semantic_operation = Mock()
        with self.assertRaisesRegex(ValueError, "global Executive Epoch"):
            facade.execute_participant_semantic_operation({"operation": "checkpoint"}, binding=BINDING)
        facade.execute_semantic_operation.assert_not_called()

    def test_participant_scientific_publication_identity_distinguishes_actual_executions(self):
        facade = SimpleNamespace(_mission_id="mission")
        request = {"operation": "record_context", "input": {"question": "same"}}
        first = MissionInterface._scientific_publication_identity(facade, authority(), request)
        successor = {**BINDING, "participant_id": "executive.3", "execution_id": "execution.3", "native_thread_id": "native.3"}
        second = MissionInterface._scientific_publication_identity(facade, authority(successor), request)
        self.assertNotEqual(first, second)

    def test_participant_exact_read_uses_current_binding_and_native_schema13_cut(self):
        facade = Facade()
        facade._store.read_root_retrieval_cut.return_value = {"project_commit": 9}
        facade._store.read_metadata.return_value = {"schema_version": 13}
        facade._require_mission = Mock(return_value={"lifecycle": "active", "effective": True})
        facade._direct_epoch_authority = Mock(side_effect=AssertionError("no historical epoch authority"))
        with patch("research_core.mission_retrieval._exact_read", return_value={"state": "present"}) as read:
            result = root_retrieve(facade, {"mode": "read", "purpose": "understand prior work", "ids": ["context:one"]},
                                   executive_epoch_id=None, participant_authority=authority())
        facade._participant_authority_in_snapshot.assert_called_once_with(BINDING)
        facade._participant_authority.assert_not_called()
        read.assert_called_once_with(facade, "context:one", source_project_commit=9, canonical_cut=9,
                                     context_source_heads={}, indexed_owners=None)
        self.assertEqual(result["completeness"], "exhausted")

    def test_participant_read_result_has_real_execution_not_legacy_child_identity(self):
        facade = Facade()
        observed = {"project_commit": 9, "observed_project_commit": 9, "root_identity": "root"}
        facade._store.read_root_retrieval_cut.return_value = observed

        def catalog(service, cut, *, wait):
            self.assertIs(service, facade)
            self.assertEqual(cut, 9)
            self.assertTrue(facade._read_scope_active)
            with wait(cut, project=True):
                self.assertFalse(facade._read_scope_active)
                observed["observed_project_commit"] = 10
            self.assertTrue(facade._read_scope_active)
            return []

        with patch("research_core.discovery_collections.usage_collections", side_effect=catalog) as collections, \
                patch("research_core.discovery_collections.enrolled_lineage", return_value=None):
            result = facade.execute_participant_research_read({"mode": "usage"}, binding=BINDING,
                                                            participant_query_context={"cursor_mac_key": "b" * 64})
        collections.assert_called_once()
        self.assertFalse(facade._read_scope_active)
        self.assertEqual([call.args[0] for call in facade._participant_authority_in_snapshot.call_args_list],
                         [BINDING, BINDING])
        validate_participant_research_read_result(result)
        self.assertEqual(result["project_commit_cut"], 9)
        self.assertEqual(result["execution_id"], "execution.2")
        self.assertNotIn("executive_epoch_id", result)
        self.assertNotIn("child_thread_id", result)
        with self.assertRaises(MissionOperationContractError):
            validate_participant_research_read_result({**result, "child_thread_id": "invented"})


if __name__ == "__main__":
    unittest.main()
