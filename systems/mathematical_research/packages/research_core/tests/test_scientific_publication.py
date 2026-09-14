"""Real Store/semantic-boundary D1 regressions; run in isolated RH staging.

Reuses the existing direct-Mission fixture lifecycle rather than a fake writer.
These deterministic checks are not model-bearing behavioral qualification.
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

import test_mission_interface_direct as direct_fixture
from research_core.context_revision import read_context_revision
from research_core.mission_evidence import read_evidence_meaning
from research_core.mission_operation_contract import (
    CHECKPOINT, INTERPRET_MATERIAL, RECORD_CANDIDATE, RECORD_CONTEXT, RETRIEVE, SYNTHESIZE,
)
from research_core.research_model import deep_thaw
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId
from research_core.workspace_store import StaleCommandError, WorkspaceIntegrityError
from research_core.workspace_store import _scientific_publication_result_from_receipt


class ScientificPublicationTests(unittest.TestCase):
    # Borrow only setup helpers, not the hundreds of unrelated inherited tests.
    setUpClass = classmethod(direct_fixture.DirectMissionInterfaceTests.setUpClass.__func__)
    setUp = direct_fixture.DirectMissionInterfaceTests.setUp
    _request = staticmethod(direct_fixture.DirectMissionInterfaceTests._request)
    _execute = direct_fixture.DirectMissionInterfaceTests._execute
    _authorize = direct_fixture.DirectMissionInterfaceTests._authorize
    _bind = direct_fixture.DirectMissionInterfaceTests._bind

    @staticmethod
    def _treatment(account="An open consumer question; no theorem is asserted.", sources=()):
        return {"question": "What does the qualified ingredient permit?", "account": account,
                "qualifications": ["Lower gaps do not imply an upper mismatch bound."],
                "sources": list(sources)}

    @staticmethod
    def _document(identity, treatments=None, exposed=()):
        return {"schema_version": 3, "kind": "first_class_context", "project_id": "project.rh",
                "mission_id": "mission.1", "context_id": identity,
                "purpose": "Mission-wide scientific understanding independent of Strategy.",
                "question": "Which parent questions and qualified interfaces remain?",
                "treatments": {} if treatments is None else treatments,
                "exposed_treatments": list(exposed), "known_omissions": [], "restricted_uses": [],
                "restrictions": ["No RH conclusion follows from this account."],
                "independence_treatment": {"treatment": "ordinary integrated judgment"}}

    def _reference(self, identity):
        value = read_context_revision(self.store, context_id=identity)
        return {"kind": "context", "identity": identity, "revision": value.revision,
                "payload_sha256": value.payload_digest}

    def _create(self, identity, document=None):
        return {"context_id": f"context:{identity}", "expected_head": None,
                "create": self._document(identity) if document is None else document, "patch": None}

    def _patch(self, identity, *, insert=None, replace=None, remove=(), add=(), drop=()):
        return {"context_id": f"context:{identity}", "expected_head": self._reference(identity), "create": None,
                "patch": {"insert": insert or {}, "replace": replace or {}, "remove": list(remove),
                          "exposure_add": list(add), "exposure_remove": list(drop), "metadata_replace": {}}}

    def _context(self, updates, *, required=()):
        response = self._execute(RECORD_CONTEXT, {"mode": "scientific", "updates": updates,
                                                 "exposure_required": list(required)}, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        return response["result"]

    def _open(self, *, bound=False):
        self.epoch = self._authorize()
        self._bind(self.epoch)
        self._context([self._create("science")])
        if bound:
            checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=self.epoch)
            self.assertEqual(checkpoint["status"], "completed", checkpoint)
            mission = self.store.get_head(TypedWorkspaceId(IdentityKind.MISSION, "mission.1"))
            root = self._reference("science")
            self.interface.bind_scientific_context_from_owner(
                expected_mission_revision=mission.reference.revision,
                expected_mission_payload_sha256=mission.payload_digest,
                expected_canonical_authority_digest=self.store.read_metadata()["canonical_authority_digest"],
                context_id="science", expected_context_revision=root["revision"],
                expected_context_payload_sha256=root["payload_sha256"],
            )
            self.goal_thread_id = "goal-thread:scientific-publication-bound-successor"
            self.goal_workspace = self.goal_workspace.parent / "scientific-bound-successor"
            self.goal_workspace.mkdir()
            self.epoch = self._authorize()
            self._bind(self.epoch)

    def _interpretation(self, identity="ingredient", *, continuation=None):
        value = {"evidence_id": f"evidence:{identity}", "capture_scopes": [{
            "adopted_root_material": {"channel": "shell", "content": f"Exact bounded fixture output: {identity}."},
            "exact_scope": "The complete deterministic fixture output.", "coverage": "complete_artifact"}],
            "interpretation": "The finite diagnostic provides a stronger lower-gap ingredient.",
            "scope": "This finite fixture only.", "strength": "numerical_diagnostic",
            "limitations": ["It supplies no upper mismatch estimate."],
            "significance": "The consumer question remains open."}
        if continuation is not None:
            value.update(expected_head=None, scientific_continuation=continuation)
        return value

    def _continuation(self, *, deeper=False):
        source = {"reference": {"source": "this_evidence"}, "selection": None,
                  "roles": ["recognition"], "why": "This ingredient motivates the unresolved consumer question.",
                  "dependency": None}
        treatment = self._treatment(sources=[source])
        if deeper:
            pair = {"context_id": "consumer", "treatment_id": "a"}
            updates = [self._create("consumer", self._document("consumer", {"a": treatment})),
                       self._patch("science", add=[pair])]
        else:
            pair = {"context_id": "science", "treatment_id": "a"}
            updates = [self._patch("science", insert={"a": treatment})]
        return {"updates": updates, "exposure_required": [pair]}

    def test_all_member_noop_journals_exact_acknowledgement_without_owner_revision(self):
        self._open()
        before = self._reference("science")
        cut = self.store.read_metadata()["current_project_commit"]
        request = {"mode": "scientific", "updates": [self._patch("science")], "exposure_required": []}
        response = self._execute(RECORD_CONTEXT, request, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        result = response["result"]
        self.assertTrue(result["semantic_noop"])
        self.assertEqual(result["project_commit"], cut + 1)
        self.assertEqual(self._reference("science"), before)
        self._context([self._patch("science", insert={"b": self._treatment("An unrelated question.")})])
        replay = self._execute(RECORD_CONTEXT, request, executive_epoch_id=self.epoch)["result"]
        self.assertEqual(replay["project_commit"], result["project_commit"])
        self.assertEqual(replay["context_references"], [before])
        self.assertTrue(replay["replayed"])

    def test_paired_deeper_question_survives_unrelated_patch_and_exact_replay(self):
        self._open(bound=True)
        request = self._interpretation(continuation=self._continuation(deeper=True))
        response = self._execute(INTERPRET_MATERIAL, request, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        publication = response["result"]["publication"]
        source = read_context_revision(self.store, context_id="consumer").record.document["treatments"]["a"]["sources"][0]
        self.assertEqual(deep_thaw(source["reference"]), publication["evidence_reference"])
        self._context([self._patch("consumer", insert={"b": self._treatment("Independent B remains open.")})])
        current = read_context_revision(self.store, context_id="consumer")
        self.assertEqual(set(current.record.document["treatments"]), {"a", "b"})
        replay = self._execute(INTERPRET_MATERIAL, request, executive_epoch_id=self.epoch)
        self.assertEqual(replay["status"], "completed", replay)
        self.assertEqual(replay["result"]["publication"]["context_references"], publication["context_references"])
        self.assertEqual(replay["result"]["publication"]["project_commit"], publication["project_commit"])
        self.assertEqual(self._reference("consumer")["revision"], current.revision)
        result_read = self._execute(RETRIEVE, {"mode": "publication_result", "command_id": publication["command_id"]},
                                    executive_epoch_id=self.epoch)
        self.assertEqual(result_read["status"], "completed", result_read)
        self.assertEqual(result_read["result"]["context_references"], publication["context_references"])
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=self.epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        self.goal_thread_id = "goal-thread:scientific-publication-after-b"
        self.goal_workspace = self.goal_workspace.parent / "scientific-after-b"
        self.goal_workspace.mkdir()
        self.epoch = self._authorize()
        self._bind(self.epoch)
        science = self.interface.executive_orientation()["scientific_context"]
        exposed = {(item["context_reference"]["identity"], item["treatment_id"]): item for item in science["treatments"]}
        self.assertIn(("consumer", "a"), exposed)
        self.assertNotIn(("consumer", "b"), exposed)
        self.assertIn("Lower gaps", exposed[("consumer", "a")]["content"]["qualifications"][0])
        successor_read = self._execute(RETRIEVE, {"mode": "publication_result", "command_id": publication["command_id"]},
                                       executive_epoch_id=self.epoch)
        self.assertEqual(successor_read["status"], "completed", successor_read)
        self.assertEqual(successor_read["result"]["project_commit"], publication["project_commit"])

    def test_missing_exposure_is_atomic_and_custody_survives_rejection(self):
        self._open(bound=True)
        continuation = self._continuation(deeper=True)
        continuation["updates"] = continuation["updates"][:1]
        response = self._execute(INTERPRET_MATERIAL, self._interpretation(continuation=continuation), executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "rejected", response)
        with self.assertRaises(StaleCommandError):
            read_evidence_meaning(self.store, evidence_id="ingredient")
        with self.assertRaises(StaleCommandError):
            read_context_revision(self.store, context_id="consumer")
        self.assertGreater(len(self.store.list_mission_raw_captures("mission.1")), 0)

    def test_unchanged_member_does_not_suppress_changed_sibling(self):
        self._open()
        before = self._reference("science")
        result = self._context([self._patch("science"), self._create("other", self._document("other", {"a": self._treatment()}))])
        self.assertFalse(result["semantic_noop"])
        self.assertEqual(self._reference("science"), before)
        self.assertEqual(self._reference("other")["revision"], 1)

    def test_valid_older_reference_cannot_be_substituted_before_command_issuance(self):
        self._open()
        old_reference = self._reference("science")
        original = self.store._apply_successor_storage_command
        def substitute_receipt(**kwargs):
            receipt = deep_thaw(kwargs["scientific_publication_receipt"])
            receipt["context_references"][0] = old_reference
            receipt["context_members"][0]["reference"] = old_reference
            kwargs["scientific_publication_receipt"] = receipt
            return original(**kwargs)
        with mock.patch.object(self.store, "_apply_successor_storage_command", side_effect=substitute_receipt):
            response = self._execute(RECORD_CONTEXT, {"mode": "scientific",
                "updates": [self._patch("science", insert={"a": self._treatment()})], "exposure_required": []},
                executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "rejected", response)
        self.assertEqual(self._reference("science"), old_reference)

    def test_receipt_cannot_omit_membership_only_journal_effect(self):
        self._open(bound=True)
        pair = {"context_id": "other", "treatment_id": "a"}
        self._context([self._create("other", self._document("other", {"a": self._treatment()}))])
        result = self._context([self._patch("science", add=[pair])], required=[pair])
        self.assertEqual(result["changed_treatments"], [])
        with self.store._connection(read_only=True) as connection:
            row = connection.execute("SELECT result_json FROM command_result WHERE command_id = ?",
                                     (result["command_id"],)).fetchone()
            receipt = json.loads(str(row["result_json"]))["result"]["scientific_publication"]
            receipt["context_references"] = []
            receipt["context_members"] = []
            with self.assertRaisesRegex(WorkspaceIntegrityError, "effect set"):
                _scientific_publication_result_from_receipt(
                    self.store, connection, receipt=receipt, command_id=result["command_id"],
                    project_commit=result["project_commit"], replayed=True,
                )

    def test_authored_selected_treatment_removal_requires_root_membership_adjustment(self):
        self._open(bound=True)
        pair = {"context_id": "other", "treatment_id": "a"}
        self._context([self._create("other", self._document("other", {"a": self._treatment()})),
                       self._patch("science", add=[pair])], required=[pair])
        removal = self._patch("other", remove=[{"treatment_id": "a", "reason": "Move to a qualified replacement."}])
        response = self._execute(RECORD_CONTEXT, {"mode": "scientific", "updates": [removal], "exposure_required": []},
                                 executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "rejected", response)
        self.assertIn("a", read_context_revision(self.store, context_id="other").record.document["treatments"])
        self._context([removal, self._patch("science", drop=[{**pair, "reason": "Explicitly remove the moved membership."}])])

    def test_after_commit_acknowledgement_failure_replays_without_new_science(self):
        self._open(bound=True)
        request = self._interpretation(continuation=self._continuation())
        def fail_publication_ack(command_id):
            if command_id.startswith("scientific-publication:"):
                raise ValueError("Injected loss of publication acknowledgement.")
        with mock.patch.object(self.store, "_after_commit", side_effect=fail_publication_ack):
            failed = self._execute(INTERPRET_MATERIAL, request, executive_epoch_id=self.epoch)
        self.assertNotEqual(failed["status"], "completed", failed)
        exact = self._reference("science")
        evidence = read_evidence_meaning(self.store, evidence_id="ingredient")
        replay = self._execute(INTERPRET_MATERIAL, request, executive_epoch_id=self.epoch)
        self.assertEqual(replay["status"], "completed", replay)
        self.assertTrue(replay["result"]["publication"]["replayed"])
        self.assertEqual(self._reference("science"), exact)
        self.assertEqual(read_evidence_meaning(self.store, evidence_id="ingredient").revision, evidence.revision)

    def test_transaction_failure_publishes_neither_member_and_keeps_custody(self):
        self._open(bound=True)
        request = self._interpretation(continuation=self._continuation())
        before = self._reference("science")
        with mock.patch("research_core.workspace_store._validate_scientific_publication_transaction",
                        side_effect=ValueError("Injected transaction validation failure.")):
            failed = self._execute(INTERPRET_MATERIAL, request, executive_epoch_id=self.epoch)
        self.assertEqual(failed["status"], "rejected", failed)
        self.assertEqual(self._reference("science"), before)
        with self.assertRaises(StaleCommandError):
            read_evidence_meaning(self.store, evidence_id="ingredient")
        captures = tuple(self.store.list_mission_raw_captures("mission.1"))
        self.assertTrue(captures)
        retried = self._execute(INTERPRET_MATERIAL, request, executive_epoch_id=self.epoch)
        self.assertEqual(retried["status"], "completed", retried)
        self.assertEqual(len(self.store.list_mission_raw_captures("mission.1")), len(captures))

    def test_synthesis_replay_precedes_resolution_of_advanced_inputs_and_target(self):
        self._open(bound=True)
        for identity in ("input-left", "input-right"):
            response = self._execute(INTERPRET_MATERIAL, self._interpretation(identity), executive_epoch_id=self.epoch)
            self.assertEqual(response["status"], "completed", response)
        consequence = {"kind": "evidence", "evidence_id": "evidence:combined", "expected_head": None,
                       "statement": "Composition remains an unfinished scientific question.",
                       "scope": "Two exact finite ingredients.", "strength": "heuristic",
                       "semantic_role": "non_exclusion", "non_inferences": ["No composed bound is proved."],
                       "scientific_continuation": self._continuation()}
        request = {"inputs": [{"id": "evidence:input-left", "role": "first ingredient"},
                              {"id": "evidence:input-right", "role": "second ingredient"}],
                   "relation_question": "Can the two finite ingredients compose?",
                   "compatibility_analysis": "The consumer normalization still requires proof.",
                   "derivation_or_incompatibility": "The local lower gaps do not prove an upper mismatch estimate.",
                   "scope": "Finite ingredients only.", "strength": "heuristic",
                   "edge_survival": "The original local ingredients survive.", "consequences": [consequence]}
        response = self._execute(SYNTHESIZE, request, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        self.assertEqual(response["result"]["rejections"], [])
        original = response["result"]["records"][0]["publication"]
        for identity in ("input-left", "input-right", "combined"):
            advanced = self._interpretation(identity)
            advanced["interpretation"] = "A later separately scoped correction preserves only the finite diagnostic."
            changed = self._execute(INTERPRET_MATERIAL, advanced, executive_epoch_id=self.epoch)
            self.assertEqual(changed["status"], "completed", changed)
        with mock.patch.object(self.interface, "_prepare_semantic_synthesis_inputs",
                               side_effect=AssertionError("Replay must not resolve current synthesis inputs.")):
            replay = self._execute(SYNTHESIZE, request, executive_epoch_id=self.epoch)
        self.assertEqual(replay["status"], "completed", replay)
        self.assertEqual(replay["result"]["rejections"], [])
        repeated = replay["result"]["records"][0]["publication"]
        self.assertEqual(repeated["project_commit"], original["project_commit"])
        self.assertEqual(repeated["evidence_reference"], original["evidence_reference"])
        self.assertEqual(read_evidence_meaning(self.store, evidence_id="combined").revision, 2)

    def test_unchanged_evidence_does_not_suppress_new_context_treatment(self):
        self._open(bound=True)
        ordinary = self._interpretation()
        response = self._execute(INTERPRET_MATERIAL, ordinary, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        prior = read_evidence_meaning(self.store, evidence_id="ingredient")
        paired = {**ordinary, "scientific_continuation": self._continuation(), "expected_head": {
            "kind": "evidence", "identity": "ingredient", "revision": prior.revision, "payload_sha256": prior.payload_digest}}
        response = self._execute(INTERPRET_MATERIAL, paired, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        result = response["result"]["publication"]
        self.assertFalse(result["semantic_noop"])
        self.assertEqual(result["evidence_reference"], paired["expected_head"])
        self.assertEqual(read_evidence_meaning(self.store, evidence_id="ingredient").revision, prior.revision)
        treatment = read_context_revision(self.store, context_id="science").record.document["treatments"]["a"]
        self.assertEqual(deep_thaw(treatment["sources"][0]["reference"]), paired["expected_head"])

    def test_malformed_paired_sibling_does_not_block_candidate_a1_or_later_evidence(self):
        self._open(bound=True)
        inputs = []
        for identity in ("left", "right"):
            response = self._execute(RECORD_CANDIDATE, {
                "candidate_id": f"candidate:{identity}", "proposal_kind": "lemma",
                "exact_statement": f"The {identity} fixture remains an open local proposal.",
                "standing": {"status": "open", "basis": "Independent checking remains."},
                "non_inferences": ["No RH conclusion."],
            }, executive_epoch_id=self.epoch)
            self.assertEqual(response["status"], "completed", response)
            inputs.append({"id": response["result"]["record_id"], "role": identity})
        independent = {"kind": "evidence", "evidence_id": "evidence:independent-before",
                       "statement": "The two proposals do not establish their composition.",
                       "scope": "The exact two fixture Candidates.", "strength": "heuristic",
                       "semantic_role": "non_exclusion", "non_inferences": ["No complete proof."]}
        malformed = {**independent, "evidence_id": "evidence:broken-pair", "expected_head": None,
                     "scientific_continuation": {"updates": "not-a-valid-list", "exposure_required": []}}
        complete = {"kind": "candidate", "candidate": {
            "candidate_id": "candidate:purported-complete", "proposal_kind": "proof_architecture",
            "exact_statement": "Every nontrivial zero of the Riemann zeta function has real part one half.",
            "mechanism": "A purported unconditional proof supplied for adversarial reconstruction.",
            "scope_and_reach": "A purported complete proof of the Riemann Hypothesis.",
            "complete_target_claim": {"target": "riemann_hypothesis", "disposition": "proof"},
            "standing": {"status": "open", "basis": "Not independently reviewed."},
            "non_inferences": ["Preservation does not establish validity."],
        }}
        request = {"inputs": inputs, "relation_question": "What remains to establish composition?",
                   "compatibility_analysis": "Neither local proposal supplies the missing bridge.",
                   "derivation_or_incompatibility": "The combined claim remains unproved.",
                   "scope": "These two local Candidates.", "strength": "heuristic",
                   "edge_survival": "The original local questions survive.",
                   "consequences": [independent, malformed, complete,
                                    {**independent, "evidence_id": "evidence:independent-after"}]}
        response = self._execute(SYNTHESIZE, request, executive_epoch_id=self.epoch)
        self.assertEqual(response["status"], "completed", response)
        self.assertEqual([item["consequence_index"] for item in response["result"]["rejections"]], [1])
        self.assertEqual(len(response["result"]["records"]), 3)
        self.assertTrue(any(item["candidate_ref"]["identity"] == "purported-complete"
                            for item in self.interface._current_open_candidate_a1()))
        self.assertEqual(read_evidence_meaning(self.store, evidence_id="independent-after").revision, 1)


if __name__ == "__main__":
    unittest.main()
