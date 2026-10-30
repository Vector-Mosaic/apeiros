"""Writer-boundary contracts; Store tests own effective-time authorization.

These exercise exact scientific values and preserved historical formats. A
recording Store makes the envelope visible without pretending to qualify its
transactional permission checks.
"""
from __future__ import annotations

import hashlib
import sys
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for item in (PACKAGE_ROOT, REPO_ROOT / "systems/workstation_control/packages"):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

from research_core.candidate_revision import (
    CandidateRevisionV4, CandidateRevisionV5, PersistedCandidateRevisionV4,
    PersistedCandidateRevisionV5, candidate_requires_a1,
    commit_candidate_revision, prepare_candidate_revision, read_candidate_revision,
    validate_candidate_revision_v4, validate_candidate_revision_v5,
)
from research_core import mission_attempt_runtime as attempt_runtime
from research_core import workspace_store as store_module
from research_core.formal_session import _assert_active_authority
from research_core.context_revision import issue_context_revision, commit_context_revision
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import (
    CaptureScope, RawCaptureArtifactInput, RawCaptureRecord,
    canonical_raw_capture_id, commit_capture_scope_annotation,
    commit_evidence_meaning, commit_raw_capture,
    prepare_capture_scope_annotation, prepare_evidence_meaning,
    read_capture_scope_annotation,
)
from research_core.mission_executive import (
    OwnerRevisionRef, prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event, reissue_direct_executive_epoch_authority,
)
from research_core.mission_frontier import prepare_branch_revision, commit_branch_revision
from research_core.participant_authority import issue_participant_authority, authority_provenance
from research_core.research_model import deep_thaw
from research_core.workspace_store import StaleCommandError


def _participant(identity="researcher.1", role="researcher"):
    return issue_participant_authority(
        project_id="project.rh", root_identity="root.rh",
        canonical_authority_digest="c" * 64, mission_id="mission.rh",
        binding={"participant_id":identity, "execution_id":"execution." + identity,
                 "native_thread_id":"thread." + identity},
        authorization={"role":role, "responsibility_id":"investigation.1",
                       "assignment_id":"assignment.1"},
    )


def _formal_intent(authority):
    runtime = SimpleNamespace(release_commit="a" * 40, release_root=Path("/qualified/release"),
        outer_containment=SimpleNamespace(boundary_id="containment.1", boundary_digest="f" * 64))
    return attempt_runtime._attempt_intent(
        binding=SimpleNamespace(session_id="session.1", session_digest="d" * 64),
        authority=authority, runtime=runtime, source_digest="e" * 64,
        attachments=(), model_profile="existing-model", reasoning_effort="existing-effort",
        baseline_capabilities=(), selected_capabilities=attempt_runtime.SelectedCapabilities(),
        attempt_id="attempt.1", previous_attempt_id=None, correction_basis=None)


def _legacy_authority():
    authorized = prepare_direct_executive_epoch_authorized_event(
        executive_epoch_id="epoch.1",
        mission_root=OwnerRevisionRef("mission", "mission.rh", 1, "1" * 64),
        predecessor_checkpoint=None,
    )
    bound = prepare_direct_executive_epoch_bound_event(
        executive_epoch_id="epoch.1", mission_id="mission.rh",
        goal_thread_id="thread.legacy", workspace_root="C:/work/rh",
    )
    rows = []
    for ordinal, event in enumerate((authorized, bound), 1):
        rows.append({
            "executive_epoch_id":event.executive_epoch_id, "event_ordinal":ordinal,
            "mission_id":event.mission_id, "project_commit_no":ordinal,
            "event_kind":event.event_kind, "event":deep_thaw(event.document),
            "event_digest":event.digest_sha256,
            "predecessor_event_ordinal":None if ordinal == 1 else 1,
            "predecessor_event_digest":None if ordinal == 1 else authorized.digest_sha256,
            "created_actor":"legacy-executive", "created_at":f"2026-10-01T00:00:0{ordinal}Z",
            "row_digest":str(ordinal) * 64,
        })
    return reissue_direct_executive_epoch_authority(
        event_readbacks=tuple(rows), project_id="project.rh", root_identity="root.rh",
        canonical_authority_digest="c" * 64,
    )


