"""Current stopped Admission and ordinary-research fence; RH staging only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from current_participant_admission_fixture import current_participant_admission_fixture
from research_core.canonical_admission import prepare_admitted_research_state
from research_core.canonical_snapshot import canonical_state_path_for_project, load_canonical_snapshot
from research_core.scientific_target import BSD, RH
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.mission_organization import OrganizationError, closeout_assignment_id
from research_core.research_model import deep_thaw
from research_core.workspace_store import WorkspaceStore, WorkspaceStoreError, StaleWriterError, _owner_content_binding_at_cut
from research_core.owner_content_access import _index
from research_core.workspace_paths import attest_current_principal
from test_workspace_organization_store import organization_store_fixture


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class CurrentParticipantRebindTests(unittest.TestCase):
    def test_inactive_preparation_refuses_other_active_and_closed_principal(self):
        harness = organization_store_fixture(self, quiesced=True)
        store = harness.store
        before = dict(store.read_metadata())
        expected = dict(expected_project_commit=before["current_project_commit"],
            expected_root_digest=before["current_root_digest"],
            expected_canonical_authority_digest=before["canonical_authority_digest"])
        # Establish an actual durable writer owned by a different principal label
        # through the normal lifecycle API, not by changing a row or attestation.
        other = store.claim_writer(owner="inactive-preparation-fixture.other-principal",
            creation_basis="wrong-principal refusal fixture", **expected)
        try:
            active = dict(store.read_metadata())
            with self.assertRaises(StaleWriterError):
                store.prepare_inactive_participant(mission_id=harness.mission_id,
                    principal_attestation=attest_current_principal(), **expected)
            self.assertEqual(dict(store.read_metadata()), active)
        finally:
            store.release_writer(other, **expected)
        closed = dict(store.read_metadata())
        with self.assertRaises(StaleWriterError):
            store.prepare_inactive_participant(mission_id=harness.mission_id,
                principal_attestation=attest_current_principal(), **expected)
        self.assertEqual(dict(store.read_metadata()), closed)

    def test_exact_current_cut_rebind_replay_and_research_fence(self):
        self._check_current_rebind(RH, "proof")

    def test_bsd_counterexample_rebind_replay_and_research_fence(self):
        self._check_current_rebind(BSD, "disproof")

    def _check_current_rebind(self, project, disposition):
        fixture = current_participant_admission_fixture(self,
            commissioning_project_id=project.project_id, disposition=disposition)
        store, interface = fixture.store, fixture.interface
        mission = fixture.harness.mission_id
        def native_cut(label):
            # Audit the actual native serving position at each authority cut.
            # Full retained-source/graph integrity is a separate read-only
            # qualification on this original Store, not repeated per operation.
            with store._connection(read_only=True) as connection:
                connection.execute("BEGIN")
                metadata = store.read_metadata()
                binding = _owner_content_binding_at_cut(connection, project_id=store.project_id,
                    source_project_commit=metadata["current_project_commit"])
                native = _index(connection, binding["owner_content_index"])
                with native.operation():
                    self.assertEqual(native.temporal_info(), {"enabled": True, "project_id": store.project_id,
                        "latest_cut": metadata["current_project_commit"]})
            print(json.dumps({"phase": label, "project_commit": metadata["current_project_commit"]}), flush=True)
        native_cut("formal_chain_ready")
        with self.assertRaises(StaleWriterError):
            store.read_participant_admission(mission_id=mission, admission_decision_ref=fixture.decision_ref)
        decision = store.read_complete_claim_admission_decision(fixture.decision_ref)
        terminal, admitted, replayed = prepare_admitted_research_state(
            deep_thaw(fixture.harness.fixture.canonical_snapshot.state), decision)
        self.assertFalse(replayed)
        self.assertEqual(admitted["target"], project.selector)
        self.assertEqual(admitted["disposition"], "proved" if disposition == "proof" else "disproved")
        target_dir = tempfile.TemporaryDirectory()
        self.addCleanup(target_dir.cleanup)
        target_path = Path(target_dir.name) / canonical_state_path_for_project(project.project_id)
        target_path.parent.mkdir(parents=True)
        target_path.write_text(json.dumps(terminal) + "\n")
        target_sha = "b" * 40
        loaded = load_canonical_snapshot(Path(target_dir.name), source_commit=target_sha, project_id=project.project_id)
        self.assertTrue(loaded.ok, loaded.failure)
        target = loaded.value
        before = dict(store.read_metadata())
        preparation = dict(mission_id=mission, principal_attestation=attest_current_principal(),
            expected_project_commit=before["current_project_commit"],
            expected_root_digest=before["current_root_digest"],
            expected_canonical_authority_digest=before["canonical_authority_digest"])
        for name, stale in (("expected_project_commit", before["current_project_commit"]-1),
                ("expected_root_digest", "0"*64), ("expected_canonical_authority_digest", "0"*64),
                ("mission_id", "mission.absent")):
            with self.subTest(preparation=name), self.assertRaises(WorkspaceStoreError):
                store.prepare_inactive_participant(**{**preparation, name: stale})
            self.assertEqual(dict(store.read_metadata()), before)
        preview = store.prepare_inactive_participant(**preparation, dry_run=True)
        self.assertEqual(preview["status"], "validated")
        self.assertEqual(dict(store.read_metadata()), before)
        prepared = store.prepare_inactive_participant(**preparation)
        self.assertEqual(prepared["status"], "quiesced")
        self.assertFalse(prepared["idempotent"])
        stopped = dict(store.read_metadata())
        self.assertIsNone(stopped["current_writer_epoch"])
        self.assertEqual(stopped["current_project_commit"], before["current_project_commit"])
        self.assertEqual(stopped["current_root_digest"], before["current_root_digest"])
        repeated = store.prepare_inactive_participant(**preparation)
        self.assertTrue(repeated["idempotent"])
        self.assertEqual(repeated["writer_epoch"], prepared["writer_epoch"])
        self.assertEqual(dict(store.read_metadata()), stopped)
        cut = store.read_participant_admission(mission_id=mission, admission_decision_ref=fixture.decision_ref)
        self.assertEqual(cut["schema_version"], "mathematical_research.participant_admission_cut.v1")
        self.assertEqual(cut["cut"]["project_commit"], stopped["current_project_commit"])
        self.assertNotIn("latest_executive_epoch", cut)
        self.assertEqual(len(cut["selected_readback"]), 5)
        self.assertEqual(dict(store.read_metadata()), stopped)
        # The Core-produced chain traverses the actual operator consumer. These
        # fixed Host observations test its contract, not native service state.
        from scripts.tools import rh_admission as operator
        proof = {"schema": operator.PARTICIPANT_READBACK_SCHEMA, "deployment_id": "research-guest", "host_id": "deployment.example.invalid",
            "binding": {"schema": operator.FETCH_BINDING_SCHEMA, "mission_id": mission,
                "release_sha": cut["source_commit"], "workspace_root": str(store.paths.root), "runtime_dir": "/fixture/runtime"},
            "systemd": {"LoadState":"loaded", "UnitFileState":"disabled", "ActiveState":"failed", "SubState":"failed",
                "MainPID":"0", "ControlPID":"0", "ControlGroup":"", "TasksCurrent":"0"},
            "source_release_sha":cut["source_commit"], "quiescence_sha256":"a"*64,
            "observed_under_host_lease":True, "source_dependencies_settled":True,
            "participant_admission":deep_thaw(cut)}
        readback = Path(target_dir.name)/"readback.json"
        readback.write_text(json.dumps(operator._result(status="ok",verb="read-inactive",summary="fixture",data=proof)))
        consumed=operator._read_authorizing_decision_from_readback(str(readback), decision_ref=fixture.decision_ref,
            project_id=store.project_id, mission_id=mission, source_commit=cut["source_commit"])
        self.assertEqual(consumed,decision)
        if project == BSD:
            # Changing the envelope cannot turn a genuine BSD Decision into an RH one.
            mislabeled = {**proof, "participant_admission": {**proof["participant_admission"], "project_id": RH.project_id}}
            readback.write_text(json.dumps(mislabeled))
            with self.assertRaisesRegex(operator.AdmissionToolError, "another project"):
                operator._read_authorizing_decision_from_readback(str(readback), decision_ref=fixture.decision_ref,
                    project_id=RH.project_id, mission_id=mission, source_commit=cut["source_commit"])
        proof["systemd"]["MainPID"]="123"
        readback.write_text(json.dumps(proof))
        with self.assertRaises(operator.AdmissionToolError):
            operator._read_authorizing_decision_from_readback(str(readback), decision_ref=fixture.decision_ref,
                project_id=store.project_id, mission_id=mission, source_commit=cut["source_commit"])
        args = dict(mission_id=mission, admission_decision_ref=fixture.decision_ref,
            source_canonical_authority_digest=fixture.canonical_authority_digest,
            target_canonical_snapshot=target, selected_release_sha=target_sha,
            predecessor_cut=cut["cut"])
        for field, value in (("project_commit", cut["cut"]["project_commit"] - 1),
                             ("root_digest", "0" * 64), ("source_root_identity", "0" * 64)):
            with self.subTest(stale=field):
                with self.assertRaises(WorkspaceStoreError):
                    store.rebind_admitted_result(**{**args, "predecessor_cut": {**cut["cut"], field: value}})
                self.assertEqual(dict(store.read_metadata()), stopped)
        if project == BSD:
            # An otherwise valid source list change cannot accompany a final verdict.
            tampered = deep_thaw(terminal)
            tampered["sources"][0]["title"] += " (unapproved edit)"
            target_path.write_text(json.dumps(tampered) + "\n")
            changed = load_canonical_snapshot(Path(target_dir.name), source_commit=target_sha, project_id=project.project_id)
            self.assertTrue(changed.ok, changed.failure)
            with self.assertRaisesRegex(WorkspaceStoreError, "beyond the admitted result"):
                store.rebind_admitted_result(**{**args, "target_canonical_snapshot": changed.value})
            self.assertEqual(dict(store.read_metadata()), stopped)
            target_path.write_text(json.dumps(terminal) + "\n")
        preview = store.rebind_admitted_result(**args, dry_run=True)
        self.assertFalse(preview.successor_admitted)
        self.assertEqual(dict(store.read_metadata()), stopped)
        native_cut("preview_rolled_back")
        outcome = store.rebind_admitted_result(**args)
        self.assertEqual(outcome.project_commit, stopped["current_project_commit"] + 1)
        self.assertFalse(outcome.idempotent)
        self.assertFalse(outcome.successor_admitted)
        self.assertIsNone(outcome.predecessor_checkpoint_ref)
        self.assertEqual(deep_thaw(outcome.predecessor_cut), deep_thaw(cut["cut"]))
        # Cleanup retains the actual newly admitted canonical authority after
        # this fixture deliberately performs the owner-mediated rebind.
        fixture.harness.fixture.authority_digest = outcome.target_canonical_authority_digest
        rebound = dict(store.read_metadata())
        self.assertIsNone(rebound["current_writer_epoch"])
        self.assertEqual(rebound["lifecycle"], "quiesced")
        self.assertEqual(deep_thaw(store.read_admitted_result(mission)), admitted)
        replay = store.rebind_admitted_result(**args)
        self.assertTrue(replay.idempotent)
        self.assertEqual(dict(store.read_metadata()), rebound)
        reopened = WorkspaceStore.open(store.paths)
        self.assertEqual(deep_thaw(reopened.read_admitted_result(mission)), admitted)
        native_cut("rebind_cold_read")
        current = MissionInterface.open(store.paths.root, store.project_id, mission, canonical_snapshot=target)
        with self.assertRaisesRegex(WorkspaceStoreError, "explicit end-stage"):
            current.admit_participant_runtime()
        self.assertEqual(dict(store.read_metadata()), rebound)
        original = current.original_participant_operation(fixture.operation_ids["decision"],
            binding=fixture.actors["admitter"])
        self.assertEqual(original["state"], "effects_recorded")
        self.assertFalse(original["may_reexecute_original_request"])
        # No implicit end-stage assignment or semantic closeout was fabricated.
        self.assertEqual(reopened.read_mission_organization_records(mission),
                         store.read_mission_organization_records(mission))

        execution = current.read_organization({"mode": "mission_execution"})
        digest = execution["admitted_result_digest"]
        self.assertEqual(len(digest), 64)
        self.assertFalse(execution["closeout_terminal"])
        with self.assertRaisesRegex(WorkspaceStoreError, "explicit end-stage"):
            current.admit_participant_runtime(closeout=True, admitted_result_digest="0" * 64)
        self.assertEqual(dict(store.read_metadata()), rebound)
        print(json.dumps({"phase": "closeout_runtime_admission"}), flush=True)
        runtime = current.admit_participant_runtime(closeout=True, admitted_result_digest=digest)
        self.assertEqual(runtime["runtime_kind"], "closeout")
        self.assertEqual(runtime["admitted_result_digest"], digest)
        # Logical execution IDs are fixture inputs. All organization, authority,
        # Strategy and original-operation effects below use their actual owners.
        serial = 0
        def host(operation, value):
            nonlocal serial
            serial += 1
            return current.execute_organization_operation({"operation_id": f"closeout-host.{serial}",
                "operation": operation, "input": value}, host_action=True)
        def expected(kind, identity):
            row = store.read_mission_organization_record(mission, kind, identity)
            return {"expected_revision": row["revision"], "expected_payload_digest": row["payload_digest"]}
        role1_before = store.read_mission_organization_record(mission, "responsibility", mission + ".role1")
        binding = {"participant_id": "participant.closeout", "execution_id": "execution.closeout",
                   "native_thread_id": "native.closeout"}
        established = host("establish_closeout", {"participant_id": binding["participant_id"],
            "launch_id": "launch.closeout", "admitted_result_digest": digest})
        self.assertEqual(established["result"]["assignment_id"], closeout_assignment_id(mission, admitted))
        self.assertEqual(role1_before, store.read_mission_organization_record(mission, "responsibility", mission + ".role1"))
        host("authorize_dispatch", {"launch_id": "launch.closeout", "dispatch_id": "dispatch.closeout",
            **expected("launch", "launch.closeout")})
        host("bind_materialization", {"launch_id": "launch.closeout", "dispatch_id": "dispatch.closeout",
            "execution_id": binding["execution_id"], "native_thread_id": binding["native_thread_id"]})
        host("report_execution", {**binding, "execution_state": "running"})
        with self.assertRaises(OrganizationError):
            current._participant_authority(fixture.actors["author"])
        self.assertEqual(current._participant_authority(binding).material["authorization"]["role"], "closeout")
        request = {"schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_strategy",
            "input": {"mission_continuation": "closeout",
                "integrated_comparison": "The exact admitted engineering fixture result completes this isolated Strategy.",
                "reconsideration_conditions": [{"condition": "The exact canonical admitted-result authority becomes stale."}]}}
        continuing = {**request, "input": {**request["input"], "mission_continuation": "continue"}}
        before_forbidden = dict(store.read_metadata())
        refused = current.execute_participant_semantic_operation(continuing, binding=binding, operation_id="closeout-forbidden-continue")
        self.assertEqual(refused["status"], "rejected", refused)
        self.assertEqual(dict(store.read_metadata()), before_forbidden)
        closed = current.execute_participant_semantic_operation(request, binding=binding, operation_id="closeout-final-strategy")
        self.assertEqual(closed["status"], "completed", closed)
        final = current.read_organization({"mode": "mission_execution"})
        self.assertTrue(final["closeout_terminal"])
        self.assertEqual(final["mission_continuation"], "closeout")
        terminal = dict(store.read_metadata())
        original = current.original_participant_operation("closeout-final-strategy", binding=binding)
        self.assertEqual(original["state"], "effects_recorded")
        self.assertFalse(original["may_reexecute_original_request"])
        duplicate = current.execute_participant_semantic_operation(request, binding=binding, operation_id="closeout-final-strategy")
        self.assertEqual(duplicate["status"], "unavailable", duplicate)
        self.assertEqual(dict(store.read_metadata()), terminal)
        with self.assertRaisesRegex(ValueError, "terminal"):
            current._participant_authority(binding)
        with self.assertRaisesRegex(WorkspaceStoreError, "no further assignment"):
            host("establish_closeout", {"participant_id": "forbidden.next", "launch_id": "forbidden.next",
                "admitted_result_digest": digest})
        self.assertEqual(dict(store.read_metadata()), terminal)
        lease = current._writer_lease()
        store.release_writer(lease, expected_project_commit=terminal["current_project_commit"],
            expected_root_digest=terminal["current_root_digest"],
            expected_canonical_authority_digest=terminal["canonical_authority_digest"])
        cold = MissionInterface.open(store.paths.root, store.project_id, mission, canonical_snapshot=target)
        with self.assertRaisesRegex(WorkspaceStoreError, "explicit end-stage"):
            cold.admit_participant_runtime()
        drain = cold.admit_participant_runtime(closeout=True, admitted_result_digest=digest)
        self.assertEqual(drain["runtime_kind"], "terminal_custody")
        # Terminal reopening settles the already-existing physical execution;
        # it cannot manufacture another launch, assignment or Strategy effect.
        settled = cold.execute_organization_operation({"operation_id": "closeout-host-settled",
            "operation": "report_execution", "input": {**binding, "execution_state": "stopped"}}, host_action=True)
        self.assertEqual(settled["status"], "completed")
        with self.assertRaisesRegex(WorkspaceStoreError, "no further assignment or dispatch"):
            cold.execute_organization_operation({"operation_id": "closeout-host-forbidden-dispatch",
                "operation": "authorize_dispatch", "input": {"launch_id": "launch.closeout", "dispatch_id": "forbidden",
                    **expected("launch", "launch.closeout")}}, host_action=True)
        ended = dict(store.read_metadata())
        store.release_writer(cold._writer_lease(), expected_project_commit=ended["current_project_commit"],
            expected_root_digest=ended["current_root_digest"],
            expected_canonical_authority_digest=ended["canonical_authority_digest"])
        native_cut("final_strategy_and_custody_settled")
        self.assertIsNone(store.read_active_executive_epoch(mission))
        self.assertTrue(cold.read_organization({"mode": "mission_execution"})["closeout_terminal"])


if __name__ == "__main__":
    unittest.main()
