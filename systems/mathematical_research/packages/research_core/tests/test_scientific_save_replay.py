"""Repeatable source-validation workload in an isolated BSD participant Store.

Run this identical module against each prepared staging source tree with its
native release binding. Timings cover a synchronous participant call through
the committed result reply. They exclude fixture setup, queueing, process
startup and the independent reopening/readback below. No time threshold is a
correctness condition. Inclusive stage times overlap.
"""
from __future__ import annotations

from contextvars import copy_context
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
import unittest
from unittest.mock import patch

import test_bsd_mission_genesis_cli as genesis
from research_core import mission_evidence, native_store, native_store_profile, release_native_runtime, workspace_store
from research_core.context_revision import read_context_revision
from research_core.evidence_store import EvidenceCAS, EvidenceStoreError
from research_core.mission_evidence import read_evidence_meaning
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.operation_timing import capture_operation_timing
from research_core.research_model import deep_thaw
from research_core.workspace_store import WorkspaceStore


def _treatment(text, sources=()):
    return {"question": "Which inputs support this synthetic calculation?", "account": text,
            "qualifications": ["Engineering fixture only."], "sources": list(sources)}


def _source(reference, key=None, *, guard=False):
    return {
        "reference": reference,
        "selection": None if key is None else {"mode": "treatments", "treatment_ids": [key]},
        "roles": ["reliance"], "why": "Use this exact input.",
        "dependency": None if not guard else {
            "observed_current_reference": reference, "change_that_matters": "Changed assumptions.",
            "dependent_judgment": "Whether these bounds apply.",
        },
    }


def _create(identity, treatments):
    document = {
        "schema_version": 3, "kind": "first_class_context",
        "project_id": genesis.TOOL.BSD_PROJECT_ID, "mission_id": genesis.TOOL.BSD_MISSION_ID,
        "context_id": identity, "purpose": "Compare filing cost on synthetic data.",
        "question": "What sources does this result use?", "treatments": treatments,
        "exposed_treatments": [], "known_omissions": [], "restricted_uses": [], "restrictions": [],
        "independence_treatment": {"treatment": "Retain the original source qualifications."},
    }
    return {"context_id": "context:" + identity, "expected_head": None, "create": document, "patch": None}


