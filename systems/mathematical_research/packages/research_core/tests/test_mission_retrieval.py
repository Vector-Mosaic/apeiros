from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import unittest
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ROOT6_PUBLIC_RETRIEVAL_SCALE_FLAG = (
    "--root6-public-retrieval-scale-qualification"
)
_ROOT6_PUBLIC_RETRIEVAL_SCALE_CLI_OPT_IN = (
    __name__ == "__main__"
    and _ROOT6_PUBLIC_RETRIEVAL_SCALE_FLAG in sys.argv[1:]
)
_ROOT6_PUBLIC_RETRIEVAL_SCALE_ENABLED = (
    _ROOT6_PUBLIC_RETRIEVAL_SCALE_CLI_OPT_IN
    or os.environ.get("RH_ROOT6_PUBLIC_RETRIEVAL_SCALE_QUALIFICATION") == "1"
)

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_mission_interface_direct as fixtures
from research_core import mission_retrieval as retrieval_module
from research_core import workspace_store as store_module
from research_core.evidence_store import EvidenceCAS
from research_core.json_support import canonical_json_bytes
from research_core.mission_evidence import (
    CaptureScope,
    InterpretedOwnerReference,
    commit_capture_scope_annotation,
    commit_evidence_meaning,
    prepare_capture_scope_annotation,
    prepare_evidence_meaning,
    read_capture_scope_annotation,
    read_evidence_meaning,
)
from research_core.mission_interface import MissionInterface
from research_core.mission_operation_contract import (
    CHECKPOINT, DISCOVERY_RETRIEVE_MODES, HISTORICAL_RETRIEVE_MODES, INTERPRET_MATERIAL, ORIENT, RECORD_BRANCH, RECORD_CANDIDATE,
    RECORD_CONTEXT,
    RECORD_STRATEGY, RETRIEVE, ROOT_RETRIEVE_MODES,
    MissionOperationContractError, project_model_usage, validate_research_read_request,
    validate_semantic_request, validate_semantic_result,
)
from research_core.research_model import deep_thaw
from research_core.workspace_store import (
    RawCaptureArtifactUnavailableError,
    StaleCommandError,
    WorkspaceIntegrityError,
    canonical_raw_capture_id,
)


class HistoricalRelationshipProjectionTests(unittest.TestCase):
    def test_retained_strategy_formats_and_unknown_gap_preserve_integrity_failures(self):
        from research_core.owner_content_access import owner_source_projection
        from test_mission_frontier import _neutral_strategy_payload

        interface = object.__new__(MissionInterface)
        interface._mission_id = "mission.1"
        interface._store = SimpleNamespace(
            read_strategy_revision=mock.Mock(),
            read_metadata=mock.Mock(return_value={"schema_version": 12}),
        )
        identity = "strategy.theta.1"
        base = {"strategy_id": identity, "mission_id": "mission.1", "revision": 1}
        capsule = {**base, "branch_id": "branch.theta", "is_current": True,
                   "lifecycle": "active", "branch_revision": 1, "attention_state": "active",
                   "decision_capsule": {"concise_rationale": "Retain the exact earlier rationale."},
                   "decision_capsule_sha256": "ab" * 32}
        placeholder = {**base, "placeholder": True}
        row = {"strategy_id": identity, "mission_id": "mission.1", "revision": 7,
               "predecessor_revision": 6, "created_actor": "fixture", "created_at": "2026-08-20T13:12:56Z"}
        record = {"source_family": "strategies", "identity": identity, "revision": 7}
        for document in (capsule, placeholder):
            stored = {**row, "payload": document, "payload_digest": hashlib.sha256(canonical_json_bytes(document)).hexdigest()}
            interface._store.read_strategy_revision.return_value = stored
            item = interface._historical_item_from_record(record, include_raw_body=False)
            projected = owner_source_projection(
                project_id="project.rh", kind="strategy", identity=identity, revision=7,
                payload_digest=stored["payload_digest"], origin_commit=1, document=document, row=row,
            )
            self.assertEqual(item["id"], f"strategy:{identity}@7")
            self.assertEqual(item["readable_content"], projected.fields["delegated"]["content"])
            self.assertEqual(json.loads(item["readable_content"])["formal_requests"], [])
            self.assertEqual(interface._historical_authoritative_document(item["id"]), document)
            scientific = interface._historical_item_from_record(
                record, include_raw_body=False, scientific_projection=True,
            )
            original_format = json.loads(scientific["readable_content"])
            self.assertEqual(original_format["retained_format"], "branch_strategy_capsule_or_conversion_placeholder")
            self.assertEqual(original_format["document"], {
                key: value for key, value in document.items()
                if key not in {"mission_id", "decision_capsule_sha256"}
            })
            self.assertEqual(original_format["formal_requests"], [])
            exact_root = retrieval_module._exact_read(interface, item["id"])
            self.assertEqual(json.loads(exact_root["readable_content"]), original_format)
            self.assertEqual(exact_root["id"], item["id"])
            interface._store.read_indexed_observation_owner = mock.Mock(return_value={
                "owner": {
                    "reference": {"kind": "strategy", "identity": identity, "revision": 7,
                                  "payload_sha256": stored["payload_digest"]},
                    "mission_id": "mission.1", "document": document,
                    "revision_provenance": {key: row[key] for key in ("predecessor_revision", "created_actor", "created_at")},
                },
            })
            with mock.patch.object(interface._store, "read_strategy_revision", side_effect=AssertionError("repeated source read")):
                at_cut = retrieval_module._exact_read(interface, item["id"], source_project_commit=23)
                history_at_cut = interface._historical_item_from_record(
                    record, include_raw_body=False, scientific_projection=True, project_commit_cut=23,
                )
                traversed_document = interface._historical_authoritative_document(item["id"], project_commit_cut=23)
            self.assertEqual(json.loads(at_cut["readable_content"]), original_format)
            self.assertEqual(json.loads(history_at_cut["readable_content"]), original_format)
            self.assertEqual(traversed_document, document)
            self.assertEqual(interface._store.read_indexed_observation_owner.call_args_list, [mock.call(
                mission_id="mission.1", kind="strategy", identity=identity, revision=7, source_project_commit=23,
            )] * 3)

        # Indexed scientific reads keep unavailable formats local, but cannot
        # downgrade an authenticated-source integrity failure to a harmless gap.
        unsupported = {**placeholder, "unrecognized": True}
        indexed = deep_thaw(interface._store.read_indexed_observation_owner.return_value)
        indexed["owner"]["document"] = unsupported
        indexed["owner"]["reference"]["payload_sha256"] = hashlib.sha256(canonical_json_bytes(unsupported)).hexdigest()
        interface._store.read_indexed_observation_owner.return_value = indexed
        with mock.patch.object(interface._store, "read_strategy_revision", side_effect=AssertionError("whole-row fallback")):
            gap = interface._historical_item_from_record(
                record, include_raw_body=False, scientific_projection=True, project_commit_cut=23,
            )
            self.assertEqual(json.loads(gap["readable_content"])["status"], "retained_format_unavailable")
            interface._store.read_indexed_observation_owner.return_value = None
            gap = interface._historical_item_from_record(
                record, include_raw_body=False, scientific_projection=True, project_commit_cut=23,
            )
            self.assertEqual(json.loads(gap["readable_content"])["status"], "unavailable")
            with mock.patch.object(interface._store, "read_indexed_observation_owner",
                                   side_effect=WorkspaceIntegrityError("source digest differs")):
                with self.assertRaisesRegex(WorkspaceIntegrityError, "source digest differs"):
                    interface._historical_item_from_record(
                        record, include_raw_body=False, scientific_projection=True, project_commit_cut=23,
                    )
                with self.assertRaisesRegex(WorkspaceIntegrityError, "source digest differs"):
                    interface._historical_authoritative_document(f"strategy:{identity}@7", project_commit_cut=23)

        interface._store.read_strategy_revision.return_value = {
            **row, "payload": {**placeholder, "unrecognized": True}, "payload_digest": "cd" * 32,
        }
        omissions = []
        gap = interface._historical_item_from_record(record, include_raw_body=False, omissions=omissions)
        self.assertEqual(gap["completeness"], "descriptor")
        self.assertEqual(json.loads(gap["readable_content"])["status"], "retained_format_unavailable")
        self.assertIn(gap["id"], omissions[0])
        self.assertEqual(gap["trust_class"], "untrusted_mathematical_material")
        root_gap = retrieval_module._exact_read(interface, f"strategy:{identity}@7")
        self.assertEqual(root_gap["status"], "unavailable")
        self.assertEqual(root_gap["reason"], "retained_format_unavailable")
        modern = dict(_neutral_strategy_payload(mission_id="mission.1"))
        interface._store.read_strategy_revision.return_value = {
            **row, "payload": modern, "payload_digest": "cd" * 32,
        }
        with self.assertRaisesRegex(ValueError, "metadata disagrees"):
            interface._historical_item_from_record(record, include_raw_body=False)
        interface._store.read_strategy_revision.side_effect = WorkspaceIntegrityError("source digest differs")
        with self.assertRaisesRegex(WorkspaceIntegrityError, "source digest differs"):
            interface._historical_item_from_record(record, include_raw_body=False)

        # Compatibility receives rows only after this real Store boundary.
        # A correctly hashed legacy payload with a different identity is not an
        # unsupported format; another Mission keeps its existing scoped absence.
        from research_core.workspace_schema import IdentityKind
        for changed, error in (({"strategy_id": "strategy.other"}, WorkspaceIntegrityError),
                               ({"mission_id": "mission.other"}, StaleCommandError)):
            document = {**placeholder, **changed}
            stored = SimpleNamespace(payload=document,
                                     payload_digest=hashlib.sha256(canonical_json_bytes(document)).hexdigest())
            def checked_store_read(**selection):
                return store_module.WorkspaceStore._successor_direct_owner_mapping(
                    interface._store, kind=IdentityKind.STRATEGY,
                    mission_id=selection["mission_id"], identity=selection["strategy_id"], stored=stored,
                )
            interface._store.read_strategy_revision.side_effect = checked_store_read
            with self.subTest(changed=changed), self.assertRaises(error):
                interface._read_historical_strategy(identity, 7)
            if error is WorkspaceIntegrityError:
                with self.assertRaises(WorkspaceIntegrityError):
                    interface._historical_item_from_record(record, include_raw_body=False)
            else:
                self.assertIsNone(interface._historical_item_from_record(record, include_raw_body=False))

        # The source boundary has already authenticated a legacy Branch's
        # linked Mission scope. Present its closed original format faithfully,
        # without substituting a current Branch or exposing operational fields.
        legacy_branch = {
            "branch_id": "branch.theta", "revision": 4,
            "project_id": "project.rh", "coordination_epoch": 12,
            "current_strategy_id": identity, "current_disposition": "suspended",
            "disposition_actor_kind": "executive", "lifecycle": "open",
        }
        interface._store.read_metadata = mock.Mock(return_value={"schema_version": 12})
        interface._store.read_indexed_observation_owner = mock.Mock(
            return_value={"owner": {"document": legacy_branch}},
        )
        branch_item = interface._historical_item_from_record(
            {"source_family": "branches", "identity": "branch.theta", "revision": 4},
            include_raw_body=False, scientific_projection=True, project_commit_cut=23,
        )
        branch_document = json.loads(branch_item["readable_content"])
        self.assertEqual(branch_document["retained_format"], "branch_control_record")
        self.assertEqual(branch_document["document"], {
            key: value for key, value in legacy_branch.items()
            if key not in {"project_id", "coordination_epoch"}
        })
        interface._store.read_indexed_observation_owner.assert_called_once_with(
            mission_id="mission.1", kind="branch", identity="branch.theta",
            revision=4, source_project_commit=23,
        )

    def test_checkpoint_document_read_preserves_projection_rejections_without_rendering(self):
        from research_core import owner_content_access
        from research_core.mission_executive import OwnerRevisionRef
        from test_mission_frontier import _neutral_strategy_payload

        row = {"predecessor_revision": 6, "created_actor": "fixture",
               "created_at": "2026-08-20T13:12:56Z"}
        modern = dict(_neutral_strategy_payload(
            mission_id="mission.1", strategy_id="strategy.parity",
        ))
        malformed_strategy = dict(modern)
        del malformed_strategy["selected_bets"]
        selected_reference = {
            "kind": "context", "identity": "context.parity", "revision": "invalid",
            "payload_sha256": "ab" * 32,
            "selection": {"mode": "treatments", "treatment_ids": ["bridge"]},
        }
        cases = (
            ("strategy", "strategy.parity", malformed_strategy, ValueError),
            ("context", "context.parity", {
                "schema_version": 3, "mission_id": "mission.1",
            }, ValueError),
            ("context", "context.parity", {
                "mission_id": "mission.1", "owner_source_references": [{
                    "reference": {"kind": "branch", "identity": "branch.parity",
                                  "revision": 1, "payload_sha256": "ab" * 32},
                }],
            }, KeyError),
            ("candidate", "candidate.parity", {
                "mission_id": "mission.1", "supporting_refs": [selected_reference],
            }, ValueError),
            ("strategy", "strategy.parity", {
                "strategy_id": "strategy.parity", "mission_id": "mission.1",
                "revision": 1, "placeholder": True,
            }, None),
            ("strategy", "strategy.parity", modern, None),
        )
        for kind, identity, document, error in cases:
            with self.subTest(kind=kind, document=document):
                digest = hashlib.sha256(canonical_json_bytes(document)).hexdigest()
                reference = OwnerRevisionRef(kind, identity, 7, digest)
                projection_arguments = dict(
                    project_id="project.rh", kind=kind, identity=identity,
                    revision=7, payload_digest=digest, origin_commit=1,
                    document=document, row=row,
                )
                # Establish the rejection/acceptance in the former projection
                # owner with a matching digest, not a fabricated hash failure.
                if error is None:
                    owner_content_access.owner_source_projection(**projection_arguments)
                else:
                    with self.assertRaises(error):
                        owner_content_access.owner_source_projection(**projection_arguments)
                source = owner_content_access.AuthenticatedOwnerDocument(
                    project_id="project.rh", mission_id="mission.1", kind=kind,
                    identity=identity, revision=7, payload_digest=digest,
                    origin_commit=1, document=document, _row=row,
                )
                posting = SimpleNamespace(
                    key=reference.revision_identity,
                    reference=f"{kind}:{identity}@7", payload_digest=digest,
                    source_origin_commit=1, origin_commit=1,
                    metadata={"reference": reference.to_mapping()},
                )
                index = SimpleNamespace(posting=mock.Mock(return_value=posting))
                with ExitStack() as stack:
                    reader = stack.enter_context(mock.patch.object(
                        owner_content_access, "read_authenticated_owner_document",
                        return_value=source,
                    ))
                    for renderer in (
                        "research_core.owner_content_access.owner_source_projection",
                        "research_core.owner_content_access.project_root_owner_fields",
                        "research_core.owner_content_access.project_delegated_owner_fields",
                        "research_core.executive_orientation.semantic_owner_document",
                        "research_core.context_revision.context_reference_projection",
                        "research_core.mission_interface._formal_request_projection",
                    ):
                        stack.enter_context(mock.patch(
                            renderer, side_effect=AssertionError("unused projection rendered"),
                        ))
                    arguments = dict(
                        project_id="project.rh", mission_id="mission.1",
                        cut_project_commit=23, index=index, include_outgoing=False,
                    )
                    if error is None:
                        resolved = store_module._resolve_indexed_checkpoint_owner_from_connection(
                            None, reference, **arguments,
                        )
                        self.assertEqual(deep_thaw(resolved.validated_document), document)
                        self.assertEqual(resolved.outgoing_refs, ())
                    else:
                        with self.assertRaises(error):
                            store_module._resolve_indexed_checkpoint_owner_from_connection(
                                None, reference, **arguments,
                            )
                    reader.assert_called_once_with(
                        None, project_id="project.rh", reference=reference.to_mapping(),
                        indexed_origin_commit=1,
                    )

    def test_candidate_selected_context_reference_remains_discoverable(self):
        document = {"supporting_refs": [{
            "kind": "context", "id": "scientific-context", "revision": 7,
            "digest_sha256": "ab" * 32,
            "selection": {"mode": "treatments", "treatment_ids": ["bridge"]},
        }]}
        edges = MissionInterface._historical_explicit_edges(
            {"id": "candidate:selection-test@1", "kind": "candidate"},
            ["owner_reference"], authoritative_document=document,
        )
        self.assertEqual(deep_thaw(edges), [{
            "relationship_kind": "owner_reference",
            "source_id": "candidate:selection-test@1",
            "target_id": "context:scientific-context@7",
            "source_path": "/supporting_refs/0",
        }])


class SelectedSearchProjectionHandoffTests(unittest.TestCase):
    """Private wrapper contract; Store custody has its own real adapter tests."""

    def _fixture(self):
        interface = object.__new__(MissionInterface)
        interface._mission_id = "mission.handoff"
        document = {"mission_id": interface._mission_id, "lifecycle": "open", "selected_bet": "Straße lemma"}
        digest = hashlib.sha256(canonical_json_bytes(document)).hexdigest()
        reference = {"kind": "session", "identity": "session.handoff", "revision": 2, "payload_sha256": digest}
        candidate = {"reference": reference, "origin_project_commit": 4,
                     "source_origin_project_commit": 4, "projection_commit": 4, "matched_fields": ["content"]}
        batch = {"items": [candidate], "next_after": None, "has_more": False,
                 "source_project_commit": 7, "descriptor_authentication_commit": 7,
                 "owner_content_index": {"projection_profile_digest": "a" * 64}}
        values = {"content": canonical_json_bytes({"selected_bet": "Straße lemma"}).decode()}
        def indexed(**selection):
            selection["selected_projection"](candidate, values)
            return batch
        interface._store = SimpleNamespace(
            get_revision=mock.Mock(return_value=SimpleNamespace(payload=document, payload_digest=digest)),
            read_owner_content_search_page=mock.Mock(side_effect=indexed),
        )
        session = SimpleNamespace(revision=2, record=SimpleNamespace(document=document, payload_sha256=digest))
        selection = {"kinds": ["session"], "fields": ["content"], "query": "STRASSE", "page_size": 2}
        return interface, selection, batch, values, session

    def test_handoff_reuses_strings_only_after_exact_root_formal_session_checks(self):
        interface, selection, batch, values, session = self._fixture()
        with (
            mock.patch("research_core.mission_interface.read_formal_session_revision", return_value=session) as formal,
            mock.patch.object(retrieval_module, "_search_fields", side_effect=AssertionError("duplicate root projection")),
        ):
            items, continuation, more = retrieval_module._indexed_search_page(interface, selection, cut=7, position=None)
        self.assertFalse(more)
        self.assertIsNone(continuation)
        self.assertEqual(items[0]["id"], "session:session.handoff@2")
        self.assertEqual(items[0]["preview"], values["content"])
        self.assertEqual(items[0]["match_provenance"], [{"field": "content", "query": "STRASSE"}])
        interface._store.get_revision.assert_called_once()
        formal.assert_called_once_with(interface._store, mission_id="mission.handoff", session_id="session.handoff", revision=2)
        self.assertNotIn("selected_projection", batch)

    def test_handoff_does_not_bypass_formal_session_or_mission_failures(self):
        for changed in ("revision", "digest", "document", "mission", "formal_error"):
            interface, selection, _batch, _values, session = self._fixture()
            if changed == "revision":
                session.revision = 3
            elif changed == "digest":
                session.record.payload_sha256 = "b" * 64
            elif changed == "document":
                session.record.document = {**session.record.document, "selected_bet": "another"}
            elif changed == "mission":
                interface._mission_id = "mission.other"
            with self.subTest(changed=changed), mock.patch(
                "research_core.mission_interface.read_formal_session_revision",
                side_effect=ValueError("noncanonical") if changed == "formal_error" else None,
                return_value=session,
            ), self.assertRaises(WorkspaceIntegrityError):
                retrieval_module._indexed_search_page(interface, selection, cut=7, position=None)

    def test_handoff_rejects_missing_duplicate_mismatched_or_unused_values(self):
        for changed in ("missing", "duplicate", "fields", "nonstring", "origin", "reference", "match", "unused"):
            interface, selection, batch, values, session = self._fixture()
            candidate = batch["items"][0]
            def indexed(**request):
                supplied = dict(values)
                if changed == "fields":
                    supplied["title"] = "extra"
                elif changed == "nonstring":
                    supplied["content"] = None
                elif changed == "match":
                    supplied["content"] = "different"
                if changed != "missing":
                    request["selected_projection"](deep_thaw(candidate), supplied)
                if changed == "duplicate":
                    request["selected_projection"](candidate, supplied)
                elif changed == "origin":
                    candidate["projection_commit"] += 1
                elif changed == "reference":
                    candidate["reference"]["payload_sha256"] = "c" * 64
                elif changed == "unused":
                    batch["items"] = []
                return batch
            interface._store.read_owner_content_search_page.side_effect = indexed
            with self.subTest(changed=changed), mock.patch(
                "research_core.mission_interface.read_formal_session_revision", return_value=session,
            ), self.assertRaises(WorkspaceIntegrityError):
                retrieval_module._indexed_search_page(interface, selection, cut=7, position=None)


class RootRetrievalTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.DirectMissionInterfaceTests.setUpClass.__func__)

    def setUp(self):
        from test_workspace_schema13_native_transition import _initialize_schema12_fixture
        # These retained Epoch/Capture/checkpoint cases use genuine schema12
        # authority. Schema13 participant reads have separate current coverage;
        # this fixture must not revive legacy Epoch writes on the new schema.
        with mock.patch.object(store_module.WorkspaceStore, "initialize_direct_mission_workspace",
                               side_effect=_initialize_schema12_fixture):
            fixtures.DirectMissionInterfaceTests.setUp(self)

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

    def _exercise_selected_checkpoint_sections(self, epoch, checkpoint_id):
        fields = ("transitive_owner_refs", "causal_pointers", "unresolved_pointers", "pending_capture_locators")
        forbidden = AssertionError("selected checkpoint query reconstructed unrelated recovery history")
        with self.store.direct_recovery_read_scope():
            checkpoint = self.store.read_continuation_checkpoint(checkpoint_id=checkpoint_id)
            expected = deep_thaw(self.store.materialize_continuation_checkpoint_sections(
                checkpoint, recovery_facts=self.store.read_direct_recovery_facts(
                    cut_project_commit=int(checkpoint["project_commit_no"])),
            ))
            # Compare the entire four-section value under the same held cut,
            # not just counts that could hide a membership or ordering change.
            with mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden):
                selected = deep_thaw(self.store.read_continuation_checkpoint_sections(checkpoint, sections=fields))
                counts = dict(self.store.read_continuation_checkpoint_counts(checkpoint))
            self.assertEqual(selected, expected)
            self.assertEqual(counts, {name: len(expected[name]) for name in fields})
        with (
            mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden),
            mock.patch.object(self.store, "materialize_continuation_checkpoint_sections", side_effect=forbidden),
            mock.patch.object(store_module, "_validated_journal_index", side_effect=forbidden),
        ):
            with (
                mock.patch.object(self.store, "read_continuation_checkpoint_sections", side_effect=AssertionError("summary built unused sections")),
                mock.patch("research_core.owner_content_access.capture_source_projections", side_effect=AssertionError("summary built unused Capture search projections")),
                mock.patch("research_core.owner_content_access.owner_source_projection", side_effect=AssertionError("summary built unused owner search projections")),
                mock.patch("research_core.owner_content_access.project_root_capture_fields", side_effect=AssertionError("summary rendered unused descriptor search fields")),
            ):
                summary = self._query(epoch, "checkpoint", checkpoint_id=checkpoint_id, section="summary")
            self.assertEqual(summary["items"][0]["counts"], {name: len(expected[name]) for name in fields})
            with self.store.direct_recovery_read_scope():
                for section in fields:
                    selected = deep_thaw(self.store.read_continuation_checkpoint_sections(
                        checkpoint, sections=(section,),
                    ))
                    self.assertEqual(selected, {section: expected[section]})
            # Reading one directly stored/derived section must not enumerate
            # either the graph or unrelated pending Capture metadata.
            with (
                mock.patch("research_core.mission_executive._owner_closure", side_effect=forbidden),
                mock.patch("research_core.owner_content_access.query_capture_descriptor_page", side_effect=forbidden),
            ):
                for section in ("causal_pointers", "unresolved_pointers"):
                    self._query(epoch, "checkpoint", checkpoint_id=checkpoint_id, section=section)
            with mock.patch("research_core.owner_content_access.query_capture_descriptor_page", side_effect=forbidden):
                self._query(epoch, "checkpoint", checkpoint_id=checkpoint_id, section="transitive_owner_refs")
            with mock.patch("research_core.mission_executive._owner_closure", side_effect=forbidden):
                self._query(epoch, "checkpoint", checkpoint_id=checkpoint_id, section="pending_capture_locators")
        with self.store.direct_recovery_read_scope(), self.assertRaises(WorkspaceIntegrityError):
            self.store.read_continuation_checkpoint_sections(
                {**deep_thaw(checkpoint), "project_commit_no": int(checkpoint["project_commit_no"]) + 1},
                sections=("unresolved_pointers",),
            )
        with self.store.direct_recovery_read_scope(), self.assertRaises(WorkspaceIntegrityError):
            self.store.read_continuation_checkpoint_counts(
                {**deep_thaw(checkpoint), "project_commit_no": int(checkpoint["project_commit_no"]) + 1},
            )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "held read snapshot"):
            self.store.read_continuation_checkpoint_counts(checkpoint)
        strategy_ref = checkpoint["document"]["strategy_root"]
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            original = connection.execute("SELECT payload_json FROM strategy_revision WHERE object_id=? AND revision=?",
                (strategy_ref["identity"], strategy_ref["revision"])).fetchone()[0]
            connection.execute("UPDATE strategy_revision SET payload_json='{}' WHERE object_id=? AND revision=?",
                (strategy_ref["identity"], strategy_ref["revision"]))
            connection.commit()
        try:
            corrupted = self.interface.execute_semantic_operation(self._request(RETRIEVE, {
                "mode": "checkpoint", "purpose": "Keep selected-source corruption visible, never return a partial count.",
                "checkpoint_id": checkpoint_id, "section": "summary",
            }), executive_epoch_id=epoch, root_query_context=self.key)
        finally:
            with closing(sqlite3.connect(self.store.paths.database)) as connection:
                connection.execute("UPDATE strategy_revision SET payload_json=? WHERE object_id=? AND revision=?",
                    (original, strategy_ref["identity"], strategy_ref["revision"]))
                connection.commit()
        self.assertEqual(corrupted["status"], "unavailable", corrupted)
        return summary["items"][0]["counts"]

    def _exercise_migrated_owner_inventory(self, epoch):
        def branch(number, *, advanced=False, identity=None):
            payload = {"branch_id": f"branch:{identity or f'branch.inventory-query.{number}'}",
                       "question": "Which exact branch was selected at the first page?",
                       "leverage_fingerprint": f"inventory-query-{number}",
                       "target_hook": "Keep the original scientific selection while later work advances."}
            if identity is not None:
                # Advance the imported Branch without replacing its stable
                # identity fields with the new-Branch fixture's question.
                retained = self.store.read_branch_revision(
                    mission_id=self.interface._mission_id, branch_id=identity,
                )
                for field in ("question", "leverage_fingerprint", "target_hook"):
                    payload[field] = retained["payload"][field]
            if advanced:
                payload["revival_conditions"] = [{"condition": "Later revision must not replace the pinned original.", "owner_refs": []}]
            result = self._execute(RECORD_BRANCH, payload, executive_epoch_id=epoch)
            self.assertEqual(result["status"], "completed", result)

        branch(0)
        branch(1)
        with self.store.direct_recovery_read_scope():
            cut = int(self.store.read_root_retrieval_cut()["project_commit"])
            checkpoint = retrieval_module._checkpoint(self.interface)
            expected = list(retrieval_module._discovery(
                self.interface, {"kinds": ["branch"]},
                self.store.read_direct_recovery_facts(cut_project_commit=None), cut, checkpoint,
            ))
        forbidden = AssertionError("descriptor inventory loaded complete owners or recovery history")
        with (
            mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden),
            mock.patch.object(store_module, "_validated_journal_index", side_effect=forbidden),
            mock.patch.object(self.interface, "_read_recovery_owner_revision", side_effect=forbidden),
        ):
            page = self._query(epoch, "inventory", kinds=["branch"], page_size=1)
        self.assertIsNotNone(page["next_cursor"])
        observed = list(page["items"])
        original_cursor = page["next_cursor"]
        branch(1, advanced=True)
        branch("retained", advanced=True, identity="branch.recovery")
        branch(2)
        iterations = 0
        while page["next_cursor"] is not None:
            fresh = MissionInterface(store=self.store, cas=EvidenceCAS(self.store.paths),
                expected_mission_id=self.interface._mission_id, canonical_snapshot=self.canonical)
            with (
                mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden),
                mock.patch.object(fresh, "_read_recovery_owner_revision", side_effect=forbidden),
            ):
                page = self._query(epoch, "inventory", service=fresh, kinds=["branch"],
                    purpose="Continue exactly the earlier branch selection.", page_size=2, cursor=page["next_cursor"])
            observed.extend(page["items"])
            iterations += 1
            self.assertLess(iterations, 20)
        self.assertEqual(observed, expected)
        self.assertIn("branch:branch.inventory-query.1@1", {item["id"] for item in observed})
        self.assertIn("branch:branch.recovery@2", {item["id"] for item in observed})
        self.assertNotIn("branch:branch.inventory-query.2@1", {item["id"] for item in observed})
        changed_filter = self.interface.execute_semantic_operation(self._request(RETRIEVE, {
            "mode": "inventory", "purpose": "Cannot reuse a branch cursor for another source selection.",
            "kinds": ["candidate"], "page_size": 2, "cursor": original_cursor,
        }), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertNotEqual(changed_filter["status"], "completed")

        # A mixed collection still emits every selected owner before Capture
        # custody descriptors, including when its phase boundary is a page edge.
        expected_owners = self._query(epoch, "inventory", kinds=["branch"], page_size=100)["items"]
        expected_captures = self._query(epoch, "captures", page_size=100)["items"]
        mixed = self._query(epoch, "inventory", kinds=["branch", "capture"], page_size=1)
        mixed_items = list(mixed["items"])
        iterations = 0
        while mixed["next_cursor"] is not None:
            mixed = self._query(epoch, "inventory", kinds=["branch", "capture"], page_size=2,
                cursor=mixed["next_cursor"])
            mixed_items.extend(mixed["items"])
            iterations += 1
            self.assertLess(iterations, 20)
        self.assertEqual(mixed_items, [*expected_owners, *expected_captures])
        with mock.patch.object(self.store, "read_owner_content_inventory_page",
                               side_effect=WorkspaceIntegrityError("selected inventory binding changed")):
            failed = self.interface.execute_semantic_operation(self._request(RETRIEVE, {
                "mode": "inventory", "purpose": "Do not convert index corruption into an empty inventory.",
                "kinds": ["branch"],
            }), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(failed["status"], "unavailable", failed)

    def _exercise_migrated_capture_inventory_without_recovery_scan(self):
        from test_workspace_schema12_migration import Schema12MigrationTests
        import test_workspace_recovery as recovery_fixtures
        from research_core.workspace_recovery import import_portable_backup_to_staging, _remove_tree
        from research_core import owner_content_access as content_access
        from research_core.mission_evidence import RawCaptureArtifactInput, prepare_raw_capture, commit_raw_capture

        migration = Schema12MigrationTests(methodName="runTest")
        self.addCleanup(migration.doCleanups)
        source = migration._fixture(retained_root5=True)
        metadata = source.store.read_metadata()
        lease = source.store.claim_writer(owner="test.indexed-retained-capture",
            creation_basis="Retain one pre-migration output for exact retrieval.",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=source.authority_digest)
        try:
            # This head really predates index introduction. Advance it once in
            # root5, then again only after an indexed first page below; the
            # continued query must retain this migrated revision, not the new head.
            source.advance_live_branch(lease, source.epoch_id)
            # A real non-head root5 Strategy origin has no root6 per-row
            # commitment. Retain it through the ordinary migration/bootstrap;
            # a newly authored schema12 row would not expose this regression.
            strategy_id = store_module.TypedWorkspaceId(store_module.IdentityKind.STRATEGY, "strategy.recovery")
            inherited_argument = "Retained finite argument; the uniform extension remains unproved."
            for ordinal in range(2):
                head = source.store.get_head(strategy_id)
                self.assertIsNotNone(head)
                payload = deep_thaw(head.payload)
                payload["integrated_comparison"] = inherited_argument if ordinal == 0 else "Later root5 account preserves the earlier qualification."
                source.store.commit_strategy_revision(
                    executive_epoch_id=source.epoch_id, mission_id=source.mission_id,
                    strategy_id=strategy_id.value, payload=payload,
                    expected_head_revision=head.reference.revision,
                    expected_head_payload_digest=head.payload_digest, dependency_heads=None,
                    lease=lease, command_id=f"history.root5.strategy-{ordinal}", actor="test.indexed-retained-capture",
                    expected_canonical_authority_digest=source.authority_digest,
                )
                if ordinal == 0:
                    inherited_revision = head.reference.revision + 1
            retained = prepare_raw_capture(source.store, mission_id=source.mission_id,
                executive_epoch_id=source.epoch_id, capture_kind="output", observation_id="indexed-retained",
                assignment_id="child:indexed-retained", provenance={"kind": "capture_fixture"},
                completion={"lifecycle": "completed"}, artifacts=(RawCaptureArtifactInput(
                    role="text_result", logical_name="retained.txt", content_bytes=b"Retained pre-migration result.",
                    media_type="text/plain", encoding="utf-8"),))
            commit_raw_capture(source.store, cas=source.cas, record=retained,
                               lease=lease, actor="test.indexed-retained-capture")
        finally:
            source.release_writer(lease)
        # Select the current compact checkpoint format before index introduction.
        # This is a real root5 checkpoint committed by its ordinary Store owner,
        # not a fabricated pre-index flag on a schema12 fixture.
        prepare_checkpoint = recovery_fixtures.prepare_direct_continuation_checkpoint

        def compact_checkpoint(**arguments):
            arguments.pop("resolver")
            return prepare_checkpoint(**{**arguments, "schema_version": 2})

        with mock.patch.object(recovery_fixtures, "prepare_direct_continuation_checkpoint",
                               side_effect=compact_checkpoint):
            lease, first_checkpoint = source.complete_checkpoint_and_keep_writer()
        self.assertEqual(first_checkpoint.document["schema_version"], 2)
        self.assertEqual(source.store.read_metadata()["root_digest_version"], 5)
        source.release_writer(lease)
        root6 = migration._migrate(source.create_backup("capture-query-root5"),
                                   target=10, label="capture-query-root6")
        indexed = migration._migrate(root6, target=12, label="capture-query-indexed")
        release_root, release_sha = source.installed_release_fixture()
        target_parent = source.root / "research-staging" / "workspaces"
        target_parent.mkdir(parents=True)
        target = (target_parent / source.mission_id).resolve(strict=False)
        self.addCleanup(_remove_tree, target, owned_parent=target_parent, ignore_errors=True)
        imported = import_portable_backup_to_staging(
            backup_directory=indexed.path, target_root=target,
            installed_release_root=release_root, installed_release_sha=release_sha,
            mission_id=source.mission_id, expected_backup_id=indexed.manifest.backup_id,
            expected_manifest_sha256=indexed.manifest.manifest_sha256,
        )
        self.assertEqual(imported.status, "staging_imported_quiesced")
        self.interface = MissionInterface.open(target, expected_project_id=source.project_id,
            expected_mission_id=source.mission_id, canonical_snapshot=source.snapshot)
        self.store, self.cas, self.canonical = self.interface._store, EvidenceCAS(self.interface._store.paths), source.snapshot
        with self.store.direct_recovery_read_scope():
            self.assertEqual(self.store.read_root_retrieval_cut()["route"],
                             "migrated_root5_exhaustive_compatibility")
        old = self._start()
        old_root = self.goal_thread_id
        old_output = self._capture(old, "indexed-old-failed")
        self._fail(old)
        middle = self._successor("indexed-checkpoint")
        continuation = self._execute(RECORD_STRATEGY, {
            "mission_continuation": "continue",
            "integrated_comparison": "Retain the recovery fixture's open Candidate while testing Capture continuity.",
            "causal_inputs": [{
                "source": {"id": "candidate:candidate.recovery-closure", "revision": 1},
                "decision_consequence": "The inherited Candidate remains open; Capture discovery does not endorse it.",
            }],
            "reconsideration_conditions": [{
                "condition": "Reconsider when independent verification resolves the retained Candidate.",
                "owner_refs": [],
            }],
        }, executive_epoch_id=middle)
        self.assertEqual(continuation["status"], "completed", continuation)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=middle)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        active = self._successor("indexed-current")
        checkpoint_counts = self._exercise_selected_checkpoint_sections(active, checkpoint["result"]["checkpoint_id"])
        with self.store.direct_recovery_read_scope():
            pre_index = self.store.read_continuation_checkpoint(checkpoint_id=first_checkpoint.document["checkpoint_id"])
            self.assertEqual(self.store.read_observation_cut(
                cut_project_commit=int(pre_index["project_commit_no"]),
            )["route"], "owner_content_index_not_introduced_at_cut")
            old_sections = deep_thaw(self.store.materialize_continuation_checkpoint_sections(
                pre_index, recovery_facts=self.store.read_direct_recovery_facts(
                    cut_project_commit=int(pre_index["project_commit_no"])),
            ))
            with mock.patch.object(self.store, "materialize_continuation_checkpoint_sections",
                                   wraps=self.store.materialize_continuation_checkpoint_sections) as fallback:
                retained_sections = deep_thaw(self.store.read_continuation_checkpoint_sections(
                    pre_index, sections=tuple(old_sections),
                ))
                retained_counts = dict(self.store.read_continuation_checkpoint_counts(pre_index))
            self.assertEqual(retained_sections, old_sections)
            self.assertEqual(retained_counts, {field: len(value) for field, value in old_sections.items()})
            self.assertEqual(fallback.call_count, 2)
        self._exercise_migrated_owner_inventory(active)
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            inherited_origin = connection.execute(
                "SELECT project_commit_no, changed_head_rows_json FROM transition_journal "
                "WHERE command_id = 'history.root5.strategy-0'",
            ).fetchone()
        self.assertIsNotNone(inherited_origin)
        self.assertGreater(inherited_origin[0], 0)
        self.assertIsNone(inherited_origin[1])
        inherited_id = f"strategy:{strategy_id.value}@{inherited_revision}"
        original_origin = store_module._require_historical_typed_revision_origin

        def forbid_inherited_row_recovery(connection, **selection):
            if selection["object_id"] == strategy_id and int(selection["row"]["revision"]) == inherited_revision:
                raise AssertionError("Scientific Strategy history reconstructed migrated whole-row origin")
            return original_origin(connection, **selection)

        with mock.patch.object(self.store, "read_strategy_revision", side_effect=AssertionError("Scientific Strategy history used the generic reader")), \
             mock.patch.object(store_module, "_require_historical_typed_revision_origin", side_effect=forbid_inherited_row_recovery):
            inherited = self._query(active, "history_read", ids=[inherited_id], include_raw_bodies=False)
            self.assertEqual(inherited["items"][0]["id"], inherited_id)
            self.assertEqual(json.loads(inherited["items"][0]["readable_content"])["integrated_comparison"], inherited_argument)
            traversed = self._query(active, "history_traverse",
                                    ids=[f"strategy:{strategy_id.value}@{inherited_revision + 1}"],
                                    relationship_kinds=["revision_predecessor"])
            self.assertEqual([item["id"] for item in traversed["items"]], [inherited_id])
            self.assertEqual(json.loads(traversed["items"][0]["readable_content"])["integrated_comparison"], inherited_argument)
            self.assertEqual(traversed["coverage"]["omissions"], [])
            with self.store.direct_recovery_read_scope():
                source_document = self.interface._historical_authoritative_document(
                    inherited_id, project_commit_cut=inherited["project_commit_cut"],
                )
            self.assertEqual(source_document["integrated_comparison"], inherited_argument)
        expected = sorted([f"capture:{retained.capture_id}", old_output]
                          + [self._capture(active, f"indexed-current-{n}") for n in range(3)])
        self._capture(active, "indexed-assignment", kind="assignment")
        query = {"capture_kinds": ["output"], "pending_state": "current_pending", "view": "all", "query": "indexed-"}

        # The real migrated route, not a forced native flag: page work may read
        # selected sources but cannot reconstruct all journal/current Evidence.
        with ExitStack() as guards:
            guards.enter_context(mock.patch.object(self.store, "read_direct_recovery_facts",
                side_effect=AssertionError("Capture query reconstructed global facts")))
            guards.enter_context(mock.patch.object(retrieval_module, "_coverage",
                side_effect=AssertionError("Capture query scanned all Evidence coverage")))
            guards.enter_context(mock.patch.object(self.store, "read_raw_capture_artifact_bytes",
                side_effect=AssertionError("Capture descriptors loaded artifact bodies")))
            reads = guards.enter_context(mock.patch.object(content_access, "read_authenticated_capture_custody",
                wraps=content_access.read_authenticated_capture_custody))
            batches = guards.enter_context(mock.patch.object(store_module, "_validated_raw_capture_reads_from_connection",
                wraps=store_module._validated_raw_capture_reads_from_connection))
            first = self._query(active, "captures", page_size=1, **query)
            self.assertEqual([item["id"] for item in first["items"]], expected[:1])
            self.assertIsNotNone(first["next_cursor"])
            self.assertEqual(reads.call_count, 1)
            self.assertTrue(batches.call_args_list)
            self.assertTrue(all(tuple(call.kwargs["capture_ids"]) ==
                (expected[0].removeprefix("capture:"),) for call in batches.call_args_list))
            # Public captures uses its latest checkpoint. Exercise the Store's
            # explicit older-baseline behavior directly, not an unadmitted input.
            with self.store.direct_recovery_read_scope():
                older = self.store.read_owner_content_capture_page(
                    mission_id=source.mission_id,
                    source_project_commit=int(self.store.read_root_retrieval_cut()["project_commit"]),
                    checkpoint_project_commit=int(first_checkpoint.document["project_commit"]),
                    matches=lambda item: item["origin_epoch_id"] == old
                    and item["failed_interval_or_late_output"],
                )
            latest = self._query(active, "captures", epoch_ids=[old], view="failed_interval_or_late_output")
            self.assertEqual([item["id"] for item in older["items"]], [old_output])
            self.assertEqual(older["items"][0]["cut_relation"], "after_latest_checkpoint")
            self.assertEqual(latest["items"], [])
            with mock.patch.object(retrieval_module, "_NATIVE_EXAMINATION_QUANTUM", 1):
                partial = self._query(active, "captures", query="no-descriptor-contains-this", page_size=1)
            self.assertEqual(partial["items"], [])
            self.assertEqual(partial["completeness"], "page")
            self.assertIsNotNone(partial["next_cursor"])

        covered = self._execute(INTERPRET_MATERIAL, {
            "judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:indexed-covered",
            "captured_material_id": expected[-1], "artifact_ordinal": 0,
            "exact_scope": "Complete fixture artifact.", "coverage": "complete_artifact", "lifecycle": "active",
        }, executive_epoch_id=active)
        self.assertEqual(covered["status"], "completed", covered)
        late = self._capture(old, "indexed-late-after-page", root=old_root)
        continued = list(first["items"])
        page = first
        while page["next_cursor"] is not None:
            page = self._query(active, "captures", page_size=2,
                               purpose="Continue the same source selection.", cursor=page["next_cursor"], **query)
            continued.extend(page["items"])
        self.assertEqual([item["id"] for item in continued], expected)
        self.assertTrue(all(item["pending_state"] == "current_pending" for item in continued))
        refreshed = self._query(active, "captures", **query)
        self.assertIn(late, {item["id"] for item in refreshed["items"]})
        self.assertNotIn(expected[-1], {item["id"] for item in refreshed["items"]})

        covered_before_checkpoint = self._execute(INTERPRET_MATERIAL, {
            "judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:checkpoint-count-covered",
            "captured_material_id": old_output, "artifact_ordinal": 0,
            "exact_scope": "Complete pre-checkpoint fixture artifact.", "coverage": "complete_artifact", "lifecycle": "active",
        }, executive_epoch_id=active)
        self.assertEqual(covered_before_checkpoint["status"], "completed", covered_before_checkpoint)
        with mock.patch.object(self.store, "read_direct_recovery_facts",
                               side_effect=AssertionError("Historical checkpoint summary rebuilt recovery facts")):
            historical_summary = self._query(active, "checkpoint", section="summary",
                checkpoint_id=checkpoint["result"]["checkpoint_id"])
        self.assertEqual(historical_summary["items"][0]["counts"], checkpoint_counts)

        # A later terminal must not leak backwards into an earlier source cut.
        with self.store.direct_recovery_read_scope():
            cut = int(self.store.read_root_retrieval_cut()["project_commit"])
        self._fail(active)
        with self.store.direct_recovery_read_scope():
            historical = self.store.read_owner_content_capture_page(
                mission_id=source.mission_id, source_project_commit=cut,
                checkpoint_project_commit=None, matches=lambda item: item["origin_epoch_id"] == active,
            )
        self.assertTrue(historical["items"])
        self.assertTrue(all(item["origin_epoch_state"] == "epoch_not_terminal" for item in historical["items"]))
        with self.store.direct_recovery_read_scope(), mock.patch.object(content_access, "read_authenticated_capture_custody",
                side_effect=WorkspaceIntegrityError("selected Capture custody changed")):
            with self.assertRaisesRegex(WorkspaceIntegrityError, "custody changed"):
                self.store.read_owner_content_capture_page(
                    mission_id=source.mission_id, source_project_commit=cut,
                    checkpoint_project_commit=None, matches=lambda item: True,
                )
        real_index = content_access._index
        for defect in ("missing_descriptor", "wrong_identity"):
            def damaged_index(*args, **kwargs):
                index = real_index(*args, **kwargs)
                def postings(*stream_args, **stream_kwargs):
                    with closing(index.postings(*stream_args, **stream_kwargs)) as actual:
                        for ordinal, member in enumerate(actual):
                            if ordinal == 0:
                                metadata = dict(member.metadata)
                                if defect == "missing_descriptor":
                                    metadata.pop("capture_descriptor")
                                else:
                                    metadata["reference"] = {**metadata["reference"], "identity": "capture.wrong"}
                                member = replace(member, metadata=metadata)
                            yield member
                return SimpleNamespace(operation=index.operation, postings=postings,
                                       posting_at_or_before=index.posting_at_or_before)
            with self.subTest(defect=defect), self.store.direct_recovery_read_scope():
                latest_cut = int(self.store.read_root_retrieval_cut()["project_commit"])
                with mock.patch.object(content_access, "_index", side_effect=damaged_index), \
                        self.assertRaises(WorkspaceIntegrityError):
                    self.store.read_owner_content_capture_page(mission_id=source.mission_id,
                        source_project_commit=latest_cut, checkpoint_project_commit=None, matches=lambda item: True)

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
            result = self._query(epoch, "inventory", purpose=f"Continue the same sources, page {count}.", page_size=2, cursor=result["next_cursor"], service=fresh)
            observed.extend(result["items"])
            self.assertLess(count, 10)
        self.assertEqual(observed, expected)
        self.assertEqual(result["completeness"], "exhausted")
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        successor = self._successor("selected-checkpoint-sections")
        self._exercise_selected_checkpoint_sections(successor, checkpoint["result"]["checkpoint_id"])

    def test_checkpoint_summary_counts_without_section_or_capture_search_materialization(self):
        epoch = self._start()
        self._capture(epoch, "checkpoint-count-one")
        self._capture(epoch, "checkpoint-count-two")
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        successor = self._successor("checkpoint-counts")
        before = deep_thaw(self.store.read_metadata())
        counts = self._exercise_selected_checkpoint_sections(successor, checkpoint["result"]["checkpoint_id"])
        self.assertEqual(counts["pending_capture_locators"], 2)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    @unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                         "requires the exact staging-admitted native library")
    def test_native_checkpoint_summary_matches_authenticated_historical_sections(self):
        from test_native_store import NativeStoreColdOpenTests
        from research_core.operation_timing import capture_operation_timing
        from research_core import native_store_profile as native_profile
        from research_core import owner_content_access as access
        from research_core.native_store import NativeConnection

        epoch = self._start()
        captures = [self._capture(epoch, "native-summary-one"),
                    self._capture(epoch, "native-summary-two")]
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        checkpoint_id = checkpoint["result"]["checkpoint_id"]
        with self.store.direct_recovery_read_scope():
            persisted = self.store.read_continuation_checkpoint(checkpoint_id=checkpoint_id)
            sections = self.store.materialize_continuation_checkpoint_sections(
                persisted, recovery_facts=self.store.read_direct_recovery_facts(
                    cut_project_commit=int(persisted["project_commit_no"])),
            )
            expected = {field: len(value) for field, value in sections.items()}

        # Reuse the existing tiny real freeze/import/publication fixture. This
        # is a native runtime read test, not another bulk-construction campaign.
        native_fixture = NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(native_fixture.doCleanups)
        fixture = SimpleNamespace(store=self.store, temporary=self.temporary)
        if self.store.read_metadata()["current_writer_epoch"] is not None:
            fixture.lease = self.interface._writer_lease()
            native_fixture.quiesce(fixture)
        native_fixture.introduce(fixture)
        self.interface = MissionInterface.open(self.store.paths.root, expected_project_id="project.rh",
            expected_mission_id="mission.1", canonical_snapshot=self.canonical)
        self.store = self.interface._store
        successor = self._successor("native-checkpoint-summary")
        # The summary selects the old checkpoint, not the later inventory or
        # coverage state. Both are genuine native writes by the fixture owner.
        later = self._capture(successor, "native-summary-after-checkpoint")
        covered = self._execute(INTERPRET_MATERIAL, {
            "judgment": "reviewed_no_current_semantic_delta",
            "annotation_id": "capture-annotation:native-summary-later-coverage",
            "captured_material_id": captures[0], "artifact_ordinal": 0,
            "exact_scope": "Complete fixture artifact after the selected checkpoint.",
            "coverage": "complete_artifact", "lifecycle": "active",
        }, executive_epoch_id=successor)
        self.assertEqual(covered["status"], "completed", covered)
        before = deep_thaw(self.store.read_metadata())
        full_snapshot_proofs = []
        verify_witness = native_profile._verify_witness
        native_operations = []
        custody_events = []
        native_call = NativeConnection.call
        raw_batch = store_module._validated_raw_capture_reads_from_connection
        custody_read = access.read_authenticated_capture_custody

        def observe_full_witness(connection):
            scope = native_profile._DIRECT_READ_PROOFS.get()
            if scope is not None and scope.connection is connection:
                full_snapshot_proofs.append(connection)
            return verify_witness(connection)

        def observe_native(bridge, name, *arguments):
            if name == "rhx_read":
                native_operations.append(arguments[1]["op"])
            return native_call(bridge, name, *arguments)

        def observe_batch(connection, **selection):
            custody_events.append(("batch", tuple(selection["capture_ids"])))
            return raw_batch(connection, **selection)

        def observe_custody(connection, **selection):
            custody_events.append(("custody", selection["reference"]["identity"]))
            return custody_read(connection, **selection)

        with (
            capture_operation_timing() as timings,
            mock.patch.object(self.store, "read_continuation_checkpoint_sections", side_effect=AssertionError("unused sections")),
            mock.patch("research_core.owner_content_access.capture_source_projections", side_effect=AssertionError("unused search projections")),
            mock.patch.object(access, "owner_source_projection", side_effect=AssertionError("unused owner search projections")),
            mock.patch.object(access, "project_root_capture_fields", side_effect=AssertionError("unused descriptor rendering")),
            mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("summary loaded artifact bytes")),
            mock.patch.object(native_profile, "_verify_witness", side_effect=observe_full_witness),
            mock.patch.object(NativeConnection, "call", new=observe_native),
            mock.patch.object(store_module, "_validated_raw_capture_reads_from_connection", side_effect=observe_batch),
            mock.patch.object(access, "read_authenticated_capture_custody", side_effect=observe_custody),
            mock.patch.object(access, "current_inventory_posting_at_cut",
                wraps=access.current_inventory_posting_at_cut) as historical_occurrences,
        ):
            summary = self._query(successor, "checkpoint", checkpoint_id=checkpoint_id, section="summary")
        self.assertEqual(summary["items"][0]["counts"], expected)
        self.assertEqual(expected["pending_capture_locators"], 2)
        self.assertGreater(timings.snapshot()["native_read"]["calls"], 0)
        self.assertEqual(len(full_snapshot_proofs), 1)
        self.assertEqual(native_operations.count("json_values"), 1)
        # Batch unchanged current descriptors without repeatedly validating
        # temporal owner populations. A changed Capture still takes the exact
        # retained-occurrence route; this authenticates its historical body
        # separately rather than substituting today's covered descriptor.
        self.assertNotIn("inventory_at_cut", native_operations)
        historical_occurrences.assert_any_call(
            mock.ANY, project_id="project.rh", mission_id="mission.1",
            kind="capture", identity=captures[0].removeprefix("capture:"),
            cut=int(persisted["project_commit_no"]),
        )
        self.assertIn("posting_at_or_before", native_operations)
        self.assertIn("json_value", native_operations)
        selected_ids = {handle.removeprefix("capture:") for handle in captures}
        preload = next(index for index, (kind, ids) in enumerate(custody_events)
                       if kind == "batch" and set(ids) == selected_ids)
        self.assertLess(preload, next(index for index, event in enumerate(custody_events)
                                     if event[0] == "custody"))
        self.assertEqual({value for kind, value in custody_events if kind == "custody"}, selected_ids)
        self.assertNotIn(later.removeprefix("capture:"), selected_ids)
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)
        # A corrupt selected batch member cannot produce partial counts or
        # inherit a previous read snapshot's successful source proof.
        corrupted_id = captures[1].removeprefix("capture:")
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            original_name = connection.execute(
                "SELECT logical_name FROM raw_capture_artifact WHERE capture_id=? AND ordinal=0",
                (corrupted_id,),
            ).fetchone()[0]
            connection.execute(
                "UPDATE raw_capture_artifact SET logical_name='changed.txt' WHERE capture_id=? AND ordinal=0",
                (corrupted_id,),
            )
            connection.commit()
        try:
            corrupted = self.interface.execute_semantic_operation(self._request(RETRIEVE, {
                "mode": "checkpoint", "purpose": "Reject one corrupt selected member, not return partial counts.",
                "checkpoint_id": checkpoint_id, "section": "summary",
            }), executive_epoch_id=successor, root_query_context=self.key)
        finally:
            with closing(sqlite3.connect(self.store.paths.database)) as connection:
                connection.execute(
                    "UPDATE raw_capture_artifact SET logical_name=? WHERE capture_id=? AND ordinal=0",
                    (original_name, corrupted_id),
                )
                connection.commit()
        self.assertEqual(corrupted["status"], "unavailable", corrupted)

    def test_capture_custody_matches_projection_and_rejects_source_corruption(self):
        from research_core import owner_content_access as access
        from research_core.owner_content_projection import validate_capture_custody_metadata

        epoch = self._start()
        capture_id = self._capture(epoch, "custody-only").removeprefix("capture:")
        with self.store.direct_recovery_read_scope():
            connection = self.store._direct_recovery_read_connection.get()
            # Indexed custody hashes the stored payload, not the public read's
            # added created_at field. Derive the reference through its existing
            # projection owner so both readers receive the actual indexed shape.
            payload = store_module._validated_raw_capture_read_from_connection(
                connection, project_id="project.rh", capture_id=capture_id)
            origin_row = store_module._validated_raw_capture_origin_row_from_connection(
                connection, project_id="project.rh", capture_id=capture_id)
            capture = {**deep_thaw(payload["record"]), "artifacts": deep_thaw(payload["artifacts"])}
            source = next(source for source in access.capture_source_projections(
                project_id="project.rh", capture=capture, origin_commit=origin_row[1])
                if source.kind == "capture" and source.revision == 0)
            reference = source.reference
            previous = access.read_authenticated_source(connection, project_id="project.rh", reference=reference)
            with (
                mock.patch.object(access, "capture_source_projections", side_effect=AssertionError("unused search projection")),
                mock.patch.object(store_module, "_validated_raw_capture_origin_row_from_connection", side_effect=AssertionError("repeated emitted origin proof")),
            ):
                actual, origin = access.read_authenticated_capture_custody(connection, project_id="project.rh", reference=reference)
            self.assertEqual(deep_thaw(actual), deep_thaw(previous.document))
            self.assertEqual(origin, previous.origin_commit)
            with self.assertRaisesRegex(WorkspaceIntegrityError, "differs from exact custody"):
                access.read_authenticated_capture_custody(connection, project_id="project.rh",
                    reference={**reference, "payload_sha256": "0" * 64})
        # These are metadata validation examples, not fabricated Store custody.
        # Keep the incidental handle/reference failures formerly inherited from
        # search rendering as well as the closed shape and lineage checks.
        malformed = []
        for field, value in (("ordinal", True), ("role", ""), ("logical_name", ""), ("extra", "not-closed")):
            changed = deep_thaw(capture)
            changed["artifacts"][0][field] = value
            malformed.append(changed)
        malformed.extend([
            {**capture, "capture_id": ""}, {**capture, "native_lineage": {"wrong": "lineage"}},
            {**capture, "provenance": {"kind": "context", "identity": "bad", "revision": "not-an-int", "payload_sha256": "0" * 64}},
        ])
        for number, changed in enumerate(malformed):
            with self.subTest(malformed=number):
                with self.assertRaises(ValueError):
                    access.capture_source_projections(project_id="project.rh", capture=changed, origin_commit=origin)
                with self.assertRaises(ValueError):
                    validate_capture_custody_metadata(changed)
        # A fresh query must reauthenticate actual rows, not reuse the previous
        # read scope's full custody proof.
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute("UPDATE raw_capture_artifact SET logical_name='changed.txt' WHERE capture_id=?", (capture_id,))
            connection.commit()
        with self.store.direct_recovery_read_scope(), self.assertRaises(WorkspaceIntegrityError):
            access.read_authenticated_capture_custody(self.store._direct_recovery_read_connection.get(),
                project_id="project.rh", reference=reference)

    def test_history_numeric_revision_pages_keep_cut_without_checkpoint_replay(self):
        epoch = self._start()
        substantial_argument = "Qualified finite argument, not a uniform claim. " * 500
        for number in range(12):
            written = self._execute(RECORD_STRATEGY, {
                "mission_continuation": "continue", "integrated_comparison": (
                    substantial_argument if number == 11 else f"Scientific progression {number}."
                ),
                "reconsideration_conditions": [{"condition": "New mathematical evidence changes the plan."}],
            }, executive_epoch_id=epoch)
            self.assertEqual(written["status"], "completed", written)
        with mock.patch.object(self.store, "read_continuation_checkpoint", side_effect=AssertionError("history replayed checkpoint")), \
             mock.patch.object(self.interface, "_historical_item_from_record", side_effect=AssertionError("inventory materialized a scientific body")):
            first = self._query(epoch, "history_inventory", source_families=["strategies"], page_size=3)
        expected_revision = int(written["result"]["revision"])
        later = self._execute(RECORD_STRATEGY, {
            "mission_continuation": "continue", "integrated_comparison": "Later than the first-page cut.",
            "reconsideration_conditions": [{"condition": "Later evidence."}],
        }, executive_epoch_id=epoch)
        self.assertEqual(later["status"], "completed", later)
        items = list(first["items"])
        page = first
        with mock.patch.object(self.store, "read_continuation_checkpoint", side_effect=AssertionError("history replayed checkpoint")), \
             mock.patch.object(self.interface, "_historical_item_from_record", side_effect=AssertionError("inventory materialized a scientific body")):
            while page["next_cursor"] is not None:
                page = self._query(epoch, "history_inventory", source_families=["strategies"],
                                   revision_scope="retained_history", page_size=4,
                                   purpose="Understand the next part of the same Strategy progression.", cursor=page["next_cursor"])
                self.assertEqual(page["project_commit_cut"], first["project_commit_cut"])
                items.extend(page["items"])
        revisions = [int(item["id"].rsplit("@", 1)[1]) for item in items if item["id"].startswith("strategy:strategy.theta.1@")]
        self.assertEqual(revisions, list(range(1, expected_revision + 1)))
        for item in items:
            self.assertEqual(item["completeness"], "descriptor")
            descriptor = json.loads(item["readable_content"])
            self.assertEqual(descriptor["content_status"], "not_requested")
            self.assertEqual(descriptor["read_selection"]["ids"], [item["id"]])
            self.assertLessEqual(descriptor["origin_project_commit"], first["project_commit_cut"])
            self.assertNotIn("Qualified finite argument", item["readable_content"])
        with mock.patch.object(self.store, "read_strategy_revision", side_effect=AssertionError("scientific read requested whole-row provenance")):
            exact = self._query(epoch, "history_read", ids=["strategy:strategy.theta.1@2", f"strategy:strategy.theta.1@{expected_revision}"], include_raw_bodies=False)
            self.assertEqual(json.loads(exact["items"][0]["readable_content"])["integrated_comparison"], "Scientific progression 0.")
            self.assertEqual(json.loads(exact["items"][1]["readable_content"])["integrated_comparison"], substantial_argument)
            with self.store.direct_recovery_read_scope():
                beyond_cut = self.interface._historical_item_from_record(
                    {"source_family": "strategies", "identity": "strategy.theta.1", "revision": expected_revision + 1},
                    include_raw_body=False, scientific_projection=True, project_commit_cut=first["project_commit_cut"],
                )
            self.assertEqual(json.loads(beyond_cut["readable_content"])["status"], "unavailable")
        with mock.patch.object(self.store, "read_continuation_checkpoint", wraps=self.store.read_continuation_checkpoint) as checkpoint_read:
            self._query(epoch, "changes_since_checkpoint")
            checkpoint_read.assert_called_once()
        self._exercise_connected_scientific_progression(epoch)

    def _exercise_connected_scientific_progression(self, epoch):
        """A literal scientific oracle, not a second call to the reader under test.

        The fixture's finite claim, failed extrapolation and corrections are
        authored below before discovery. Store writers establish ordinary
        provenance; neither the index nor its projector generates expectations.
        This verifies delivery and distinctions, not mathematical/model judgment.
        """
        statements = (
            "Checked finite cases n=1,2,3 satisfy |R_n| ≤ nδ.",
            "The three finite cases survive; extrapolation to a uniform bound is unsupported.",
            "Case n=3 is withdrawn after a correction; only n=1,2 remain checked.",
        )
        scopes = ("The three named finite cases only.", "The same finite cases, not the uniform extension.",
                  "Only the two remaining finite cases.")
        limitations = (
            ["The constant depends on n.", "The endpoint boundary term remains unproved."],
            ["The nδ estimate cannot supply a constant independent of n.", "The endpoint boundary term remains unproved."],
            ["The third case is no longer supported.", "A uniform endpoint estimate remains open."],
        )
        non_inferences = ["No bound independent of n follows.", "No RH conclusion follows."]
        original_bytes = "Finite worksheet: n=1,2,3; δ>0.\nOnly these cases were checked. 😀"
        pending_text = {
            "progression-a": "Worker proposes an endpoint cancellation. It is not reviewed or proved.",
            "progression-b": "Worker flags the n-dependent constant; the uniform extension still needs an argument.",
            "progression-late": "Late failed-epoch output: try a new endpoint estimate; this is an unreviewed proposal.",
        }
        old_root = self.goal_thread_id

        def capture(name, text, *, origin_epoch=epoch, root=old_root):
            result = self.interface.capture_native_material_observation({
                "observationId": f"observation:{name}", "materialKind": "output", "content": text,
                "rootThreadId": root, "parentThreadId": root, "childThreadId": f"child:{name}",
            }, executive_epoch_id=origin_epoch)
            return str(result["material_id"])

        worksheet = capture("progression-worksheet", original_bytes)
        worksheet_id = worksheet.removeprefix("capture:")
        worksheet_handle = f"capture-artifact:{worksheet_id}#0"

        def publish(active, index, previous=None):
            record = prepare_evidence_meaning(
                authority=self.interface._direct_epoch_authority(active), evidence_id="evidence.progression-finite",
                statement=statements[index], exact_scope=scopes[index], strength="conditional", semantic_role="result",
                authority_basis="Fixture executive interpretation, not independent verification.",
                sources=(CaptureScope(worksheet_id, 0, "The complete finite worksheet; no uniform argument."),),
                limitations=limitations[index], non_inferences=non_inferences,
                expected_head_revision=None if previous is None else previous.revision,
                expected_head_payload_digest=None if previous is None else previous.payload_digest,
            )
            commit_evidence_meaning(self.store, record=record, lease=self.interface._writer_lease(),
                                    actor="connected-progression-fixture")
            self.assertEqual(record.revision, index + 1)
            return record

        comparisons = (
            "Retain the finite benchmark and investigate whether its n-dependent bound can be made uniform.",
            "Keep the finite benchmark, reject the unsupported extrapolation, and work on the missing endpoint estimate.",
            "Withdraw the third case, preserve the first two, and reassess the endpoint approach before using it.",
        )
        consequences = ("The finite benchmark is a starting point, not a uniform result.",
                        "The correction changes the next work; no repetition of the finite worksheet is needed.",
                        "A later correction narrows the retained finite support.")

        def strategy(active, index):
            result = self._execute(RECORD_STRATEGY, {
                "mission_continuation": "continue", "integrated_comparison": comparisons[index],
                "causal_inputs": [{"source": {"id": "evidence:evidence.progression-finite", "revision": index + 1},
                                   "decision_consequence": consequences[index]}],
                "context_treatment": ([] if index == 0 else [{
                    "context": {"id": "context:context.progression-frontier", "revision": index},
                    "treatment": "Use the independently retained qualifications to choose the next endpoint question.",
                }]),
                "reconsideration_conditions": [{"condition": "Reconsider if the exact missing endpoint estimate is proved."}],
            }, executive_epoch_id=active)
            self.assertEqual(result["status"], "completed", result)
            return int(result["result"]["revision"])

        first_evidence = publish(epoch, 0)
        first_strategy_revision = strategy(epoch, 0)
        branch = self._execute(RECORD_BRANCH, {
            "branch_id": "branch:branch.progression-endpoint", "question": "Can the endpoint estimate be made uniform?",
            "leverage_fingerprint": "connected-progression-endpoint", "target_hook": "Test the missing endpoint estimate.",
            "nonclaims": ["The finite benchmark does not answer this question."],
            "owner_refs": [{"id": "evidence:evidence.progression-finite", "revision": 1}],
        }, executive_epoch_id=epoch)
        self.assertEqual(branch["status"], "completed", branch)
        early_outputs = {name: capture(name, pending_text[name]) for name in ("progression-a", "progression-b")}
        self._fail(epoch)
        successor = self._successor("connected-progression-corrector")
        second_evidence = publish(successor, 1, first_evidence)
        def treatment(evidence, account):
            return {"question": "What remains after the extrapolation fails?", "account": account,
                "qualifications": ["The finite benchmark does not establish a uniform endpoint estimate."],
                "sources": [{"reference": {"kind": "evidence", "identity": evidence.evidence_id,
                    "revision": evidence.revision, "payload_sha256": evidence.payload_digest},
                    "selection": None, "roles": ["recognition"],
                    "why": "The exact corrected result motivates the remaining question, not its solution.", "dependency": None}]}

        context_document = {
            "schema_version": 3, "kind": "first_class_context", "project_id": "project.rh",
            "mission_id": "mission.1", "context_id": "context.progression-frontier",
            "purpose": "Preserve finite-versus-uniform understanding independently of Strategy.",
            "question": "What remains after the extrapolation fails?", "exposed_treatments": [],
            "treatments": {"endpoint": treatment(second_evidence, comparisons[1])},
            "known_omissions": ["No uniform endpoint estimate is established."],
            "restricted_uses": ["Do not treat the unreviewed worker proposals as accepted support."],
            "restrictions": ["Use only the declared finite domain."],
            "independence_treatment": {"method": "Direct comparison of exact retained source revisions."},
        }
        context = self._execute(RECORD_CONTEXT, {"mode": "scientific", "exposure_required": [], "updates": [{
            "context_id": "context:context.progression-frontier", "expected_head": None,
            "create": context_document, "patch": None,
        }]}, executive_epoch_id=successor)
        self.assertEqual(context["status"], "completed", context)
        second_strategy_revision = strategy(successor, 1)
        self.assertEqual(second_strategy_revision, first_strategy_revision + 1)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=successor)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        checkpoint_id = checkpoint["result"]["checkpoint_id"]
        active = self._successor("connected-progression-reader")
        history_page = self._query(active, "history_inventory", source_families=["strategies"], page_size=1)
        held_cut = history_page["project_commit_cut"]
        capture_selection = {"view": "all", "pending_state": "current_pending", "capture_kinds": ["output"],
                             "thread_ids": [f"child:{name}" for name in pending_text]}
        capture_page = self._query(active, "captures", page_size=1, **capture_selection)
        self.assertIsNotNone(history_page["next_cursor"])
        self.assertIsNotNone(capture_page["next_cursor"])

        # Change science, pending coverage and the old failed epoch after both
        # first pages. Continuation must not float to any of these new facts.
        third_evidence = publish(active, 2, second_evidence)
        context_later = self._execute(RECORD_CONTEXT, {"mode": "scientific", "exposure_required": [], "updates": [{
            "context_id": "context:context.progression-frontier",
            "expected_head": deep_thaw(context["result"]["context_references"][0]), "create": None,
            "patch": {"insert": {}, "replace": {"endpoint": treatment(third_evidence, comparisons[2])},
                "remove": [], "exposure_add": [], "exposure_remove": [],
                "metadata_replace": {"known_omissions": ["Case n=3 is withdrawn; no uniform endpoint estimate is established."]}},
        }]}, executive_epoch_id=active)
        self.assertEqual(context_later["status"], "completed", context_later)
        third_strategy_revision = strategy(active, 2)
        # Cover the output not returned on the first page, so the continued
        # query must actively recover its old pending state, not reuse a body.
        unconsumed = next(handle for handle in early_outputs.values() if handle != capture_page["items"][0]["id"])
        covered = self._execute(INTERPRET_MATERIAL, {
            "judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:progression-reviewed",
            "captured_material_id": unconsumed, "artifact_ordinal": 0,
            "exact_scope": "Complete proposal reviewed; no established result follows.",
            "coverage": "complete_artifact", "lifecycle": "active",
        }, executive_epoch_id=active)
        self.assertEqual(covered["status"], "completed", covered)
        late = capture("progression-late", pending_text["progression-late"])
        before_reads = deep_thaw(self.store.read_metadata())

        def finish(page, mode, selection):
            collected = list(page["items"])
            pages = 0
            while page["next_cursor"] is not None:
                fresh = MissionInterface(store=self.store, cas=EvidenceCAS(self.store.paths),
                    expected_mission_id="mission.1", canonical_snapshot=self.canonical)
                page = self._query(active, mode, service=fresh, page_size=3,
                    purpose="Continue the same selected scientific progression, not newer work.",
                    cursor=page["next_cursor"], **selection)
                if mode == "history_inventory":
                    self.assertEqual(page["project_commit_cut"], held_cut)
                collected.extend(page["items"])
                pages += 1
                self.assertLess(pages, 20)
            self.assertEqual(len(collected), len({item["id"] for item in collected}))
            return collected

        held_history = finish(history_page, "history_inventory", {"source_families": ["strategies"]})
        self.assertEqual([item["id"] for item in held_history],
                         [f"strategy:strategy.theta.1@{revision}" for revision in range(1, second_strategy_revision + 1)])
        retained_descriptor = json.loads(held_history[-1]["readable_content"])
        self.assertEqual(retained_descriptor["content_status"], "not_requested")
        selection = dict(retained_descriptor["read_selection"])
        selected_mode = selection.pop("mode")
        from_descriptor = self._query(active, selected_mode, **selection)
        self.assertEqual(json.loads(from_descriptor["items"][0]["readable_content"])["integrated_comparison"], comparisons[1])
        held_outputs = finish(capture_page, "captures", capture_selection)
        self.assertEqual({item["id"] for item in held_outputs}, set(early_outputs.values()))
        fresh_outputs = self._query(active, "captures", page_size=10, **capture_selection)["items"]
        self.assertEqual({item["id"] for item in fresh_outputs}, (set(early_outputs.values()) - {unconsumed}) | {late})
        for item in fresh_outputs:
            self.assertEqual(item["origin_epoch_id"], epoch)
            self.assertEqual(item["trust_class"], "custody_descriptor")
        late_descriptor = next(item for item in fresh_outputs if item["id"] == late)
        self.assertEqual(late_descriptor["late_classification"], "after_failed_terminal")
        self.assertEqual(late_descriptor["cut_relation"], "after_latest_checkpoint")

        # Expected argument and qualification fields are literals above, not
        # produced by semantic_owner_document or another retrieval invocation.
        evidence_ids = [f"evidence:evidence.progression-finite@{revision}" for revision in (1, 2, 3)]
        strategy_ids = [f"strategy:strategy.theta.1@{revision}"
                        for revision in (first_strategy_revision, second_strategy_revision, third_strategy_revision)]
        exact = self._query(active, "history_read", ids=[*evidence_ids, *strategy_ids,
            "context:context.progression-frontier@1", "context:context.progression-frontier@2"], include_raw_bodies=False)
        documents = {item["id"]: json.loads(item["readable_content"]) for item in exact["items"]}
        self.assertEqual([item["id"] for item in exact["items"]], [*evidence_ids, *strategy_ids,
            "context:context.progression-frontier@1", "context:context.progression-frontier@2"])
        self.assertEqual(exact["coverage"]["omissions"], [])
        for index, evidence_id in enumerate(evidence_ids):
            document = documents[evidence_id]
            self.assertEqual(document["subject"]["statement"], statements[index])
            self.assertEqual(document["exact_scope"], scopes[index])
            self.assertEqual(document["rigor"], "conditional")
            self.assertEqual(document["limitations"], limitations[index])
            self.assertEqual(document["non_inferences"], non_inferences)
            self.assertEqual(document["source_navigation"]["items"], [{"ordinal": 0, "handle": worksheet_handle,
                "exact_scope": {"description": "The complete finite worksheet; no uniform argument."}}])
            decision = documents[strategy_ids[index]]
            self.assertEqual(decision["integrated_comparison"], comparisons[index])
            self.assertEqual(decision["causal_inputs"], [{
                "source_ref": {"id": "evidence:evidence.progression-finite", "revision": index + 1},
                "decision_consequence": consequences[index],
            }])
        for revision, omission in ((1, context_document["known_omissions"]),
                                   (2, ["Case n=3 is withdrawn; no uniform endpoint estimate is established."])):
            document = documents[f"context:context.progression-frontier@{revision}"]
            self.assertEqual(document["known_omissions"], omission)
            self.assertEqual(document["restricted_uses"], context_document["restricted_uses"])
            self.assertEqual(document["treatments"]["endpoint"]["account"], comparisons[revision])
            self.assertEqual(document["treatments"]["endpoint"]["qualifications"],
                             ["The finite benchmark does not establish a uniform endpoint estimate."])
        followed = self._query(active, "history_traverse", ids=[strategy_ids[1]], relationship_kinds=["owner_reference"])
        followed_documents = {item["id"]: json.loads(item["readable_content"]) for item in followed["items"]}
        self.assertEqual(set(followed_documents), {evidence_ids[1], "context:context.progression-frontier@1"})
        self.assertEqual(followed_documents[evidence_ids[1]]["subject"]["statement"], statements[1])
        self.assertEqual(followed_documents["context:context.progression-frontier@1"]["known_omissions"],
                         ["No uniform endpoint estimate is established."])
        sources = self._query(active, "history_traverse", ids=[evidence_ids[1]], relationship_kinds=["capture_artifact"])
        self.assertEqual([item["id"] for item in sources["items"]], [worksheet_handle])
        self.assertEqual(json.loads(sources["items"][0]["readable_content"])["content_status"], "not_requested")
        raw = self._query(active, "read", ids=[worksheet_handle, late_descriptor["artifacts"][0]["handle"]])["items"]
        self.assertEqual([item["trust_class"] for item in raw], ["untrusted_raw_material", "untrusted_raw_material"])
        self.assertEqual([json.loads(item["readable_content"])["content"] for item in raw],
                         [original_bytes, pending_text["progression-late"]])

        # A later-created Branch sorts before its Evidence family. Its origin
        # and explicit edge, not list position, identify what it builds on.
        inventory = self._query(active, "history_inventory", source_families=["branches", "evidence"], page_size=100)
        by_id = {item["id"]: json.loads(item["readable_content"]) for item in inventory["items"]}
        ordered_ids = [item["id"] for item in inventory["items"]]
        self.assertEqual([identity for identity in ordered_ids if identity.startswith("evidence:")], evidence_ids)
        branch_id = "branch:branch.progression-endpoint@1"
        self.assertLess(ordered_ids.index(branch_id), ordered_ids.index(evidence_ids[0]))
        self.assertGreater(by_id[branch_id]["origin_project_commit"], by_id[evidence_ids[0]]["origin_project_commit"])
        self.assertTrue(any("not a cross-source event timeline" in limit for limit in inventory["coverage"]["limits"]))
        references = self._query(active, "history_traverse", ids=[branch_id], relationship_kinds=["owner_reference"])
        self.assertEqual({item["id"] for item in references["items"]}, {evidence_ids[0]})
        checkpoint_refs = self._query(active, "checkpoint", checkpoint_id=checkpoint_id, section="transitive_owner_refs")
        checkpoint_handles = {item["handle"] for item in checkpoint_refs["items"]}
        self.assertIn(evidence_ids[1], checkpoint_handles)
        self.assertIn("context:context.progression-frontier@1", checkpoint_handles)
        self.assertNotIn(evidence_ids[2], checkpoint_handles)
        self.assertNotIn("context:context.progression-frontier@2", checkpoint_handles)
        self.assertEqual(before_reads, deep_thaw(self.store.read_metadata()))

    def test_publication_result_without_receipt_reports_observed_cut_not_failure(self):
        epoch = self._start()
        # This exact selector has no purpose field; the general collection
        # helper supplies one and would exercise shape rejection, not lookup.
        response = self.interface.execute_semantic_operation(
            self._request(RETRIEVE, {"mode": "publication_result", "command_id": "publication:unobserved"}),
            executive_epoch_id=epoch, root_query_context=self.key,
        )
        self.assertEqual(response["status"], "completed", response)
        validate_semantic_result(RETRIEVE, response)
        result = deep_thaw(response["result"])
        self.assertEqual(result, {
            "mode": "publication_result", "command_id": "publication:unobserved",
            "state": "not_committed_at_observed_cut", "pending_status": "unknown",
            "observed_project_commit": self.store.read_metadata()["current_project_commit"],
        })

    def test_history_unknown_record_gap_keeps_next_page_and_readable_siblings(self):
        epoch = self._start()
        for number in range(2):
            written = self._execute(RECORD_STRATEGY, {
                "mission_continuation": "continue", "integrated_comparison": f"Known retained account {number}.",
                "reconsideration_conditions": [{"condition": "Relevant new mathematics."}],
            }, executive_epoch_id=epoch)
            self.assertEqual(written["status"], "completed", written)
        original = self.store.read_indexed_observation_owner

        def retained_format(**selection):
            # Inject only at the authenticated owner-reader boundary: origin and
            # index selection remain real; this is not a corrupted-Store test.
            indexed = deep_thaw(original(**selection))
            if indexed is not None and selection["kind"] == "strategy" and selection["revision"] == 2:
                owner = indexed["owner"]
                owner["document"] = {"strategy_id": owner["reference"]["identity"], "mission_id": "mission.1", "unsupported_retained_format": True}
                owner["reference"]["payload_sha256"] = hashlib.sha256(canonical_json_bytes(owner["document"])).hexdigest()
            return indexed

        with mock.patch.object(self.store, "read_indexed_observation_owner", side_effect=retained_format), \
             mock.patch.object(self.store, "read_strategy_revision", side_effect=AssertionError("scientific read requested whole-row provenance")):
            first = self._query(epoch, "history_inventory", source_families=["strategies"], page_size=2)
            self.assertEqual([item["id"] for item in first["items"]], ["strategy:strategy.theta.1@1", "strategy:strategy.theta.1@2"])
            self.assertTrue(all(item["completeness"] == "descriptor" for item in first["items"]))
            self.assertEqual(first["coverage"]["omissions"], [])
            next_page = self._query(epoch, "history_inventory", source_families=["strategies"], page_size=1, cursor=first["next_cursor"])
            requested = ["strategy:strategy.theta.1@1", "strategy:strategy.absent@1",
                         "strategy:strategy.theta.1@2", "strategy:strategy.theta.1@3"]
            read = self._query(epoch, "history_read", ids=requested, include_raw_bodies=False)
        self.assertEqual([item["id"] for item in next_page["items"]], ["strategy:strategy.theta.1@3"])
        self.assertEqual(next_page["items"][0]["completeness"], "descriptor")
        self.assertIsNone(next_page["next_cursor"])
        self.assertEqual([item["id"] for item in read["items"]], requested)
        self.assertEqual([item["completeness"] for item in read["items"]], ["complete", "descriptor", "descriptor", "complete"])
        self.assertEqual(json.loads(read["items"][1]["readable_content"])["status"], "unavailable")
        self.assertEqual(json.loads(read["items"][2]["readable_content"])["status"], "retained_format_unavailable")
        self.assertEqual(len(read["coverage"]["omissions"]), 2)
        original_lookup = self.store.read_retained_history_record
        def missing_predecessor(**selection):
            if selection["source_family"] == "strategies" and selection["revision"] == 2:
                return None
            return original_lookup(**selection)
        with mock.patch.object(self.store, "read_retained_history_record", side_effect=missing_predecessor), \
             mock.patch.object(self.store, "read_strategy_revision", side_effect=AssertionError("traversal requested whole-row provenance")):
            traversed = self._query(epoch, "history_traverse", ids=["strategy:strategy.theta.1@3"],
                                    relationship_kinds=["revision_predecessor"])
        self.assertEqual([item["id"] for item in traversed["items"]], ["strategy:strategy.theta.1@2"])
        self.assertEqual(traversed["items"][0]["completeness"], "descriptor")
        self.assertEqual(traversed["items"][0]["edge_provenance"][0]["source_id"], "strategy:strategy.theta.1@3")
        self.assertEqual(len(traversed["coverage"]["omissions"]), 1)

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

    def test_sparse_indexed_search_avoids_owner_scan_and_preserves_fixed_cut(self):
        epoch = self._start()
        lease = self.interface._writer_lease()
        authority_digest = str(
            self.store.read_metadata()["canonical_authority_digest"]
        )
        self.assertEqual(retrieval_module._NATIVE_EXAMINATION_QUANTUM, 256)
        # Sparse results must seek indexed candidates, not consume one empty
        # page per former owner-examination quantum.
        for number in range(retrieval_module._NATIVE_EXAMINATION_QUANTUM):
            branch_id = f"branch.sparse.{number:04d}"
            outcome = self.store.commit_branch_revision(
                executive_epoch_id=epoch,
                mission_id="mission.1",
                branch_id=branch_id,
                payload={
                    "branch_id": branch_id,
                    "mission_id": "mission.1",
                    "question": (
                        "sparse-page-needle"
                        if number
                        >= retrieval_module._NATIVE_EXAMINATION_QUANTUM - 2
                        else f"nonmatching sparse owner {number:04d}"
                    ),
                },
                expected_head_revision=None,
                expected_head_payload_digest=None,
                lease=lease,
                command_id=f"sparse-search.branch.{number:04d}",
                actor="coordinating-codex",
                expected_canonical_authority_digest=authority_digest,
            )
            self.assertEqual(len(outcome.changed_heads), 1)
        expected_ids = [f"branch:branch.sparse.{number:04d}@1" for number in
                        range(retrieval_module._NATIVE_EXAMINATION_QUANTUM - 2,
                              retrieval_module._NATIVE_EXAMINATION_QUANTUM)]

        observed = []
        with mock.patch.object(
            self.store,
            "read_root_owner_page",
            wraps=self.store.read_root_owner_page,
        ) as owner_reads:
            page = self._query(
                epoch,
                "search",
                query="sparse-page-needle",
                kinds=["branch"],
                page_size=1,
            )
        self.assertEqual(owner_reads.call_count, 0)
        self.assertEqual([item["id"] for item in page["items"]], expected_ids[:1])
        self.assertEqual(page["state"], "present")
        self.assertEqual(page["completeness"], "page")
        self.assertIsNotNone(page["next_cursor"])

        post_cut_id = "branch.sparse.post-cut"
        self.store.commit_branch_revision(
            executive_epoch_id=epoch,
            mission_id="mission.1",
            branch_id=post_cut_id,
            payload={
                "branch_id": post_cut_id,
                "mission_id": "mission.1",
                "question": "sparse-page-needle after the fixed cut",
            },
            expected_head_revision=None,
            expected_head_payload_digest=None,
            lease=lease,
            command_id="sparse-search.branch.post-cut",
            actor="coordinating-codex",
            expected_canonical_authority_digest=authority_digest,
        )

        while True:
            observed.extend(item["id"] for item in page["items"])
            if page["next_cursor"] is None:
                break
            fresh = MissionInterface(
                store=self.store,
                cas=EvidenceCAS(self.store.paths),
                expected_mission_id="mission.1",
                canonical_snapshot=self.canonical,
            )
            with mock.patch.object(
                self.store,
                "read_root_owner_page",
                wraps=self.store.read_root_owner_page,
            ) as owner_reads:
                page = self._query(
                    epoch,
                    "search",
                    query="sparse-page-needle",
                    kinds=["branch"],
                    page_size=1,
                    cursor=page["next_cursor"],
                    service=fresh,
                )
            self.assertEqual(owner_reads.call_count, 0)
        self.assertEqual(observed, expected_ids)
        self.assertNotIn(f"branch:{post_cut_id}@1", observed)

        refreshed = []
        cursor = None
        while True:
            fresh = MissionInterface(
                store=self.store,
                cas=EvidenceCAS(self.store.paths),
                expected_mission_id="mission.1",
                canonical_snapshot=self.canonical,
            )
            selection = {
                "query": "sparse-page-needle",
                "kinds": ["branch"],
                "page_size": 1,
            }
            if cursor is not None:
                selection["cursor"] = cursor
            page = self._query(
                epoch,
                "search",
                service=fresh,
                **selection,
            )
            refreshed.extend(item["id"] for item in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(refreshed, expected_ids + [f"branch:{post_cut_id}@1"])

    def test_shared_native_examination_quantum_counts_filtered_candidates(self):
        first_epoch = self._start()
        strategy = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": "Establish the sparse-mode checkpoint cut.",
                "reconsideration_conditions": [
                    {"condition": "Reconsider only on exact later evidence."}
                ],
            },
            executive_epoch_id=first_epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=first_epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        checkpoint_id = str(checkpoint["result"]["checkpoint_id"])
        epoch = self._successor("shared-native-examination-quantum")
        for number in range(3):
            recorded = self._execute(
                RECORD_BRANCH,
                {
                    "branch_id": f"branch:branch.filtered-quantum.{number}",
                    "question": f"Filtered examination fixture {number}.",
                    "leverage_fingerprint": f"filtered-quantum-{number}",
                    "target_hook": "Remain outside the selected relation.",
                },
                executive_epoch_id=epoch,
            )
            self.assertEqual(recorded["status"], "completed", recorded)
            self._capture(epoch, f"filtered-quantum-{number}")
        candidate = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": "candidate:candidate.filtered-quantum",
                "proposal_kind": "lemma",
                "exact_statement": "Three exact hooks exercise a filtered page quantum.",
                "standing": {
                    "status": "open",
                    "basis": "Bound the shared native collector.",
                },
                "obligations": [
                    f"filtered-hook-{number}" for number in range(3)
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(candidate["status"], "completed", candidate)

        cases = (
            (
                "changes_since_checkpoint",
                {
                    "checkpoint_id": checkpoint_id,
                    "kinds": ["branch"],
                    "relations": ["advanced"],
                },
            ),
            (
                "hooks",
                {
                    "query": "never-matching-hook-query",
                    "owner_kinds": ["candidate"],
                    "hook_classes": ["unresolved"],
                },
            ),
            (
                "captures",
                {"pending_state": "fully_covered"},
            ),
        )
        with mock.patch.object(
            retrieval_module, "_NATIVE_EXAMINATION_QUANTUM", 2
        ):
            for mode, selection in cases:
                with self.subTest(mode=mode):
                    page = self._query(
                        epoch,
                        mode,
                        page_size=1,
                        **selection,
                    )
                    self.assertEqual(page["items"], [])
                    self.assertEqual(page["state"], "none")
                    self.assertEqual(page["completeness"], "page")
                    self.assertIsNotNone(page["next_cursor"])
                    pages = 1
                    while page["next_cursor"] is not None:
                        fresh = MissionInterface(
                            store=self.store,
                            cas=EvidenceCAS(self.store.paths),
                            expected_mission_id="mission.1",
                            canonical_snapshot=self.canonical,
                        )
                        page = self._query(
                            epoch,
                            mode,
                            page_size=1,
                            cursor=page["next_cursor"],
                            service=fresh,
                            **selection,
                        )
                        self.assertEqual(page["items"], [])
                        pages += 1
                    self.assertLess(pages, 20)
                    self.assertEqual(page["completeness"], "exhausted")
                    self.assertEqual(page["state"], "none")
                    self.assertIsNone(page["next_cursor"])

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

    def test_changes_cursor_pins_new_owner_revisions_across_matching_later_writes(self):
        first_epoch = self._start()
        strategy = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": (
                    "Establish the exact pre-change continuation boundary."
                ),
                "reconsideration_conditions": [
                    {"condition": "Reconsider only on exact later evidence."}
                ],
            },
            executive_epoch_id=first_epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=first_epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        baseline = str(checkpoint["result"]["checkpoint_id"])
        epoch = self._successor("changes-fixed-cut")
        branch_ids = []
        for number in range(3):
            branch_id = f"branch:branch.changes-fixed-cut.{number}"
            recorded = self._execute(
                RECORD_BRANCH,
                {
                    "branch_id": branch_id,
                    "question": f"Which fixed-cut change is number {number}?",
                    "leverage_fingerprint": f"changes-fixed-cut-{number}",
                    "target_hook": "Exercise exact changes seek continuation.",
                },
                executive_epoch_id=epoch,
            )
            self.assertEqual(recorded["status"], "completed", recorded)
            branch_ids.append(branch_id)

        selection = {
            "checkpoint_id": baseline,
            "kinds": ["branch"],
            "relations": ["new"],
        }
        expected = self._query(
            epoch,
            "changes_since_checkpoint",
            page_size=100,
            **selection,
        )["items"]
        page = self._query(
            epoch,
            "changes_since_checkpoint",
            page_size=1,
            **selection,
        )
        observed = list(page["items"])
        self.assertIsNotNone(page["next_cursor"])

        advanced = self._execute(
            RECORD_BRANCH,
            {
                "branch_id": branch_ids[1],
                "question": "Which fixed-cut change is number 1?",
                "leverage_fingerprint": "changes-fixed-cut-1",
                "target_hook": "Exercise exact changes seek continuation.",
                "revival_conditions": [
                    {
                        "condition": "Remain outside the already issued cursor cut.",
                        "owner_refs": [],
                    }
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(advanced["status"], "completed", advanced)
        added = self._execute(
            RECORD_BRANCH,
            {
                "branch_id": "branch:branch.changes-fixed-cut.after",
                "question": "Which matching owner was added after the cursor cut?",
                "leverage_fingerprint": "changes-fixed-cut-after",
                "target_hook": "Remain outside the already issued cursor horizon.",
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(added["status"], "completed", added)

        continued_handles = []
        while page["next_cursor"] is not None:
            fresh = MissionInterface(
                store=self.store,
                cas=EvidenceCAS(self.store.paths),
                expected_mission_id="mission.1",
                canonical_snapshot=self.canonical,
            )
            page = self._query(
                epoch,
                "changes_since_checkpoint",
                page_size=1,
                cursor=page["next_cursor"],
                service=fresh,
                **selection,
            )
            observed.extend(page["items"])
            continued_handles.extend(
                item["current_handle"] for item in page["items"]
            )
        self.assertEqual(observed, expected)
        self.assertIn(
            "branch:branch.changes-fixed-cut.1@1",
            continued_handles,
        )
        self.assertNotIn(
            "branch:branch.changes-fixed-cut.1@2",
            continued_handles,
        )

        current = self._query(
            epoch,
            "changes_since_checkpoint",
            page_size=100,
            **selection,
        )["items"]
        self.assertEqual(len(current), len(expected) + 1)
        self.assertIn(
            "branch:branch.changes-fixed-cut.1@2",
            {item["current_handle"] for item in current},
        )
        self.assertIn(
            "branch:branch.changes-fixed-cut.after@1",
            {item["current_handle"] for item in current},
        )

    def test_scope_tamper_filter_page_size_key_and_authority_changes_reject_without_writes(self):
        epoch = self._start()
        hook_fixture = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": "candidate:candidate.cursor-tamper-hooks",
                "proposal_kind": "lemma",
                "exact_statement": "Two authored obligations force a hook continuation.",
                "standing": {
                    "status": "open",
                    "basis": "Exercise closed, MAC-protected hook cursor fields.",
                },
                "obligations": ["cursor-hook-one", "cursor-hook-two"],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(hook_fixture["status"], "completed", hook_fixture)
        first = self._query(epoch, "inventory", page_size=1)
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        decoded = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        decoded["cut"] -= 1
        tampered = base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip("=")

        def tamper_native_position(source_cursor: str, *, field: str) -> str:
            outer = json.loads(
                base64.urlsafe_b64decode(
                    source_cursor + "=" * (-len(source_cursor) % 4)
                )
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
            elif field == "horizon":
                position["horizon"]["candidate"] += 1
            elif field == "hook_root":
                position["seek"]["hook_after"]["descriptor"]["root_digest"] = (
                    "0" * 64
                )
            elif field == "hook_owner_reference":
                position["seek"]["hook_after"]["descriptor"][
                    "owner_reference"
                ]["payload_sha256"] = "0" * 64
            elif field == "hook_origin":
                position["seek"]["hook_after"]["descriptor"][
                    "origin_project_commit"
                ] += 1
            elif field == "hook_count":
                position["seek"]["hook_after"]["descriptor"][
                    "entry_count"
                ] += 1
            elif field == "hook_field_count":
                counts = position["seek"]["hook_after"]["descriptor"][
                    "field_counts"
                ]
                counts[next(iter(sorted(counts)))] += 1
            elif field == "strategy_root":
                position["seek"]["strategy"]["connection_index"][
                    "root_digest"
                ] = "0" * 64
            elif field == "strategy_origin":
                position["seek"]["strategy"]["connection_index"][
                    "origin_project_commit"
                ] += 1
            else:
                raise AssertionError(field)
            document["position"] = canonical_json_bytes(position).decode("utf-8")
            altered_opaque = base64.urlsafe_b64encode(
                canonical_json_bytes(document) + tag
            ).decode("ascii").rstrip("=")
            outer["token"] = altered_opaque
            return base64.urlsafe_b64encode(
                canonical_json_bytes(outer)
            ).decode("ascii").rstrip("=")

        tampered_last_key = tamper_native_position(cursor, field="last_key")
        tampered_horizon = tamper_native_position(cursor, field="horizon")
        before = deep_thaw(self.store.read_metadata())
        for altered, key in [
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

        search = self._query(epoch, "search", query="theta", page_size=1)
        self.assertIsNotNone(search["next_cursor"])
        changed_query = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "search",
                    "purpose": "Deliberate test selection.",
                    "query": "changed-query",
                    "page_size": 1,
                    "cursor": search["next_cursor"],
                },
            ),
            executive_epoch_id=epoch,
            root_query_context=self.key,
        )
        self.assertEqual(changed_query["status"], "rejected", changed_query)
        self.assertEqual(
            changed_query["error"]["code"], "mission_retrieval_cursor_invalid"
        )

        hook = self._query(epoch, "hooks", page_size=1)
        self.assertIsNotNone(hook["next_cursor"])
        hook_cursor = str(hook["next_cursor"])
        for field in (
            "hook_root",
            "hook_owner_reference",
            "hook_origin",
            "hook_count",
            "hook_field_count",
            "strategy_root",
            "strategy_origin",
        ):
            altered_cursor = tamper_native_position(hook_cursor, field=field)
            rejected = self.interface.execute_semantic_operation(
                self._request(
                    RETRIEVE,
                    {
                        "mode": "hooks",
                        "purpose": "Deliberate test selection.",
                        "page_size": 1,
                        "cursor": altered_cursor,
                    },
                ),
                executive_epoch_id=epoch,
                root_query_context=self.key,
            )
            self.assertEqual(rejected["status"], "rejected", (field, rejected))
            self.assertEqual(
                rejected["error"]["code"], "mission_retrieval_cursor_invalid"
            )
        changed_relation = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "hooks",
                    "purpose": "Deliberate test selection.",
                    "page_size": 1,
                    "strategy_relation": "not_directly_referenced",
                    "cursor": hook_cursor,
                },
            ),
            executive_epoch_id=epoch,
            root_query_context=self.key,
        )
        self.assertEqual(changed_relation["status"], "rejected", changed_relation)
        self.assertEqual(
            changed_relation["error"]["code"], "mission_retrieval_cursor_invalid"
        )
        with mock.patch.object(self.interface, "_direct_epoch_authority", return_value=None):
            denied = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Deliberate test selection.", "page_size": 1, "cursor": cursor}), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(denied["status"], "rejected", denied)
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_search_indexes_metadata_and_exact_child_lineage_not_raw_content(self):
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

    def test_root_search_reuses_selected_strings_without_weakening_owner_read(self):
        epoch = self._start()
        with (
            mock.patch.object(retrieval_module, "_search_fields", side_effect=AssertionError("duplicate root rendering")),
            mock.patch("research_core.owner_content_access.project_root_owner_fields", side_effect=AssertionError("full root variant")),
            mock.patch("research_core.owner_content_access.project_delegated_owner_fields", side_effect=AssertionError("full delegated variant")),
            mock.patch.object(self.interface, "_read_recovery_owner_revision", wraps=self.interface._read_recovery_owner_revision) as owners,
        ):
            result = self._query(epoch, "search", query="theta", kinds=["branch"], fields=["id", "title"])
        self.assertTrue(result["items"])
        self.assertEqual(owners.call_count, len(result["items"]))

    def test_index_unavailable_is_not_a_partial_default_search_or_scan_fallback(self):
        epoch = self._start()
        before = deep_thaw(self.store.read_metadata())
        with (
            mock.patch.object(self.store, "read_owner_content_search_page",
                              side_effect=store_module.OwnerContentIndexUnavailableError("explicit index introduction required")) as indexed,
            mock.patch.object(self.store, "read_root_owner_page", side_effect=AssertionError("owner scan fallback")),
            mock.patch.object(self.store, "read_root_capture_page", side_effect=AssertionError("capture scan fallback")),
            mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=AssertionError("historical fallback")),
        ):
            response = self.interface.execute_semantic_operation(
                self._request(RETRIEVE, {"mode": "search", "purpose": "Default complete route", "query": "theta"}),
                executive_epoch_id=epoch, root_query_context=self.key,
            )
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"]["code"], "mission_operation_unavailable")
        self.assertIsNone(response["result"])
        validate_semantic_result(RETRIEVE, response)
        self.assertEqual(set(indexed.call_args.kwargs["kinds"]), {
            "mission", "strategy", "branch", "candidate", "context", "evidence",
            "session", "capture", "capture-annotation",
        })
        self.assertEqual(set(indexed.call_args.kwargs["fields"]), {"id", "title", "content"})
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_mathematical_absent_query_does_not_prepare_irrelevant_capture_history(self):
        epoch = self._start()
        for number in range(32):
            self._capture(epoch, f"unrelated-search-custody-{number}")
        with (
            mock.patch.object(self.store, "read_root_owner_page", side_effect=AssertionError("owner population scan")),
            mock.patch.object(self.store, "read_root_capture_page", side_effect=AssertionError("irrelevant capture scan")),
            mock.patch.object(self.interface, "_read_recovery_owner_revision", wraps=self.interface._read_recovery_owner_revision) as owners,
        ):
            result = self._query(epoch, "search", query="no-such-mathematical-consumer-needle",
                                 kinds=["branch", "candidate", "evidence", "context", "strategy"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["completeness"], "exhausted")
        self.assertEqual(owners.call_count, 0)

    def test_indexed_cursor_preserves_source_cut_while_serving_root_advances(self):
        epoch = self._start()
        selection = {"query": "theta", "kinds": ["branch", "strategy"], "page_size": 1}
        expected = self._query(epoch, "search", **{**selection, "page_size": 25})["items"]
        original = self.store.read_owner_content_search_page
        batches = []

        def observed_batch(**kwargs):
            batch = deep_thaw(original(**kwargs))
            batches.append(batch)
            return batch

        with mock.patch.object(self.store, "read_owner_content_search_page", side_effect=observed_batch):
            first = self._query(epoch, "search", **selection)
            self.assertIsNotNone(first["next_cursor"])
            # Issue the prior authenticated position shape through the real
            # outer cursor owner, as an in-flight pre-conversion caller would.
            with mock.patch.object(retrieval_module, "_index_binding", side_effect=lambda batch: {
                "descriptor_authentication_commit": batch["descriptor_authentication_commit"],
                "owner_content_index": deep_thaw(batch["owner_content_index"]),
            }):
                legacy_first = self._query(epoch, "search", **selection)
            self.assertIsNotNone(legacy_first["next_cursor"])
            changed = self._execute(
                RECORD_STRATEGY,
                {"mission_continuation": "continue",
                 "integrated_comparison": "Later Strategy must not replace the cursor's exact revision.",
                 "reconsideration_conditions": [{"condition": "Only later exact evidence changes this decision."}]},
                executive_epoch_id=epoch,
            )
            self.assertEqual(changed["status"], "completed", changed)
            future = self._execute(
                RECORD_BRANCH,
                {"branch_id": "branch:branch.theta.after-cut",
                 "question": "theta source created after the first page",
                 "leverage_fingerprint": "theta-after-cursor-cut",
                 "target_hook": "Must not splice into a fixed historical search."},
                executive_epoch_id=epoch,
            )
            self.assertEqual(future["status"], "completed", future)
            with closing(sqlite3.connect(self.store.paths.database)) as connection:
                self.assertIsNone(connection.execute(
                    "SELECT 1 FROM owner_content_index_node WHERE node_digest = ?",
                    (batches[0]["owner_content_index"]["root"]["digest"],),
                ).fetchone(), "the old physical serving root must actually be reclaimed")
            for first_page in (first, legacy_first):
                observed = list(first_page["items"])
                page = first_page
                while page["next_cursor"] is not None:
                    page = self._query(epoch, "search", **selection, cursor=page["next_cursor"])
                    observed.extend(page["items"])
                self.assertEqual(observed, expected)

        self.assertEqual(batches[0]["source_project_commit"], batches[-1]["source_project_commit"])
        self.assertGreater(batches[-1]["descriptor_authentication_commit"],
                           batches[0]["descriptor_authentication_commit"])
        self.assertNotEqual(batches[-1]["owner_content_index"]["root"],
                            batches[0]["owner_content_index"]["root"])
        # The caller/query MAC still matters, and logical index interpretation
        # remains fixed even though no obsolete physical graph is retained.
        for changed_field in ("source_project_commit", "projection_profile_digest"):
            def changed_binding(**kwargs):
                batch = deep_thaw(original(**kwargs))
                if changed_field == "source_project_commit":
                    batch[changed_field] += 1
                else:
                    batch["owner_content_index"][changed_field] = "0" * 64
                return batch

            with self.subTest(binding=changed_field), mock.patch.object(
                    self.store, "read_owner_content_search_page", side_effect=changed_binding):
                rejected = self.interface.execute_semantic_operation(
                    self._request(RETRIEVE, {"mode": "search", "purpose": "Deliberate test selection.",
                                             **selection, "cursor": first["next_cursor"]}),
                    executive_epoch_id=epoch, root_query_context=self.key,
                )
            self.assertEqual(rejected["status"], "rejected", rejected)
            self.assertEqual(rejected["error"]["code"], "mission_retrieval_cursor_invalid")

    def test_exact_read_outcomes_preserve_order_and_local_unavailability(self):
        epoch, _, _, capture = self._prepare_exact_retrieval_fixture()
        evidence = self._source_evidence(epoch, "evidence.followup-unavailable", sources=(
            CaptureScope(capture.capture_id, 0, "The selected follow-up artifact."),
        ))
        artifact = f"capture-artifact:{capture.capture_id}#0"
        original = self.store.read_raw_capture_artifact_bytes
        def selected_unavailable(**kwargs):
            if kwargs["artifact_ordinal"] == 0:
                raise RawCaptureArtifactUnavailableError(capture_id=capture.capture_id, artifact_ordinal=0, disposition="quarantined")
            return original(**kwargs)
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=selected_unavailable):
            result = self._query(epoch, "read", ids=["mission:mission.1", artifact, "branch:absent", f"capture-artifact:{capture.capture_id}#1", f"evidence:{evidence.evidence_id}@1"])
            historical = self._query(epoch, "history_read", ids=[
                f"evidence:{evidence.evidence_id}@1", artifact, "branch:absent@1",
                f"capture-artifact:{capture.capture_id}#1",
            ], include_raw_bodies=True)
        self.assertEqual([item["status"] for item in result["items"]], ["readable", "unavailable", "not_found", "readable", "readable"])
        self.assertEqual(result["items"][1]["requested_id"], artifact)
        self.assertNotIn("readable_content", result["items"][1])
        self.assertEqual(json.loads(result["items"][0]["readable_content"])["purpose"], self.genesis_seed["mission"]["purpose"])
        self.assertEqual(json.loads(result["items"][4]["readable_content"])["source_navigation"]["items"][0]["handle"], artifact)
        self.assertEqual([item["completeness"] for item in historical["items"]], ["complete", "descriptor", "descriptor", "complete"])
        self.assertEqual(json.loads(historical["items"][1]["readable_content"])["reason"], "quarantined")
        self.assertEqual(len(historical["coverage"]["omissions"]), 2)
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=WorkspaceIntegrityError("artifact digest differs")):
            failed = self.interface.execute_semantic_operation(self._request(RETRIEVE, {
                "mode": "history_read", "purpose": "Read the selected original source.",
                "ids": [artifact], "include_raw_bodies": True,
            }), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(failed["status"], "unavailable", failed)
        self.assertEqual(failed["error"]["code"], "mission_operation_unavailable")

    def _source_evidence(self, epoch, identity, *, sources=(), inputs=(), previous=None):
        record = prepare_evidence_meaning(
            authority=self.interface._direct_epoch_authority(epoch),
            evidence_id=identity,
            statement=f"Exact source-navigation fixture {identity}.",
            exact_scope="Synthetic fixture only; qualifications remain literal.",
            strength="conditional",
            semantic_role="result",
            authority_basis="Executive interpretation of the exact fixture.",
            sources=sources,
            interpreted_inputs=inputs,
            expected_dependency_heads={
                f"{item.kind}:{item.identity}": (item.revision, item.payload_sha256)
                for item in inputs
            },
            non_inferences=("No RH conclusion follows.",),
            expected_head_revision=None if previous is None else previous.revision,
            expected_head_payload_digest=None if previous is None else previous.payload_digest,
        )
        commit_evidence_meaning(
            self.store, record=record, lease=self.interface._writer_lease(),
            actor="source-navigation-fixture",
        )
        return record

    def test_exact_evidence_sources_preserve_revision_order_scopes_and_artifact_bytes(self):
        epoch, exact_text, exact_binary, capture = self._prepare_exact_retrieval_fixture()
        scopes = (
            CaptureScope(capture.capture_id, 1, "  The binary finite case only.\n"),
            CaptureScope(capture.capture_id, 0, {"lines": [1, 1], "qualification": "δ😀 only"}),
            CaptureScope(capture.capture_id, 0, {"description": "Same artifact, another scope.", "excluded": ["uniform claim"]}),
        )
        first = self._source_evidence(epoch, "evidence.source-navigation", sources=scopes)
        second = self._source_evidence(
            epoch, first.evidence_id, sources=(scopes[2],), previous=first,
        )
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(
            self.store, "read_raw_capture_artifact_bytes",
            side_effect=AssertionError("Evidence navigation loaded a raw artifact body"),
        ), mock.patch.object(
            self.store, "read_evidence_meaning_revision",
            wraps=self.store.read_evidence_meaning_revision,
        ) as reads:
            result = self._query(epoch, "read", ids=[
                f"evidence:{first.evidence_id}@1", f"evidence:{first.evidence_id}",
            ])
        self.assertEqual(reads.call_args_list, [
            mock.call(first.evidence_id, revision=1),
            mock.call(first.evidence_id),
            mock.call(first.evidence_id, revision=2),
        ])
        self.assertEqual([item["id"] for item in result["items"]], [
            f"evidence:{first.evidence_id}@1", f"evidence:{first.evidence_id}@2",
        ])
        old, current = [json.loads(item["readable_content"]) for item in result["items"]]
        expected = [
            {"ordinal": index, "handle": f"capture-artifact:{scope.capture_id}#{scope.artifact_ordinal}",
             "exact_scope": deep_thaw(scope.exact_scope)}
            for index, scope in enumerate(scopes)
        ]
        self.assertEqual(old["source_navigation"], {
            "schema_version": "mathematical_research.evidence_source_navigation.v1",
            "relation": "recorded_capture_scopes", "items": expected,
        })
        self.assertEqual(current["source_navigation"]["items"], [{**expected[2], "ordinal": 0}])
        with mock.patch.object(self.store, "read_raw_capture_artifact_bytes", side_effect=AssertionError("History navigation loaded raw bytes")):
            historical = self._query(epoch, "history_read", ids=[
                f"evidence:{first.evidence_id}@1", f"evidence:{first.evidence_id}@2",
            ], include_raw_bodies=False)
            targets = self._query(epoch, "history_traverse", ids=[f"evidence:{first.evidence_id}@1"],
                                  relationship_kinds=["capture_artifact"])
        self.assertEqual([json.loads(item["readable_content"]) for item in historical["items"]], [old, current])
        self.assertEqual({item["id"] for item in targets["items"]}, {item["handle"] for item in expected})
        self.assertEqual(sum(len(item["edge_provenance"]) for item in targets["items"]), 3)
        for item in targets["items"]:
            self.assertEqual(item["completeness"], "descriptor")
            descriptor = json.loads(item["readable_content"])
            self.assertEqual(descriptor["content_status"], "not_requested")
            self.assertTrue(descriptor["read_selection"]["include_raw_bodies"])
        exact_owner = read_evidence_meaning(self.store, evidence_id=first.evidence_id, revision=1)
        self.assertEqual(exact_owner.sources, scopes)
        self.assertEqual(exact_owner.payload_digest, first.payload_digest)
        self.assertEqual(second.revision, 2)
        # A head chosen before an advance must not mix that revision's meaning
        # with a second unsuffixed source read. Return the genuine prior payload
        # for head resolution while the Store's current head is already r2.
        old_stored = self.store.read_evidence_meaning_revision(first.evidence_id, revision=1)
        original_read = self.store.read_evidence_meaning_revision
        def head_advanced(identity, revision=None):
            return old_stored if revision is None else original_read(identity, revision=revision)
        with mock.patch.object(self.store, "read_evidence_meaning_revision", side_effect=head_advanced) as raced_reads:
            raced = self._query(epoch, "read", ids=[f"evidence:{first.evidence_id}"])
        self.assertEqual(raced_reads.call_args_list, [
            mock.call(first.evidence_id), mock.call(first.evidence_id, revision=1),
        ])
        self.assertEqual(raced["items"][0]["id"], f"evidence:{first.evidence_id}@1")
        self.assertEqual(json.loads(raced["items"][0]["readable_content"]), old)
        for item in result["items"]:
            self.assertEqual(item["trust_class"], "semantic_owner_projection")
            self.assertEqual(item["completeness"], "complete_declared_semantic_projection")
        followed = self._query(epoch, "read", ids=list(dict.fromkeys(item["handle"] for item in expected)))
        by_id = {item["id"]: item for item in followed["items"]}
        for scope in scopes:
            item = by_id[f"capture-artifact:{scope.capture_id}#{scope.artifact_ordinal}"]
            self.assertEqual(item["status"], "readable")
            self.assertEqual(item["trust_class"], "untrusted_raw_material")
            transfer = json.loads(item["readable_content"])
            raw = (transfer["content"].encode(transfer["text_encoding"])
                   if transfer["representation"] == "text"
                   else base64.b64decode(transfer["content"]))
            self.assertEqual(raw, exact_text if scope.artifact_ordinal == 0 else exact_binary)
            self.assertEqual(raw, self.store.read_raw_capture_artifact_bytes(
                cas=self.cas, mission_id="mission.1",
                capture_id=capture.capture_id, artifact_ordinal=scope.artifact_ordinal,
            )[1])
        with mock.patch.object(
            self.store, "read_raw_capture_artifact_bytes",
            side_effect=AssertionError("Compact search loaded an artifact body"),
        ):
            searched = self._query(epoch, "search", query="source-navigation", kinds=["evidence"])
        self.assertTrue(searched["items"])
        self.assertNotIn("source_navigation", json.dumps(searched))
        self.assertNotIn("evidence_sources", self.interface._read_recovery_owner_revision(
            kind="evidence", identity=first.evidence_id, revision=1,
        ))
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_exact_evidence_synthesis_keeps_exact_inputs_and_expands_only_on_followup(self):
        epoch, _, _, capture = self._prepare_exact_retrieval_fixture()
        first = self._source_evidence(epoch, "evidence.source-premise-a", sources=(
            CaptureScope(capture.capture_id, 0, "First finite premise only."),
        ))
        other = self._source_evidence(epoch, "evidence.source-premise-b", sources=(
            CaptureScope(capture.capture_id, 1, "Second finite premise only."),
        ))
        derived = self._source_evidence(epoch, "evidence.source-synthesis", inputs=tuple(
            InterpretedOwnerReference("evidence", record.evidence_id, record.revision, record.payload_digest)
            for record in (first, other)
        ))
        self._source_evidence(epoch, first.evidence_id, sources=(
            CaptureScope(capture.capture_id, 1, "Later scope must not replace premise 1."),
        ), previous=first)
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(
            self.store, "read_raw_capture_artifact_bytes",
            side_effect=AssertionError("Synthesis read expanded a raw source"),
        ), mock.patch.object(
            self.store, "read_evidence_meaning_revision",
            wraps=self.store.read_evidence_meaning_revision,
        ) as reads:
            result = self._query(epoch, "read", ids=[f"evidence:{derived.evidence_id}@1"])
        reads.assert_called_once_with(derived.evidence_id, revision=1)
        document = json.loads(result["items"][0]["readable_content"])
        self.assertEqual(document["subject"]["interpreted_owner_inputs"], [
            {"id": f"evidence:{record.evidence_id}", "revision": 1}
            for record in (first, other)
        ])
        self.assertEqual(document["source_navigation"]["items"], [])
        followed = self._query(epoch, "read", ids=[f"evidence:{first.evidence_id}@1"])
        self.assertEqual(json.loads(followed["items"][0]["readable_content"])["source_navigation"]["items"], [
            {"ordinal": 0, "handle": f"capture-artifact:{capture.capture_id}#0",
             "exact_scope": {"description": "First finite premise only."}},
        ])
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

    def test_exact_evidence_source_navigation_preserves_denial_and_integrity_boundaries(self):
        epoch, _, _, capture = self._prepare_exact_retrieval_fixture()
        record = self._source_evidence(epoch, "evidence.source-denial", sources=(
            CaptureScope(capture.capture_id, 0, "One scoped fixture source."),
        ))
        selected = f"evidence:{record.evidence_id}@1"
        with mock.patch.object(self.store, "read_evidence_meaning_revision", side_effect=StaleCommandError("disposed")):
            result = self._query(epoch, "read", ids=[selected, "mission:mission.1"])
        self.assertEqual([item["status"] for item in result["items"]], ["not_found", "readable"])
        self.assertNotIn("readable_content", result["items"][0])
        with mock.patch.object(self.store, "read_evidence_meaning_revision", side_effect=WorkspaceIntegrityError("shared integrity defect")):
            rejected = self.interface.execute_semantic_operation(
                self._request(RETRIEVE, {"mode": "read", "purpose": "Exact integrity boundary.", "ids": [selected]}),
                executive_epoch_id=epoch, root_query_context=self.key,
            )
        self.assertEqual(rejected["status"], "unavailable", rejected)
        self.assertEqual(rejected["error"]["code"], "mission_operation_unavailable")
        with mock.patch.object(self.interface, "_direct_epoch_authority", return_value=None), mock.patch.object(
            self.store, "read_evidence_meaning_revision", side_effect=AssertionError("read before authorization"),
        ):
            denied = self.interface.execute_semantic_operation(
                self._request(RETRIEVE, {"mode": "read", "purpose": "Unauthorized exact read.", "ids": [selected]}),
                executive_epoch_id=epoch, root_query_context=self.key,
            )
        self.assertNotEqual(denied["status"], "completed", denied)
        # A real authored-relation mutation is a shared integrity failure, not
        # a harmless missing source that could leave its Evidence readable.
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "UPDATE evidence_capture_source SET exact_scope_json = ? "
                "WHERE evidence_id = ? AND evidence_revision = 1",
                ('{"description":"tampered qualification"}', record.evidence_id),
            )
            connection.commit()
        corrupted = self.interface.execute_semantic_operation(
            self._request(RETRIEVE, {"mode": "read", "purpose": "Read corrupted source relation.", "ids": [selected]}),
            executive_epoch_id=epoch, root_query_context=self.key,
        )
        self.assertEqual(corrupted["status"], "unavailable", corrupted)
        self.assertEqual(corrupted["error"]["code"], "mission_operation_unavailable")

    def test_native_inventory_avoids_recovery_materialization_and_reports_native_failure(self):
        epoch = self._start()
        before = deep_thaw(self.store.read_metadata())
        with mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=WorkspaceIntegrityError("fixture integrity failure")):
            response = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Read actual owners."}), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(response["status"], "completed", response)
        self.assertEqual(
            set(response["result"]["scope"]),
            {"basis", "checkpoint_id", "selection"},
        )
        with mock.patch.object(self.store, "read_root_owner_page", side_effect=WorkspaceIntegrityError("fixture native integrity failure")):
            response = self.interface.execute_semantic_operation(self._request(RETRIEVE, {"mode": "inventory", "purpose": "Read actual owners."}), executive_epoch_id=epoch, root_query_context=self.key)
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"]["code"], "mission_operation_unavailable")
        self.assertEqual(before, deep_thaw(self.store.read_metadata()))

        # Schema12 changes use retained descriptors rather than rebuilding a
        # recovery inventory per page. The migration selector covers old cuts.
        strategy = self._execute(
            RECORD_STRATEGY,
            {"mission_continuation": "continue",
             "integrated_comparison": "Establish the pre-change continuation boundary for indexed retrieval.",
             "reconsideration_conditions": [{"condition": "Reconsider on exact later research changes."}]},
            executive_epoch_id=epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        epoch = self._successor("indexed-change-continuation")
        selection = {"checkpoint_id": checkpoint["result"]["checkpoint_id"],
                     "kinds": ["branch"], "relations": ["new", "advanced", "retired"]}

        def record_branch(number, *, advanced=False):
            values = {"branch_id": f"branch:branch.indexed-changes.{number}",
                      "question": f"Which fixed-cut change is {number}?",
                      "leverage_fingerprint": f"indexed-changes-{number}",
                      "target_hook": "Preserve the exact change cut."}
            if advanced:
                values["revival_conditions"] = [{"condition": "A later revision is outside the earlier cursor.",
                                                 "owner_refs": []}]
            result = self._execute(RECORD_BRANCH, values, executive_epoch_id=epoch)
            self.assertEqual(result["status"], "completed", result)

        record_branch(0)
        record_branch(1)
        forbidden = AssertionError("indexed changes reconstructed whole history")
        with (
            mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden),
            mock.patch.object(store_module, "_validated_journal_index", side_effect=forbidden),
            mock.patch.object(store_module, "_direct_recovery_facts_from_connection", side_effect=forbidden),
        ):
            page = self._query(epoch, "changes_since_checkpoint", page_size=1, **selection)
        self.assertEqual(len(page["items"]), 1)
        self.assertIsNotNone(page["next_cursor"])
        observed = list(page["items"])
        record_branch(1, advanced=True)
        record_branch(2)
        while page["next_cursor"] is not None:
            fresh = MissionInterface(store=self.store, cas=EvidenceCAS(self.store.paths),
                                     expected_mission_id="mission.1", canonical_snapshot=self.canonical)
            with (
                mock.patch.object(self.store, "read_direct_recovery_facts", side_effect=forbidden),
                mock.patch.object(store_module, "_validated_journal_index", side_effect=forbidden),
            ):
                page = self._query(epoch, "changes_since_checkpoint", page_size=2,
                                   cursor=page["next_cursor"], service=fresh, **selection)
            observed.extend(page["items"])
        self.assertEqual([item["current_handle"] for item in observed], [
            "branch:branch.indexed-changes.0@1", "branch:branch.indexed-changes.1@1",
        ])
        with mock.patch.object(retrieval_module, "_NATIVE_EXAMINATION_QUANTUM", 1):
            sparse = {**selection, "relations": ["retired"]}
            page = self._query(epoch, "changes_since_checkpoint", page_size=1, **sparse)
            self.assertEqual(page["items"], [])
            self.assertEqual(page["completeness"], "page")
            pages = 1
            while page["next_cursor"] is not None:
                page = self._query(epoch, "changes_since_checkpoint", page_size=1,
                                   cursor=page["next_cursor"], **sparse)
                self.assertEqual(page["items"], [])
                pages += 1
                self.assertLess(pages, 20)
            self.assertEqual(page["completeness"], "exhausted")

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
                    self.assertEqual(
                        set(result["scope"]),
                        {"basis", "checkpoint_id", "selection"},
                    )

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
        unresolved_owner = self.store.read_candidate_revision(
            mission_id="mission.1",
            candidate_id="candidate.explicit-unresolved",
        )
        exact_unresolved_ref = {
            "kind": "candidate",
            "identity": "candidate.explicit-unresolved",
            "revision": unresolved_owner["revision"],
            "payload_sha256": unresolved_owner["payload_digest"],
        }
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
        incomplete_work = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": "candidate:candidate.incomplete-work-only",
                "proposal_kind": "lemma",
                "exact_statement": "The checked finite cases do not settle the general claim.",
                "standing": {
                    "status": "open",
                    "basis": "The general argument has not been completed.",
                },
                "limitations": [
                    "Only the explicitly checked finite cases are currently supported."
                ],
                "non_inferences": [
                    "Do not infer the general claim from the checked finite cases."
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(incomplete_work["status"], "completed", incomplete_work)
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
        plain_branch = self._execute(
            RECORD_BRANCH,
            {
                "branch_id": "branch:branch.plain-open",
                "question": "Can this ordinary open route be completed?",
                "leverage_fingerprint": "plain-open-is-not-unresolved",
                "target_hook": "Continue ordinary work without an unresolved fact.",
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(plain_branch["status"], "completed", plain_branch)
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
        pending_capture_id = self._capture_pending_material(epoch)
        checkpoint_model_input = {}
        checkpoint = self._execute(
            CHECKPOINT,
            checkpoint_model_input,
            executive_epoch_id=epoch,
        )
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        baseline = checkpoint["result"]["checkpoint_id"]
        stored_checkpoint = self.store.read_continuation_checkpoint(
            checkpoint_id=baseline
        )
        self.assertIsNotNone(stored_checkpoint)
        assert stored_checkpoint is not None
        self.assertIn(
            {
                "owner_ref": exact_unresolved_ref,
                "json_pointer": "/objections/0",
            },
            deep_thaw(stored_checkpoint["document"]["unresolved_pointers"]),
        )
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
            (item["retrieval_handle"], item["json_pointer"]): item
            for item in reconstruction["recovery_opening"]["hooks"]["unresolved"]
        }
        self.assertIn(
            (
                "candidate:candidate.explicit-unresolved@1",
                "/objections/0",
            ),
            reconstructed_unresolved,
        )
        self.assertEqual(
            reconstructed_unresolved[
                (
                    "candidate:candidate.explicit-unresolved@1",
                    "/objections/0",
                )
            ]["owner_ref"],
            exact_unresolved_ref,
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
        unresolved_owner_handles = {
            item["owner_handle"] for item in unresolved["items"]
        }
        excluded_owner_handles = {
            "ordinary open Candidate": (
                f"{plain_open['result']['record_id']}@"
                f"{plain_open['result']['revision']}"
            ),
            "generic incomplete work": (
                f"{incomplete_work['result']['record_id']}@"
                f"{incomplete_work['result']['revision']}"
            ),
            "ordinary open Branch": (
                f"{plain_branch['result']['record_id']}@"
                f"{plain_branch['result']['revision']}"
            ),
            "revival condition": (
                f"{branch['result']['record_id']}@{branch['result']['revision']}"
            ),
            "Strategy reconsideration and revival conditions": (
                f"{strategy['result']['record_id']}@{strategy['result']['revision']}"
            ),
        }
        for category, owner_handle in excluded_owner_handles.items():
            with self.subTest(non_unresolved_category=category):
                self.assertNotIn(owner_handle, unresolved_owner_handles)
        self.assertNotIn(
            pending_capture_id,
            canonical_json_bytes(unresolved["items"]).decode("utf-8"),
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

        later_checkpoint_result = self._execute(
            CHECKPOINT,
            {},
            executive_epoch_id=epoch2,
        )
        self.assertEqual(later_checkpoint_result["status"], "completed")
        later_checkpoint_id = later_checkpoint_result["result"]["checkpoint_id"]
        later_checkpoint = self.store.read_continuation_checkpoint(
            checkpoint_id=later_checkpoint_id
        )
        self.assertIsNotNone(later_checkpoint)
        assert later_checkpoint is not None
        epoch3 = self._successor("checkpoint-origin-authentication")

        with (
            mock.patch(
                "research_core.workspace_store._validated_journal_index",
                side_effect=AssertionError("exact checkpoint read built a journal index"),
            ),
            mock.patch(
                "research_core.workspace_store._validated_transition_journal_chain",
                side_effect=AssertionError("exact checkpoint read traversed the journal"),
            ),
            mock.patch(
                "research_core.workspace_store._direct_recovery_facts_from_connection",
                side_effect=AssertionError("exact checkpoint read materialized history"),
            ),
        ):
            exact_baseline = self.store.read_continuation_checkpoint(
                checkpoint_id=baseline
            )
        self.assertIsNotNone(exact_baseline)

        checkpoint_table = store_module.AuxiliaryTable.CONTINUATION_CHECKPOINT
        checkpoint_spec = store_module._AUXILIARY_SPECS[checkpoint_table]
        with sqlite3.connect(self.store.paths.database) as connection:
            connection.row_factory = sqlite3.Row
            original_row = connection.execute(
                "SELECT * FROM continuation_checkpoint WHERE checkpoint_id = ?",
                (baseline,),
            ).fetchone()
            assert original_row is not None
            original_values = {
                column: original_row[column]
                for column in checkpoint_spec.columns
            }
            forged_document = json.loads(str(original_row["document_json"]))
            forged_document["unresolved_pointers"][0]["json_pointer"] = (
                "/objections/999"
            )
            forged_json = canonical_json_bytes(forged_document).decode("utf-8")
            forged_values = {
                **original_values,
                "document_json": forged_json,
                "payload_digest": hashlib.sha256(
                    forged_json.encode("utf-8")
                ).hexdigest(),
            }
            forged_row_digest = store_module._row_digest(
                checkpoint_table.value,
                forged_values,
            )
            connection.execute(
                "UPDATE continuation_checkpoint SET document_json = ?, "
                "payload_digest = ?, row_digest = ? WHERE checkpoint_id = ?",
                (
                    forged_values["document_json"],
                    forged_values["payload_digest"],
                    forged_row_digest,
                    baseline,
                ),
            )

        reopened = MissionInterface.open(
            self.store.paths.root,
            "project.rh",
            "mission.1",
            canonical_snapshot=self.canonical,
        )
        self.interface = reopened
        self.store = reopened._store
        before_rejected_reads = deep_thaw(self.store.read_metadata())
        self.assertEqual(
            self.store.read_continuation_checkpoint(
                checkpoint_id=later_checkpoint_id
            )["checkpoint_id"],
            later_checkpoint_id,
        )
        for selector in (
            {"checkpoint_id": baseline},
            {"executive_epoch_id": stored_checkpoint["executive_epoch_id"]},
        ):
            with self.subTest(checkpoint_selector=selector):
                with self.assertRaises(WorkspaceIntegrityError):
                    self.store.read_continuation_checkpoint(**selector)
        rejected = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "checkpoint",
                    "purpose": "Reject a checkpoint with no exact origin.",
                    "checkpoint_id": baseline,
                    "section": "unresolved_pointers",
                },
            ),
            executive_epoch_id=epoch3,
            root_query_context=self.key,
        )
        self.assertEqual(rejected["status"], "unavailable", rejected)
        self.assertEqual(
            rejected["error"]["code"],
            "mission_operation_unavailable",
        )
        self.assertEqual(before_rejected_reads, deep_thaw(self.store.read_metadata()))

        rebound_values = {
            **original_values,
            "project_commit_no": later_checkpoint["project_commit_no"],
        }
        rebound_row_digest = store_module._row_digest(
            checkpoint_table.value,
            rebound_values,
        )
        with sqlite3.connect(self.store.paths.database) as connection:
            connection.execute(
                "UPDATE continuation_checkpoint SET project_commit_no = ?, "
                "document_json = ?, payload_digest = ?, row_digest = ? "
                "WHERE checkpoint_id = ?",
                (
                    rebound_values["project_commit_no"],
                    rebound_values["document_json"],
                    rebound_values["payload_digest"],
                    rebound_row_digest,
                    baseline,
                ),
            )
        with self.assertRaises(WorkspaceIntegrityError):
            self.store.read_continuation_checkpoint(checkpoint_id=baseline)
        self.assertEqual(before_rejected_reads, deep_thaw(self.store.read_metadata()))

        with sqlite3.connect(self.store.paths.database) as connection:
            connection.execute(
                "UPDATE project_commit SET created_by = ? WHERE commit_no = ?",
                (
                    "forged-checkpoint-origin",
                    later_checkpoint["project_commit_no"],
                ),
            )
        for selector in (
            {"checkpoint_id": later_checkpoint_id},
            {"executive_epoch_id": later_checkpoint["executive_epoch_id"]},
        ):
            with self.subTest(checkpoint_origin_selector=selector):
                with self.assertRaises(WorkspaceIntegrityError):
                    self.store.read_continuation_checkpoint(**selector)
        rejected_origin = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "checkpoint",
                    "purpose": "Reject a checkpoint with a corrupt commit origin.",
                    "checkpoint_id": later_checkpoint_id,
                    "section": "unresolved_pointers",
                },
            ),
            executive_epoch_id=epoch3,
            root_query_context=self.key,
        )
        self.assertEqual(rejected_origin["status"], "unavailable", rejected_origin)
        self.assertEqual(before_rejected_reads, deep_thaw(self.store.read_metadata()))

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
        orientation = self.interface.executive_orientation()
        usage_call = orientation["retrieval"]["usage_call"]
        self.assertEqual(
            usage_call,
            {"operation": "usage", "input": {"for_operation": "retrieve"}},
        )
        startup_json = json.dumps(orientation, ensure_ascii=False)
        self.assertNotIn(output, startup_json)
        self.assertNotIn(
            'Exact output for earlier-output. Quoted proof: {"closure":"δ😀"}',
            startup_json,
        )

        guide = deep_thaw(
            project_model_usage(for_operation=usage_call["input"]["for_operation"])
        )
        published = next(
            example["call"]
            for example in guide["examples"]
            if example["call"]["input"].get("view")
            == "failed_interval_or_late_output"
        )
        self.assertEqual(
            published,
            {
                "operation": "retrieve",
                "input": {
                    "mode": "captures",
                    "purpose": "Inspect retained output relevant to failed-epoch continuity.",
                    "view": "failed_interval_or_late_output",
                    "page_size": 25,
                },
            },
        )
        self.assertNotIn("ids", published["input"])
        response = self.interface.execute_semantic_operation(
            self._request(published["operation"], published["input"]),
            executive_epoch_id=active,
            root_query_context=self.key,
        )
        self.assertEqual(response["status"], "completed", response)
        result = deep_thaw(response["result"])
        self.assertEqual([item["id"] for item in result["items"]], [output])
        descriptor = result["items"][0]
        self.assertEqual(descriptor["origin_epoch_id"], earlier)
        self.assertEqual(descriptor["late_classification"], "at_or_before_terminal")
        artifact_handle = descriptor["artifacts"][0]["handle"]
        selected = self._query(active, "read", ids=[artifact_handle])["items"][0]
        self.assertEqual(selected["status"], "readable")
        self.assertEqual(selected["completeness"], "complete")
        self.assertEqual(selected["trust_class"], "untrusted_raw_material")
        self.assertEqual(
            json.loads(selected["readable_content"])["content"],
            'Exact output for earlier-output. Quoted proof: {"closure":"δ😀"}',
        )

    def test_late_old_failed_output_is_selected_but_assignments_and_covered_material_are_not(self):
        old = self._start()
        old_root = self.goal_thread_id
        original_strategy = self._query(old, "read", ids=["strategy:strategy.theta.1"])["items"][0]["id"]
        old_output = self._capture(old, "old-pending")
        self._fail(old)
        checkpoint_epoch = self._successor("checkpoint-after-old-failure")
        self._capture_pending_material(checkpoint_epoch)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=checkpoint_epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        active = self._successor("active-after-cut")
        late = self._capture(old, "late-output", root=old_root)
        self._capture(old, "late-assignment", root=old_root, kind="assignment")
        startup = self.interface.executive_orientation()
        self.assertEqual(self._query(active, "read", ids=["strategy:strategy.theta.1"])["items"][0]["id"], original_strategy)
        discovery = next(call for call in startup["retrieval"]["recommended_calls"]
                         if call["input"].get("mode") == "captures"
                         and call["input"].get("pending_state") == "current_pending")
        self.assertEqual(discovery["input"]["view"], "all")
        self.assertEqual(discovery["input"]["capture_kinds"], ["output"])
        self.assertNotIn("checkpoint_id", discovery["input"])
        selected = self.interface.execute_semantic_operation(
            self._request(discovery["operation"], discovery["input"]),
            executive_epoch_id=active, root_query_context=self.key,
        )
        self.assertEqual(selected["status"], "completed", selected)
        found = {item["id"]: item for item in selected["result"]["items"]}
        self.assertIn(old_output, found)
        self.assertIn(late, found)
        self.assertEqual(found[old_output]["cut_relation"], "at_or_before_latest_checkpoint")
        self.assertEqual(found[late]["cut_relation"], "after_latest_checkpoint")
        for handle in (old_output, late):
            self.assertEqual(found[handle]["origin_epoch_id"], old)
            self.assertEqual(found[handle]["trust_class"], "custody_descriptor")
            exact = self._query(active, "read", ids=[found[handle]["artifacts"][0]["handle"]])
            self.assertEqual(exact["items"][0]["trust_class"], "untrusted_raw_material")
        self.assertNotIn("Exact output for old-pending", json.dumps(deep_thaw(startup)))
        self.assertEqual([item["id"] for item in self._query(active, "captures", view="failed_interval_or_late_output")["items"]], [late])
        narrow = self._query(active, "captures", thread_ids=["child:late-output"], origin_epoch_states=["failed_before_checkpoint"], late_classifications=["after_failed_terminal"], cut_relation="after_latest_checkpoint")
        self.assertEqual([item["id"] for item in narrow["items"]], [late])
        covered = self._execute(INTERPRET_MATERIAL, {"judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:late-reviewed", "captured_material_id": late, "artifact_ordinal": 0, "exact_scope": "Complete artifact reviewed without new mathematical claim.", "coverage": "complete_artifact", "lifecycle": "active"}, executive_epoch_id=active)
        self.assertEqual(covered["status"], "completed", covered)
        self.assertEqual(self._query(active, "captures", view="failed_interval_or_late_output")["items"], [])
        self.assertIn(old_output, {item["id"] for item in self._query(active, "captures", pending_state="current_pending")["items"]})
        annotation = self._query(active, "read", ids=["capture-annotation:late-reviewed@1"])
        self.assertEqual(annotation["items"][0]["status"], "readable")
        self._exercise_migrated_capture_inventory_without_recovery_scan()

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

    def test_candidate_hook_index_excludes_other_genealogy_and_preserves_source_indices(self):
        synthetic_genealogy = [
            {
                "relation": "derived_from",
                "candidate_ref": {
                    "candidate_id": f"synthetic.nonrecombining.{index:04d}",
                    "revision": 1,
                    "digest_sha256": "1" * 64,
                },
            }
            for index in range(1_024)
        ]
        synthetic_genealogy.insert(
            777,
            {
                "relation": "recombines",
                "candidate_ref": {
                    "candidate_id": "synthetic.recombining",
                    "revision": 1,
                    "digest_sha256": "2" * 64,
                },
            },
        )
        entries = store_module._root_hook_entries(
            "candidate", {"genealogy": synthetic_genealogy}
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0]["item_index"], 0)
        self.assertEqual(entries[0][1]["source_item_index"], 777)
        self.assertEqual(
            entries[0][1]["authored_value"]["relation"], "recombines"
        )

        epoch = self._start()
        source_ids = [
            f"candidate:candidate.genealogy-source-{suffix}"
            for suffix in ("a", "b", "c")
        ]
        for source_id in source_ids:
            created = self._execute(
                RECORD_CANDIDATE,
                {
                    "candidate_id": source_id,
                    "proposal_kind": "lemma",
                    "exact_statement": f"Source fixture {source_id}.",
                    "standing": {
                        "status": "open",
                        "basis": "Exact genealogy-index source fixture.",
                    },
                },
                executive_epoch_id=epoch,
            )
            self.assertEqual(created["status"], "completed", created)

        target_id = "candidate:candidate.genealogy-index-target"
        genealogy = [
            {"relation": relation, "candidate": {"id": source_id}}
            for relation, source_id in (
                ("derived_from", source_ids[0]),
                ("recombines", source_ids[1]),
                ("repair_of", source_ids[2]),
                ("alternative_to", source_ids[0]),
                ("recombines", source_ids[2]),
                ("split_from", source_ids[1]),
            )
        ]
        created = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": target_id,
                "proposal_kind": "lemma",
                "exact_statement": "Only explicit recombinations are root hooks.",
                "standing": {
                    "status": "open",
                    "basis": "Exercise filtered revision-local hook indexing.",
                },
                "genealogy": genealogy,
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(created["status"], "completed", created)
        exact = json.loads(
            self._query(epoch, "read", ids=[target_id])["items"][0][
                "readable_content"
            ]
        )
        expected = [
            (f"/genealogy/{index}", value)
            for index, value in enumerate(exact["genealogy"])
            if value["relation"] == "recombines"
        ]
        self.assertEqual(len(expected), 2)

        page = self._query(
            epoch,
            "hooks",
            query="candidate.genealogy-source-",
            owner_kinds=["candidate"],
            hook_classes=["recombination"],
            page_size=1,
        )
        observed = [
            (page["items"][0]["json_pointer"], page["items"][0]["value"])
        ]
        self.assertIsNotNone(page["next_cursor"])

        revised = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": target_id,
                "proposal_kind": "lemma",
                "exact_statement": "Only explicit recombinations are root hooks.",
                "standing": {
                    "status": "open",
                    "basis": "Exercise filtered revision-local hook indexing.",
                },
                "genealogy": [
                    {"relation": "derived_from", "candidate": {"id": source_ids[0]}}
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(revised["status"], "completed", revised)
        while page["next_cursor"] is not None:
            fresh = MissionInterface(
                store=self.store,
                cas=EvidenceCAS(self.store.paths),
                expected_mission_id="mission.1",
                canonical_snapshot=self.canonical,
            )
            page = self._query(
                epoch,
                "hooks",
                query="candidate.genealogy-source-",
                owner_kinds=["candidate"],
                hook_classes=["recombination"],
                page_size=1,
                cursor=page["next_cursor"],
                service=fresh,
            )
            observed.extend(
                (item["json_pointer"], item["value"])
                for item in page["items"]
            )
        self.assertEqual(observed, expected)
        self.assertEqual(
            self._query(
                epoch,
                "hooks",
                query="candidate.genealogy-source-",
                owner_kinds=["candidate"],
                hook_classes=["recombination"],
            )["items"],
            [],
        )

    def test_hook_cursor_authenticates_one_large_owner_once_and_resumes_its_index(self):
        epoch = self._start()
        hook_count = 128
        candidate_id = "candidate:candidate.hook-index-scale"
        values = [f"hook-index-scale-{index:04d}" for index in range(hook_count)]
        recorded = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": candidate_id,
                "proposal_kind": "lemma",
                "exact_statement": "A synthetic owner exercises indexed hook paging.",
                "standing": {
                    "status": "open",
                    "basis": "This is a retrieval-only scaling fixture.",
                },
                "obligations": values,
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(recorded["status"], "completed", recorded)
        strategy = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": (
                    "Bind the exact first Candidate revision for fixed-cut paging."
                ),
                "reconsideration_conditions": [
                    {"condition": "Reconsider after the Candidate advances."}
                ],
                "owner_refs": [{"id": candidate_id}],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)
        cut = int(self.store.read_metadata()["current_project_commit"])

        original = store_module._root_hook_entries
        original_strategy = store_module._root_strategy_connection_entries
        candidate_projections = []
        strategy_projections = []
        observe_derivations = True

        def observed(kind, document):
            if observe_derivations and kind == "candidate" and document.get("candidate_id") == (
                "candidate.hook-index-scale"
            ):
                candidate_projections.append(len(canonical_json_bytes(document)))
            return original(kind, document)

        def observed_strategy(kind, document):
            if observe_derivations and kind == "strategy":
                strategy_projections.append(len(canonical_json_bytes(document)))
            return original_strategy(kind, document)

        forbidden = (
            "read_direct_recovery_facts",
            "_validated_journal_index",
            "_direct_recovery_facts_from_connection",
        )
        patches = [
            mock.patch.object(
                self.store,
                forbidden[0],
                side_effect=AssertionError("complete recovery called"),
            ),
            mock.patch.object(
                store_module,
                forbidden[1],
                side_effect=AssertionError("journal reconstruction called"),
            ),
            mock.patch.object(
                store_module,
                forbidden[2],
                side_effect=AssertionError("panorama reconstruction called"),
            ),
            mock.patch.object(
                store_module,
                "_root_hook_entries",
                side_effect=observed,
            ),
            mock.patch.object(
                store_module,
                "_root_strategy_connection_entries",
                side_effect=observed_strategy,
            ),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        page = self._query(
            epoch,
            "hooks",
            query="hook-index-scale-",
            owner_kinds=["candidate"],
            hook_classes=["unresolved"],
            strategy_relation="directly_referenced",
            page_size=1,
        )
        first_cursor = page["next_cursor"]
        self.assertIsNotNone(first_cursor)
        outer = json.loads(
            base64.urlsafe_b64decode(
                first_cursor + "=" * (-len(first_cursor) % 4)
            )
        )
        self.assertEqual(outer["cut"], cut)

        observe_derivations = False
        new_values = [
            f"hook-index-scale-new-{index:04d}" for index in range(hook_count)
        ]
        later = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": candidate_id,
                "proposal_kind": "lemma",
                "exact_statement": "A synthetic owner exercises indexed hook paging.",
                "standing": {
                    "status": "open",
                    "basis": "This is a retrieval-only scaling fixture.",
                },
                "obligations": new_values,
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(later["status"], "completed", later)
        later_strategy = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": (
                    "The successor Strategy deliberately drops the prior direct ref."
                ),
                "reconsideration_conditions": [
                    {"condition": "Reconsider on exact later evidence."}
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(later_strategy["status"], "completed", later_strategy)
        observe_derivations = True

        items = list(page["items"])
        pages = 1
        while page["next_cursor"] is not None:
            fresh = MissionInterface(
                store=self.store,
                cas=EvidenceCAS(self.store.paths),
                expected_mission_id="mission.1",
                canonical_snapshot=self.canonical,
            )
            page = self._query(
                epoch,
                "hooks",
                query="hook-index-scale-",
                owner_kinds=["candidate"],
                hook_classes=["unresolved"],
                strategy_relation="directly_referenced",
                page_size=1,
                cursor=page["next_cursor"],
                service=fresh,
            )
            pages += 1
            items.extend(page["items"])

        self.assertEqual(pages, hook_count)
        self.assertEqual(
            [item["json_pointer"] for item in items],
            [f"/obligations/{index}" for index in range(hook_count)],
        )
        self.assertEqual([item["value"] for item in items], values)
        self.assertTrue(all(item["strategy_connections"] for item in items))
        self.assertTrue(
            all(
                item["strategy_connections"] == items[0]["strategy_connections"]
                for item in items
            )
        )
        self.assertEqual(
            len({(item["owner_handle"], item["json_pointer"]) for item in items}),
            hook_count,
        )
        self.assertEqual(len(candidate_projections), 1, candidate_projections)
        self.assertEqual(len(strategy_projections), 1, strategy_projections)

        observe_derivations = False
        fresh_direct = self._query(
            epoch,
            "hooks",
            query="hook-index-scale-new-",
            owner_kinds=["candidate"],
            hook_classes=["unresolved"],
            strategy_relation="directly_referenced",
        )
        self.assertEqual(fresh_direct["items"], [])
        fresh_other = self._query(
            epoch,
            "hooks",
            query="hook-index-scale-new-",
            owner_kinds=["candidate"],
            hook_classes=["unresolved"],
            strategy_relation="not_directly_referenced",
            page_size=100,
        )
        fresh_other_items = list(fresh_other["items"])
        while fresh_other["next_cursor"] is not None:
            fresh_other = self._query(
                epoch,
                "hooks",
                query="hook-index-scale-new-",
                owner_kinds=["candidate"],
                hook_classes=["unresolved"],
                strategy_relation="not_directly_referenced",
                page_size=100,
                cursor=fresh_other["next_cursor"],
            )
            fresh_other_items.extend(fresh_other["items"])
        self.assertEqual(
            [item["owner_handle"] for item in fresh_other_items],
            ["candidate:candidate.hook-index-scale@2"] * hook_count,
        )
        self.assertEqual(
            [item["value"] for item in fresh_other_items], new_values
        )
        self.assertTrue(
            all(not item["strategy_connections"] for item in fresh_other_items)
        )

    @unittest.skipUnless(
        _ROOT6_PUBLIC_RETRIEVAL_SCALE_ENABLED,
        "explicit non-default native root6 public retrieval scale qualification",
    )
    def test_native_root6_public_retrieval_scale_qualification(self):
        """Exercise the real semantic facade without an exhaustive fallback.

        One staged native schema10/root6 workspace supplies the same Branch
        corpus to inventory, search, changes-since-checkpoint, and hooks.  A
        parallel Capture corpus exercises the route-specific coverage seek.
        The explicit opt-in gate keeps roughly sixty-five thousand
        semantic continuation requests out of ordinary local and CI runs.
        """

        epoch = self._start()
        strategy = self._execute(
            RECORD_STRATEGY,
            {
                "mission_continuation": "continue",
                "integrated_comparison": (
                    "Establish the exact pre-scale continuation boundary."
                ),
                "reconsideration_conditions": [
                    {"condition": "Reconsider only on exact later evidence."}
                ],
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(strategy["status"], "completed", strategy)
        checkpoint = self._execute(CHECKPOINT, {}, executive_epoch_id=epoch)
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        checkpoint_id = str(checkpoint["result"]["checkpoint_id"])
        epoch = self._successor("root-retrieval-scale")

        generated_branches: list[str] = []
        generated_captures: list[str] = []
        measurements: list[dict[str, object]] = []
        original_connect = sqlite3.connect
        original_owner_record = store_module._root_owner_record_at_cut_from_connection
        original_hook_entries = store_module._root_hook_entries
        original_strategy_entries = store_module._root_strategy_connection_entries
        cursor_key = {"cursor_mac_key": "dc" * 32}
        authority = self.interface._direct_epoch_authority(epoch)
        self.assertIsNotNone(authority)
        assert authority is not None
        lease = self.interface._writer_lease()
        authority_digest = str(
            self.store.read_metadata()["canonical_authority_digest"]
        )
        branch_template = None
        shared_blob = replace(
            EvidenceCAS(self.store.paths).ingest_bytes(
                b"Exact bounded public-retrieval scale observation.",
                original_name="root-retrieval-scale.txt",
                media_type="text/plain",
                encoding="utf-8",
            ).record,
            availability_state="verified_available",
        )

        def grow_branches(size: int) -> None:
            nonlocal branch_template
            while len(generated_branches) < size:
                ordinal = len(generated_branches)
                identity = f"branch.root-retrieval-scale.{ordinal:05d}"
                semantic_input = {
                    "branch_id": f"branch:{identity}",
                    "question": (
                        "Which exact bounded retrieval row is selected for "
                        f"qualification ordinal {ordinal:05d}?"
                    ),
                    "leverage_fingerprint": f"root-retrieval-scale-{ordinal:05d}",
                    "target_hook": "Retain one explicit, constant-size revival hook.",
                    "revival_conditions": [
                        {
                            "condition": (
                                "root-retrieval-scale-hook-" f"{ordinal:05d}"
                            ),
                            "owner_refs": [],
                        }
                    ],
                }
                if branch_template is None:
                    result = self._execute(
                        RECORD_BRANCH,
                        semantic_input,
                        executive_epoch_id=epoch,
                    )
                    self.assertEqual(result["status"], "completed", result)
                    branch_template = deep_thaw(
                        self.store.read_branch_revision(
                            mission_id="mission.1",
                            branch_id=identity,
                        )["payload"]
                    )
                else:
                    payload = deep_thaw(branch_template)
                    payload.update(
                        {
                            "branch_id": identity,
                            "question": semantic_input["question"],
                            "leverage_fingerprint": semantic_input[
                                "leverage_fingerprint"
                            ],
                            "revival_conditions": semantic_input[
                                "revival_conditions"
                            ],
                        }
                    )
                    outcome = self.store.commit_branch_revision(
                        executive_epoch_id=epoch,
                        mission_id="mission.1",
                        branch_id=identity,
                        payload=payload,
                        expected_head_revision=None,
                        expected_head_payload_digest=None,
                        lease=lease,
                        command_id=f"root6-public-scale.branch.{ordinal:05d}",
                        actor="root6-public-scale-fixture",
                        expected_canonical_authority_digest=authority_digest,
                    )
                    self.assertEqual(outcome.changed_heads[0].object_id.value, identity)
                generated_branches.append(identity)
                if len(generated_branches) % 1_000 == 0:
                    print(
                        "ROOT6_PUBLIC_SCALE_PROGRESS="
                        + json.dumps(
                            {
                                "phase": "branch_setup",
                                "records": len(generated_branches),
                            },
                            sort_keys=True,
                        ),
                        flush=True,
                    )

        def grow_captures(size: int) -> None:
            while len(generated_captures) < size:
                ordinal = len(generated_captures)
                observation_id = f"observation.root-retrieval-scale.{ordinal:05d}"
                capture_id = canonical_raw_capture_id(
                    project_id="project.rh",
                    capture_kind="output",
                    observation_id=observation_id,
                )
                self.store.commit_raw_capture(
                    record={
                        "capture_id": capture_id,
                        "mission_id": "mission.1",
                        "executive_epoch_id": epoch,
                        "capture_kind": "output",
                        "observation_id": observation_id,
                        "assignment_id": (
                            f"assignment.root-retrieval-scale.{ordinal:05d}"
                        ),
                        "provenance": {
                            "kind": "synthetic_public_retrieval_scale_fixture"
                        },
                        "completion": {"lifecycle": "completed"},
                    },
                    artifacts=(
                        {
                            "ordinal": 0,
                            "role": "result",
                            "logical_name": "root-retrieval-scale.txt",
                            "blob_sha256": shared_blob.sha256,
                        },
                    ),
                    blobs=(shared_blob,),
                    lease=lease,
                    command_id=f"root6-public-scale.capture.{ordinal:05d}",
                    actor="root6-public-scale-fixture",
                )
                generated_captures.append(f"capture:{capture_id}")
                if len(generated_captures) % 1_000 == 0:
                    print(
                        "ROOT6_PUBLIC_SCALE_PROGRESS="
                        + json.dumps(
                            {
                                "phase": "capture_setup",
                                "records": len(generated_captures),
                            },
                            sort_keys=True,
                        ),
                        flush=True,
                    )

        def selection_for(mode: str, page_size: int) -> dict[str, object]:
            common: dict[str, object] = {
                "mode": mode,
                "purpose": "Measure exact native root6 seek pagination.",
                "page_size": page_size,
            }
            if mode == "inventory":
                return {**common, "kinds": ["branch"]}
            if mode == "search":
                return {
                    **common,
                    "query": "root-retrieval-scale-hook-",
                    "kinds": ["branch"],
                    "fields": ["content"],
                }
            if mode == "changes_since_checkpoint":
                return {
                    **common,
                    "checkpoint_id": checkpoint_id,
                    "kinds": ["branch"],
                    "relations": ["new"],
                }
            if mode == "hooks":
                return {
                    **common,
                    "query": "root-retrieval-scale-hook-",
                    "hook_classes": ["revival"],
                    "owner_kinds": ["branch"],
                    "strategy_relation": "not_directly_referenced",
                }
            if mode == "captures":
                return common
            raise AssertionError(mode)

        def expected_count(mode: str, size: int) -> int:
            return size + 1 if mode == "inventory" else size

        def assert_item(mode: str, item: dict[str, object], ordinal: int) -> None:
            if mode == "inventory":
                if ordinal == 0:
                    expected_handle = "branch:branch.theta@1"
                else:
                    expected_handle = (
                        f"branch:{generated_branches[ordinal - 1]}@1"
                    )
                self.assertEqual(item["id"], expected_handle)
                self.assertEqual(item["kind"], "branch")
                return
            if mode == "captures":
                self.assertEqual(item["id"], generated_captures[ordinal])
                self.assertEqual(item["kind"], "capture")
                return
            identity = generated_branches[ordinal]
            handle = f"branch:{identity}@1"
            if mode == "search":
                self.assertEqual(item["id"], handle)
                self.assertEqual(
                    item["match_provenance"],
                    [
                        {
                            "field": "content",
                            "query": "root-retrieval-scale-hook-",
                        }
                    ],
                )
                return
            if mode == "changes_since_checkpoint":
                self.assertEqual(item["kind"], "branch")
                self.assertEqual(item["before_handle"], None)
                self.assertEqual(item["current_handle"], handle)
                self.assertEqual(item["changes"], ["new"])
                return
            self.assertEqual(mode, "hooks")
            self.assertEqual(item["owner_handle"], handle)
            self.assertEqual(item["hook_class"], "revival")
            self.assertEqual(item["semantic_field"], "revival_conditions")
            self.assertEqual(item["json_pointer"], "/revival_conditions/0")
            self.assertEqual(
                item["value"],
                {
                    "condition": f"root-retrieval-scale-hook-{ordinal:05d}",
                    "owner_refs": [],
                },
            )
            self.assertEqual(item["strategy_connections"], [])

        def exhaust(mode: str, *, size: int, page_size: int) -> dict[str, object]:
            expected = expected_count(mode, size)
            expected_pages = (expected + page_size - 1) // page_size
            meter = {
                "connections": 0,
                "statements": 0,
                "vm_steps": 0,
                "owner_reads": 0,
                "hook_derivations": 0,
                "strategy_derivations": 0,
                "violations": [],
            }
            totals = {
                "pages": 0,
                "items": 0,
                "statements": 0,
                "vm_steps": 0,
                "owner_reads": 0,
                "hook_derivations": 0,
                "strategy_derivations": 0,
                "min_page_statements": None,
                "max_page_statements": 0,
                "min_page_vm_steps": None,
                "max_page_vm_steps": 0,
                "first_quarter_max_statements": 0,
                "last_quarter_max_statements": 0,
                "first_quarter_max_vm_steps": 0,
                "last_quarter_max_vm_steps": 0,
            }
            exact_database_uri = self.store.paths.database.resolve().as_uri()
            expected_database_target = exact_database_uri + "?mode=ro"

            def instrumented_connect(*args, **kwargs):
                connection = original_connect(*args, **kwargs)
                target = str(args[0]) if args else str(kwargs.get("database", ""))
                meter["connections"] += 1
                if not (
                    kwargs.get("uri") is True
                    and target == expected_database_target
                ):
                    meter["violations"].append(
                        "unexpected SQLite target or access mode"
                    )

                # Meter every connection, including an accidental ordinary or
                # alternate-target connection, so no same-request SQL/VM work
                # can escape the structural qualification.
                def trace(statement: str) -> None:
                    meter["statements"] += 1
                    if re.match(
                        r"\s*(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER|"
                        r"VACUUM|REINDEX|ATTACH|DETACH)\b",
                        statement,
                        re.I,
                    ):
                        meter["violations"].append("write SQL during retrieval")
                    if re.search(
                        r"PRAGMA\s+(?:\w+\.)?(?:integrity_check|foreign_key_check)\b",
                        statement,
                        re.I,
                    ):
                        meter["violations"].append("complete integrity PRAGMA")

                def progress() -> int:
                    meter["vm_steps"] += 100
                    return 0

                connection.set_trace_callback(trace)
                connection.set_progress_handler(progress, 100)
                return connection

            def observed_owner(*args, **kwargs):
                meter["owner_reads"] += 1
                return original_owner_record(*args, **kwargs)

            def observed_hooks(*args, **kwargs):
                meter["hook_derivations"] += 1
                return original_hook_entries(*args, **kwargs)

            def observed_strategy(*args, **kwargs):
                meter["strategy_derivations"] += 1
                return original_strategy_entries(*args, **kwargs)

            before_metadata = deep_thaw(self.store.read_metadata())
            cursor = None
            first_cut = int(before_metadata["current_project_commit"])
            selection = selection_for(mode, page_size)
            started = time.perf_counter()
            forbidden = AssertionError(
                f"native {mode} retrieval selected an exhaustive helper"
            )
            patches = (
                mock.patch.object(sqlite3, "connect", new=instrumented_connect),
                mock.patch.object(
                    self.store,
                    "read_direct_recovery_facts",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    self.store,
                    "read_raw_capture_artifact_bytes",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    self.store,
                    "read_metadata",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    self.interface,
                    "reconstruct",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    type(self.store),
                    "_verify_current_boundary",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    type(self.store),
                    "verify_integrity",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    store_module,
                    "_validated_journal_index",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    store_module,
                    "_validated_transition_journal_chain",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    store_module,
                    "_direct_recovery_facts_from_connection",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    store_module,
                    "_capture_coverage_current_entries",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    store_module,
                    "_capture_coverage_evidence_scopes_from_connection",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    store_module,
                    "_root_owner_record_at_cut_from_connection",
                    new=observed_owner,
                ),
                mock.patch.object(
                    store_module,
                    "_root_hook_entries",
                    new=observed_hooks,
                ),
                mock.patch.object(
                    store_module,
                    "_root_strategy_connection_entries",
                    new=observed_strategy,
                ),
                mock.patch.object(
                    retrieval_module,
                    "_discovery",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    retrieval_module,
                    "_hooks",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    retrieval_module,
                    "_filtered_captures",
                    side_effect=forbidden,
                ),
                mock.patch.object(
                    retrieval_module,
                    "change_descriptors_in_snapshot",
                    side_effect=forbidden,
                ),
            )
            with ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                while True:
                    page_before = {
                        key: int(meter[key])
                        for key in (
                            "connections",
                            "statements",
                            "vm_steps",
                            "owner_reads",
                            "hook_derivations",
                            "strategy_derivations",
                        )
                    }
                    request_selection = dict(selection)
                    if cursor is not None:
                        request_selection["cursor"] = cursor
                    response = self.interface.execute_semantic_operation(
                        self._request(RETRIEVE, request_selection),
                        executive_epoch_id=epoch,
                        root_query_context=cursor_key,
                    )
                    self.assertEqual(response["status"], "completed", response)
                    page = deep_thaw(response["result"])
                    page_no = int(totals["pages"]) + 1
                    items = list(page["items"])
                    remaining = expected - int(totals["items"])
                    self.assertEqual(len(items), min(page_size, remaining))
                    self.assertTrue(items)
                    for item in items:
                        assert_item(mode, item, int(totals["items"]))
                        totals["items"] = int(totals["items"]) + 1

                    page_cost = {
                        key: int(meter[key]) - page_before[key]
                        for key in page_before
                    }
                    self.assertEqual(page_cost["connections"], 1, page_cost)
                    if mode == "hooks":
                        self.assertLessEqual(
                            page_cost["hook_derivations"],
                            len(items) + 2,
                            page_cost,
                        )
                        self.assertLessEqual(
                            page_cost["strategy_derivations"],
                            1 if page_no == 1 else 0,
                            page_cost,
                        )
                    else:
                        self.assertEqual(page_cost["hook_derivations"], 0, page_cost)
                        self.assertEqual(
                            page_cost["strategy_derivations"], 0, page_cost
                        )
                    if mode == "search":
                        self.assertLessEqual(
                            page_cost["owner_reads"], len(items) + 2, page_cost
                        )

                    for key in (
                        "statements",
                        "vm_steps",
                        "owner_reads",
                        "hook_derivations",
                        "strategy_derivations",
                    ):
                        totals[key] = int(totals[key]) + page_cost[key]
                    for key in ("statements", "vm_steps"):
                        minimum = f"min_page_{key}"
                        maximum = f"max_page_{key}"
                        totals[minimum] = (
                            page_cost[key]
                            if totals[minimum] is None
                            else min(int(totals[minimum]), page_cost[key])
                        )
                        totals[maximum] = max(int(totals[maximum]), page_cost[key])
                    quarter = max(1, expected_pages // 4)
                    if page_no <= quarter:
                        totals["first_quarter_max_statements"] = max(
                            int(totals["first_quarter_max_statements"]),
                            page_cost["statements"],
                        )
                        totals["first_quarter_max_vm_steps"] = max(
                            int(totals["first_quarter_max_vm_steps"]),
                            page_cost["vm_steps"],
                        )
                    if page_no > expected_pages - quarter:
                        totals["last_quarter_max_statements"] = max(
                            int(totals["last_quarter_max_statements"]),
                            page_cost["statements"],
                        )
                        totals["last_quarter_max_vm_steps"] = max(
                            int(totals["last_quarter_max_vm_steps"]),
                            page_cost["vm_steps"],
                        )

                    self.assertEqual(page["mode"], mode)
                    self.assertEqual(page["scope"]["basis"], "current_at_first_page")
                    self.assertEqual(
                        set(page["scope"]),
                        {"basis", "checkpoint_id", "selection"},
                    )
                    self.assertEqual(page["scope"]["checkpoint_id"], checkpoint_id)
                    cursor = page["next_cursor"]
                    totals["pages"] = page_no
                    if page_no < expected_pages:
                        self.assertEqual(page["completeness"], "page")
                        self.assertIsNotNone(cursor)
                        outer = json.loads(
                            base64.urlsafe_b64decode(
                                str(cursor) + "=" * (-len(str(cursor)) % 4)
                            )
                        )
                        self.assertEqual(set(outer), {"cut", "checkpoint_id", "token"})
                        self.assertEqual(outer["cut"], first_cut)
                        self.assertEqual(outer["checkpoint_id"], checkpoint_id)
                    else:
                        self.assertEqual(page["completeness"], "exhausted")
                        self.assertIsNone(cursor)
                        break

            elapsed = time.perf_counter() - started
            self.assertEqual(meter["violations"], [], meter["violations"])
            self.assertEqual(int(totals["pages"]), expected_pages)
            self.assertEqual(int(totals["items"]), expected)
            self.assertEqual(
                deep_thaw(self.store.read_metadata()), before_metadata
            )
            self.assertLessEqual(
                int(totals["last_quarter_max_statements"]),
                int(totals["first_quarter_max_statements"]) * 1.35 + 32,
                totals,
            )
            self.assertLessEqual(
                int(totals["last_quarter_max_vm_steps"]),
                int(totals["first_quarter_max_vm_steps"]) * 1.50 + 5_000,
                totals,
            )
            result = {
                "mode": mode,
                "records": size,
                "page_size": page_size,
                **totals,
                "elapsed_seconds": round(elapsed, 6),
                "vm_step_quantum": 100,
                "cut": first_cut,
            }
            print(
                "ROOT6_PUBLIC_SCALE_CELL="
                + json.dumps(result, sort_keys=True),
                flush=True,
            )
            return result

        for size in (100, 300, 1_000, 10_000):
            if size != 300:
                grow_branches(size)
            grow_captures(size)
            modes = (
                ("inventory", "search", "changes_since_checkpoint", "hooks", "captures")
                if size != 300
                else ("captures",)
            )
            page_sizes = (25, 8, 1) if size != 300 else (1,)
            for mode in modes:
                for page_size in page_sizes:
                    measurements.append(
                        exhaust(mode, size=size, page_size=page_size)
                    )

        for mode in (
            "inventory",
            "search",
            "changes_since_checkpoint",
            "hooks",
            "captures",
        ):
            for page_size in (1, 8, 25):
                selected = [
                    item
                    for item in measurements
                    if item["mode"] == mode
                    and item["page_size"] == page_size
                    and item["records"] in {100, 1_000, 10_000}
                ]
                self.assertEqual(
                    [item["records"] for item in selected],
                    [100, 1_000, 10_000],
                    selected,
                )
                for smaller, larger in zip(selected, selected[1:]):
                    smaller_count = int(smaller["items"])
                    larger_count = int(larger["items"])
                    near_linear_ratio = (
                        larger_count * larger_count.bit_length()
                    ) / (smaller_count * smaller_count.bit_length())
                    self.assertLessEqual(
                        int(larger["statements"]),
                        int(smaller["statements"])
                        * near_linear_ratio
                        * 1.35
                        + 1_000,
                        selected,
                    )
                    self.assertLessEqual(
                        int(larger["vm_steps"]),
                        int(smaller["vm_steps"])
                        * near_linear_ratio
                        * 1.65
                        + 10_000,
                        selected,
                    )
                    logarithmic_ratio = (
                        larger_count.bit_length() / smaller_count.bit_length()
                    )
                    self.assertLessEqual(
                        int(larger["max_page_statements"]),
                        int(smaller["max_page_statements"])
                        * logarithmic_ratio
                        * 1.35
                        + 32,
                        selected,
                    )
                    # VM work includes both the authenticated projection path
                    # and SQLite's growing digest-index path.  A squared-log
                    # per-page envelope still rejects any linear scan of N.
                    self.assertLessEqual(
                        int(larger["max_page_vm_steps"]),
                        int(smaller["max_page_vm_steps"])
                        * logarithmic_ratio**2
                        * 1.50
                        + 5_000,
                        selected,
                    )

        for mode in (
            "inventory",
            "search",
            "changes_since_checkpoint",
            "hooks",
            "captures",
        ):
            for size in (100, 1_000, 10_000):
                selected = {
                    int(item["page_size"]): item
                    for item in measurements
                    if item["mode"] == mode and item["records"] == size
                }
                self.assertEqual(set(selected), {1, 8, 25})
                one = selected[1]
                for page_size in (8, 25):
                    larger_page = selected[page_size]
                    self.assertLessEqual(
                        int(larger_page["max_page_statements"]),
                        int(one["max_page_statements"]) * (page_size + 2) + 32,
                        selected,
                    )
                    self.assertLessEqual(
                        int(larger_page["max_page_vm_steps"]),
                        int(one["max_page_vm_steps"]) * (page_size + 2) + 5_000,
                        selected,
                    )

        print(
            "ROOT6_PUBLIC_RETRIEVAL_SCALE_QUALIFICATION="
            + json.dumps(measurements, sort_keys=True),
            flush=True,
        )

    def test_hook_projection_is_root6_bound_and_full_audit_rederives_its_owner(self):
        epoch = self._start()
        candidate_id = "candidate:candidate.hook-transition-binding"
        values = ["bound-hook-zero", "bound-hook-one", "bound-hook-two"]
        recorded = self._execute(
            RECORD_CANDIDATE,
            {
                "candidate_id": candidate_id,
                "proposal_kind": "lemma",
                "exact_statement": "The hook projection has one exact root6 origin.",
                "standing": {
                    "status": "open",
                    "basis": "Exercise transition-bound indexed continuation.",
                },
                "obligations": values,
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(recorded["status"], "completed", recorded)
        later = self._execute(
            RECORD_BRANCH,
            {
                "branch_id": "branch:branch.after-hook-binding",
                "question": "Can the exact prior projection remain independently bound?",
                "leverage_fingerprint": "hook-transition-binding",
                "target_hook": "Leave the Candidate origin behind the current cut.",
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(later["status"], "completed", later)

        first = self._query(
            epoch,
            "hooks",
            query="bound-hook-",
            owner_kinds=["candidate"],
            hook_classes=["unresolved"],
            page_size=1,
        )
        self.assertEqual(len(first["items"]), 1)
        self.assertIn(first["items"][0]["value"], values)
        first_value = first["items"][0]["value"]
        self.assertIsNotNone(first["next_cursor"])
        outer = json.loads(
            base64.urlsafe_b64decode(
                first["next_cursor"] + "=" * (-len(first["next_cursor"]) % 4)
            )
        )
        opaque = str(outer["token"])
        sealed = base64.urlsafe_b64decode(
            opaque + "=" * (-len(opaque) % 4)
        )
        cursor_document = json.loads(sealed[:-32])
        position = json.loads(cursor_document["position"])
        descriptor = position["seek"]["hook_after"]["descriptor"]
        strategy_descriptor = position["seek"]["strategy"]["connection_index"]
        with self.store.direct_recovery_read_scope():
            hook_mutations = {
                "root": lambda value: value.__setitem__(
                    "root_digest", "0" * 64
                ),
                "owner": lambda value: value["owner_reference"].__setitem__(
                    "payload_sha256", "0" * 64
                ),
                "origin": lambda value: value.__setitem__(
                    "origin_project_commit", value["origin_project_commit"] + 1
                ),
                "entry-count": lambda value: value.__setitem__(
                    "entry_count", value["entry_count"] + 1
                ),
                "field-count": lambda value: value["field_counts"].__setitem__(
                    "obligations", value["field_counts"]["obligations"] + 1
                ),
            }
            for name, mutate in hook_mutations.items():
                with self.subTest(direct_hook_descriptor=name):
                    altered = json.loads(json.dumps(descriptor))
                    mutate(altered)
                    with self.assertRaises(WorkspaceIntegrityError):
                        self.store.read_root_hook_item(
                            descriptor=altered,
                            hook_class="unresolved",
                            semantic_field="obligations",
                            item_index=1,
                        )

            for name, mutate in (
                (
                    "root",
                    lambda value: value.__setitem__(
                        "root_digest", "0" * 64
                    ),
                ),
                (
                    "owner",
                    lambda value: value["owner_reference"].__setitem__(
                        "payload_sha256", "0" * 64
                    ),
                ),
                (
                    "origin",
                    lambda value: value.__setitem__(
                        "origin_project_commit",
                        value["origin_project_commit"] + 1,
                    ),
                ),
                (
                    "entry-count",
                    lambda value: value.__setitem__(
                        "entry_count", value["entry_count"] + 1
                    ),
                ),
            ):
                with self.subTest(direct_strategy_descriptor=name):
                    altered = json.loads(json.dumps(strategy_descriptor))
                    mutate(altered)
                    with self.assertRaises(WorkspaceIntegrityError):
                        self.store.read_root_strategy_connections(
                            descriptor=altered,
                            owner_reference=descriptor["owner_reference"],
                        )

        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "UPDATE candidate_revision SET payload_json = '{}' "
                "WHERE object_id = ? AND revision = 1",
                (candidate_id.removeprefix("candidate:"),),
            )
            connection.commit()
        second = self._query(
            epoch,
            "hooks",
            query="bound-hook-",
            owner_kinds=["candidate"],
            hook_classes=["unresolved"],
            page_size=1,
            cursor=first["next_cursor"],
        )
        self.assertEqual(len(second["items"]), 1)
        self.assertIn(second["items"][0]["value"], values)
        self.assertNotEqual(second["items"][0]["value"], first_value)
        with self.assertRaises(WorkspaceIntegrityError):
            self.store.verify_integrity()

    def test_capture_continuation_preserves_as_of_pending_coverage(self):
        epoch = self._start()
        captures = sorted(self._capture(epoch, f"coverage-{number}") for number in range(2))
        first = self._query(epoch, "captures", page_size=1)
        covered = self._execute(INTERPRET_MATERIAL, {"judgment": "reviewed_no_current_semantic_delta", "annotation_id": "capture-annotation:later-coverage", "captured_material_id": captures[1], "artifact_ordinal": 0, "exact_scope": "The exact complete artifact.", "coverage": "complete_artifact", "lifecycle": "active"}, executive_epoch_id=epoch)
        self.assertEqual(covered["status"], "completed", covered)
        fresh = MissionInterface(
            store=self.store,
            cas=EvidenceCAS(self.store.paths),
            expected_mission_id="mission.1",
            canonical_snapshot=self.canonical,
        )
        second = self._query(
            epoch,
            "captures",
            page_size=1,
            cursor=first["next_cursor"],
            service=fresh,
        )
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

        fresh = MissionInterface(
            store=self.store,
            cas=EvidenceCAS(self.store.paths),
            expected_mission_id="mission.1",
            canonical_snapshot=self.canonical,
        )
        second = self._query(
            epoch,
            "captures",
            pending_state="fully_covered",
            page_size=1,
            cursor=first["next_cursor"],
            service=fresh,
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

    def test_capture_is_fully_covered_only_after_every_artifact_is_covered(self):
        epoch = self._start()
        blob = replace(
            self.cas.ingest_bytes(
                b"Two-artifact Capture coverage fixture.",
                original_name="two-artifact.txt",
                media_type="text/plain",
                encoding="utf-8",
            ).record,
            availability_state="verified_available",
        )
        capture_id = canonical_raw_capture_id(
            project_id="project.rh",
            capture_kind="output",
            observation_id="observation.coverage.two-artifact",
        )
        self.store.commit_raw_capture(
            record={
                "capture_id": capture_id,
                "mission_id": "mission.1",
                "executive_epoch_id": epoch,
                "capture_kind": "output",
                "observation_id": "observation.coverage.two-artifact",
                "assignment_id": "assignment.coverage.two-artifact",
                "provenance": {"kind": "direct_retrieval_test_fixture"},
                "completion": {"lifecycle": "completed"},
            },
            artifacts=tuple(
                {
                    "ordinal": ordinal,
                    "role": "result",
                    "logical_name": f"artifact-{ordinal}.txt",
                    "blob_sha256": blob.sha256,
                }
                for ordinal in (0, 1)
            ),
            blobs=(blob,),
            lease=self.interface._writer_lease(),
            command_id="capture.coverage.two-artifact",
            actor="coordinating-codex",
        )
        capture_handle = f"capture:{capture_id}"

        def selected(state: str) -> list[dict]:
            return self._query(
                epoch,
                "captures",
                query=capture_id,
                pending_state=state,
            )["items"]

        self.assertEqual([item["id"] for item in selected("current_pending")], [capture_handle])
        self.assertEqual(selected("fully_covered"), [])
        for ordinal in (0, 1):
            covered = self._execute(
                INTERPRET_MATERIAL,
                {
                    "judgment": "reviewed_no_current_semantic_delta",
                    "annotation_id": f"capture-annotation:two-artifact-{ordinal}",
                    "captured_material_id": capture_handle,
                    "artifact_ordinal": ordinal,
                    "exact_scope": f"The exact complete artifact {ordinal}.",
                    "coverage": "complete_artifact",
                    "lifecycle": "active",
                },
                executive_epoch_id=epoch,
            )
            self.assertEqual(covered["status"], "completed", covered)
            if ordinal == 0:
                self.assertEqual(
                    [item["id"] for item in selected("current_pending")],
                    [capture_handle],
                )
                self.assertEqual(selected("fully_covered"), [])

        self.assertEqual(selected("current_pending"), [])
        fully_covered = selected("fully_covered")
        self.assertEqual([item["id"] for item in fully_covered], [capture_handle])
        self.assertEqual(
            [artifact["pending"] for artifact in fully_covered[0]["artifacts"]],
            [False, False],
        )

        removed = self._execute(
            INTERPRET_MATERIAL,
            {
                "judgment": "reviewed_no_current_semantic_delta",
                "annotation_id": "capture-annotation:two-artifact-0",
                "captured_material_id": capture_handle,
                "artifact_ordinal": 0,
                "exact_scope": "The exact complete artifact 0.",
                "coverage": "complete_artifact",
                "lifecycle": "removed",
            },
            executive_epoch_id=epoch,
        )
        self.assertEqual(removed["status"], "completed", removed)
        partial = selected("current_pending")
        self.assertEqual([item["id"] for item in partial], [capture_handle])
        self.assertEqual(
            [artifact["pending"] for artifact in partial[0]["artifacts"]],
            [True, False],
        )
        self.assertEqual(selected("fully_covered"), [])

    def test_capture_retrieval_rejects_an_absent_selected_epoch_chain(self):
        source_epoch = self._start()
        capture_handle = self._capture(source_epoch, "missing-epoch-chain")
        self._fail(source_epoch)
        active_epoch = self._successor("after-missing-capture-epoch")
        cut_project_commit = int(
            self.store.read_metadata()["current_project_commit"]
        )
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "DELETE FROM executive_epoch_event WHERE executive_epoch_id = ?",
                (source_epoch,),
            )
            connection.commit()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "journal reference has no persisted row|prior bound Executive Epoch",
        ):
            with self.store.direct_recovery_read_scope():
                self.store.read_direct_recovery_facts(
                    cut_project_commit=cut_project_commit
                )
        response = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "captures",
                    "purpose": "Reject a Capture whose exact Epoch was removed.",
                    "query": capture_handle.removeprefix("capture:"),
                },
            ),
            executive_epoch_id=active_epoch,
            root_query_context=self.key,
        )
        self.assertEqual(response["status"], "unavailable", response)
        self.assertRegex(
            response["error"]["message"],
            "exact origin|prior (?:bound )?Executive Epoch",
        )

    def test_capture_change_rejects_an_absent_selected_epoch_chain(self):
        checkpoint_epoch = self._start()
        self._capture_pending_material(checkpoint_epoch)
        checkpoint = self._execute(
            CHECKPOINT,
            {},
            executive_epoch_id=checkpoint_epoch,
        )
        self.assertEqual(checkpoint["status"], "completed", checkpoint)
        checkpoint_id = checkpoint["result"]["checkpoint_id"]
        source_epoch = self._successor("capture-change-source")
        self._capture(source_epoch, "capture-change-missing-epoch")
        self._fail(source_epoch)
        active_epoch = self._successor("capture-change-query")
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "DELETE FROM executive_epoch_event WHERE executive_epoch_id = ?",
                (source_epoch,),
            )
            connection.commit()
        response = self.interface.execute_semantic_operation(
            self._request(
                RETRIEVE,
                {
                    "mode": "changes_since_checkpoint",
                    "purpose": "Reject a changed Capture whose Epoch was removed.",
                    "checkpoint_id": checkpoint_id,
                    "kinds": ["capture"],
                    "relations": ["new"],
                },
            ),
            executive_epoch_id=active_epoch,
            root_query_context=self.key,
        )
        self.assertEqual(response["status"], "unavailable", response)
        self.assertRegex(
            response["error"]["message"],
            "exact origin|prior (?:bound )?Executive Epoch",
        )

    def test_raw_capture_writer_rejects_an_authorized_but_unbound_epoch(self):
        epoch = self._authorize()
        blob = replace(
            EvidenceCAS(self.store.paths).ingest_bytes(
                b"An unbound epoch cannot own this synthetic result.",
                original_name="unbound-result.txt",
                media_type="text/plain",
                encoding="utf-8",
            ).record,
            availability_state="verified_available",
        )
        observation_id = "observation.unbound-epoch"
        capture_id = canonical_raw_capture_id(
            project_id="project.rh",
            capture_kind="output",
            observation_id=observation_id,
        )
        before = deep_thaw(self.store.read_metadata())
        with self.assertRaisesRegex(
            StaleCommandError,
            "was not bound before capture",
        ):
            self.store.commit_raw_capture(
                record={
                    "capture_id": capture_id,
                    "mission_id": "mission.1",
                    "executive_epoch_id": epoch,
                    "capture_kind": "output",
                    "observation_id": observation_id,
                    "assignment_id": "assignment.unbound-epoch",
                    "provenance": {"kind": "synthetic_unbound_epoch_fixture"},
                    "completion": {"lifecycle": "completed"},
                },
                artifacts=(
                    {
                        "ordinal": 0,
                        "role": "result",
                        "logical_name": "unbound-result.txt",
                        "blob_sha256": blob.sha256,
                    },
                ),
                blobs=(blob,),
                lease=self.interface._writer_lease(),
                command_id="capture.unbound-epoch",
                actor="coordinating-codex",
            )
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_capture_epoch_proof_reuse_is_exact_snapshot_scoped(self):
        epoch = self._start()
        chain = self.store.read_executive_epoch_events(executive_epoch_id=epoch)
        bound = next(int(item["project_commit_no"]) for item in chain if item["event_kind"] == "bound")
        arguments = {"project_id": "project.rh", "mission_id": "mission.1",
                     "executive_epoch_id": epoch, "origin_commit": bound + 1, "stale": False}
        prove = store_module._require_raw_capture_epoch_before_origin
        read_chain = store_module._read_executive_epoch_events_from_connection
        authenticate = store_module._require_root_retrieval_epoch_chain_origins
        with self.store.direct_recovery_read_scope():
            connection = self.store._direct_recovery_read_connection.get()
            with mock.patch.object(store_module, "_read_executive_epoch_events_from_connection", wraps=read_chain) as reads, \
                    mock.patch.object(store_module, "_require_root_retrieval_epoch_chain_origins", wraps=authenticate) as origins:
                prove(connection, **arguments)
                prove(connection, **{**arguments, "origin_commit": bound + 2})
                self.assertEqual((reads.call_count, origins.call_count), (1, 1))
                with self.assertRaisesRegex(WorkspaceIntegrityError, "prior bound Executive Epoch"):
                    prove(connection, **{**arguments, "origin_commit": bound})
                self.assertEqual((reads.call_count, origins.call_count), (1, 1))
                # A writer admission and distinct scopes cannot consume this
                # read-only proof, even while the same ContextVar is installed.
                prove(connection, **{**arguments, "stale": True})
                self.assertEqual((reads.call_count, origins.call_count), (2, 2))
                with self.assertRaisesRegex(WorkspaceIntegrityError, "prior bound Executive Epoch"):
                    prove(connection, **{**arguments, "mission_id": "mission.other"})
                with self.assertRaises(WorkspaceIntegrityError):
                    prove(connection, **{**arguments, "project_id": "project.other"})
                self.assertEqual(reads.call_count, 4)
                with closing(store_module.open_snapshot_connection(self.store.paths.database)) as another:
                    another.execute("BEGIN")
                    prove(another, **arguments)
                    prove(another, **arguments)
                self.assertEqual(reads.call_count, 6)
        self.assertIsNone(store_module._ACTIVE_DIRECT_RECOVERY_EPOCH_PROOFS.get())

        # Generic audit/migration history caches are not immutable read-scope
        # proof authority. Both calls must still validate the exact Epoch.
        with self.store.snapshot_connection() as connection, \
                mock.patch.object(store_module, "_read_executive_epoch_events_from_connection", wraps=read_chain) as reads:
            token = store_module._ACTIVE_EXPLICIT_HISTORY_READ_CACHE.set((connection, {}))
            try:
                prove(connection, **arguments)
                prove(connection, **arguments)
            finally:
                store_module._ACTIVE_EXPLICIT_HISTORY_READ_CACHE.reset(token)
            self.assertEqual(reads.call_count, 2)

        # A failed proof is never cached. A fresh snapshot after normal exit
        # redoes authentication, and exceptional exit clears its proof too.
        with self.assertRaisesRegex(RuntimeError, "fixture snapshot exit"):
            with self.store.direct_recovery_read_scope(), \
                    mock.patch.object(store_module, "_require_root_retrieval_epoch_chain_origins",
                        side_effect=[WorkspaceIntegrityError("fixture origin failure"), None]) as origins:
                connection = self.store._direct_recovery_read_connection.get()
                with self.assertRaisesRegex(WorkspaceIntegrityError, "fixture origin failure"):
                    prove(connection, **arguments)
                prove(connection, **arguments)
                self.assertEqual(origins.call_count, 2)
                raise RuntimeError("fixture snapshot exit")
        self.assertIsNone(store_module._ACTIVE_DIRECT_RECOVERY_EPOCH_PROOFS.get())
        self.assertIsNone(self.store._direct_recovery_read_connection.get())
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute("DELETE FROM executive_epoch_event WHERE executive_epoch_id=?", (epoch,))
            connection.commit()
        with self.store.direct_recovery_read_scope(), self.assertRaisesRegex(WorkspaceIntegrityError, "prior bound Executive Epoch"):
            prove(self.store._direct_recovery_read_connection.get(), **arguments)

    def test_capture_epoch_binding_rejects_nonmonotonic_terminal_history(self):
        impossible_chain = (
            {
                "mission_id": "mission.1",
                "event_kind": "authorized",
                "project_commit_no": 10,
            },
            {
                "mission_id": "mission.1",
                "event_kind": "bound",
                "project_commit_no": 20,
            },
            {
                "mission_id": "mission.1",
                "event_kind": "failed_before_checkpoint",
                "project_commit_no": 15,
            },
        )
        with (
            closing(sqlite3.connect(":memory:")) as connection,
            mock.patch.object(
                store_module,
                "_read_executive_epoch_events_from_connection",
                return_value=impossible_chain,
            ),
            mock.patch.object(
                store_module,
                "_require_root_retrieval_epoch_chain_origins",
            ),
            self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "prior bound Executive Epoch",
            ),
        ):
            store_module._require_raw_capture_epoch_before_origin(
                connection,
                project_id="project.rh",
                mission_id="mission.1",
                executive_epoch_id="epoch.impossible",
                origin_commit=25,
                stale=False,
            )

    def test_exact_capture_read_and_replay_require_the_prior_bound_epoch(self):
        epoch = self._start()
        blob = replace(
            EvidenceCAS(self.store.paths).ingest_bytes(
                b"Exact replay must retain its bound Epoch lineage.",
                original_name="bound-replay.txt",
                media_type="text/plain",
                encoding="utf-8",
            ).record,
            availability_state="verified_available",
        )
        observation_id = "observation.bound-replay"
        capture_id = canonical_raw_capture_id(
            project_id="project.rh",
            capture_kind="output",
            observation_id=observation_id,
        )
        record = {
            "capture_id": capture_id,
            "mission_id": "mission.1",
            "executive_epoch_id": epoch,
            "capture_kind": "output",
            "observation_id": observation_id,
            "assignment_id": "assignment.bound-replay",
            "provenance": {"kind": "synthetic_bound_replay_fixture"},
            "completion": {"lifecycle": "completed"},
        }
        artifacts = (
            {
                "ordinal": 0,
                "role": "result",
                "logical_name": "bound-replay.txt",
                "blob_sha256": blob.sha256,
            },
        )
        command_id = "capture.bound-replay"
        self.store.commit_raw_capture(
            record=record,
            artifacts=artifacts,
            blobs=(blob,),
            lease=self.interface._writer_lease(),
            command_id=command_id,
            actor="coordinating-codex",
        )
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "DELETE FROM executive_epoch_event WHERE executive_epoch_id = ?",
                (epoch,),
            )
            connection.commit()

        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "prior bound Executive Epoch",
        ):
            self.store.read_raw_capture(capture_id)
        before_replay = deep_thaw(self.store.read_metadata())
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "prior bound Executive Epoch",
        ):
            self.store.commit_raw_capture(
                record=record,
                artifacts=artifacts,
                blobs=(blob,),
                lease=self.interface._writer_lease(),
                command_id=command_id,
                actor="coordinating-codex",
            )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "prior bound Executive Epoch",
        ):
            self.store.commit_raw_capture(
                record=record,
                artifacts=artifacts,
                blobs=(blob,),
                lease=self.interface._writer_lease(),
                command_id=f"{command_id}.semantic-noop",
                actor="coordinating-codex",
            )
        self.assertEqual(deep_thaw(self.store.read_metadata()), before_replay)

    def test_raw_capture_semantic_noop_authenticates_its_historical_origin(self):
        epoch = self._start()
        blob = replace(
            EvidenceCAS(self.store.paths).ingest_bytes(
                b"A semantic no-op still depends on exact historical custody.",
                original_name="capture-noop-origin.txt",
                media_type="text/plain",
                encoding="utf-8",
            ).record,
            availability_state="verified_available",
        )
        observation_id = "observation.capture-noop-origin"
        capture_id = canonical_raw_capture_id(
            project_id="project.rh",
            capture_kind="output",
            observation_id=observation_id,
        )
        record = {
            "capture_id": capture_id,
            "mission_id": "mission.1",
            "executive_epoch_id": epoch,
            "capture_kind": "output",
            "observation_id": observation_id,
            "assignment_id": "assignment.capture-noop-origin",
            "provenance": {"kind": "semantic_noop_origin_fixture"},
            "completion": {"lifecycle": "completed"},
        }
        artifacts = (
            {
                "ordinal": 0,
                "role": "result",
                "logical_name": "capture-noop-origin.txt",
                "blob_sha256": blob.sha256,
            },
        )
        created = self.store.commit_raw_capture(
            record=record,
            artifacts=artifacts,
            blobs=(blob,),
            lease=self.interface._writer_lease(),
            command_id="capture.noop-origin.created",
            actor="coordinating-codex",
        )
        self._capture(epoch, "capture-noop-origin-later")
        before_healthy_noop = deep_thaw(self.store.read_metadata())
        healthy_noop_command = "capture.noop-origin.healthy-different-command"
        healthy_noop = self.store.commit_raw_capture(
            record=record,
            artifacts=artifacts,
            blobs=(blob,),
            lease=self.interface._writer_lease(),
            command_id=healthy_noop_command,
            actor="coordinating-codex",
        )
        self.assertTrue(healthy_noop.replayed)
        self.assertTrue(healthy_noop.result["semantic_noop"])
        self.assertEqual(
            deep_thaw(self.store.read_metadata()),
            before_healthy_noop,
        )
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM command_result WHERE command_id = ?",
                        (healthy_noop_command,),
                    ).fetchone()[0]
                ),
                0,
            )
            stored_writes = json.loads(
                str(
                    connection.execute(
                        "SELECT auxiliary_writes_json FROM transition_journal "
                        "WHERE project_commit_no = ?",
                        (created.project_commit,),
                    ).fetchone()[0]
                )
            )
            next(
                item for item in stored_writes if item["table"] == "raw_capture"
            )["row_digest"] = "f" * 64
            connection.execute(
                "UPDATE transition_journal SET auxiliary_writes_json = ? "
                "WHERE project_commit_no = ?",
                (
                    canonical_json_bytes(stored_writes).decode("utf-8"),
                    created.project_commit,
                ),
            )
            connection.commit()

        before_noop = deep_thaw(self.store.read_metadata())
        failed_noop_command = "capture.noop-origin.after-corruption"
        with self.assertRaises(WorkspaceIntegrityError):
            self.store.commit_raw_capture(
                record=record,
                artifacts=artifacts,
                blobs=(blob,),
                lease=self.interface._writer_lease(),
                command_id=failed_noop_command,
                actor="coordinating-codex",
            )
        self.assertEqual(deep_thaw(self.store.read_metadata()), before_noop)
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM command_result WHERE command_id = ?",
                        (failed_noop_command,),
                    ).fetchone()[0]
                ),
                0,
            )

    def test_capture_dependent_reads_writes_noops_and_replays_require_exact_custody(self):
        source_epoch = self._start()
        capture_id = self._capture(
            source_epoch,
            "dependent-custody",
        ).removeprefix("capture:")
        self._fail(source_epoch)
        active_epoch = self._successor("dependent-custody-active")
        replacement_capture_id = self._capture(
            active_epoch,
            "dependent-custody-replacement",
        ).removeprefix("capture:")
        authority = self.interface._direct_epoch_authority(active_epoch)
        self.assertIsNotNone(authority)
        assert authority is not None
        scope = {
            "artifact_ordinal": 0,
            "coverage": "complete artifact",
            "description": "The exact Capture artifact under test.",
        }
        annotation = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id="dependent-custody",
            capture_id=capture_id,
            exact_scope=scope,
            lifecycle="active",
        )
        annotation_command = "capture-annotation.dependent-custody"
        commit_capture_scope_annotation(
            self.store,
            record=annotation,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id=annotation_command,
        )
        evidence = prepare_evidence_meaning(
            authority=authority,
            evidence_id="dependent-custody",
            statement="One exact Capture is retained for the custody regression.",
            exact_scope="The exact Capture artifact only.",
            strength="heuristic",
            semantic_role="result",
            authority_basis="current executive interpretation",
            sources=(
                CaptureScope(
                    capture_id=capture_id,
                    artifact_ordinal=0,
                    exact_scope={
                        "description": "The exact Capture artifact under test.",
                        "coverage": "complete artifact",
                    },
                ),
            ),
            non_inferences=("No general result follows from this fixture.",),
            limitations=("This is a custody regression fixture.",),
        )
        evidence_command = "evidence.dependent-custody"
        commit_evidence_meaning(
            self.store,
            record=evidence,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id=evidence_command,
        )
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "DELETE FROM executive_epoch_event WHERE executive_epoch_id = ?",
                (source_epoch,),
            )
            connection.commit()
        before = deep_thaw(self.store.read_metadata())

        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "prior bound Executive Epoch|journal reference has no persisted row",
        ):
            self.store.read_capture_scope_annotation("dependent-custody")
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "prior bound Executive Epoch|journal reference has no persisted row",
        ):
            self.store.list_mission_capture_scope_annotation_heads("mission.1")
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "prior bound Executive Epoch|journal reference has no persisted row",
        ):
            with self.store.direct_recovery_read_scope():
                self.store.read_root_owner_at_cut(
                    kind="evidence",
                    identity=evidence.evidence.evidence_id,
                    cut_project_commit=int(before["current_project_commit"]),
                )
        for record, command_id, commit in (
            (annotation, annotation_command, commit_capture_scope_annotation),
            (evidence, evidence_command, commit_evidence_meaning),
        ):
            with self.subTest(replay=command_id), self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "prior bound Executive Epoch|journal reference has no persisted row",
            ):
                commit(
                    self.store,
                    record=record,
                    lease=self.interface._writer_lease(),
                    actor="coordinating-codex",
                    command_id=command_id,
                )
            with self.subTest(noop=command_id), self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "prior bound Executive Epoch|journal reference has no persisted row",
            ):
                commit(
                    self.store,
                    record=record,
                    lease=self.interface._writer_lease(),
                    actor="coordinating-codex",
                    command_id=f"{command_id}.semantic-noop",
                )

        new_annotation = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id="dependent-custody-new",
            capture_id=capture_id,
            exact_scope=scope,
            lifecycle="active",
        )
        new_evidence = prepare_evidence_meaning(
            authority=authority,
            evidence_id="dependent-custody-new",
            statement="A new interpretation cannot rely on corrupted custody.",
            exact_scope="The exact Capture artifact only.",
            strength="heuristic",
            semantic_role="result",
            authority_basis="current executive interpretation",
            sources=(
                CaptureScope(
                    capture_id=capture_id,
                    artifact_ordinal=0,
                    exact_scope={
                        "description": "The exact Capture artifact under test.",
                        "coverage": "complete artifact",
                    },
                ),
            ),
            non_inferences=("No general result follows from this fixture.",),
            limitations=("This is a custody regression fixture.",),
        )
        for record, command_id, commit in (
            (
                new_annotation,
                "capture-annotation.dependent-custody-new",
                commit_capture_scope_annotation,
            ),
            (
                new_evidence,
                "evidence.dependent-custody-new",
                commit_evidence_meaning,
            ),
        ):
            with self.subTest(new_write=command_id), self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "prior bound Executive Epoch|journal reference has no persisted row",
            ):
                commit(
                    self.store,
                    record=record,
                    lease=self.interface._writer_lease(),
                    actor="coordinating-codex",
                    command_id=command_id,
                )

        moved_evidence = prepare_evidence_meaning(
            authority=authority,
            evidence_id=evidence.evidence.evidence_id,
            statement="The replacement Capture would supersede the first source.",
            exact_scope="The exact replacement Capture artifact only.",
            strength="heuristic",
            semantic_role="result",
            authority_basis="current executive interpretation",
            sources=(
                CaptureScope(
                    capture_id=replacement_capture_id,
                    artifact_ordinal=0,
                    exact_scope={
                        "description": "The exact replacement Capture artifact.",
                        "coverage": "complete artifact",
                    },
                ),
            ),
            non_inferences=("No general result follows from this fixture.",),
            limitations=("This is a custody regression fixture.",),
            expected_head_revision=evidence.evidence.revision,
            expected_head_payload_digest=evidence.payload_digest,
        )
        for record, command_id, commit in (
            (
                moved_evidence,
                "evidence.dependent-custody-move",
                commit_evidence_meaning,
            ),
        ):
            with self.subTest(move=command_id), self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "prior bound Executive Epoch|journal reference has no persisted row",
            ):
                commit(
                    self.store,
                    record=record,
                    lease=self.interface._writer_lease(),
                    actor="coordinating-codex",
                    command_id=command_id,
                )
        self.assertEqual(deep_thaw(self.store.read_metadata()), before)

    def test_old_evidence_and_annotation_replays_authenticate_the_original_effect(self):
        epoch = self._start()
        first_capture_id = self._capture(
            epoch,
            "old-replay-effect-first",
        ).removeprefix("capture:")
        second_capture_id = self._capture(
            epoch,
            "old-replay-effect-second",
        ).removeprefix("capture:")
        authority = self.interface._direct_epoch_authority(epoch)
        self.assertIsNotNone(authority)
        assert authority is not None

        def evidence_revision(
            capture_id: str,
            *,
            expected_revision: int | None = None,
            expected_digest: str | None = None,
        ):
            return prepare_evidence_meaning(
                authority=authority,
                evidence_id="old-replay-effect",
                statement=f"Exact replay source is {capture_id}.",
                exact_scope="One exact Capture artifact.",
                strength="heuristic",
                semantic_role="result",
                authority_basis="current executive interpretation",
                sources=(
                    CaptureScope(
                        capture_id=capture_id,
                        artifact_ordinal=0,
                        exact_scope={
                            "description": "The exact replay Capture artifact.",
                            "coverage": "complete artifact",
                        },
                    ),
                ),
                non_inferences=("No broader result follows.",),
                limitations=("Replay-effect custody fixture only.",),
                expected_head_revision=expected_revision,
                expected_head_payload_digest=expected_digest,
            )

        first_evidence = evidence_revision(first_capture_id)
        evidence_command = "evidence.old-replay-effect"
        first_evidence_outcome = commit_evidence_meaning(
            self.store,
            record=first_evidence,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id=evidence_command,
        )
        second_evidence = evidence_revision(
            second_capture_id,
            expected_revision=first_evidence.evidence.revision,
            expected_digest=first_evidence.payload_digest,
        )
        commit_evidence_meaning(
            self.store,
            record=second_evidence,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id="evidence.old-replay-effect.advance",
        )
        before_evidence_replay = deep_thaw(self.store.read_metadata())
        evidence_replay = commit_evidence_meaning(
            self.store,
            record=first_evidence,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id=evidence_command,
        )
        self.assertTrue(evidence_replay.replayed)
        self.assertEqual(
            evidence_replay.project_commit,
            first_evidence_outcome.project_commit,
        )
        self.assertEqual(
            deep_thaw(self.store.read_metadata()),
            before_evidence_replay,
        )
        self.assertEqual(
            self.store.read_evidence_meaning_revision(
                first_evidence.evidence.evidence_id
            )["record"]["revision"],
            2,
        )

        annotation_scope = {
            "artifact_ordinal": 0,
            "coverage": "complete artifact",
            "description": "The exact replay annotation scope.",
        }
        first_annotation = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id="old-replay-effect",
            capture_id=first_capture_id,
            exact_scope=annotation_scope,
            lifecycle="active",
        )
        annotation_command = "capture-annotation.old-replay-effect"
        first_annotation_outcome = commit_capture_scope_annotation(
            self.store,
            record=first_annotation,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id=annotation_command,
        )
        second_annotation = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id="old-replay-effect",
            capture_id=first_capture_id,
            exact_scope=annotation_scope,
            lifecycle="removed",
            expected_head_revision=first_annotation.revision,
            expected_head_payload_digest=first_annotation.payload_digest,
        )
        commit_capture_scope_annotation(
            self.store,
            record=second_annotation,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id="capture-annotation.old-replay-effect.advance",
        )
        before_annotation_replay = deep_thaw(self.store.read_metadata())
        annotation_replay = commit_capture_scope_annotation(
            self.store,
            record=first_annotation,
            lease=self.interface._writer_lease(),
            actor="coordinating-codex",
            command_id=annotation_command,
        )
        self.assertTrue(annotation_replay.replayed)
        self.assertEqual(
            annotation_replay.project_commit,
            first_annotation_outcome.project_commit,
        )
        self.assertEqual(
            deep_thaw(self.store.read_metadata()),
            before_annotation_replay,
        )
        self.assertEqual(
            self.store.read_capture_scope_annotation(
                first_annotation.annotation_id
            )["revision"],
            2,
        )

        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            connection.execute(
                "DELETE FROM evidence_capture_source "
                "WHERE evidence_id = ? AND evidence_revision = 1",
                (first_evidence.evidence.evidence_id,),
            )
            connection.execute(
                "DELETE FROM capture_scope_annotation_revision "
                "WHERE annotation_id = ? AND revision = 1",
                (first_annotation.annotation_id,),
            )
            connection.commit()
        before_failed_replays = deep_thaw(self.store.read_metadata())
        for record, command_id, commit in (
            (first_evidence, evidence_command, commit_evidence_meaning),
            (first_annotation, annotation_command, commit_capture_scope_annotation),
        ):
            with self.subTest(command_id=command_id), self.assertRaises(
                WorkspaceIntegrityError
            ):
                commit(
                    self.store,
                    record=record,
                    lease=self.interface._writer_lease(),
                    actor="coordinating-codex",
                    command_id=command_id,
                )
            self.assertEqual(
                deep_thaw(self.store.read_metadata()),
                before_failed_replays,
            )
        self.assertEqual(
            self.store.read_evidence_meaning_revision(
                first_evidence.evidence.evidence_id
            )["record"]["revision"],
            2,
        )
        self.assertEqual(
            self.store.read_capture_scope_annotation(
                first_annotation.annotation_id
            )["revision"],
            2,
        )

    def test_direct_recovery_rejects_an_unjournaled_capture_artifact(self):
        epoch = self._start()
        capture_id = self._capture(
            epoch,
            "extra-artifact",
        ).removeprefix("capture:")
        cut_project_commit = int(
            self.store.read_metadata()["current_project_commit"]
        )
        with closing(sqlite3.connect(self.store.paths.database)) as connection:
            artifact = connection.execute(
                "SELECT role, logical_name, blob_sha256 "
                "FROM raw_capture_artifact WHERE capture_id = ? AND ordinal = 0",
                (capture_id,),
            ).fetchone()
            self.assertIsNotNone(artifact)
            assert artifact is not None
            connection.execute(
                "INSERT INTO raw_capture_artifact("
                "capture_id, ordinal, role, logical_name, blob_sha256"
                ") VALUES (?, 1, ?, ?, ?)",
                (
                    capture_id,
                    str(artifact[0]),
                    f"extra-{artifact[1]}",
                    str(artifact[2]),
                ),
            )
            connection.commit()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "artifact inventory differs from authoritative journal history",
        ):
            with self.store.direct_recovery_read_scope():
                self.store.read_direct_recovery_facts(
                    cut_project_commit=cut_project_commit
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

    def test_all_usage_examples_validate_and_shared_read_keeps_its_own_request_shape(self):
        from research_core.executive_orientation import ROOT_RETRIEVAL_MODES

        guide = deep_thaw(project_model_usage(for_operation=RETRIEVE))
        modes = {item["properties"]["mode"]["const"] for item in guide["input_schema"]["oneOf"]}
        self.assertEqual(modes, set(ROOT_RETRIEVE_MODES))
        self.assertEqual(set(ROOT_RETRIEVAL_MODES), modes - {"publication_result"})
        # Existing owner projects validated call examples; validate them again
        # here through the actual model request parser, not JSON-schema alone.
        for example in guide["examples"]:
            call = example["call"]
            validate_semantic_request(fixtures.DirectMissionInterfaceTests._request(call["operation"], call["input"]))
        # All workers use the shared read contract, without a historical grant
        # or executive semantic-operation envelope. Root discovery modes still
        # belong to the root interface; shared reads have their own selections.
        for selection in (
            {"mode": "read", "purpose": "Read shared research.", "ids": ["branch:branch.theta.1@1"]},
            {"mode": "read", "purpose": "Read the exact release claim.", "ids": ["canonical:claims/claim.T-001@0"]},
            {"mode": "canonical_items", "purpose": "Find adjudicated claim publications."},
            {"mode": "search", "purpose": "Search shared research.", "query": "theta"},
            {"mode": "history_search", "purpose": "Search retained research.", "query": "theta", "fields": ["content"]},
        ):
            request = {"mode": "retrieve", "selection": selection}
            self.assertEqual(deep_thaw(validate_research_read_request(request)), request)
        for mode in set(ROOT_RETRIEVE_MODES) - {"read", "search", "canonical_items", *HISTORICAL_RETRIEVE_MODES, *DISCOVERY_RETRIEVE_MODES}:
            selection = {"mode": mode, "purpose": "Root-only bounded discovery."}
            if mode == "checkpoint":
                selection["section"] = "summary"
            elif mode == "publication_result":
                selection = {"mode": mode, "command_id": "scientific-publication.exact"}
            with self.assertRaises(MissionOperationContractError):
                validate_research_read_request({"mode": "retrieve", "selection": selection})


if __name__ == "__main__":
    unittest.main(
        argv=[
            argument
            for argument in sys.argv
            if argument != _ROOT6_PUBLIC_RETRIEVAL_SCALE_FLAG
        ]
    )