def _candidate(authority, **changes):
    values = dict(
        authority=authority, candidate_id="candidate.1", proposal_kind="lemma",
        exact_statement="The stated transformation preserves the stated domain.",
        standing={"status":"open", "basis":"The preservation argument remains conditional."},
        non_inferences=("No unconditional claim about RH.",), repo_root=REPO_ROOT,
    )
    values.update(changes)
    return prepare_candidate_revision(**values)


def _persisted(record):
    cls = PersistedCandidateRevisionV5 if type(record) is CandidateRevisionV5 else PersistedCandidateRevisionV4
    return cls(record=record, revision=1, payload_digest=record.digest_sha256,
               predecessor_revision=None, created_actor="original-author",
               created_at="2026-10-01T00:00:00Z", is_current_head=True)


def _candidate_command_source(authority, record):
    write = store_module.RevisionWrite(
        object_id=store_module.TypedWorkspaceId(store_module.IdentityKind.CANDIDATE, record.document["candidate_id"]),
        payload=record.document, expected_revision=None,
    )
    request = {"mission_id": record.document["mission_id"],
               "candidate_id": record.document["candidate_id"],
               "semantic_payload_digest": record.digest_sha256, "a1_requirement": None}
    return store_module._SuccessorStorageCommandSource(
        family=store_module.RevisionCommandFamily.CANDIDATE,
        command_kind="commit_candidate_revision",
        request_digest=store_module.canonical_payload(request).sha256,
        projection_digest=store_module._successor_projection_digest((write,), (), ()),
        semantic_payload=record.document, executive_epoch_id=None,
        target_head_key=write.object_id.key, expected_target_revision=None,
        expected_target_payload_digest=None, dependency_heads=(),
        participant_authority=authority.to_mapping(),
    )