def _replace(reference, **treatments):
    return {"context_id": "context:" + reference["identity"], "expected_head": reference, "create": None,
            "patch": {"insert": {}, "replace": treatments, "remove": [], "exposure_add": [],
                      "exposure_remove": [], "metadata_replace": {}}}


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native library")
class ScientificSaveReplayTests(unittest.TestCase):
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    open_organization = genesis.BSDMissionGenesisCliTests.open_organization

    def setUp(self):
        genesis.BSDMissionGenesisCliTests.setUp(self)
        # An explicitly admitted uninstalled staging library has no release
        # descriptor. The runtime owner then uses that exact library and pin
        # without inheriting installed compatibility. Always report which lane.
        release = Path(os.environ["RH_NATIVE_INDEX_LIBRARY"]).resolve().parents[1]
        self.enterContext(release_native_runtime.release_native_environment(release))
        self.mission, organization = self.open_organization()
        self.organization = organization
        self.store = self.mission._store
        self.assertEqual(self.store.read_metadata()["schema_version"], 13)
        with self.store._connection(read_only=True) as connection:
            self.installed = native_store.bridge_for(connection).installed_compatibility is not None
        # Exercise the actual participant permission check on every operation.
        # A bare assignment cannot edit Context accounts or their treatments.
        self.worker = organization.bootstrap(scopes=[
            {"owner_kind": "context", "owner_id": identity, "treatment_ids": None}
            for identity in ("basis-0", "basis-1", "basis-2", "basis-3", "distinct", "selected")
        ])

    def _publish(self, operation_id, *updates, expected_error=None):
        result = self.mission.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_context",
            "input": {"mode": "scientific", "updates": list(updates), "exposure_required": []},
        }, binding=self.worker, operation_id=operation_id)
        if expected_error:
            self.assertEqual(result["error"]["code"], expected_error, result)
            return result["error"]
        self.assertEqual(result["status"], "completed", result)
        return result["result"]

    def _evidence(self, identity):
        captured = self.mission.capture_participant_material_observation({
            "observation_id": "observe-" + identity, "material_kind": "output",
            "content": "Exact synthetic input " + identity,
        }, binding=self.worker)
        outcome = self.mission.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "interpret_material",
            "input": {
                "evidence_id": "evidence:" + identity, "capture_scopes": [{
                    "captured_material_id": captured["material_id"], "artifact_ordinal": 0,
                    "exact_scope": "Entire fixture.", "coverage": "complete_artifact"}],
                "interpretation": "Synthetic calculation " + identity, "scope": "Fixture only.",
                "strength": "heuristic", "limitations": ["No proof."], "significance": "Test retention.",
            },
        }, binding=self.worker, operation_id="interpret-" + identity)
        self.assertEqual(outcome["status"], "completed", outcome)
        evidence = read_evidence_meaning(self.store, evidence_id=identity)
        return {"kind": "evidence", "identity": identity, "revision": evidence.revision,
                "payload_sha256": evidence.payload_digest}

    def _adopt(self, text, operation_id):
        return self.mission.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "interpret_material",
            "input": {
                "evidence_id": "evidence:adopted", "capture_scopes": [{
                    "adopted_root_material": {"channel": "shell", "content": text},
                    "exact_scope": "Entire fixture.", "coverage": "complete_artifact"}],
                "interpretation": "Synthetic calculation.", "scope": "Fixture only.",
                "strength": "heuristic", "limitations": ["No proof."], "significance": "Test custody.",
            },
        }, binding=self.worker, operation_id=operation_id)

    def test_adopted_bytes_use_commit_identity_and_replay_checks_existing_custody(self):
        before = self.store.read_metadata()["current_project_commit"]
        original = mission_evidence.read_raw_capture
        text = "Exact synthetic in-memory material"
        with (
            patch.object(mission_evidence, "read_raw_capture", wraps=original) as reads,
            patch("research_core.mission_interface.read_raw_capture",
                  side_effect=AssertionError("adoption already has the acknowledged Capture ID")),
            patch("research_core.mission_interface.commit_evidence_meaning",
                  side_effect=ValueError("Rejected after custody.")),
        ):
            failed = self._adopt(text, "adopt-partial")
        self.assertEqual(failed["status"], "rejected", failed)
        # One existing-custody check during commit. No file inputs to open.
        reads.assert_called_once()
        key = reads.call_args.kwargs["capture_id"]
        capture = original(self.store, capture_id=key)
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before + 1)
        self.assertEqual(self._adopt(text, "adopt-partial")["status"], "unavailable")
        # A new interpretation can cite the same material without ingesting it again.
        with patch.object(EvidenceCAS, "ingest_bytes", side_effect=AssertionError("duplicate install")):
            result = self._adopt(text, "adopt-new-interpretation")
        self.assertEqual(result["status"], "completed", result)
        evidence = read_evidence_meaning(self.store, evidence_id="adopted")
        self.assertEqual(evidence.sources[0].capture_id, capture.capture_id)
        # The second operation records its own custody and interpretation
        # effects. The original bytes, Capture and origin remain identical.
        reopened = WorkspaceStore.open(self.store.paths)
        retained = mission_evidence.read_raw_capture(reopened, capture_id=key)
        self.assertEqual(retained, capture)
        for name, expected in (("adopt-partial", [before + 1]),
                               ("adopt-new-interpretation", [before + 2, before + 3])):
            result = reopened.read_mission_participant_operation(
                mission_id=genesis.TOOL.BSD_MISSION_ID, operation_id=name, binding=self.worker)
            self.assertEqual([row["project_commit"] for row in result["effects"]], expected)

    def test_adopted_artifact_must_survive_until_evidence_commit(self):
        text = "A private synthetic adopted artifact"
        artifact = EvidenceCAS(self.store.paths).path_for_digest(hashlib.sha256(text.encode()).hexdigest())
        before = self.store.read_metadata()["current_project_commit"]

        def damage_after_commit(*args, **kwargs):
            result = mission_evidence.commit_raw_capture(*args, **kwargs)
            self.assertEqual(artifact.read_bytes(), text.encode())
            mode = stat.S_IMODE(artifact.stat().st_mode)
            artifact.chmod(mode | stat.S_IWUSR)
            artifact.write_bytes(b"x" * len(text))
            artifact.chmod(mode)
            return result

        with patch("research_core.mission_interface.commit_raw_capture",
                   side_effect=damage_after_commit) as commit:
            with self.assertRaises(EvidenceStoreError) as rejected:
                self._adopt(text, "corrupt-after-adoption")
            self.assertEqual(rejected.exception.code, "blob_corrupt")
            commit.assert_called_once()
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before + 1)
        with self.assertRaises(workspace_store.StaleCommandError):
            read_evidence_meaning(self.store, evidence_id="adopted")
        with self.assertRaises(EvidenceStoreError) as replay:
            self._adopt(text, "corrupt-at-reuse")
        self.assertEqual(replay.exception.code, "blob_corrupt")
        self.assertEqual(artifact.read_bytes(), b"x" * len(text))

    def test_verified_replay(self):
        evidence = [self._evidence("input-" + str(i)) for i in range(2)]
        # Multiple changed heads in one commit select the real indexed-origin
        # route. Advance one so that we exercise retained and current sources.
        source_keys = ("a", "b", "c", "d")
        sources = self._publish("prepare-inputs", *[
            _create("basis-" + str(i), {
                key: _treatment((f"Finite bound {key} for synthetic input {i}. " * 32)[:1024])
                for key in source_keys
            }) for i in range(4)
        ])["context_references"]
        self._publish("advance-source", _replace(sources[0], a=_treatment("Updated input.")))
        rows = []
        checks = []
        heads = {}
        for group, keys in (("distinct", source_keys[:1]), ("selected", source_keys)):
            treatments = {
                "observation": _treatment("Initial observation."),
                "premises": _treatment("Exact selected premises.", [
                    *(_source(ref, key) for ref in sources for key in keys),
                    *(_source(ref) for ref in evidence),
                ]),
            }
            heads[group], = self._publish("prepare-" + group, _create(group, treatments))["context_references"]
        for cycle in range(4):
            for group in (("distinct", "selected") if cycle % 2 == 0 else ("selected", "distinct")):
                account = f"Independent synthetic observation {cycle} for {group}."
                update = _replace(heads[group], observation=_treatment(account))
                key = f"measure-{group}-{cycle}"
                with capture_operation_timing() as timing, native_store.capture_native_work() as work:
                    start = time.perf_counter()
                    result = self._publish(key, update)
                    elapsed = time.perf_counter() - start
                stages = timing.snapshot()
                for stage in ("scientific_validation", "exact_source", "history_origin",
                              "native_apply", "native_finalize"):
                    self.assertGreater(stages[stage]["calls"], 0)
                    self.assertEqual(stages[stage]["failed_calls"], 0)
                head, = result["context_references"]
                self.assertEqual((head["identity"], head["revision"]), (group, cycle + 2))
                self.assertFalse(result["semantic_noop"])
                self.assertFalse(result["replayed"])
                heads[group] = head
                rows.append({"group": group, "cycle": cycle, "seconds": elapsed,
                             "native_work": work.snapshot(),
                             "stages": {label: stages[label] for label in (
                                 "transaction", "scientific_validation", "exact_source",
                                 "history_origin", "native_apply", "native_finalize", "native_read",
                             ) if label in stages}})
                checks.append((result, account))
        reopened = WorkspaceStore.open(self.store.paths)
        for result, account in checks:
            head, = result["context_references"]
            actual = read_context_revision(reopened, context_id=head["identity"], revision=head["revision"])
            self.assertEqual(actual.payload_digest, head["payload_sha256"])
            treatments = actual.record.document["treatments"]
            self.assertEqual(treatments["observation"]["account"], account)
            self.assertEqual(deep_thaw(treatments["premises"]), deep_thaw(
                read_context_revision(reopened, context_id=head["identity"], revision=1)
                .record.document["treatments"]["premises"]
            ))
            receipt = reopened.read_scientific_publication_result(
                mission_id=genesis.TOOL.BSD_MISSION_ID, command_id=result["command_id"])
            self.assertEqual(receipt["project_commit"], result["project_commit"])
            self.assertEqual(deep_thaw(receipt["context_references"]), deep_thaw(result["context_references"]))
        print("RH_SCIENTIFIC_SAVE_REPLAY=" + json.dumps({
            "installed": self.installed, "contexts": len(sources), "evidence": len(evidence),
            "selections_per_context": {"distinct": 1, "selected": 4}, "operations": rows,
        }, sort_keys=True), flush=True)

    def test_setup_and_filing_reads_authenticate_each_independent_snapshot(self):
        self._evidence("shared-input")
        evidence = read_evidence_meaning(self.store, evidence_id="shared-input")
        capture_id = evidence.sources[0].capture_id
        capture = self.store.read_raw_capture(capture_id)
        digest = capture["artifacts"][0]["blob_sha256"]
        with (
            patch.object(native_store_profile, "_verify_witness",
                         wraps=native_store_profile._verify_witness) as witness,
            patch.object(native_store_profile, "_verify_physical_contract",
                         wraps=native_store_profile._verify_physical_contract) as physical,
        ):
            with WorkspaceStore.open_read_setup(self.store.paths) as opened:
                self.assertEqual(opened.read_raw_capture(capture_id), capture)
                inventory = opened.read_capture_blob_inventory([digest])
                self.assertIn(digest, inventory)
                self.assertEqual(read_evidence_meaning(opened, evidence_id="shared-input"), evidence)
                self.assertEqual((witness.call_count, physical.call_count), (1, 1))
            self.assertIsNone(native_store_profile._DIRECT_READ_PROOFS.get())
            self.assertEqual(opened.read_raw_capture(capture_id), capture)
            self.assertEqual(opened.read_capture_blob_inventory([digest]), inventory)
            self.assertEqual(read_evidence_meaning(opened, evidence_id="shared-input"), evidence)
            self.assertEqual((witness.call_count, physical.call_count), (4, 4))
            opened.reissue_writer_lease(genesis.TOOL.attest_current_principal())
            if self.installed:
                self.assertEqual((witness.call_count, physical.call_count), (5, 5))
            self.assertIsNone(native_store_profile._WRITER_VERIFICATION_PROOFS.get())

        # The held setup keeps its pinned WAL view. The next independent read
        # and the next reissue must both see the changed witness in this fixture.
        with WorkspaceStore.open_read_setup(self.store.paths) as opened:
            with self.store._connection() as writer:
                writer.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1", ("0" * 64,))
            self.assertEqual(opened.read_raw_capture(capture_id), capture)
        for read in (
            lambda: WorkspaceStore.open(self.store.paths),
            lambda: opened.read_raw_capture(capture_id),
            lambda: opened.read_capture_blob_inventory([digest]),
            lambda: read_evidence_meaning(opened, evidence_id="shared-input"),
            lambda: opened.reissue_writer_lease(genesis.TOOL.attest_current_principal()),
        ):
            with self.assertRaisesRegex(workspace_store.WorkspaceIntegrityError, "native Store profile"):
                read()

    def test_installed_scientific_checks_start_fresh_after_each_mutation(self):
        if not self.installed:
            self.skipTest("requires the installed native compatibility binding")
        verify = native_store_profile._verify_witness
        checks = {}

        def observe(connection):
            if native_store_profile._SCIENTIFIC_CONNECTION.get() is connection:
                proof = native_store_profile._profile_proofs(connection)
                self.assertIsNotNone(proof)
                checks.setdefault(connection, []).append(proof)
            return verify(connection)

        with patch.object(native_store_profile, "_verify_witness", observe):
            self._evidence("distinct-intervals")
        self.assertEqual(len(checks), 2)  # Capture and Evidence
        for proofs in checks.values():
            # Preflight, issued rows, coverage projection, finalized successor.
            self.assertEqual(len(proofs), 4)
            self.assertEqual(len({id(proof) for proof in proofs}), 4)
            changes = [proof.total_changes for proof in proofs]
            self.assertEqual(changes, sorted(set(changes)))

    def test_interrupted_filing_preflight_releases_authorizer_before_rollback(self):
        if not self.installed:
            self.skipTest("requires the installed native compatibility binding")
        request = {"observation_id": "preflight", "material_kind": "output", "content": "Synthetic output."}
        before = self.store.read_metadata()

        def reject(connection, **kwargs):
            proof = native_store_profile._profile_proofs(connection)
            self.assertTrue(proof.adoption_checked)
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("UPDATE workspace_metadata SET project_id=project_id WHERE 0")
            raise workspace_store.WorkspaceIntegrityError("interrupted before first write")

        with patch.object(workspace_store, "_validate_participant_scientific_authority", reject):
            with self.assertRaisesRegex(workspace_store.WorkspaceIntegrityError, "interrupted before first write"):
                self.mission.capture_participant_material_observation(request, binding=self.worker)
        self.assertIsNone(native_store_profile._WRITER_VERIFICATION_PROOFS.get())
        self.assertEqual(self.store.read_metadata(), before)
        self.mission.capture_participant_material_observation(request, binding=self.worker)
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before["current_project_commit"] + 1)

    def test_filing_descriptor_shares_only_the_starting_profile_check(self):
        before = self.store.read_metadata()["current_project_commit"]
        descriptor = workspace_store._mission_write_index_descriptor
        cuts = []

        def observe(connection, metadata):
            cuts.append(metadata["current_project_commit"])
            proofs = native_store_profile._profile_proofs(connection)
            self.assertEqual(proofs is not None, self.installed)
            if self.installed:
                # The active writer has already earned this cut's profile.
                self.assertTrue(proofs.adoption_checked)
                self.assertIsNotNone(proofs.introduction)
            bridge = native_store.bridge_for(connection)
            with (
                patch.object(bridge, "call", wraps=bridge.call) as calls,
                patch.object(native_store_profile, "_verify_witness",
                             wraps=native_store_profile._verify_witness) as witness,
            ):
                result = descriptor(connection, metadata)
            reads = [call.args[2]["op"] for call in calls.call_args_list if call.args[0] == "rhx_read"]
            self.assertEqual("profile_adoption" in reads, not self.installed)
            if bridge.format_id == native_store.POSTING_SEGMENT_FORMAT_ID:
                self.assertEqual("posting_segment_profile_adoption" in reads, not self.installed)
            self.assertEqual(witness.called, not self.installed)
            return result

        with patch.object(workspace_store, "_mission_write_index_descriptor", observe):
            self._evidence("profile-check")
        self.assertEqual(cuts, [before, before + 1])  # Capture, then Evidence
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before + 2)

    def test_filing_rechecks_profile_after_native_finalization_and_rolls_back_drift(self):
        before = self.store.read_metadata()
        retire = native_store.NativeIndex.retire_previous_root
        request = {"observation_id": "profile-drift", "material_kind": "output",
                   "content": "Synthetic capture for rollback."}

        def corrupt_successor(index, previous):
            self.assertIsNone(native_store_profile._profile_proofs(index.connection))
            retire(index, previous)
            index.connection.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1",
                                     ("0" * 64,))

        with patch.object(native_store.NativeIndex, "retire_previous_root", corrupt_successor):
            with self.assertRaisesRegex(workspace_store.WorkspaceIntegrityError, "native Store profile"):
                self.mission.capture_participant_material_observation(request, binding=self.worker)
        self.assertEqual(WorkspaceStore.open(self.store.paths).read_metadata(), before)
        self.mission.capture_participant_material_observation(request, binding=self.worker)
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before["current_project_commit"] + 1)

    def test_one_origin_per_context_and_every_selection_checked(self):
        basis, = self._publish("initial", _create("basis-0", {
            "a": _treatment("First source."), "b": _treatment("Second source."),
        }))["context_references"]
        before = self.store.read_metadata()["current_project_commit"]
        def update(*sources):
            return _create("selected", {"observation": _treatment("Includes both.", sources)})

        shared = _source(basis, "a", guard=True)
        invalid = update(shared, _source(basis, "z"))
        error = self._publish("absent-treatment", invalid, expected_error="mission_operation_state_conflict")
        self.assertIn("source treatment is absent", error["message"])
        altered = {**basis, "payload_sha256": "f" * 64}
        error = self._publish("bad-digest", update(shared, _source(altered, "b")),
                              expected_error="mission_operation_state_conflict")
        self.assertIn("absent or stale", error["message"])
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before)

        authenticate = workspace_store._scientific_exact_source
        proofs = []
        def observe(connection, **kwargs):
            if kwargs["reference"] == basis:
                proofs.append(native_store_profile._profile_proofs(connection) is not None)
            return authenticate(connection, **kwargs)
        with patch.object(workspace_store, "_scientific_exact_source", observe):
            result = self._publish("valid-selection", update(shared, _source(basis, "b")))
        self.assertEqual(proofs, [self.installed])
        self.assertEqual(result["project_commit"], before + 1)
        self.assertEqual(read_context_revision(self.store, context_id="selected").revision, 1)

    def test_changed_guard_while_preparing_and_later_unguarded_historical_use(self):
        basis, = self._publish("initial", _create("basis-0", {"a": _treatment("Before.")}))["context_references"]
        publish = self.store.commit_scientific_context_publication
        other = copy_context()
        def change_between_preparation_and_commit(**kwargs):
            # Independent participant invocation before acquiring the first
            # request's writer transaction. No synthetic revision/SQL rewrite.
            with patch.object(self.store, "commit_scientific_context_publication", publish):
                other.run(self._publish, "change-first", _replace(basis, a=_treatment("After.")))
            return publish(**kwargs)

        before = self.store.read_metadata()["current_project_commit"]
        stale = _create("selected", {"observation": _treatment("Depends on head.", [_source(basis, "a", guard=True)])})
        with patch.object(self.store, "commit_scientific_context_publication", change_between_preparation_and_commit):
            error = self._publish("stale", stale, expected_error="mission_operation_state_conflict")
        self.assertIn("stale", error["message"])
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before + 1)
        self.assertEqual(read_context_revision(self.store, context_id="basis-0").revision, 2)
        accepted = self._publish("historical", _create("selected", {
            "observation": _treatment("Uses the old revision.", [_source(basis, "a")]),
        }))
        self.assertEqual(accepted["project_commit"], before + 2)
        self.assertEqual(accepted["changed_treatments"][0]["content"]["sources"][0]["reference"], basis)

    def test_publication_rechecks_evidence_bytes_and_scope(self):
        evidence = self._evidence("input-0")
        original, = self._publish("initial", _create("selected", {
            "premises": _treatment("Keep this Evidence.", [_source(evidence)]),
            "observation": _treatment("Version one."),
        }))["context_references"]
        edit = _replace(original, observation=_treatment("Version two."))
        before = self.store.read_metadata()["current_project_commit"]
        with patch.object(EvidenceCAS, "verify_record",
                          side_effect=EvidenceStoreError("blob_corrupt", "Synthetic byte mismatch.")) as verify:
            error = self._publish("missing-blob", edit, expected_error="mission_operation_state_conflict")
        self.assertTrue(verify.called)
        self.assertIn("Blob bytes", error["message"])
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before)
        self.assertEqual(read_context_revision(self.store, context_id="selected").revision, 1)

        holder = self.worker
        editor = self.organization.assignment(holder, responsibility_id=genesis.TOOL.BSD_MISSION_ID + ".role1")
        self.organization.apply("grant_maintenance", {
            "grant_id": "edit-context", "grantee_kind": "participant", "grantee_id": editor["participant_id"],
            "scope": {"owner_kind": "context", "owner_id": "selected", "treatment_ids": ["observation"]},
            "reason": "Edit the observation only.",
        }, holder)
        self.worker = editor
        head, = self._publish("authorized", edit)["context_references"]
        self.organization.apply("revoke_maintenance", {
            "grant_id": "edit-context", **self.organization.expected("maintenance_grant", "edit-context"),
            "reason": "End of assignment.",
        }, holder)
        before = self.store.read_metadata()["current_project_commit"]
        self._publish("revoked", _replace(head, observation=_treatment("Unauthorized.")),
                      expected_error="mission_operation_not_allowed")
        self.assertEqual(self.store.read_metadata()["current_project_commit"], before)
        self.assertEqual(read_context_revision(self.store, context_id="selected").revision, 2)

    def test_atomic_index_failure_and_recovery_after_missing_acknowledgement(self):
        basis, = self._publish("initial", _create("basis-0", {"a": _treatment("Basis.")}))["context_references"]
        updates = [_create(identity, {"observation": _treatment("Retained.", [_source(basis, "a")])})
                   for identity in ("distinct", "selected")]
        before = self.store.read_metadata()
        original = native_store.NativeIndex.retire_previous_root
        finalized = []
        def after_finalize(index, previous):
            original(index, previous)
            finalized.append(True)
            raise workspace_store.WorkspaceIntegrityError("Fault after native finalization, before COMMIT")
        with patch.object(native_store.NativeIndex, "retire_previous_root", after_finalize):
            self._publish("precommit", *updates, expected_error="mission_operation_unavailable")
        self.assertEqual(finalized, [True])
        self.assertEqual(self.store.read_metadata(), before)
        self.assertEqual(self.mission.original_participant_operation("precommit", binding=self.worker)["state"],
                         "no_committed_effects")
        with patch.object(self.store, "_after_commit", side_effect=ValueError("Lost acknowledgement.")):
            error = self._publish("lost", *updates, expected_error="mission_operation_unavailable")
        self.assertIn("post-COMMIT acknowledgement failed", error["message"])
        reopened = WorkspaceStore.open(self.store.paths)
        recovered = reopened.read_mission_participant_operation(
            mission_id=genesis.TOOL.BSD_MISSION_ID, operation_id="lost", binding=self.worker,
        )
        effect, = recovered["effects"]
        self.assertTrue(effect["participant_operation"]["atomic_owner_effect"])
        receipt = reopened.read_scientific_publication_result(
            mission_id=genesis.TOOL.BSD_MISSION_ID, command_id=effect["command_id"])
        self.assertEqual(receipt["project_commit"], before["current_project_commit"] + 1)
        self.assertEqual({ref["identity"] for ref in receipt["context_references"]}, {"distinct", "selected"})
        for ref in receipt["context_references"]:
            current = read_context_revision(reopened, context_id=ref["identity"])
            self.assertEqual((current.revision, current.payload_digest), (1, ref["payload_sha256"]))
        blocked = self._publish("lost", *updates, expected_error="mission_operation_unavailable")
        self.assertIn("already has committed effects", blocked["message"])
        self.assertEqual(reopened.read_metadata()["current_project_commit"], receipt["project_commit"])
