from __future__ import annotations

import copy
import hashlib
import sys
import tempfile
import unittest
from dataclasses import fields
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
for value in (PACKAGE_ROOT, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.context_catalog import (  # noqa: E402
    ComposedContext,
    ContextRevisionRecord,
    PersistedContextRevision,
    ContextSelection,
    _issue_test_context_execution_policy,
    _issue_test_context_source_snapshot,
    compose_authored_context,
    commit_context_revision,
    commit_native_context_judgment,
    commit_authored_context_evidence,
    context_reference_key,
    issue_context_assignment,
    issue_context_catalog,
    issue_context_revision,
    issue_executive_context_source,
    issue_native_context_judgment,
    issue_native_delegation_context_assignment,
    issue_context_selection,
    rebind_composed_context,
    read_context_revision,
)
from research_core.context_manifest import (  # noqa: E402
    CONTEXT_MANIFEST_SCHEMA_VERSION,
    validate_context_manifest,
    validate_context_manifest_document,
)
from research_core.context_projection import (  # noqa: E402
    SESSION_EXECUTION_RESPONSE_INSTRUCTION,
    _render_test_composed_context,
    render_composed_context,
)
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_executive import (  # noqa: E402
    DirectExecutiveEpochAuthority,
    ExecutiveEpochAuthority,
    OwnerRevisionRef,
    commit_executive_epoch,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    prepare_executive_epoch_record,
    reissue_direct_executive_epoch_authority,
)
from research_core.mission_model import MissionBundle, validate_mission_bundle  # noqa: E402
from research_core.mission_semantic_output import (  # noqa: E402
    SemanticOutputContract,
    semantic_output_contract,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_projections import (  # noqa: E402
    project_autonomous_context,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
    WorkspaceIntegrityError,
    WorkspaceStore,
)
from research_core_test_support import mission_runtime_bootstrap_document  # noqa: E402


def _digest(value: object) -> str:
    raw = value if isinstance(value, bytes) else canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


def _execution_contract(
    composed: ComposedContext,
    semantic_contract: SemanticOutputContract,
) -> dict[str, object]:
    document = composed.manifest.document
    return {
        "project_id": document["project_id"],
        "mission_id": document["mission_id"],
        "mission_revision": document["mission_revision"],
        "session_id": document["session_id"],
        "session_revision": document["session_revision"],
        "context_id": document["context_id"],
        "context_revision": document["revision"],
        "session_function": document["session_function"],
        "input_references": deep_thaw(document["input_references"]),
        "output_contract_sha256": document["semantic_contract_sha256"],
        **deep_thaw(semantic_contract.to_mapping()),
        "response_instruction": SESSION_EXECUTION_RESPONSE_INSTRUCTION,
    }


class ContextManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.canonical = loaded.value
        projected = project_autonomous_context(cls.canonical)
        if not projected.ok or projected.value is None:
            raise AssertionError(projected.failure)
        cls.projections = projected.value
        cls.semantic_contract = semantic_output_contract(
            REPO_ROOT,
            "research_synthesis_outcome",
        )

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        self.bundle = validated.value
        self.store, self.lease, self.cas = self._initialize_runtime(
            "primary",
            self.bundle,
        )
        self.authority = self._open_epoch(
            self.store,
            self.lease,
            self.cas,
            epoch_id="epoch.context.1",
            command_id="context.epoch.open.1",
        )

    def _open_direct_epoch(self) -> DirectExecutiveEpochAuthority:
        mission_head = self.store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, "mission.1")
        )
        self.assertIsNotNone(mission_head)
        assert mission_head is not None
        epoch_id = "epoch.direct-context.1"
        authorized = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=epoch_id,
            mission_root=OwnerRevisionRef(
                "mission",
                "mission.1",
                mission_head.reference.revision,
                mission_head.payload_digest,
            ),
            predecessor_checkpoint=None,
        )
        bound = prepare_direct_executive_epoch_bound_event(
            executive_epoch_id=epoch_id,
            mission_id="mission.1",
            goal_thread_id="goal-thread:direct-context-test",
            workspace_root="C:/work/rh",
        )
        authority_digest = str(
            self.store.read_metadata()["canonical_authority_digest"]
        )
        self.store.authorize_executive_epoch(
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            event=authorized,
            lease=self.lease,
            command_id="context.direct.authorize",
            actor="coordinating-codex",
            expected_canonical_authority_digest=authority_digest,
        )
        self.store.bind_executive_epoch(
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            event=bound,
            expected_event_ordinal=1,
            expected_event_digest=authorized.digest_sha256,
            lease=self.lease,
            command_id="context.direct.bind",
            actor="coordinating-codex",
            expected_canonical_authority_digest=authority_digest,
        )

        event_readbacks = self.store.read_active_executive_epoch("mission.1")
        self.assertIsNotNone(event_readbacks)
        assert event_readbacks is not None
        return reissue_direct_executive_epoch_authority(
            event_readbacks=event_readbacks,
            project_id="project.rh",
            root_identity=self.store.paths.root_identity,
            canonical_authority_digest=authority_digest,
        )

    def _initialize_runtime(self, name: str, bundle: MissionBundle):
        paths = WorkspacePaths.from_root(Path(self.temporary.name) / name)
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="context-contract-test",
        )
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner=f"context-contract-test:{name}",
            creation_basis="disposable-context-contract",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            bundle,
            lease=lease,
            command_id=f"context.bootstrap.{name}",
            actor="context-contract-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return store, lease, EvidenceCAS(store.paths)

    @staticmethod
    def _resource_limits() -> dict[str, object]:
        return {
            "allowed_network_scopes": [],
            "allowed_filesystem_scopes": ["disposable_workspace"],
            "allowed_effects": ["noncanonical_research_state"],
        }

    def _open_epoch(
        self,
        store: WorkspaceStore,
        lease,
        cas: EvidenceCAS,
        *,
        epoch_id: str,
        command_id: str,
    ) -> ExecutiveEpochAuthority:
        record = prepare_executive_epoch_record(
            store,
            cas=cas,
            mission_id="mission.1",
            executive_epoch_id=epoch_id,
            objective="Author one bounded noncanonical research Context.",
            non_goals=("Do not choose Strategy or mutate canonical mathematics.",),
            resource_limits=self._resource_limits(),
            validation_criteria=("Bind every catalog fact exactly once.",),
            stopping_conditions=("Checkpoint before resource exhaustion.",),
            goal_thread_id=f"goal-thread:{epoch_id}",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-12T04:00:00Z",
        )
        committed = commit_executive_epoch(
            store,
            cas=cas,
            record=record,
            lease=lease,
            command_id=command_id,
            actor="coordinating-codex",
        )
        self.assertIsNotNone(committed.authority)
        assert committed.authority is not None
        return committed.authority

    def _execution_policy(self, bundle: MissionBundle):
        authorization = next(
            item
            for item in bundle.document["authorizations"]
            if item["authorization_id"]
            == bundle.document["effective_authorization_id"]
        )
        return _issue_test_context_execution_policy(
            mission_authorization=authorization,
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            model_profile="fake-model.v1",
            reasoning_effort="not_applicable",
            principal_id="context-contract-test",
            allowed_security_classifications=authorization[
                "allowed_security_classifications"
            ],
            execution_policy_requirements={
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            supported_media_types=("application/octet-stream", "text/plain"),
            supported_encodings=("utf-8",),
            binary_encoding_supported=True,
            staged_input_supported=True,
            prompt_transport="stdin_prompt",
            prompt_measurement_profile="utf8_bytes_v1",
            max_prompt_bytes=10_000_000,
            max_prompt_units=10_000_000,
            qualification_receipt_sha256=_digest(
                {"kind": "test_provider_input_qualification", "revision": 1}
            ),
            provider_input_capability_sha256=_digest(
                {"kind": "test_provider_input_capability", "revision": 1}
            ),
        )

    def _catalog(
        self,
        *,
        max_references: int = 10_000,
        evidence_documents=(),
    ):
        bundle = self.store.read_mission_runtime_snapshot().mission_bundle
        execution_policy = self._execution_policy(bundle)
        assignment_result = issue_context_assignment(
            bundle,
            self.semantic_contract,
            execution_policy,
            topology="branch_work",
            session_id="session.context.branch.1",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
        )
        self.assertTrue(assignment_result.ok, assignment_result.failure)
        assert assignment_result.value is not None
        source = _issue_test_context_source_snapshot(
            self.canonical,
            self.projections,
            bundle,
            assignment_result.value,
            self.semantic_contract,
            evidence_documents=evidence_documents,
            context_budget_ceilings={
                "max_utf8_bytes": 10_000_000,
                "max_references": max_references,
                "max_attachment_count": 100,
                "max_attachment_bytes": 128 * 1024 * 1024,
            },
        )
        issued = issue_context_catalog(source)
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        return source, issued.value, assignment_result.value, source.validation_policy

    def test_formal_context_resolves_evidence_by_durable_payload_digest(self) -> None:
        payload = {
            "evidence_id": "evidence.context-payload.1",
            "revision": 1,
            "availability_state": "verified_available",
            "canonical_effect": "none",
            "content": "one exact noncanonical research observation",
        }
        payload_sha256 = _digest(payload)
        blob = b"one exact noncanonical research observation\n"
        evidence_document = {
            "evidence_id": payload["evidence_id"],
            "revision": payload["revision"],
            "payload": payload,
            "payload_sha256": payload_sha256,
            "closure_id": "closure.context-payload.1",
            "closure_digest": _digest({"closure_id": "closure.context-payload.1"}),
            "blobs": [
                {
                    "role": "primary_material",
                    "ordinal": 0,
                    "sha256": _digest(blob),
                    "byte_length": len(blob),
                    "media_type": "text/plain",
                    "encoding": "utf-8",
                    "inline_utf8": blob.decode("utf-8"),
                    "attachment": None,
                }
            ],
            "relations": [],
            "provenance": [],
            "independence_disclosures": [],
            "is_current_head": True,
            "reachability": [
                {
                    "reason": "current evidence head",
                    "path": [
                        {
                            "kind": "evidence",
                            "identity": payload["evidence_id"],
                            "revision": payload["revision"],
                            "payload_sha256": payload_sha256,
                        }
                    ],
                }
            ],
        }
        _source, catalog, assignment, policy = self._catalog(
            evidence_documents=(evidence_document,)
        )
        evidence_entry = next(
            item
            for item in catalog.document["entries"]
            if item["reference"]["kind"] == "evidence"
            and item["reference"]["identity"] == payload["evidence_id"]
        )
        self.assertEqual(evidence_entry["reference"]["payload_sha256"], payload_sha256)
        self.assertNotEqual(_digest(evidence_entry["record"]), payload_sha256)

        selection = self._selection(catalog, assignment, policy)
        self.assertTrue(selection.ok, selection.failure)
        composed = compose_authored_context(
            catalog,
            assignment,
            policy,
            self.semantic_contract,
            selection.value,
            store=self.store,
            cas=self.cas,
            context_id="context.evidence-payload.1",
            repo_root=REPO_ROOT,
        )
        self.assertTrue(composed.ok, composed.failure)
        rendered = _render_test_composed_context(
            self.canonical,
            self.projections,
            composed.value,
            session_execution_contract=_execution_contract(
                composed.value, self.semantic_contract
            ),
        )
        self.assertTrue(rendered.ok, rendered.failure)
        selected = rendered.value.sections["selected_records"]
        resolved = next(
            item
            for item in selected
            if item["reference"]["identity"] == payload["evidence_id"]
        )
        self.assertEqual(resolved["reference"]["payload_sha256"], payload_sha256)

    def _native_catalog(self):
        bundle = self.store.read_mission_runtime_snapshot().mission_bundle
        execution_policy = self._execution_policy(bundle)
        assignment_result = issue_native_delegation_context_assignment(
            bundle,
            self.semantic_contract,
            execution_policy,
            self.authority,
            store=self.store,
            cas=self.cas,
            delegation_id="native-delegation.context.1",
            delegation_function="adversarial_reconstruction",
            exact_question="Independently challenge the exact transform step.",
            role="native_critic_subagent",
        )
        self.assertTrue(assignment_result.ok, assignment_result.failure)
        assert assignment_result.value is not None
        source = _issue_test_context_source_snapshot(
            self.canonical,
            self.projections,
            bundle,
            assignment_result.value,
            self.semantic_contract,
        )
        issued = issue_context_catalog(source)
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        return source, issued.value, assignment_result.value, source.validation_policy

    @staticmethod
    def _partition(catalog, *, required_only: bool = False):
        inclusions = []
        omissions = []
        for entry in catalog.document["entries"]:
            row = {
                "reference": deep_thaw(entry["reference"]),
                "reason": (
                    "required control for this exact assignment"
                    if entry["requirement_kind"] is not None
                    else "coordinating Codex selected this fact for the assignment"
                ),
            }
            if required_only and entry["requirement_kind"] is None:
                row["reason"] = "coordinating Codex intentionally omitted this fact"
                omissions.append(row)
            else:
                inclusions.append(row)
        return inclusions, omissions

    def _selection(
        self,
        catalog,
        assignment,
        policy,
        *,
        authority: ExecutiveEpochAuthority | None = None,
        inclusions=None,
        omissions=None,
    ):
        if inclusions is None and omissions is None:
            inclusions, omissions = self._partition(catalog)
        return issue_context_selection(
            catalog,
            assignment,
            policy,
            authority or self.authority,
            store=self.store,
            cas=self.cas,
            inclusions=inclusions or (),
            omissions=omissions or (),
            authored_at="2026-08-12T04:15:00Z",
        )

    def test_autonomous_projection_is_canonical_only_and_rebuildable(self) -> None:
        with patch(
            "research_core.research_projections.load_legacy_campaign_snapshot",
            side_effect=AssertionError("legacy Campaign must not be loaded"),
        ):
            projected = project_autonomous_context(self.canonical)
        self.assertTrue(projected.ok, projected.failure)
        self.assertEqual(projected.value.digest_sha256, self.projections.digest_sha256)

    def test_catalog_is_fact_only_and_two_authored_partitions_are_valid(self) -> None:
        _source, catalog, assignment, policy = self._catalog()
        prohibited = {
            "applicability",
            "classification",
            "materiality_reason",
            "target_guard",
            "relevance_rank",
        }
        self.assertNotIn("inclusions", catalog.document)
        self.assertNotIn("omissions", catalog.document)
        for entry in catalog.document["entries"]:
            self.assertEqual(
                set(entry),
                {"reference", "record_family", "requirement_kind", "record"},
            )
            self.assertFalse(prohibited & set(entry))
            self.assertNotIn("applicable", entry["record_family"])

        all_in, all_out = self._partition(catalog)
        all_selected = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=all_in,
            omissions=all_out,
        )
        self.assertTrue(all_selected.ok, all_selected.failure)

        required_in, optional_out = self._partition(catalog, required_only=True)
        self.assertTrue(optional_out)
        minimal_selected = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=required_in,
            omissions=optional_out,
        )
        self.assertTrue(minimal_selected.ok, minimal_selected.failure)
        self.assertNotEqual(
            all_selected.value.digest_sha256,
            minimal_selected.value.digest_sha256,
        )

    def test_native_delegation_context_has_no_session_or_attempt_identity(self) -> None:
        source, catalog, assignment, policy = self._native_catalog()
        self.assertEqual(assignment.document["assignment_kind"], "native_delegation")
        self.assertEqual(
            assignment.document["assignment_id"],
            "native-delegation.context.1",
        )
        for field_name in (
            "session_id",
            "session_revision",
            "topology",
            "session_function",
        ):
            self.assertIsNone(assignment.document[field_name])
        before = self.store.read_mission_runtime_snapshot().mission_bundle
        self.assertEqual(len(before.document["sessions"]), 0)
        self.assertEqual(len(before.document["attempt_references"]), 0)

        selection = self._selection(catalog, assignment, policy)
        self.assertTrue(selection.ok, selection.failure)
        composed = compose_authored_context(
            catalog,
            assignment,
            policy,
            self.semantic_contract,
            selection.value,
            store=self.store,
            cas=self.cas,
            context_id="context.native-delegation.1",
            repo_root=REPO_ROOT,
        )
        self.assertTrue(composed.ok, composed.failure)
        document = composed.value.manifest.document
        self.assertEqual(document["assignment_kind"], "native_delegation")
        self.assertIsNone(document["session_id"])
        self.assertEqual(source.assignment.digest_sha256, assignment.digest_sha256)
        after = self.store.read_mission_runtime_snapshot().mission_bundle
        self.assertEqual(before.digest_sha256, after.digest_sha256)

    def test_schema9_root5_rejects_native_context_judgment_as_evidence(self) -> None:
        source = issue_executive_context_source(
            self.store,
            snapshot=self.store.read_mission_runtime_snapshot(),
            canonical_snapshot=self.canonical,
            projections=self.projections,
            semantic_contract=self.semantic_contract,
            authority=self.authority,
        )
        catalog_result = issue_context_catalog(source)
        self.assertTrue(catalog_result.ok, catalog_result.failure)
        reference = deep_thaw(catalog_result.value.document["entries"][0]["reference"])
        issued = issue_native_context_judgment(
            source,
            self.authority,
            context_id="context.native-material.1",
            subject="Does this Strategy expose the target obstruction?",
            active_material_references=(
                {"reference": reference, "why": "directly defines the active route"},
            ),
            invalidation_dependencies=(
                {
                    "reference": reference,
                    "change_that_matters": "the Strategy payload changes",
                    "dependent_judgment": "the active route definition",
                },
            ),
            known_omissions=(
                {
                    "description": "independent literature comparison not yet read",
                    "possible_consequence": "the route may duplicate a known obstruction",
                },
            ),
            independence_treatment={
                "purpose": "preserve one critic's route independence",
                "temporarily_withheld": ["author verdict"],
                "collision_condition": "before relying on the critique",
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            r"^schema9/root5 rejects the obsolete capture-as-Evidence "
            r"and Context-through-Evidence writers$",
        ):
            commit_native_context_judgment(
                self.store,
                issued.value,
                cas=self.cas,
                authority=self.authority,
                lease=self.lease,
                actor="coordinating-codex",
            )

    def test_schema9_root5_rejects_authored_context_as_evidence(self) -> None:
        _source, catalog, assignment, policy = self._native_catalog()
        selection = self._selection(catalog, assignment, policy)
        self.assertTrue(selection.ok, selection.failure)
        composed = compose_authored_context(
            catalog,
            assignment,
            policy,
            self.semantic_contract,
            selection.value,
            store=self.store,
            cas=self.cas,
            context_id="context.native-persisted.1",
            repo_root=REPO_ROOT,
        )
        self.assertTrue(composed.ok, composed.failure)
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            r"^schema9/root5 rejects the obsolete capture-as-Evidence "
            r"and Context-through-Evidence writers$",
        ):
            commit_authored_context_evidence(
                self.store,
                composed.value,
                cas=self.cas,
                lease=self.lease,
                command_id="context.evidence.commit.1",
                actor="coordinating-codex",
                recorded_at="2026-08-12T04:30:00Z",
            )

    def test_first_class_context_owns_meaning_not_session_or_rendering_state(self) -> None:
        direct_authority = self._open_direct_epoch()
        _source, catalog, _assignment, _policy = self._native_catalog()
        reference = deep_thaw(
            next(
                entry["reference"]
                for entry in catalog.document["entries"]
                if entry["reference"]["kind"] == "branch"
            )
        )
        record = issue_context_revision(
            authority=direct_authority,
            context_id="context.rh.obstruction.1",
            purpose="Choose the next falsifiable attack on the active obstruction.",
            question="Which mechanism can distinguish a real route from a local analogy?",
            indispensable_ground=(
                {"reference": reference, "why": "it defines the current obstruction"},
            ),
            owner_source_references=(
                {
                    "reference": reference,
                    "retrieval": "lossless owner revision",
                    "provenance": "current verified research owner",
                },
            ),
            known_omissions=("independent literature collision",),
            restricted_uses=("do not treat analogy as proof",),
            independence_treatment={
                "method": "withhold incumbent verdict until construction",
            },
            restrictions=("no RH-completion claim",),
            invalidation_conditions=(
                {
                    "reference": reference,
                    "condition": "the referenced obstruction meaning changes",
                },
            ),
        )
        self.assertIs(type(record), ContextRevisionRecord)
        record.verify_issued()
        self.assertEqual(record.dependency_heads, (record.document["owner_source_references"][0]["reference"],))
        for forbidden in (
            "session_id",
            "executive_epoch_id",
            "provider",
            "rendered_prompt",
            "budget",
            "created_at",
        ):
            self.assertNotIn(forbidden, record.document)
        with self.assertRaises(ValueError):
            ContextRevisionRecord(
                document=record.document,
                digest_sha256=record.digest_sha256,
                dependency_heads=record.dependency_heads,
            )

        committed = commit_context_revision(
            self.store,
            authority=direct_authority,
            record=record,
            lease=self.lease,
            actor="coordinating-codex",
        )
        replayed = commit_context_revision(
            self.store,
            authority=direct_authority,
            record=record,
            lease=self.lease,
            actor="coordinating-codex",
        )
        semantic_noop = commit_context_revision(
            self.store,
            authority=direct_authority,
            record=record,
            lease=self.lease,
            actor="coordinating-codex",
            command_id="context.same-meaning.new-command",
        )
        self.assertTrue(replayed.replayed)
        self.assertTrue(semantic_noop.replayed)
        self.assertEqual(committed.project_commit, replayed.project_commit)
        self.assertEqual(committed.project_commit, semantic_noop.project_commit)

        persisted = read_context_revision(
            self.store,
            context_id="context.rh.obstruction.1",
        )
        self.assertIs(type(persisted), PersistedContextRevision)
        self.assertEqual(persisted.revision, 1)
        self.assertTrue(persisted.is_current_head)
        self.assertEqual(persisted.record.document, record.document)

        current_authority = direct_authority
        corrected = issue_context_revision(
            authority=current_authority,
            context_id="context.rh.obstruction.1",
            purpose=record.document["purpose"],
            question="Which exact obstruction should the next construction discriminate?",
            indispensable_ground=record.document["indispensable_ground"],
            owner_source_references=record.document["owner_source_references"],
            known_omissions=record.document["known_omissions"],
            restricted_uses=record.document["restricted_uses"],
            independence_treatment=record.document["independence_treatment"],
            restrictions=record.document["restrictions"],
            invalidation_conditions=record.document["invalidation_conditions"],
        )
        commit_context_revision(
            self.store,
            authority=current_authority,
            record=corrected,
            lease=self.lease,
            actor="coordinating-codex",
            expected_head_revision=persisted.revision,
            expected_head_payload_digest=persisted.payload_digest,
        )
        revised = read_context_revision(
            self.store,
            context_id="context.rh.obstruction.1",
        )
        historical = read_context_revision(
            self.store,
            context_id="context.rh.obstruction.1",
            revision=1,
        )
        self.assertEqual(revised.revision, 2)
        self.assertEqual(revised.predecessor_revision, 1)
        self.assertFalse(historical.is_current_head)
        self.assertEqual(historical.record.document, record.document)

    def test_partition_rejects_missing_unknown_duplicate_and_omitted_control(self) -> None:
        _source, catalog, assignment, policy = self._catalog()
        inclusions, omissions = self._partition(catalog)

        missing = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=inclusions[:-1],
            omissions=omissions,
        )
        self.assertFalse(missing.ok)

        unknown_reference = {
            "kind": "unknown",
            "identity": "unknown.1",
            "revision": 1,
            "payload_sha256": "f" * 64,
        }
        unknown_rows = inclusions + [
            {"reference": unknown_reference, "reason": "unknown fixture"}
        ]
        unknown_rows.sort(key=lambda item: context_reference_key(item["reference"]))
        unknown = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=unknown_rows,
            omissions=omissions,
        )
        self.assertFalse(unknown.ok)

        duplicate = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=inclusions + [copy.deepcopy(inclusions[-1])],
            omissions=omissions,
        )
        self.assertFalse(duplicate.ok)

        required = next(
            entry
            for entry in catalog.document["entries"]
            if entry["requirement_kind"] is not None
        )
        required_key = context_reference_key(required["reference"])
        control_in = [
            item
            for item in inclusions
            if context_reference_key(item["reference"]) != required_key
        ]
        control_out = [
            {
                "reference": deep_thaw(required["reference"]),
                "reason": "Codex attempted to omit a required control",
            }
        ]
        control_out.sort(key=lambda item: context_reference_key(item["reference"]))
        omitted_control = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=control_in,
            omissions=control_out,
        )
        self.assertFalse(omitted_control.ok)

    def test_budget_blocks_without_ranking_trimming_or_mutating_selection(self) -> None:
        _source, catalog, assignment, policy = self._catalog(max_references=1)
        inclusions, omissions = self._partition(catalog)
        authored_before = canonical_json_bytes(inclusions)
        result = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=inclusions,
            omissions=omissions,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "context_budget_exceeded")
        self.assertEqual(canonical_json_bytes(inclusions), authored_before)

    def test_composition_manifest_render_and_byte_exact_rebind(self) -> None:
        source, catalog, assignment, policy = self._catalog()
        selection = self._selection(catalog, assignment, policy)
        self.assertTrue(selection.ok, selection.failure)
        assert selection.value is not None
        composed = compose_authored_context(
            catalog,
            assignment,
            policy,
            self.semantic_contract,
            selection.value,
            store=self.store,
            cas=self.cas,
            context_id="context.executive-authored.1",
            repo_root=REPO_ROOT,
        )
        self.assertTrue(composed.ok, composed.failure)
        assert composed.value is not None
        document = deep_thaw(composed.value.manifest.document)
        self.assertEqual(
            document["profile"],
            "executive_authored_complete_partition",
        )
        self.assertEqual(document["authored_selection_sha256"], selection.value.digest_sha256)
        self.assertNotIn("complete_applicable_classification", document)
        self.assertNotIn("target_strength_restrictions", document)
        validated = validate_context_manifest(document, repo_root=REPO_ROOT)
        self.assertTrue(validated.ok, validated.failure)

        rebound = rebind_composed_context(
            catalog,
            assignment,
            policy,
            self.semantic_contract,
            selection.value,
            document,
            store=self.store,
            cas=self.cas,
            repo_root=REPO_ROOT,
        )
        self.assertTrue(rebound.ok, rebound.failure)
        self.assertEqual(
            canonical_json_bytes(rebound.value.manifest.document),
            canonical_json_bytes(document),
        )

        rendered = _render_test_composed_context(
            self.canonical,
            self.projections,
            composed.value,
            session_execution_contract=_execution_contract(
                composed.value,
                self.semantic_contract,
            ),
        )
        self.assertTrue(rendered.ok, rendered.failure)
        output_contract = rendered.value.sections["output_contract"]
        self.assertTrue(output_contract["selection_is_authored"])
        self.assertFalse(output_contract["selection_is_issuer_derived"])
        self.assertTrue(output_contract["composition_is_issuer_sealed"])
        self.assertIn(
            "required_control_references",
            rendered.value.sections["proof_guards"],
        )
        self.assertNotIn(
            "complete_applicable_classification",
            rendered.value.sections,
        )
        self.assertEqual(source.source_kind, "test_fixture_exhaustive")
        live = render_composed_context(
            self.canonical,
            self.projections,
            composed.value,
            session_execution_contract=_execution_contract(
                composed.value,
                self.semantic_contract,
            ),
        )
        self.assertFalse(live.ok)
        self.assertEqual(live.failure.code, "context_source_not_live")

    def test_foreign_and_tampered_executive_authority_fail_closed(self) -> None:
        _source, catalog, assignment, policy = self._catalog()
        inclusions, omissions = self._partition(catalog)

        other_store, other_lease, other_cas = self._initialize_runtime(
            "foreign",
            self.bundle,
        )
        foreign_authority = self._open_epoch(
            other_store,
            other_lease,
            other_cas,
            epoch_id="epoch.context.foreign",
            command_id="context.epoch.open.foreign",
        )
        foreign = self._selection(
            catalog,
            assignment,
            policy,
            authority=foreign_authority,
            inclusions=inclusions,
            omissions=omissions,
        )
        self.assertFalse(foreign.ok)

        tampered = object.__new__(ExecutiveEpochAuthority)
        for field in fields(ExecutiveEpochAuthority):
            object.__setattr__(tampered, field.name, getattr(self.authority, field.name))
        object.__setattr__(tampered, "authority_sha256", "0" * 64)
        rejected_tamper = self._selection(
            catalog,
            assignment,
            policy,
            authority=tampered,
            inclusions=inclusions,
            omissions=omissions,
        )
        self.assertFalse(rejected_tamper.ok)

    def test_manifest_tampering_and_valid_looking_unissued_types_fail(self) -> None:
        _source, catalog, assignment, policy = self._catalog()
        selection = self._selection(catalog, assignment, policy)
        self.assertTrue(selection.ok, selection.failure)
        composed = compose_authored_context(
            catalog,
            assignment,
            policy,
            self.semantic_contract,
            selection.value,
            store=self.store,
            cas=self.cas,
            context_id="context.tamper.1",
            repo_root=REPO_ROOT,
        )
        self.assertTrue(composed.ok, composed.failure)
        document = deep_thaw(composed.value.manifest.document)
        document["inclusions"][0]["reason"] = "tampered reason"
        rejected = validate_context_manifest_document(document, repo_root=REPO_ROOT)
        self.assertFalse(rejected.ok)
        self.assertEqual(CONTEXT_MANIFEST_SCHEMA_VERSION, 1)

        with self.assertRaises(ValueError):
            ContextSelection(
                document=deep_thaw(selection.value.document),
                digest_sha256=selection.value.digest_sha256,
                authority=self.authority,
            )


if __name__ == "__main__":
    unittest.main()