class ParticipantScientificWriterTests(unittest.TestCase):
    def test_new_candidate_has_real_participant_provenance_and_no_invented_epoch(self):
        authority = _participant()
        record = _candidate(authority)
        self.assertIs(type(record), CandidateRevisionV5)
        self.assertTrue(validate_candidate_revision_v5(record.document).ok)
        self.assertEqual(deep_thaw(record.document["provenance"]), authority_provenance(authority))
        self.assertNotIn("executive_epoch_id", record.document["provenance"])
        self.assertEqual(record.document["canonical_effect"], "none")
        self.assertEqual(record.document["authority_class"], "candidate_only")

    def test_repeated_source_validation_preserves_candidate_preparation_authority(self):
        authority = _participant()
        record = _candidate(authority)
        source = _candidate_command_source(authority, record)
        original = authority.to_mapping()
        normalized = {**original, "authorization": {}}
        bindings = []
        for _ in range(3):
            bindings.append(store_module._typed_command_source_binding(source.family, source))
            self.assertEqual(source.participant_preparation_authority, original)
            self.assertEqual(source.participant_authority, normalized)
            self.assertEqual(
                store_module.canonical_payload(source.participant_preparation_authority).sha256,
                record.document["provenance"]["authority_sha256"],
            )
        self.assertEqual(bindings, [bindings[0]] * len(bindings))

    def test_source_revalidation_rejects_changed_normalized_identity(self):
        authority = _participant()
        record = _candidate(authority)
        for changed in ("native_thread_id", "operation_id"):
            with self.subTest(changed=changed):
                source = _candidate_command_source(authority, record)
                store_module._typed_command_source_binding(source.family, source)
                altered = deep_thaw(source.participant_authority)
                if changed == "native_thread_id":
                    altered["binding"][changed] = "thread.unrelated"
                else:
                    altered[changed] = "operation.unrelated"
                object.__setattr__(source, "participant_authority", altered)
                with self.assertRaises(ValueError):
                    store_module._typed_command_source_binding(source.family, source)
                self.assertEqual(source.participant_preparation_authority, authority.to_mapping())

    def test_legacy_candidate_schema_remains_readable_and_unchanged(self):
        old = _candidate(_legacy_authority())
        self.assertIs(type(old), CandidateRevisionV4)
        self.assertTrue(validate_candidate_revision_v4(old.document).ok)
        self.assertEqual(old.document["schema_version"], 4)
        self.assertEqual(old.document["provenance"]["kind"], "native_executive_epoch")
        original_digest = old.digest_sha256
        successor = _candidate(_participant(), predecessor=_persisted(old), limitations=("New qualification.",))
        self.assertIs(type(successor), CandidateRevisionV5)
        self.assertEqual(successor.document["provenance"], old.document["provenance"])
        self.assertEqual(old.digest_sha256, original_digest)
        old.verify_integrity()

    def test_successor_preserves_original_participant_ancestry_without_republishing_as_author(self):
        original = _candidate(_participant("researcher.original"))
        successor_authority = _participant("executive.successor", "executive")
        successor = _candidate(successor_authority, predecessor=_persisted(original),
                               limitations=("Uniformity remains unresolved.",))
        self.assertEqual(successor.document["provenance"], original.document["provenance"])
        store = Mock()
        store.read_active_executive_epoch.side_effect = AssertionError("new participant must not borrow an Epoch")
        commit_candidate_revision(store, authority=successor_authority, record=successor,
                                  lease=object(), actor="actual-successor",
                                  expected_head_revision=1,
                                  expected_head_payload_digest=original.digest_sha256)
        sent = store.commit_candidate_revision.call_args.kwargs
        self.assertIsNone(sent["executive_epoch_id"])
        self.assertEqual(sent["participant_authority"], successor_authority.to_mapping())
        self.assertEqual(sent["actor"], "actual-successor")
        store.read_active_executive_epoch.assert_not_called()

    def test_new_candidate_cannot_claim_unrelated_native_authorship(self):
        with self.assertRaisesRegex(ValueError, "actual author or exact predecessor"):
            _candidate(_participant(), provenance=authority_provenance(_participant("someone.else")))
        with self.assertRaisesRegex(ValueError, "actual author or exact predecessor"):
            _candidate(_participant(), provenance=authority_provenance(_legacy_authority()))

    def test_complete_claim_retains_atomic_a1_requirement(self):
        authority = _participant()
        record = _candidate(authority, complete_target_claim={"target":"riemann_hypothesis", "disposition":"proof"})
        self.assertTrue(candidate_requires_a1(record.document))
        store = Mock()
        commit_candidate_revision(store, authority=authority, record=record,
                                  lease=object(), actor="participant")
        sent = store.commit_candidate_revision.call_args.kwargs
        self.assertEqual(sent["a1_requirement"]["required_atomic_effect"], "open_preservation_first_a1_hold")
        self.assertEqual(sent["expected_canonical_authority_digest"], "c" * 64)

    def test_store_rejection_is_not_downgraded_to_legacy_or_retried(self):
        authority = _participant()
        store = Mock()
        store.commit_candidate_revision.side_effect = StaleCommandError("responsibility transferred")
        with self.assertRaisesRegex(StaleCommandError, "responsibility transferred"):
            commit_candidate_revision(store, authority=authority, record=_candidate(authority),
                                      lease=object(), actor="retiring-participant")
        self.assertEqual(store.commit_candidate_revision.call_count, 1)
        store.read_active_executive_epoch.assert_not_called()

    def test_v5_readback_preserves_exact_version_and_original_author(self):
        record = _candidate(_participant())
        store = Mock()
        store.read_candidate_revision.return_value = {
            "payload":deep_thaw(record.document), "revision":1,
            "payload_digest":record.digest_sha256, "predecessor_revision":None,
            "created_actor":"original-author", "created_at":"2026-10-01T00:00:00Z",
        }
        result = read_candidate_revision(store, mission_id="mission.rh", candidate_id="candidate.1")
        self.assertIs(type(result), PersistedCandidateRevisionV5)
        self.assertEqual(result.record.digest_sha256, record.digest_sha256)
        self.assertEqual(result.created_actor, "original-author")

    def test_context_and_branch_forward_exact_effect_authority(self):
        authority = _participant("executive.1", "executive")
        ref = {"kind":"evidence", "identity":"evidence.1", "revision":1, "payload_sha256":"e" * 64}
        record = issue_context_revision(
            authority=authority, context_id="context.1", purpose="Exact domain account",
            question="Which domain is preserved?", indispensable_ground=({"reference":ref,"why":"Exact finite domain."},),
            owner_source_references=({"reference":ref,"retrieval":"exact owner","provenance":"captured argument"},),
            known_omissions=(), restricted_uses=(), restrictions=(),
            independence_treatment={"basis":"authored synthesis"}, invalidation_conditions=(),
        )
        store = Mock()
        commit_context_revision(store, authority=authority, record=record, lease=object(), actor="executive")
        self.assertEqual(store.commit_context_revision.call_args.kwargs["participant_authority"], authority.to_mapping())
        self.assertIsNone(store.commit_context_revision.call_args.kwargs["executive_epoch_id"])
        store.list_mission_branch_heads.return_value = ()
        prepared = prepare_branch_revision(store, project_id="project.rh", mission_id="mission.rh",
                                           branch_id="branch.1", question="Investigate preservation",
                                           leverage_fingerprint="preservation", target_hook="Understand exact domain")
        commit_branch_revision(store, authority=authority, prepared=prepared, lease=object(), actor="executive")
        self.assertEqual(store.commit_branch_revision.call_args.kwargs["participant_authority"], authority.to_mapping())

    def test_evidence_and_annotation_do_not_require_retyping_by_an_executive(self):
        authority = _participant("helper.1", "helper")
        record = prepare_evidence_meaning(
            authority=authority, evidence_id="evidence.1", statement="Finite case disagrees with the proposed sign.",
            exact_scope="the captured finite case", strength="objection", semantic_role="objection",
            authority_basis="direct inspection of captured output",
            sources=(CaptureScope("capture.1", 0, "entire finite result"),),
            non_inferences=("No claim about the remaining cases.",),
        )
        store = Mock()
        commit_evidence_meaning(store, record=record, lease=object(), actor="helper")
        self.assertEqual(store.commit_evidence_meaning_revision.call_args.kwargs["participant_authority"], authority.to_mapping())
        annotation = prepare_capture_scope_annotation(authority=authority,
            annotation_id="annotation.1", capture_id="capture.2",
            exact_scope={"basis":"no semantic change at the inspected scope"}, lifecycle="active")
        commit_capture_scope_annotation(store, record=annotation, lease=object(), actor="helper")
        sent = store.commit_capture_scope_annotation_revision.call_args.kwargs
        self.assertIsNone(sent["created_epoch_id"])
        self.assertEqual(sent["participant_authority"], authority.to_mapping())
        store.read_capture_scope_annotation.return_value = {
            "annotation_id":annotation.annotation_id, "revision":1, "capture_id":annotation.capture_id,
            "exact_scope":deep_thaw(annotation.exact_scope), "lifecycle":"active",
            "payload_digest":annotation.payload_digest, "created_actor":"helper", "created_epoch_id":None,
            "created_at":"2026-10-01T00:00:00Z",
        }
        self.assertIsNone(read_capture_scope_annotation(store, annotation_id="annotation.1").created_epoch_id)

    def test_raw_capture_exact_replay_forwards_authority_without_reopening_files(self):
        authority = _participant()
        artifact = RawCaptureArtifactInput(role="output", logical_name="result.txt",
                                           content_bytes=b"finite result", media_type="text/plain", encoding="utf-8")
        capture_id = canonical_raw_capture_id(project_id="project.rh", capture_kind="output", observation_id="observation.1")
        payload = {"capture_id":capture_id,"project_id":"project.rh","mission_id":"mission.rh",
                   "executive_epoch_id":None,"capture_kind":"output","observation_id":"observation.1",
                   "assignment_id":"assignment.1","provenance":authority_provenance(authority),
                   "completion":{"lifecycle":"completed"},"artifacts":[artifact.descriptor(0).to_payload()]}
        record = RawCaptureRecord(**{key:value for key,value in payload.items() if key != "artifacts"},
                                  artifacts=(artifact.descriptor(0),),
                                  digest_sha256=hashlib.sha256(canonical_json_bytes(payload)).hexdigest(),
                                  _artifact_inputs=(artifact,))
        store, cas = Mock(project_id="project.rh"), Mock()
        with patch("research_core.mission_evidence.read_raw_capture", return_value=record):
            commit_raw_capture(store, cas=cas, record=record, lease=object(), actor="capture-owner",
                               participant_authority=authority)
        self.assertEqual(store.commit_raw_capture.call_args.kwargs["participant_authority"], authority.to_mapping())
        cas.ingest_bytes.assert_not_called()
        cas.ingest_exact_file.assert_not_called()
        cas.verify_record.assert_called_once()


    def test_formal_permission_uses_actual_current_participant_and_mission_root(self):
        authority = _participant("executive.1", "executive")
        store = Mock()
        store.read_metadata.return_value = {"project_id":"project.rh", "root_identity":"root.rh",
                                            "canonical_authority_digest":"c" * 64}
        store.direct_recovery_read_scope.side_effect = nullcontext
        lazy_state = object()
        store.read_mission_organization_state.return_value = lazy_state
        store.get_head.return_value = SimpleNamespace(reference=SimpleNamespace(revision=7), payload_digest="7" * 64)
        facts = {"current_holder":True, "preparing":False, "work_disposition":"continue"}
        with patch("research_core.formal_session.authorize_scientific_effect", return_value=facts) as authorize:
            reference = _assert_active_authority(store, authority)
        self.assertEqual(reference["revision"], 7)
        self.assertEqual(reference["identity"], "mission.rh")
        self.assertIs(authorize.call_args.args[0], lazy_state)
        self.assertEqual(authorize.call_args.args[1], authority.binding)
        store.read_mission_organization_records.assert_not_called()
        store.read_mission_organization_state.assert_called_once_with(authority.mission_id)
        store.read_active_executive_epoch.assert_not_called()
        with patch("research_core.formal_session.authorize_scientific_effect",
                   return_value={**facts, "current_holder":False}):
            with self.assertRaisesRegex(StaleCommandError, "effective active participant"):
                _assert_active_authority(store, authority)

    def test_formal_intent_records_real_responsibility_and_execution(self):
        authority = _participant("researcher.1")
        intent = _formal_intent(authority)
        self.assertEqual(intent.coordination_id, authority.responsibility_id)
        self.assertEqual(intent.coordination_digest, authority.authority_sha256)
        self.assertEqual(intent.authorization_id,
                         "participant-authority.v1." + canonical_json_bytes(authority.binding).hex())
        restored = attempt_runtime.AttemptIntent.from_dict(intent.as_dict())
        self.assertEqual(attempt_runtime.formal_attempt_original_participant_binding(restored),
                         dict(authority.binding))
        self.assertEqual(restored.digest, intent.digest)
        self.assertEqual(intent.authorization_digest, authority.authority_sha256)
        self.assertEqual(intent.model_profile, "existing-model")

    def test_formal_origin_preserves_legacy_and_rejects_ambiguous_or_noncanonical_binding(self):
        legacy = _formal_intent(_legacy_authority())
        self.assertEqual(legacy.authorization_id, "authority.epoch.1")
        self.assertIsNone(attempt_runtime.formal_attempt_original_participant_binding(legacy))
        managed = _formal_intent(_participant())
        for authorization_id in (
            "participant-authority.researcher.1.execution.researcher.1",
            "participant-authority.v1.00",
            "participant-authority.v1." + canonical_json_bytes({"participant_id":"p"}).hex(),
            "participant-authority.v1." + canonical_json_bytes(_participant().binding).hex().upper(),
        ):
            with self.subTest(authorization_id=authorization_id):
                with self.assertRaises(attempt_runtime.FormalAttemptBridgeError):
                    attempt_runtime.formal_attempt_original_participant_binding(
                        replace(managed, authorization_id=authorization_id))

    def test_formal_result_must_bind_original_intent_not_successor_intent(self):
        original = _formal_intent(_participant("original"))
        successor = _formal_intent(_participant("successor"))
        binding = SimpleNamespace(session_id=original.session_id, session_digest=original.session_digest)
        result = SimpleNamespace(attempt_id=original.attempt_id, session_id=original.session_id,
            session_digest=original.session_digest, attempt_intent_digest=original.digest, artifacts=())
        attempt_runtime._require_exact_result(result=result, binding=binding,
            attempt_id=original.attempt_id, intent=original, sealed_artifacts=())
        with self.assertRaises(attempt_runtime.FormalAttemptBridgeError):
            attempt_runtime._require_exact_result(result=result, binding=binding,
                attempt_id=original.attempt_id, intent=successor, sealed_artifacts=())

    def test_formal_output_custody_retains_original_actor_separately_from_successor(self):
        original = _participant("original")
        successor = _participant("successor", "executive")
        intent = _formal_intent(original)
        binding = SimpleNamespace(session_id=intent.session_id, session_digest=intent.session_digest)
        result = SimpleNamespace(attempt_id=intent.attempt_id, result_digest="c" * 64,
            session_id=intent.session_id, session_digest=intent.session_digest,
            attempt_state=attempt_runtime.AttemptState.SUCCEEDED,
            provider_effect_certainty=attempt_runtime.ProviderEffectCertainty.KNOWN, artifacts=())
        artifact = SimpleNamespace(path="/sealed/output.txt", name="output.txt", sha256="b" * 64,
            size_bytes=1, media_type="text/plain", custody_root=None, relative_path=None)
        capture = SimpleNamespace(capture_id="capture.1")
        cas = Mock()
        cas.classify_exact_file_quarantine.return_value = None
        with (patch.object(attempt_runtime, "_unique_result_artifacts", return_value=((artifact, True),)),
              patch.object(attempt_runtime, "_rehash_artifact"),
              patch.object(attempt_runtime, "prepare_raw_capture", return_value=capture) as prepare,
              patch.object(attempt_runtime, "read_raw_capture", side_effect=StaleCommandError("absent")),
              patch.object(attempt_runtime, "commit_raw_capture") as commit):
            attempt_runtime._capture_verified_outputs(Mock(), cas=cas, authority=successor,
                binding=binding, intent=intent, result=result, accept_trusted=True,
                lease=object(), actor="successor")
        self.assertEqual(prepare.call_args.kwargs["provenance"]["original_participant_binding"],
                         dict(original.binding))
        self.assertIs(commit.call_args.kwargs["participant_authority"], successor)

    def test_formal_recovery_does_not_recreate_original_attempt_as_successor(self):
        authority = _participant("executive.successor", "executive")
        binding = SimpleNamespace(session_id="session.1", session_digest="d" * 64)
        original_intent = SimpleNamespace(previous_attempt_id=None, correction_basis=None,
                                         authorization_id="original.execution", authorization_digest="a" * 64)
        attempt_id = attempt_runtime._attempt_id(binding, previous_attempt_id=None, correction_basis=None)
        original = SimpleNamespace(session_id=binding.session_id, session=binding, attempt_id=attempt_id,
                                   intent=original_intent, state=attempt_runtime.AttemptState.SUCCEEDED)
        adapter = Mock()
        adapter.journal.list_attempts.return_value = (original,)
        session = SimpleNamespace(revision=1, record=SimpleNamespace(document={"session_id":"session.1", "lifecycle":"open"}))
        prepared = SimpleNamespace(record=session.record)
        completed = SimpleNamespace(attempt_result=SimpleNamespace(attempt_state=attempt_runtime.AttemptState.SUCCEEDED))
        # Existing recovery must not consult new release inputs or reconstruct
        # a provider intent. The exact type guard remains exercised.
        runtime = object.__new__(attempt_runtime.FormalAttemptRuntimeFacts)
        with (patch.object(attempt_runtime, "_require_adapter"),
              patch.object(attempt_runtime, "_current_formal_request", return_value=({}, None, None, None)),
              patch.object(attempt_runtime, "prepare_formal_session_creation", return_value=prepared),
              patch.object(attempt_runtime, "commit_formal_session_creation"),
              patch.object(attempt_runtime, "read_formal_session_revision", return_value=session),
              patch.object(attempt_runtime, "formal_session_binding", return_value=binding),
              patch.object(attempt_runtime, "_stage_formal_context_package", side_effect=AssertionError("must reuse original")),
              patch.object(attempt_runtime, "_attempt_intent", side_effect=AssertionError("must retain original actor")),
              patch.object(attempt_runtime, "prepare_formal_attempt", side_effect=AssertionError("no duplicate preparation")),
              patch.object(attempt_runtime, "reconcile_and_settle_formal_attempt", return_value=completed)):
            result = attempt_runtime.execute_formal_attempt_operation(
                Mock(), cas=Mock(), authority=authority, adapter=adapter, runtime=runtime,
                selected_bet_sha256="b" * 64, correction_basis=None, lease=object())
        self.assertIs(result, completed)
        self.assertIs(original.intent, original_intent)
        adapter.install_fence.assert_not_called()
        adapter.dispatch.assert_not_called()

if __name__ == "__main__":
    unittest.main()
