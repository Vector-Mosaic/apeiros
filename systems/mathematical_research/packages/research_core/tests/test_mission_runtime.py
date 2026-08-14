from __future__ import annotations

import copy
import hashlib
import stat
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptBlockedError,
    AttemptJournal,
    CodexExecProvider,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    PromptInputAssessment,
    ResearchAttemptAdapter,
    sha256_file,
)

from research_core.canonical_snapshot import (  # noqa: E402
    load_canonical_snapshot,
)
from research_core.context_catalog import (  # noqa: E402
    context_attachment_logical_name,
    issue_context_catalog,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    EvidenceStoreError,
    build_closure_manifest,
)
from research_core.attempt_contract import (  # noqa: E402
    validate_intent_against_mission,
    validate_session_execution_intent,
)
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_bytes,
)
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.mission_attempt_runtime import (  # noqa: E402
    MissionAttemptExecutionConfiguration,
    build_mission_session_execution_intent,
)
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    prepare_executive_epoch_record,
)
from research_core.mission_semantic_output import semantic_output_contract  # noqa: E402
from research_core.mission_runtime import (  # noqa: E402
    BranchWorkSessionRequest,
    MissionRuntimeError,
    MissionSupportSessionRequest,
    plan_and_activate_branch_work_session,
    plan_and_activate_mission_support_session,
    reconcile_branch_work_session_handoff,
    reconcile_mission_support_session_handoff,
)
from research_core.research_projections import project_autonomous_context  # noqa: E402
from research_core.research_model import (  # noqa: E402
    OperationFailure,
    SourceClass,
    deep_thaw,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _context_blob_delivery_mode,
    _historical_session_context_roots,
    _issue_revision_command_authority,
)
from research_core_test_support import (  # noqa: E402
    autonomous_loop_compose_store_context,
    autonomous_loop_fake_provider_input_capability,
    autonomous_loop_reload_and_close_semantic_session,
    current_attempt_reservations,
    current_single_attempt_policy,
    mission_runtime_bootstrap_document,
    StoreBoundMissionSemanticOutputFixture,
)


class InjectedReplyLoss(RuntimeError):
    pass


