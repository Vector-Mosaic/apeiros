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
    ContextSelection,
    _issue_test_context_execution_policy,
    _issue_test_context_source_snapshot,
    compose_authored_context,
    commit_native_context_judgment,
    commit_authored_context_evidence,
    context_reference_key,
    issue_context_assignment,
    issue_context_catalog,
    issue_executive_context_source,
    issue_native_context_judgment,
    issue_native_context_panorama,
    issue_native_delegation_context_assignment,
    issue_context_selection,
    rebind_composed_context,
    read_authored_context_evidence,
    read_native_context_judgment,
    render_native_context_handle,
    retrieve_native_context,
    search_native_context,
)
from research_core.context_manifest import (  # noqa: E402
    CONTEXT_MANIFEST_SCHEMA_VERSION,
    assess_native_context_judgment_staleness,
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
    ExecutiveEpochAuthority,
    commit_continuation_checkpoint,
    commit_executive_epoch,
    prepare_checkpoint_reference,
    prepare_continuation_checkpoint,
    prepare_executive_epoch_record,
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
from research_core.workspace_store import WorkspaceStore  # noqa: E402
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
            "token_budget": 100_000,
            "elapsed_time_seconds": 7_200,
            "native_subagent_concurrency": 3,
            "formal_attempt_limit": 0,
            "remote_compute_job_limit": 0,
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

    def test_native_panorama_search_one_item_context_and_local_staleness(self) -> None:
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
        catalog = catalog_result.value
        panorama = issue_native_context_panorama(source)
        self.assertTrue(panorama.ok, panorama.failure)
        self.assertNotIn("entries", panorama.value.document)
        self.assertGreater(panorama.value.document["available_count"], 1)
        sections = panorama.value.document["sections"]
        for capsule in (
            *sections["mission_and_objective"],
            *sections["proof_standard"],
            *sections["frontier"]["current_strategies"],
            *sections["frontier"]["current_branches"],
        ):
            self.assertEqual(
                capsule["handle"],
                render_native_context_handle(
                    {
                        "kind": capsule["kind"],
                        "identity": capsule["identity"],
                        "revision": capsule["revision"],
                        "payload_sha256": capsule["handle"].rsplit("/", 1)[1],
                    }
                ),
            )
        self.assertEqual(
            sections["frontier"]["current_strategies"][0]["identity"],
            "strategy.theta.1",
        )

        searched = search_native_context(source, query="strategy.theta.1")
        self.assertTrue(searched.ok, searched.failure)
        self.assertGreater(searched.value["match_count"], 0)
        first = searched.value["matches"][0]
        handle = first["handle"]
        self.assertEqual(handle, render_native_context_handle(first["reference"]))
        retrieved = retrieve_native_context(source, references=(handle,))
        self.assertTrue(retrieved.ok, retrieved.failure)
        item = retrieved.value.document["items"][0]
        self.assertTrue(item["complete"])
        self.assertEqual(
            item["canonical_utf8"].encode("utf-8"),
            canonical_json_bytes(item["record"]),
        )

        reference = deep_thaw(first["reference"])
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
        outcome, persisted = commit_native_context_judgment(
            self.store,
            issued.value,
            cas=self.cas,
            authority=self.authority,
            lease=self.lease,
            actor="coordinating-codex",
        )
        self.assertFalse(outcome.replayed)
        reopened = read_native_context_judgment(
            self.store,
            cas=self.cas,
            evidence_id=persisted.evidence_id,
        )
        self.assertEqual(reopened.judgment.document, issued.value.document)

        current_refs = [
            deep_thaw(entry["reference"]) for entry in catalog.document["entries"]
        ]
        self.assertTrue(
            assess_native_context_judgment_staleness(
                issued.value, current_references=current_refs
            ).current
        )
        unrelated = copy.deepcopy(current_refs)
        unrelated[-1]["payload_sha256"] = "0" * 64
        self.assertTrue(
            assess_native_context_judgment_staleness(
                issued.value, current_references=unrelated
            ).current
        )
        dependent = copy.deepcopy(current_refs)
        dependency_key = context_reference_key(reference)[:2]
        for candidate in dependent:
            if context_reference_key(candidate)[:2] == dependency_key:
                candidate["payload_sha256"] = "1" * 64
        local = assess_native_context_judgment_staleness(
            issued.value, current_references=dependent
        )
        self.assertFalse(local.current)
        self.assertEqual(len(local.stale_dependencies), 1)

    def test_authored_context_evidence_persists_and_rehydrates_exact_bytes(self) -> None:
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
        before = self.store.read_mission_runtime_snapshot().mission_bundle
        outcome, persisted = commit_authored_context_evidence(
            self.store,
            composed.value,
            cas=self.cas,
            lease=self.lease,
            command_id="context.evidence.commit.1",
            actor="coordinating-codex",
            recorded_at="2026-08-12T04:30:00Z",
        )
        self.assertFalse(outcome.replayed)
        persisted.verify_issued()
        self.assertEqual(persisted.assignment.document["assignment_kind"], "native_delegation")
        self.assertEqual(persisted.selection.digest_sha256, selection.value.digest_sha256)
        self.assertEqual(
            persisted.manifest.digest_sha256,
            composed.value.manifest.digest_sha256,
        )
        self.assertEqual(
            persisted.selection.authority.authority_sha256,
            self.authority.authority_sha256,
        )
        after = self.store.read_mission_runtime_snapshot().mission_bundle
        self.assertEqual(before.digest_sha256, after.digest_sha256)
        self.assertEqual(len(after.document["sessions"]), 0)
        self.assertEqual(len(after.document["attempt_references"]), 0)

        reopened_store = WorkspaceStore.open(
            self.store.paths,
            expected_project_id="project.rh",
            expected_canonical_authority=self.canonical.authority_vector.to_mapping(),
        )
        reopened = read_authored_context_evidence(
            reopened_store,
            cas=EvidenceCAS(reopened_store.paths),
            assignment_id=assignment.document["assignment_id"],
        )
        reopened.verify_issued()
        self.assertEqual(reopened.assignment_kind, "native_delegation")
        self.assertEqual(
            reopened.context_selection_sha256,
            persisted.selection.digest_sha256,
        )
        self.assertEqual(
            reopened.context_manifest_sha256,
            persisted.manifest.digest_sha256,
        )
        self.assertEqual(
            reopened.executive_epoch_authority_sha256,
            self.authority.authority_sha256,
        )
        self.assertEqual(reopened.selection_bytes, persisted.selection_bytes)
        self.assertEqual(reopened.manifest_bytes, persisted.manifest_bytes)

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

    def test_stale_foreign_and_tampered_executive_authority_fail_closed(self) -> None:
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

        strategy_ref = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="strategy",
            identity="strategy.theta.1",
        )
        branch_ref = prepare_checkpoint_reference(
            self.store,
            cas=self.cas,
            mission_id="mission.1",
            kind="branch",
            identity="branch.theta",
        )
        checkpoint = prepare_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=self.authority,
            strategy={
                "reference": strategy_ref,
                "rationale": "Current disposable Strategy.",
            },
            rejected_alternatives=(),
            branches=(
                {
                    "reference": branch_ref,
                    "posture": "live",
                    "rationale": "Current disposable Branch.",
                },
            ),
            strongest_evidence=(),
            objections=(),
            failed_mechanisms=(),
            proof_obligations=(),
            candidates_and_holds=(),
            context_and_provenance=(),
            resource_posture={"tokens_used": 100, "time_seconds": 10},
            stopping_conditions=("Context authority test complete.",),
            next_reassessment={"question": "Reconstruct in a fresh epoch."},
            unresolved_risks=("No mathematical work was performed.",),
            invalidation_conditions=("Any identity mismatch.",),
            terminal_fact={"status": "checkpointed"},
            authored_at="2026-08-12T05:00:00Z",
        )
        commit_continuation_checkpoint(
            self.store,
            cas=self.cas,
            authority=self.authority,
            checkpoint=checkpoint,
            lease=self.lease,
            command_id="context.checkpoint.1",
            actor="coordinating-codex",
        )
        stale = self._selection(
            catalog,
            assignment,
            policy,
            inclusions=inclusions,
            omissions=omissions,
        )
        self.assertFalse(stale.ok)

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