class MissionRuntimeTests(unittest.TestCase):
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

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self._store_leases = {}
        self._stores_with_epoch = set()
        self.document = self._base_document()
        self.store, self.lease = self._bootstrap("workspace", self.document)
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(
            self.backend,
            input_capability=autonomous_loop_fake_provider_input_capability(),
        )
        self.adapter = ResearchAttemptAdapter(
            AttemptJournal(self.root / "workstation-attempts.sqlite"),
            [self.provider],
            source_verifier=FakeSourceVerifier(),
        )
        self._branch_requests = {}

    def _base_document(self):
        document = mission_runtime_bootstrap_document()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        return document

    def _bootstrap(self, name, document):
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        paths = WorkspacePaths.from_root(self.root / name)
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="mission-runtime-test",
        )
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner="mission-runtime-test",
            creation_basis="focused-controller-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            validated.value,
            lease=lease,
            command_id=f"mission-runtime.bootstrap.{name}",
            actor="mission-runtime-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        self._store_leases[id(store)] = lease
        return store, lease

    def _ensure_executive_epoch(self, store) -> None:
        cache_key = id(store)
        if cache_key in self._stores_with_epoch:
            return
        lease = self._store_leases[cache_key]
        suffix = hashlib.sha256(str(store.paths.root).encode("utf-8")).hexdigest()[:16]
        record = prepare_executive_epoch_record(
            store,
            cas=EvidenceCAS(store.paths),
            mission_id="mission.1",
            executive_epoch_id=f"epoch.mission-runtime.{suffix}",
            objective="Exercise the bounded Mission runtime test path.",
            non_goals=("Do not revise Strategy or canonical mathematics.",),
            resource_limits={
                "token_budget": 100_000,
                "elapsed_time_seconds": 7_200,
                "native_subagent_concurrency": 1,
                "formal_attempt_limit": 100,
                "remote_compute_job_limit": 0,
                "allowed_network_scopes": [],
                "allowed_filesystem_scopes": ["disposable_workspace"],
                "allowed_effects": ["noncanonical_research_state"],
            },
            validation_criteria=("Preserve all worker output as proposal-only Evidence.",),
            stopping_conditions=("Stop after the bounded test assertion.",),
            goal_thread_id=f"goal-thread:mission-runtime:{suffix}",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-13T00:00:00Z",
        )
        commit_executive_epoch(
            store,
            cas=EvidenceCAS(store.paths),
            record=record,
            lease=lease,
            command_id=f"mission-runtime.open-epoch.{suffix}",
            actor="coordinating-codex-fixture",
        )
        self._stores_with_epoch.add(cache_key)

    def test_mission_genesis_requires_current_issuer_sealed_live_authority(
        self,
    ) -> None:
        metadata = self.store.read_metadata()
        stored_authority = loads_strict_json_bytes(
            str(metadata["canonical_authority_json"]).encode("utf-8")
        )
        self.assertEqual(
            canonical_json_bytes(stored_authority),
            canonical_json_bytes(
                deep_thaw(self.canonical.authority_vector.to_mapping())
            ),
        )
        self.assertEqual(metadata["operating_mode"], "mission_runtime")
        self.assertEqual(metadata["root_digest_version"], 4)
        self.assertEqual(metadata["project_id"], "project.rh")

        mapping_root = self.root / "mapping-genesis"
        with self.assertRaises(TypeError):
            WorkspaceStore.initialize_mission_runtime(  # type: ignore[call-arg]
                WorkspacePaths.from_root(mapping_root),
                project_id="project.rh",
                canonical_authority=deep_thaw(
                    self.canonical.authority_vector.to_mapping()
                ),
                actor="mission-runtime-test",
            )
        self.assertFalse(mapping_root.exists())

        synthetic = load_canonical_snapshot(
            REPO_ROOT,
            source_class=SourceClass.SYNTHETIC_FIXTURE,
        )
        self.assertTrue(synthetic.ok, synthetic.failure)
        assert synthetic.value is not None
        synthetic_root = self.root / "synthetic-genesis"
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "requires live canonical authority",
        ):
            WorkspaceStore.initialize_mission_runtime(
                WorkspacePaths.from_root(synthetic_root),
                project_id="project.rh",
                canonical_snapshot=synthetic.value,
                actor="mission-runtime-test",
            )
        self.assertFalse(synthetic_root.exists())

        tampered = copy.copy(self.canonical)
        object.__setattr__(tampered, "normalized_digest", "0" * 64)
        tampered_root = self.root / "tampered-genesis"
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "lacks current issuer authority",
        ):
            WorkspaceStore.initialize_mission_runtime(
                WorkspacePaths.from_root(tampered_root),
                project_id="project.rh",
                canonical_snapshot=tampered,
                actor="mission-runtime-test",
            )
        self.assertFalse(tampered_root.exists())

        stale_root = self.root / "stale-genesis"
        stale = OperationFailure(
            "authority_surface_changed",
            "canonical_state",
            "injected currentness drift",
        )
        with patch(
            "research_core.canonical_snapshot.verify_snapshot_current",
            return_value=stale,
        ):
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "canonical snapshot is not current",
            ):
                WorkspaceStore.initialize_mission_runtime(
                    WorkspacePaths.from_root(stale_root),
                    project_id="project.rh",
                    canonical_snapshot=self.canonical,
                    actor="mission-runtime-test",
                )
        self.assertFalse(stale_root.exists())

        inactive_root = self.root / "mode-bypass"
        with self.assertRaises(TypeError):
            WorkspaceStore.initialize(  # type: ignore[call-arg]
                WorkspacePaths.from_root(inactive_root),
                project_id="project.rh",
                canonical_authority={"source_class": "synthetic_fixture"},
                actor="mission-runtime-test",
                _operating_mode="mission_runtime",
                _root_digest_version=3,
            )
        self.assertFalse(inactive_root.exists())

        revalidated_root = self.root / "revalidated-genesis"
        with patch(
            "research_core.canonical_snapshot.verify_snapshot_current",
            side_effect=(None, None),
        ) as currentness:
            revalidated = WorkspaceStore.initialize_mission_runtime(
                WorkspacePaths.from_root(revalidated_root),
                project_id="project.rh",
                canonical_snapshot=self.canonical,
                actor="mission-runtime-test",
            )
        self.assertEqual(currentness.call_count, 2)
        revalidated_metadata = revalidated.read_metadata()
        self.assertEqual(revalidated_metadata["operating_mode"], "mission_runtime")
        self.assertEqual(revalidated_metadata["root_digest_version"], 4)

    def _request(self, store=None):
        target_store = store or self.store
        cache_key = id(target_store)
        if cache_key not in self._branch_requests:
            self._ensure_executive_epoch(target_store)
            composed_context = autonomous_loop_compose_store_context(
                store=target_store,
                canonical_snapshot=self.canonical,
                projections=self.projections,
                topology="branch_work",
                session_id="session.runtime.1",
                context_id="context.runtime.1",
                semantic_output_kind="research_synthesis_outcome",
                strategy_id="strategy.theta.1",
                program_revision="program.theta@1",
            )
            self._branch_requests[cache_key] = BranchWorkSessionRequest(
                composed_context=composed_context,
                resource_reservations=current_attempt_reservations(
                    identity_prefix="reservation.runtime.1",
                ),
                attempt_policy=current_single_attempt_policy(),
            )
        return self._branch_requests[cache_key]

    def _support_context(
        self,
        store,
        *,
        input_references,
        session_id="session.support.strategy.1",
        context_id="context.support.strategy.1",
        semantic_output_kind="research_strategy_decision",
        support_function="strategy_work",
        exact_question="Select the next exact Strategy action.",
    ):
        self._ensure_executive_epoch(store)
        return autonomous_loop_compose_store_context(
            store=store,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            topology="mission_support",
            session_id=session_id,
            context_id=context_id,
            semantic_output_kind=semantic_output_kind,
            mission_id="mission.1",
            support_function=support_function,
            exact_question=exact_question,
            input_references=input_references,
        )

    @staticmethod
    def _resource_reservations():
        return current_attempt_reservations(
            identity_prefix="reservation.support.1",
            vcpu=1,
            memory_mb=512,
            disk_mb=1024,
            timeout_seconds=60,
        )

    def _advance_evidence_with_own_closure(
        self,
        fixture,
        *,
        evidence_id: str,
        expected_revision: int | None,
        expected_payload_digest: str | None,
        subtype: str = "derivation",
        subject=None,
        root_evidence_references=(),
        additional_closure_members=(),
        additional_blob_records=(),
        relations=(),
        blob_bytes: bytes | None = None,
        media_type: str = "text/plain",
        encoding: str | None = "utf-8",
    ):
        revision = 1 if expected_revision is None else expected_revision + 1
        cas = EvidenceCAS(fixture.store.paths)
        installed = cas.ingest_bytes(
            (
                f"exact Evidence {evidence_id}@{revision}".encode("utf-8")
                if blob_bytes is None
                else blob_bytes
            ),
            original_name="superseding-evidence.txt",
            media_type=media_type,
            encoding=encoding,
        )
        blob = replace(installed.record, availability_state="verified_available")
        evidence = EvidenceItemRevision(
            evidence_id=evidence_id,
            revision=revision,
            subtype=subtype,
            subject=(
                {"mission_id": "mission.1"}
                if subject is None
                else deep_thaw(subject)
            ),
            exact_scope="superseding Context-history regression revision",
            rigor="exact_symbolic",
            limitations=("fixture only",),
            non_inferences=("does not establish canonical mathematical truth",),
            security_classification="internal",
            retention="retain",
            blob_roles=(("primary", blob.sha256),),
            availability_state="verified_available",
        )
        evidence_digest = hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest()
        provenance = {
            "provenance_id": f"provenance.{evidence_id}.{revision}",
            "evidence_id": evidence_id,
            "evidence_revision": revision,
            "origin": {"source": "Store-backed Context-history regression"},
            "activity": {"kind": "supersede_revision"},
            "agent": {"id": "mission-runtime-test"},
            "tool": {"id": "unittest"},
            "input": (
                {"initial_revision": True}
                if expected_payload_digest is None
                else {"previous_payload_sha256": expected_payload_digest}
            ),
            "transformation": {"kind": "exact_revision"},
            "custody": {"state": "sealed"},
        }
        disclosure = {
            "disclosure_id": f"disclosure.{evidence_id}.{revision}",
            "evidence_id": evidence_id,
            "evidence_revision": revision,
            "model": {"model": "fixture"},
            "exposure": {"context": "exact_previous_revision"},
            "method": {"method": "test"},
            "sources": [],
            "implementation": {"shared": False},
            "environment": {"kind": "temporary"},
            "correlation": {"known": []},
        }
        dependency_id = f"dependency.{evidence_id}.{revision}"
        dependency_digest = hashlib.sha256(dependency_id.encode("utf-8")).hexdigest()
        closure = build_closure_manifest(
            closure_id=f"closure.{evidence_id}.{revision}",
            root=ClosureReference("evidence", "evidence", evidence_id, revision),
            members=(
                ClosureMember(
                    "evidence",
                    evidence_id,
                    revision,
                    evidence_digest,
                    references=(
                        ClosureReference("blob", "blob", blob.sha256),
                        ClosureReference(
                            "provenance",
                            "provenance",
                            provenance["provenance_id"],
                            1,
                        ),
                        ClosureReference(
                            "independence_disclosure",
                            "independence_disclosure",
                            disclosure["disclosure_id"],
                            1,
                        ),
                        ClosureReference(
                            "dependency", "dependency", dependency_id, 1
                        ),
                        *root_evidence_references,
                    ),
                ),
                ClosureMember(
                    "provenance",
                    provenance["provenance_id"],
                    1,
                    hashlib.sha256(canonical_json_bytes(provenance)).hexdigest(),
                ),
                ClosureMember(
                    "independence_disclosure",
                    disclosure["disclosure_id"],
                    1,
                    hashlib.sha256(canonical_json_bytes(disclosure)).hexdigest(),
                ),
                ClosureMember(
                    "dependency", dependency_id, 1, dependency_digest
                ),
                ClosureMember("blob", blob.sha256, None, blob.sha256),
                *additional_closure_members,
            ),
            blobs={
                blob.sha256: blob,
                **{record.sha256: record for record in additional_blob_records},
            },
            cas=cas,
            canonical_pre_state=deep_thaw(
                fixture.canonical_snapshot.authority_vector.to_mapping()
            ),
        )
        auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.BLOB,
                {
                    "sha256": blob.sha256,
                    "byte_length": blob.length,
                    "media_type": blob.media_type,
                    "encoding": blob.encoding,
                    "integrity_state": blob.integrity_state,
                    "availability_state": blob.availability_state,
                    "logical_cas_path": blob.logical_path,
                    "first_verified_at": blob.first_verified_at,
                    "last_verified_at": blob.last_verified_at,
                    "quarantine_state": blob.quarantine_state,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": evidence_id,
                    "revision": revision,
                    "subtype": evidence.subtype,
                    "subject_json": deep_thaw(evidence.subject),
                    "exact_scope_json": {"scope": evidence.exact_scope},
                    "rigor": evidence.rigor,
                    "limitations_json": list(evidence.limitations),
                    "non_inferences_json": list(evidence.non_inferences),
                    "security_json": {
                        "classification": evidence.security_classification
                    },
                    "retention_json": {"policy": evidence.retention},
                    "availability_state": evidence.availability_state,
                    "payload_digest": evidence_digest,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_BLOB,
                {
                    "evidence_id": evidence_id,
                    "evidence_revision": revision,
                    "ordinal": 0,
                    "role": "primary",
                    "blob_sha256": blob.sha256,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.PROVENANCE_EVENT,
                {
                    "provenance_id": provenance["provenance_id"],
                    "evidence_id": evidence_id,
                    "evidence_revision": revision,
                    **{
                        f"{key}_json": value
                        for key, value in provenance.items()
                        if key
                        not in {"provenance_id", "evidence_id", "evidence_revision"}
                    },
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                {
                    "disclosure_id": disclosure["disclosure_id"],
                    "evidence_id": evidence_id,
                    "evidence_revision": revision,
                    **{
                        f"{key}_json": value
                        for key, value in disclosure.items()
                        if key
                        not in {"disclosure_id", "evidence_id", "evidence_revision"}
                    },
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.CLOSURE_MANIFEST,
                {
                    "closure_id": closure.closure_id,
                    "root_kind": closure.root.target_kind,
                    "root_digest": closure.manifest_sha256,
                    "members_json": [
                        member.to_payload() for member in closure.members
                    ],
                    "contract_json": closure.to_payload(),
                },
            ),
            *(
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_RELATION,
                    {
                        "relation_id": relation.relation_id,
                        "source_evidence_id": relation.source_evidence[0],
                        "source_revision": relation.source_evidence[1],
                        "target_evidence_id": relation.target_evidence[0],
                        "target_revision": relation.target_evidence[1],
                        "relation_kind": relation.relation_kind,
                        "scope_json": relation.to_payload()["exact_scope"],
                    },
                )
                for relation in relations
            ),
        )
        advance = (
            EvidenceHeadAdvance(evidence_id, revision, evidence_digest)
            if expected_revision is None
            else EvidenceHeadAdvance(
                evidence_id,
                revision,
                evidence_digest,
                expected_revision=expected_revision,
                expected_payload_digest=expected_payload_digest,
            )
        )
        action = "commit" if expected_revision is None else "supersede"
        command_id = f"mission-runtime.evidence.{action}.{evidence_id}.{revision}"
        request = {"closure_id": closure.closure_id}
        result = {"accepted": True, "canonical_effect": "none"}
        preconditions = fixture.preconditions()
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.EVIDENCE,
            source=closure,
            project_id=fixture.store.project_id,
            root_identity=fixture.store.paths.root_identity,
            command_id=command_id,
            actor="mission-runtime-test",
            command_kind="commit_verified_evidence_bundle",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary,
            evidence_head_advances=(advance,),
            **preconditions,
        )
        fixture.store.apply_revision_command(
            lease=fixture.lease,
            command_authority=authority,
            command_id=command_id,
            actor="mission-runtime-test",
            command_kind="commit_verified_evidence_bundle",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary,
            evidence_head_advances=(advance,),
            **preconditions,
        )
        return evidence, evidence_digest, closure, blob

    def _plan(self, store=None, lease=None, request=None):
        target_store = store or self.store
        return plan_and_activate_branch_work_session(
            target_store,
            adapter=self.adapter,
            lease=lease or self.lease,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            request=request or self._request(target_store),
            actor="mission-runtime-test",
        )

    def test_plans_activates_and_returns_exact_no_effect_handoff(self) -> None:
        before_commit = self.store.read_mission_runtime_snapshot().project_commit
        handoff = self._plan()
        self.assertEqual(handoff.lifecycle, "active")
        self.assertTrue(handoff.launch_eligible)
        self.assertEqual(handoff.provider_effect, "none")
        self.assertEqual(handoff.canonical_effect, "none")
        self.assertEqual(handoff.strategy_effect, "none")
        self.assertEqual(handoff.mathematical_effect, "none")
        self.assertEqual(
            hashlib.sha256(handoff.context_packet_path.read_bytes()).hexdigest(),
            handoff.context_packet_sha256,
        )
        packet = loads_strict_json_bytes(handoff.context_packet_path.read_bytes())
        contract = packet["sections"]["session_execution_contract"]
        self.assertEqual(contract["session_id"], "session.runtime.1")
        self.assertEqual(contract["session_revision"], 1)
        self.assertEqual(contract["context_id"], "context.runtime.1")
        self.assertEqual(contract["input_references"], [])
        self.assertEqual(
            contract["output_contract_sha256"],
            contract["output_schema_sha256"],
        )
        selected_records = packet["sections"]["selected_records"]
        semantic_records = [
            item
            for item in selected_records
            if item["reference"]["kind"] == "semantic_output_contract"
            and item["reference"]["identity"] == "research_synthesis_outcome"
        ]
        self.assertEqual(len(semantic_records), 1)
        self.assertEqual(
            semantic_records[0]["record"]["output_schema_document"]["properties"][
                "kind"
            ]["const"],
            "research_synthesis_outcome",
        )
        self.assertNotIn("output_schema_document", contract)
        self.assertEqual(
            contract["output_schema_catalog_reference"],
            semantic_records[0]["reference"],
        )
        self.assertEqual(packet["sections"]["base_views"], [])
        self.assertEqual(packet["included_references"], [])
        self.assertEqual(packet["omitted_references"], [])
        outside_selected = deep_thaw(packet)
        outside_selected["sections"]["selected_records"] = []
        outside_bytes = canonical_json_bytes(outside_selected)
        for item in selected_records:
            with self.subTest(reference=item["reference"]):
                self.assertNotIn(canonical_json_bytes(item["record"]), outside_bytes)
        snapshot = self.store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.project_commit, before_commit + 3)
        self.assertEqual(
            next(
                item
                for item in snapshot.mission_bundle.document["sessions"]
                if item["session_id"] == "session.runtime.1"
            )["lifecycle"],
            "active",
        )
        self.assertEqual(snapshot.mission_bundle.document["attempt_references"], ())
        self.assertEqual(snapshot.mission_bundle.document["settlements"], ())

    def test_reconcile_is_idempotent_and_does_not_add_an_attempt(self) -> None:
        request = self._request()
        first = self._plan()
        second = reconcile_branch_work_session_handoff(
            self.store,
            adapter=self.adapter,
            lease=self.lease,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            request=request,
            actor="mission-runtime-test",
        )
        self.assertEqual(second.project_commit, first.project_commit)
        self.assertEqual(second.context_packet_sha256, first.context_packet_sha256)
        snapshot = self.store.read_mission_runtime_snapshot()
        self.assertEqual(len(snapshot.mission_bundle.document["sessions"]), 1)
        self.assertEqual(snapshot.mission_bundle.document["attempt_references"], ())

    def test_lost_create_reply_resumes_planned_session_without_provider_effect(self) -> None:
        before_commit = self.store.read_mission_runtime_snapshot().project_commit
        real_apply = self.store.apply_mission_state_transition
        crashed = False
        captured = {}

        def commit_then_lose_reply(certificate, **kwargs):
            nonlocal crashed
            outcome = real_apply(certificate, **kwargs)
            if (
                not crashed
                and certificate.transition_kind.value == "create_planned_session"
            ):
                captured["certificate"] = certificate
                captured["kwargs"] = kwargs
                crashed = True
                raise InjectedReplyLoss()
            return outcome

        with patch.object(
            self.store,
            "apply_mission_state_transition",
            side_effect=commit_then_lose_reply,
        ):
            with self.assertRaises(InjectedReplyLoss):
                self._plan()
        interim = self.store.read_mission_runtime_snapshot()
        self.assertEqual(interim.project_commit, before_commit + 2)
        self.assertEqual(interim.mission_bundle.document["sessions"][0]["lifecycle"], "planned")
        replay_kwargs = dict(captured["kwargs"])
        replay_kwargs.pop("prompt_assessment_adapter")
        replay_kwargs.pop("prompt_input_assessment")
        replay = real_apply(captured["certificate"], **replay_kwargs)
        self.assertEqual(replay.project_commit, interim.project_commit)
        self.assertEqual(
            self.store.read_mission_runtime_snapshot().project_commit,
            interim.project_commit,
        )
        handoff = self._plan()
        self.assertEqual(handoff.lifecycle, "active")
        self.assertEqual(handoff.provider_effect, "none")
        self.assertEqual(handoff.project_commit, before_commit + 3)

    def test_low_level_create_rejects_forged_structural_assessment_without_state(
        self,
    ) -> None:
        captured = {}
        real_apply = self.store.apply_mission_state_transition

        def capture_before_store(certificate, **kwargs):
            if certificate.transition_kind.value == "create_planned_session":
                captured["certificate"] = certificate
                captured["kwargs"] = kwargs
                raise InjectedReplyLoss()
            return real_apply(certificate, **kwargs)

        with patch.object(
            self.store,
            "apply_mission_state_transition",
            side_effect=capture_before_store,
        ):
            with self.assertRaises(InjectedReplyLoss):
                self._plan()
        self.assertIn("certificate", captured)
        original = captured["kwargs"]["prompt_input_assessment"]
        forged = PromptInputAssessment(**original.as_dict())
        before = self.store.read_metadata()
        forged_kwargs = dict(captured["kwargs"])
        forged_kwargs["prompt_input_assessment"] = forged
        with self.assertRaises(WorkspaceIntegrityError) as rejected:
            real_apply(captured["certificate"], **forged_kwargs)
        self.assertIn("Workstation authority", str(rejected.exception))
        after = self.store.read_metadata()
        self.assertEqual(after, before)
        snapshot = self.store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.mission_bundle.document["contexts"], ())
        self.assertEqual(snapshot.mission_bundle.document["sessions"], ())

    def test_bootstrap_rejects_structural_session_assessment_without_state(
        self,
    ) -> None:
        document = mission_runtime_bootstrap_document()
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        paths = WorkspacePaths.from_root(self.root / "forged-session-bootstrap")
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical,
            actor="mission-runtime-test",
        )
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner="mission-runtime-test",
            creation_basis="forged-session-bootstrap",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        before = store.read_metadata()
        with self.assertRaisesRegex(ValueError, "issuer-owned Session creation"):
            store.persist_mission_runtime_bundle(
                validated.value,
                lease=lease,
                command_id="mission-runtime.bootstrap.forged-session",
                actor="mission-runtime-test",
                expected_project_commit=int(before["current_project_commit"]),
                expected_root_digest=str(before["current_root_digest"]),
                expected_canonical_authority_digest=str(
                    before["canonical_authority_digest"]
                ),
            )
        self.assertEqual(store.read_metadata(), before)
        self.assertIsNone(
            store.get_head(
                TypedWorkspaceId(IdentityKind.CONTEXT, "context.1")
            )
        )
        self.assertIsNone(
            store.get_head(
                TypedWorkspaceId(IdentityKind.SESSION, "session.1")
            )
        )

    def test_stale_adapter_assessment_fails_before_packet_cas_or_session_state(
        self,
    ) -> None:
        self._ensure_executive_epoch(self.store)
        before = self.store.read_metadata()
        cas = EvidenceCAS(self.store.paths)
        before_files = tuple(
            sorted(
                path.relative_to(cas.cas_root).as_posix()
                for path in cas.cas_root.rglob("*")
                if path.is_file()
            )
        )
        with patch.object(
            ResearchAttemptAdapter,
            "verify_issued_prompt_assessment",
            side_effect=AttemptBlockedError(
                "prompt_input_assessment_not_issued",
                "injected stale assessment",
            ),
        ):
            with self.assertRaises(MissionRuntimeError) as rejected:
                self._plan()
        self.assertEqual(rejected.exception.code, "mission_runtime_prompt_input_unfit")
        self.assertEqual(self.store.read_metadata(), before)
        after_files = tuple(
            sorted(
                path.relative_to(cas.cas_root).as_posix()
                for path in cas.cas_root.rglob("*")
                if path.is_file()
            )
        )
        self.assertEqual(after_files, before_files)
        snapshot = self.store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.mission_bundle.document["contexts"], ())
        self.assertEqual(snapshot.mission_bundle.document["sessions"], ())

    def test_provider_policy_mismatch_fails_before_packet_cas_or_session_state(
        self,
    ) -> None:
        request = self._request()
        current_capability = self.provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        stale_provider = FakeAttemptProvider(
            FakeProviderBackend(),
            input_capability=replace(
                current_capability,
                max_prompt_units=current_capability.max_prompt_units - 1,
            ),
        )
        stale_adapter = ResearchAttemptAdapter(
            AttemptJournal(self.root / "stale-provider-policy.sqlite"),
            [stale_provider],
            source_verifier=FakeSourceVerifier(),
        )
        before = self.store.read_metadata()
        cas = EvidenceCAS(self.store.paths)
        before_files = tuple(
            sorted(
                path.relative_to(cas.cas_root).as_posix()
                for path in cas.cas_root.rglob("*")
                if path.is_file()
            )
        )

        with self.assertRaises(MissionRuntimeError) as rejected:
            plan_and_activate_branch_work_session(
                self.store,
                adapter=stale_adapter,
                lease=self.lease,
                canonical_snapshot=self.canonical,
                projections=self.projections,
                request=request,
                actor="mission-runtime-test",
            )

        self.assertEqual(
            rejected.exception.code,
            "mission_runtime_prompt_capability_stale",
        )
        self.assertEqual(self.store.read_metadata(), before)
        self.assertEqual(
            tuple(
                sorted(
                    path.relative_to(cas.cas_root).as_posix()
                    for path in cas.cas_root.rglob("*")
                    if path.is_file()
                )
            ),
            before_files,
        )
        snapshot = self.store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.mission_bundle.document["contexts"], ())
        self.assertEqual(snapshot.mission_bundle.document["sessions"], ())

    def test_wrong_ready_unit_output_digest_has_zero_session_effect(self) -> None:
        document = self._base_document()
        ready_unit = document["strategies"][0]["decision_capsule"][
            "selected_ready_unit"
        ]
        ready_unit["output_contract_sha256"] = "f" * 64
        document["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(document["strategies"][0]["decision_capsule"])
        ).hexdigest()
        bad_store, bad_lease = self._bootstrap("bad-output", document)
        self._ensure_executive_epoch(bad_store)
        before = bad_store.read_mission_runtime_snapshot()
        with self.assertRaises(WorkspaceIntegrityError) as captured:
            self._plan(store=bad_store, lease=bad_lease)
        self.assertIn("ready unit and semantic output schema differ", str(captured.exception))
        snapshot = bad_store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.project_commit, before.project_commit)
        self.assertEqual(snapshot.root_digest, before.root_digest)
        self.assertEqual(snapshot.mission_bundle.document["contexts"], ())
        self.assertEqual(snapshot.mission_bundle.document["sessions"], ())
        with bad_store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM outbox_intent"
                ).fetchone()[0],
                0,
            )

    def test_branch_context_assignment_rejects_support_functions_without_state_effect(
        self,
    ) -> None:
        for function in ("review",):
            with self.subTest(function=function):
                document = self._base_document()
                strategy = document["strategies"][0]
                strategy["decision_capsule"]["selected_ready_unit"][
                    "unit_kind"
                ] = function
                strategy["decision_capsule_sha256"] = hashlib.sha256(
                    canonical_json_bytes(strategy["decision_capsule"])
                ).hexdigest()
                store, lease = self._bootstrap(f"branch-{function}", document)
                self._ensure_executive_epoch(store)
                before = store.read_mission_runtime_snapshot()
                with self.assertRaises(WorkspaceIntegrityError) as captured:
                    self._plan(store=store, lease=lease)
                self.assertIn(
                    f"{function} is Mission-support work",
                    str(captured.exception),
                )
                snapshot = store.read_mission_runtime_snapshot()
                self.assertEqual(snapshot.project_commit, before.project_commit)
                self.assertEqual(snapshot.root_digest, before.root_digest)
                self.assertEqual(snapshot.mission_bundle.document["sessions"], ())
                self.assertEqual(snapshot.mission_bundle.document["contexts"], ())

    def test_generic_review_is_mission_support_synthesis_work(self) -> None:
        document = self._base_document()
        for authorization in document["authorizations"]:
            if authorization["authorization_id"] == "auth.child.2":
                authorization["allow_no_program"] = True
        store, lease = self._bootstrap("support-review", document)
        input_references = (
            {
                "kind": "branch",
                "identity": "branch.theta",
                "revision": 1,
            },
        )
        request = MissionSupportSessionRequest(
            composed_context=self._support_context(
                store,
                input_references=input_references,
                session_id="session.support.review.1",
                context_id="context.support.review.1",
                semantic_output_kind="research_synthesis_outcome",
                support_function="review",
                exact_question="Independently review the exact current Branch.",
            ),
            resource_reservations=self._resource_reservations(),
            attempt_policy=current_single_attempt_policy(),
        )
        handoff = plan_and_activate_mission_support_session(
            store,
            adapter=self.adapter,
            lease=lease,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            request=request,
            actor="mission-runtime-test",
        )
        self.assertEqual(handoff.lifecycle, "active")
        snapshot = store.read_mission_runtime_snapshot()
        session = next(
            item
            for item in snapshot.mission_bundle.document["sessions"]
            if item["session_id"] == request.session_id
        )
        self.assertEqual(session["session_function"], "review")
        self.assertEqual(
            session["output_contract_sha256"],
            semantic_output_contract(
                REPO_ROOT, "research_synthesis_outcome"
            ).schema_sha256,
        )

    def test_mission_support_plans_reconciles_without_owning_branch(self) -> None:
        document = self._base_document()
        for authorization in document["authorizations"]:
            if authorization["authorization_id"] == "auth.child.2":
                authorization["allow_no_program"] = True
        store, lease = self._bootstrap("support", document)
        input_references = (
            {
                "kind": "branch",
                "identity": "branch.theta",
                "revision": 1,
            },
        )
        request = MissionSupportSessionRequest(
            composed_context=self._support_context(
                store,
                input_references=input_references,
            ),
            resource_reservations=self._resource_reservations(),
            attempt_policy=current_single_attempt_policy(),
        )
        first = plan_and_activate_mission_support_session(
            store,
            adapter=self.adapter,
            lease=lease,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            request=request,
            actor="mission-runtime-test",
        )
        self.assertIsNone(first.branch_id)
        self.assertIsNone(first.strategy_id)
        self.assertEqual(first.lifecycle, "active")
        self.assertGreater(first.context_packet_byte_length, 262_144)
        second = reconcile_mission_support_session_handoff(
            store,
            adapter=self.adapter,
            lease=lease,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            request=request,
            actor="mission-runtime-test",
        )
        self.assertEqual(second.project_commit, first.project_commit)
        snapshot = store.read_mission_runtime_snapshot()
        session = next(
            item
            for item in snapshot.mission_bundle.document["sessions"]
            if item["session_id"] == request.session_id
        )
        self.assertEqual(session["topology"], "mission_support")
        self.assertEqual(session["session_function"], "strategy_work")
        self.assertEqual(
            [dict(item) for item in session["input_references"]],
            [dict(item) for item in request.input_references],
        )
        support_packet = loads_strict_json_bytes(first.context_packet_path.read_bytes())
        self.assertEqual(
            support_packet["sections"]["session_execution_contract"][
                "input_references"
            ],
            [dict(item) for item in request.input_references],
        )

        configuration = MissionAttemptExecutionConfiguration(
            configuration_id="configuration.support.strategy.1",
            source_commit="c" * 40,
            source_tree_sha256="d" * 64,
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            model_profile="fake-model.v1",
            reasoning_effort="not_applicable",
            sandbox_policy="workspace-write",
            resource_request={
                "vcpu": 1,
                "memory_mb": 512,
                "disk_mb": 1024,
                "timeout_seconds": 60,
                "max_output_bytes": 1024,
            },
            allowed_tools=("python",),
            network_policy="denied",
            network_allowlist=(),
            cancellation_policy={
                "authorization_bound": True,
                "coordination_bound": True,
                "on_pause": "request_cancel",
                "on_revoke": "request_cancel",
                "retry_on_unknown": False,
            },
            execution_policy_requirements={
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            working_directory=str(self.root / "support-work"),
            output_root=str(self.root / "support-output"),
            created_at="2026-08-09T12:00:00Z",
        )
        intent = build_mission_session_execution_intent(
            snapshot.mission_bundle,
            store=store,
            session_id=request.session_id,
            configuration=configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
        )
        self.assertEqual(intent.document["schema_version"], 5)
        self.assertEqual(intent.document["result_schema_version"], 5)
        self.assertEqual(intent.document["topology"], "mission_support")
        self.assertIsNone(intent.document["branch_id"])
        self.assertIsNone(intent.document["branch_digest"])
        self.assertIsNone(intent.document["strategy_id"])
        self.assertIsNone(intent.document["strategy_digest"])
        self.assertEqual(
            [dict(item) for item in intent.document["input_references"]],
            [dict(item) for item in request.input_references],
        )
        admitted = validate_intent_against_mission(intent, snapshot.mission_bundle)
        self.assertTrue(admitted.ok, admitted.failure)

        ungrounded = deep_thaw(intent.document)
        ungrounded["input_references"] = []
        rejected = validate_session_execution_intent(ungrounded, repo_root=REPO_ROOT)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "attempt_contract_invalid")
        self.assertIn("input_references", rejected.failure.location)

    def test_mission_support_rejects_ungrounded_request(self) -> None:
        with self.assertRaises(WorkspaceIntegrityError) as captured:
            autonomous_loop_compose_store_context(
                store=self.store,
                canonical_snapshot=self.canonical,
                projections=self.projections,
                topology="mission_support",
                session_id="session.support.ungrounded",
                context_id="context.support.ungrounded",
                semantic_output_kind="research_synthesis_outcome",
                mission_id="mission.1",
                support_function="synthesis",
                exact_question="Synthesize the exact current record.",
                input_references=(),
            )
        self.assertIn("nonempty", str(captured.exception))

    def test_store_issues_zero_attachment_codex_context_policy(self) -> None:
        document = self._base_document()
        codex_profile = {
            "provider_id": "codex_exec",
            "provider_profile": "codex-provider.v1",
            "model_profile": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
        }
        for authorization in document["authorizations"]:
            authorization["allowed_execution_profiles"] = [codex_profile.copy()]
        store, _lease = self._bootstrap("codex-zero-attachments", document)
        capability = CodexExecProvider().input_capability(
            codex_profile["provider_profile"],
            codex_profile["model_profile"],
        )
        source = store.read_context_source_snapshot(
            snapshot=store.read_mission_runtime_snapshot(),
            canonical_snapshot=self.canonical,
            projections=self.projections,
            semantic_contract=semantic_output_contract(
                REPO_ROOT,
                "research_synthesis_outcome",
            ),
            provider_input_capability=capability,
            principal_id="mission-runtime-test",
            execution_policy_requirements={
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            topology="branch_work",
            session_id="session.codex.zero-attachments",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
        )
        self.assertEqual(
            source.validation_policy.document["max_attachment_count"],
            0,
        )
        self.assertEqual(
            source.validation_policy.document["max_attachment_bytes"],
            0,
        )

    def test_codex_conservative_prompt_assessment_fits_only_within_exact_cap(
        self,
    ) -> None:
        provider = CodexExecProvider()
        adapter = ResearchAttemptAdapter(
            AttemptJournal(self.root / "codex-assessment.sqlite"),
            [provider],
            source_verifier=FakeSourceVerifier(),
        )
        small = b"x" * 262_144
        small_assessment = adapter.assess_prompt_bytes(
            "codex_exec",
            "codex-provider.v1",
            "gpt-5.6-sol",
            hashlib.sha256(small).hexdigest(),
            small,
        )
        small_assessment.verify_issued()
        self.assertTrue(small_assessment.fits)
        self.assertEqual(small_assessment.measured_units, len(small))
        self.assertIsNone(
            provider.input_capability(
                "codex-provider.v1",
                "gpt-5.6-sol",
            ).qualification_receipt_sha256
        )
        large = b"x" * 2_262_585
        large_assessment = adapter.assess_prompt_bytes(
            "codex_exec",
            "codex-provider.v1",
            "gpt-5.6-sol",
            hashlib.sha256(large).hexdigest(),
            large,
        )
        large_assessment.verify_issued()
        self.assertFalse(large_assessment.fits)

    def test_codex_large_context_blocks_before_packet_cas_or_session_state(
        self,
    ) -> None:
        document = self._base_document()
        profile = {
            "provider_id": "codex_exec",
            "provider_profile": "codex-provider.v1",
            "model_profile": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
        }
        for authorization in document["authorizations"]:
            authorization["allowed_execution_profiles"] = [profile.copy()]
        store, lease = self._bootstrap("codex-large-context", document)
        provider = CodexExecProvider()
        capability = provider.input_capability(
            profile["provider_profile"],
            profile["model_profile"],
        )
        adapter = ResearchAttemptAdapter(
            AttemptJournal(self.root / "codex-large-context.sqlite"),
            [provider],
            source_verifier=FakeSourceVerifier(),
        )
        self._ensure_executive_epoch(store)
        composed = autonomous_loop_compose_store_context(
            store=store,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            topology="branch_work",
            session_id="session.codex.large-context",
            context_id="context.codex.large-context",
            semantic_output_kind="research_synthesis_outcome",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
            provider_input_capability=capability,
        )
        before = store.read_metadata()
        cas = EvidenceCAS(store.paths)
        before_files = tuple(
            sorted(
                path.relative_to(cas.cas_root).as_posix()
                for path in cas.cas_root.rglob("*")
                if path.is_file()
            )
        )
        with self.assertRaises(MissionRuntimeError) as rejected:
            plan_and_activate_branch_work_session(
                store,
                adapter=adapter,
                lease=lease,
                canonical_snapshot=self.canonical,
                projections=self.projections,
                request=BranchWorkSessionRequest(
                    composed_context=composed,
                    resource_reservations=current_attempt_reservations(
                        identity_prefix="reservation.codex.large-context",
                    ),
                    attempt_policy=current_single_attempt_policy(),
                ),
                actor="mission-runtime-test",
            )
        self.assertEqual(
            rejected.exception.code,
            "mission_runtime_prompt_input_unfit",
        )
        self.assertEqual(store.read_metadata(), before)
        self.assertEqual(
            tuple(
                sorted(
                    path.relative_to(cas.cas_root).as_posix()
                    for path in cas.cas_root.rglob("*")
                    if path.is_file()
                )
            ),
            before_files,
        )
        snapshot = store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.mission_bundle.document["contexts"], ())
        self.assertEqual(snapshot.mission_bundle.document["sessions"], ())

    def test_live_store_packet_exposes_only_digest_derived_attachment_names(
        self,
    ) -> None:
        fixture = StoreBoundMissionSemanticOutputFixture(
            self,
            session_count_ceiling=3,
            allow_no_program=True,
        )
        fixture.arrange_output(fixture.exact_output())
        fixture.execute()
        autonomous_loop_reload_and_close_semantic_session(
            fixture,
            session_id="session.1",
            command_id="mission-runtime.binary-context.semantic-close",
        )
        binary = b"\x00\xff\x10exact-binary-context"
        evidence, _digest, _closure, blob = self._advance_evidence_with_own_closure(
            fixture,
            evidence_id="evidence.binary.context.1",
            expected_revision=None,
            expected_payload_digest=None,
            blob_bytes=binary,
            media_type="application/octet-stream",
            encoding=None,
        )
        composed = autonomous_loop_compose_store_context(
            store=fixture.store,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            topology="branch_work",
            session_id="session.binary.context.1",
            context_id="context.binary.context.1",
            semantic_output_kind="research_synthesis_outcome",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
        )
        handoff = plan_and_activate_branch_work_session(
            fixture.store,
            adapter=fixture.adapter,
            lease=fixture.lease,
            canonical_snapshot=self.canonical,
            projections=self.projections,
            request=BranchWorkSessionRequest(
                composed_context=composed,
                resource_reservations=current_attempt_reservations(
                    identity_prefix="reservation.binary.context.1",
                ),
                attempt_policy=current_single_attempt_policy(),
            ),
            actor="mission-runtime-test",
        )
        packet_bytes = handoff.context_packet_path.read_bytes()
        packet = loads_strict_json_bytes(packet_bytes)
        evidence_record = next(
            item["record"]
            for item in packet["sections"]["selected_records"]
            if item["reference"]["kind"] == "evidence"
            and item["reference"]["identity"] == evidence.evidence_id
        )
        self.assertEqual(
            deep_thaw(evidence_record["blobs"][0]["attachment"]),
            {"logical_name": context_attachment_logical_name(blob.sha256)},
        )
        self.assertNotIn(b"logical_cas_path", packet_bytes)
        self.assertNotIn(b"cas/sha256", packet_bytes)

    def test_context_blob_delivery_enforces_exact_capability(self) -> None:
        common = {
            "supported_media_types": frozenset(
                {"application/octet-stream", "application/x-ndjson", "text/plain"}
            ),
            "supported_encodings": frozenset({"utf-8"}),
            "binary_encoding_supported": True,
        }
        self.assertEqual(
            _context_blob_delivery_mode(
                media_type="application/x-ndjson",
                encoding="utf-8",
                staged_input_supported=False,
                **common,
            ),
            "inline",
        )
        self.assertIsNone(
            _context_blob_delivery_mode(
                media_type="text/html",
                encoding="utf-8",
                staged_input_supported=False,
                **common,
            )
        )
        self.assertEqual(
            _context_blob_delivery_mode(
                media_type="application/octet-stream",
                encoding=None,
                staged_input_supported=True,
                **common,
            ),
            "staged_copy",
        )
        self.assertIsNone(
            _context_blob_delivery_mode(
                media_type="application/octet-stream",
                encoding=None,
                staged_input_supported=False,
                **common,
            )
        )

    def test_historical_session_requirement_is_a_required_context_root(self) -> None:
        session = deep_thaw(mission_runtime_bootstrap_document()["sessions"][0])
        session["input_references"] = []
        session["resolution_requirement_ref"] = {
            "relation_id": "resolution.old.1",
            "requirement_evidence_id": "evidence.old",
            "requirement_revision": 1,
            "requirement_kind": "review",
        }
        self.assertEqual(
            [deep_thaw(item) for item in _historical_session_context_roots(session)],
            [
                {
                    "kind": "evidence",
                    "identity": "evidence.old",
                    "revision": 1,
                    "digest_sha256": None,
                    "reason": "historical_session_resolution_requirement",
                }
            ],
        )

    def test_store_reconstructs_superseded_session_input_evidence_and_rejects_cas_tamper(
        self,
    ) -> None:
        fixture = StoreBoundMissionSemanticOutputFixture(
            self,
            session_count_ceiling=3,
            concurrent_attempt_ceiling=2,
            allow_no_program=True,
        )
        capability = fixture.provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        contract = semantic_output_contract(REPO_ROOT, "research_synthesis_outcome")
        policy_requirements = {
            "resource_minimum": "hard",
            "tool_minimum": "hard",
            "network_minimum": "hard",
            "sandbox_minimum": "hard",
        }
        evidence_id = "evidence.history.session-input"
        target_evidence, old_digest, target_closure, target_blob = (
            self._advance_evidence_with_own_closure(
                fixture,
                evidence_id=evidence_id,
                expected_revision=None,
                expected_payload_digest=None,
                subtype="source",
                subject={
                    "mission_id": "mission.1",
                    "role": "historical_session_input",
                },
            )
        )
        self.assertEqual(target_evidence.revision, 1)
        input_reference = {
            "kind": "evidence",
            "identity": evidence_id,
            "revision": 1,
            "digest_sha256": old_digest,
            "closure_id": target_closure.closure_id,
            "closure_digest": target_closure.manifest_sha256,
            "blob_sha256": target_blob.sha256,
            "blob_byte_length": target_blob.length,
        }
        composed = autonomous_loop_compose_store_context(
            store=fixture.store,
            canonical_snapshot=fixture.canonical_snapshot,
            projections=fixture.projections,
            topology="mission_support",
            session_id="session.historical.requirement",
            context_id="context.historical.requirement",
            semantic_output_kind="research_synthesis_outcome",
            mission_id="mission.1",
            support_function="synthesis",
            exact_question="Preserve one exact historical Session input.",
            input_references=(input_reference,),
            repo_root=REPO_ROOT,
        )
        plan_and_activate_mission_support_session(
            fixture.store,
            adapter=fixture.adapter,
            lease=fixture.lease,
            canonical_snapshot=fixture.canonical_snapshot,
            projections=fixture.projections,
            request=MissionSupportSessionRequest(
                composed_context=composed,
                resource_reservations=current_attempt_reservations(
                    identity_prefix="reservation.history",
                ),
                attempt_policy=current_single_attempt_policy(),
            ),
            actor="mission-runtime-test",
        )

        evidence, new_digest, _closure, _blob = (
            self._advance_evidence_with_own_closure(
                fixture,
                evidence_id=evidence_id,
                expected_revision=1,
                expected_payload_digest=old_digest,
            )
        )
        self.assertEqual(evidence.revision, 2)

        def read_history_source(session_id: str):
            return fixture.store.read_context_source_snapshot(
                snapshot=fixture.store.read_mission_runtime_snapshot(),
                canonical_snapshot=fixture.canonical_snapshot,
                projections=fixture.projections,
                semantic_contract=contract,
                provider_input_capability=capability,
                principal_id="mission-runtime-test",
                execution_policy_requirements=policy_requirements,
                topology="mission_support",
                session_id=session_id,
                mission_id="mission.1",
                support_function="synthesis",
                exact_question="Inspect exact retained research history.",
                input_references=(
                    {
                        "kind": "branch",
                        "identity": "branch.theta",
                        "revision": 1,
                    },
                ),
            )

        history = read_history_source("session.history.inspect")
        materials = {
            (item.document["evidence_id"], item.document["revision"]): item.document
            for item in history.evidence_materials
        }
        self.assertIn((evidence_id, 1), materials)
        self.assertIn((evidence_id, 2), materials)
        old_material = materials[(evidence_id, 1)]
        new_material = materials[(evidence_id, 2)]
        self.assertFalse(old_material["is_current_head"])
        self.assertTrue(new_material["is_current_head"])
        self.assertEqual(old_material["payload_sha256"], old_digest)
        self.assertEqual(new_material["payload_sha256"], new_digest)
        historical_paths = [
            item
            for item in old_material["reachability"]
            if item["reason"] == "historical_session_input"
        ]
        self.assertEqual(len(historical_paths), 1)
        self.assertEqual(
            historical_paths[0]["path"][0]["identity"],
            "session.historical.requirement",
        )
        self.assertEqual(
            historical_paths[0]["path"][-1]["revision"],
            1,
        )
        history_catalog = issue_context_catalog(history)
        self.assertTrue(history_catalog.ok, history_catalog.failure)
        old_entries = [
            item
            for item in history_catalog.value.document["entries"]
            if item["reference"]["kind"] == "evidence"
            and item["reference"]["identity"] == evidence_id
            and item["reference"]["revision"] == 1
        ]
        self.assertEqual(len(old_entries), 1)
        self.assertEqual(
            canonical_json_bytes(deep_thaw(old_entries[0]["record"])),
            canonical_json_bytes(deep_thaw(old_material)),
        )

        old_blob_sha256 = str(old_material["blobs"][0]["sha256"])
        old_blob_path = EvidenceCAS(fixture.store.paths).path_for_digest(
            old_blob_sha256
        )
        old_blob_path.chmod(stat.S_IREAD | stat.S_IWRITE)
        old_blob_path.write_bytes(b"tampered historical Evidence")
        with self.assertRaises((EvidenceStoreError, WorkspaceIntegrityError)):
            read_history_source("session.history.tampered")

    def test_optional_unsupported_evidence_is_omitted_but_required_is_blocked(
        self,
    ) -> None:
        fixture = StoreBoundMissionSemanticOutputFixture(
            self,
            session_count_ceiling=2,
            allow_no_program=True,
        )
        output_document = fixture.exact_output()
        raw = canonical_json_bytes(output_document)

        def complete(request) -> None:
            output = (
                Path(request.execution_spec.output_directory)
                / "final-message.json"
            )
            output.write_bytes(raw)
            fixture.backend.observations[request.attempt_id] = ProviderObservation(
                provider_id=fixture.provider.provider_id,
                provider_ref=f"fake:{request.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="final_message",
                        path=str(output),
                        sha256=sha256_file(output),
                        size_bytes=output.stat().st_size,
                        media_type="text/html",
                        encoding="utf-8",
                    ),
                ),
            )

        fixture.backend.on_launch = complete
        fixture.execute()
        attempt = fixture.store.read_mission_attempt_snapshot(session_id="session.1")
        binding = attempt.evidence_binding
        self.assertIsNotNone(binding)
        capability = fixture.provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        contract = semantic_output_contract(REPO_ROOT, "research_synthesis_outcome")
        requirements = {
            "resource_minimum": "hard",
            "tool_minimum": "hard",
            "network_minimum": "hard",
            "sandbox_minimum": "hard",
        }
        source = fixture.store.read_context_source_snapshot(
            snapshot=fixture.store.read_mission_runtime_snapshot(),
            canonical_snapshot=fixture.canonical_snapshot,
            projections=fixture.projections,
            semantic_contract=contract,
            provider_input_capability=capability,
            principal_id="mission-runtime-test",
            execution_policy_requirements=requirements,
            topology="branch_work",
            session_id="session.optional.unsupported",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
        )
        self.assertTrue(source.policy_exclusions_present)
        included_evidence_ids = {
            item.document["evidence_id"] for item in source.evidence_materials
        }
        self.assertIn("mission-continuity:mission.1", included_evidence_ids)
        self.assertNotIn(binding["evidence_id"], included_evidence_ids)
        with fixture.store.snapshot_connection() as connection:
            blob = connection.execute(
                "SELECT eb.blob_sha256, b.byte_length FROM evidence_blob eb "
                "JOIN blob b ON b.sha256 = eb.blob_sha256 "
                "WHERE eb.evidence_id = ? AND eb.evidence_revision = ? "
                "AND eb.role LIKE '%.final_message'",
                (binding["evidence_id"], binding["evidence_revision"]),
            ).fetchone()
        self.assertIsNotNone(blob)
        evidence_reference = {
            "kind": "evidence",
            "identity": binding["evidence_id"],
            "revision": binding["evidence_revision"],
            "digest_sha256": binding["evidence_payload_digest"],
            "closure_id": binding["closure_id"],
            "closure_digest": binding["closure_digest"],
            "blob_sha256": str(blob["blob_sha256"]),
            "blob_byte_length": int(blob["byte_length"]),
        }
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "required Context Evidence is outside the exact provider input policy",
        ):
            fixture.store.read_context_source_snapshot(
                snapshot=fixture.store.read_mission_runtime_snapshot(),
                canonical_snapshot=fixture.canonical_snapshot,
                projections=fixture.projections,
                semantic_contract=contract,
                provider_input_capability=capability,
                principal_id="mission-runtime-test",
                execution_policy_requirements=requirements,
                topology="mission_support",
                session_id="session.required.unsupported",
                mission_id="mission.1",
                support_function="synthesis",
                exact_question="Synthesize the exact required Evidence.",
                input_references=(evidence_reference,),
            )



if __name__ == "__main__":
    unittest.main()
