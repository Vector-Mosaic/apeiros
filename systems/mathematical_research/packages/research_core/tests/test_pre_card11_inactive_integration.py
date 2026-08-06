from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest import mock


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
TESTS_ROOT = Path(__file__).resolve().parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from research_core.attempt_contract import validate_inactive_attempt_admission  # noqa: E402
from research_core.canonical_snapshot import (  # noqa: E402
    load_canonical_snapshot,
    load_legacy_campaign_snapshot,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_model import MissionBundle, validate_mission_bundle  # noqa: E402
from research_core.operator_views import (  # noqa: E402
    ProofStatusBinding,
    RHProofStatus,
    SourceRevisionBinding,
    build_task_presentation_from_research_control_snapshot,
)
from research_core.qualification_controller import (  # noqa: E402
    CollisionIdentity,
    PurportedCompleteArtifactStatus,
    QualificationArmSpec,
    QualificationAttestationKind,
    QualificationCustodyMode,
    QualificationExposureBinding,
    QualificationRole,
    TargetRestatementFinding,
    build_collision_evidence,
    build_qualification_custody,
    build_qualification_manifest,
    close_qualification_case_barrier,
    issue_literal_duplicate_merge_permit,
    issue_metadata_only_reveal_permit,
    package_purported_complete_route,
    plan_a1_after_verified_preservation,
    plan_purported_complete_route_intake,
    prepare_purported_complete_route_a1_bundle,
    qualification_readback,
    seal_arm_output,
    seal_arm_post_disposition,
    seal_arm_preselection,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    _remove_tree,
    derive_research_control_recovery_readback,
)
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    SensitiveRecordReference,
    prepare_alert_bundle,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    RevisionWrite,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _issue_revision_command_authority,
)
from research_core_test_support import (  # noqa: E402
    mission_bundle_v3_document,
    resolve_verified_test_source_commit,
)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _preconditions(store: WorkspaceStore) -> dict[str, object]:
    metadata = store.read_metadata()
    return {
        "expected_project_commit": int(metadata["current_project_commit"]),
        "expected_root_digest": str(metadata["current_root_digest"]),
        "expected_canonical_authority_digest": str(
            metadata["canonical_authority_digest"]
        ),
    }


def _apply_authorized(
    *,
    store: WorkspaceStore,
    family: RevisionCommandFamily,
    source: object,
    lease: object,
    **envelope,
):
    authority = _issue_revision_command_authority(
        family=family,
        source=source,
        project_id=store.project_id,
        root_identity=store.paths.root_identity,
        **{key: value for key, value in envelope.items() if key != "lease"},
    )
    return store.apply_revision_command(
        lease=lease,
        command_authority=authority,
        **envelope,
    )


def _mission_writes(bundle: MissionBundle) -> tuple[RevisionWrite, ...]:
    collections = (
        ("missions", IdentityKind.MISSION, "mission_id"),
        ("branches", IdentityKind.BRANCH, "branch_id"),
        ("strategies", IdentityKind.STRATEGY, "strategy_id"),
        ("contexts", IdentityKind.CONTEXT, "context_id"),
        ("sessions", IdentityKind.SESSION, "session_id"),
        ("candidates", IdentityKind.CANDIDATE, "candidate_id"),
    )
    return tuple(
        RevisionWrite(
            TypedWorkspaceId(kind, str(record[identity_key])),
            deep_thaw(record),
            expected_revision=None,
            authorization={"basis": "pre-card11-disposable-qualification"},
        )
        for collection, kind, identity_key in collections
        for record in bundle.document[collection]
    )


def _reservation_writes(
    bundle: MissionBundle,
    *,
    command_id: str,
) -> tuple[AuxiliaryWrite, ...]:
    sessions = {
        str(item["session_id"]): item for item in bundle.document["sessions"]
    }
    return tuple(
        AuxiliaryWrite(
            AuxiliaryTable.RESERVATION,
            {
                "reservation_id": item["reservation_id"],
                "mission_id": sessions[str(item["session_id"])]["mission_id"],
                "mission_revision": sessions[str(item["session_id"])][
                    "mission_revision"
                ],
                "session_id": item["session_id"],
                "ceiling_json": {
                    "resource_kind": item["resource_kind"],
                    "amount": item["amount"],
                },
                "lifecycle": item["status"],
                "command_id": command_id,
            },
        )
        for item in bundle.document["reservations"]
    )


def _alert_writes(bundle) -> tuple[AuxiliaryWrite, ...]:
    writes = [
        AuxiliaryWrite(
            AuxiliaryTable.ALERT_EVENT,
            {
                "alert_id": bundle.event.alert_id,
                "severity": bundle.event.alert_class.value,
                "summary_json": {
                    "summary_code": bundle.event.summary_code.value,
                    "trigger_digest": bundle.event.trigger_digest,
                    "closure_digest": bundle.event.closure_digest,
                },
            },
        ),
        *(
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_SCOPE,
                {
                    "alert_id": bundle.event.alert_id,
                    "ordinal": ordinal,
                    "scope_kind": "typed_reference",
                    "scope_id": scope_id,
                },
            )
            for ordinal, scope_id in enumerate(bundle.event.scope)
        ),
        AuxiliaryWrite(
            AuxiliaryTable.ALERT_DELIVERY_INTENT,
            {
                "delivery_intent_id": bundle.delivery_intent.delivery_intent_id,
                "alert_id": bundle.event.alert_id,
                "transport_kind": bundle.delivery_intent.channel,
            },
        ),
    ]
    if bundle.hold is not None:
        writes.append(
            AuxiliaryWrite(
                AuxiliaryTable.HOLD,
                {
                    "hold_id": bundle.hold.hold_id,
                    "alert_id": bundle.hold.alert_id,
                    "exact_scope_json": list(bundle.hold.scope),
                    "lifecycle": "open",
                },
            )
        )
    return tuple(writes)


class _ExternalEffectGuard:
    """Deny and count process/network escapes during one disposable replica."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self._stack = ExitStack()
        self._original_run = subprocess.run
        self._original_popen = subprocess.Popen

    def _reject(self, boundary: str):
        def rejected(*_args, **_kwargs):
            self.calls.append(boundary)
            raise AssertionError(
                f"pre-Card-11 qualification attempted external boundary: {boundary}"
            )

        return rejected

    @staticmethod
    def _process_name(args: object) -> str:
        command = args[0] if isinstance(args, (list, tuple)) and args else args
        try:
            return Path(os.fspath(command)).name.casefold()
        except TypeError:
            return ""

    def _guarded_run(self, args, *positional, **keywords):
        if self._process_name(args) in {"whoami", "whoami.exe", "icacls", "icacls.exe"}:
            return self._original_run(args, *positional, **keywords)
        return self._reject(f"subprocess.run:{self._process_name(args)}")(
            args,
            *positional,
            **keywords,
        )

    def _guarded_popen(self, args, *positional, **keywords):
        if self._process_name(args) in {"whoami", "whoami.exe", "icacls", "icacls.exe"}:
            return self._original_popen(args, *positional, **keywords)
        return self._reject(f"subprocess.Popen:{self._process_name(args)}")(
            args,
            *positional,
            **keywords,
        )

    def __enter__(self) -> "_ExternalEffectGuard":
        patches = (
            mock.patch.object(subprocess, "run", side_effect=self._guarded_run),
            mock.patch.object(subprocess, "Popen", side_effect=self._guarded_popen),
            mock.patch.object(os, "system", side_effect=self._reject("os.system")),
            mock.patch.object(
                socket,
                "create_connection",
                side_effect=self._reject("socket.create_connection"),
            ),
            mock.patch.object(
                socket.socket,
                "connect",
                side_effect=self._reject("socket.socket.connect"),
            ),
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=self._reject("urllib.request.urlopen"),
            ),
        )
        for patcher in patches:
            self._stack.enter_context(patcher)
        return self

    def __exit__(self, *exc_info) -> bool:
        return bool(self._stack.__exit__(*exc_info))


class PreCard11InactiveIntegrationTests(unittest.TestCase):
    def test_external_effect_guard_rejects_process_provider_lane(self) -> None:
        with _ExternalEffectGuard() as guard:
            with self.assertRaisesRegex(
                AssertionError,
                "subprocess.run:hcloud",
            ):
                subprocess.run(
                    ["hcloud", "server", "list"],
                    check=False,
                )
        self.assertEqual(guard.calls, ["subprocess.run:hcloud"])

    def test_canonical_complete_route_a1_requires_prior_verified_evidence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="rh-pre11-a1-gate-") as raw:
            store = WorkspaceStore.initialize(
                WorkspacePaths.from_root(Path(raw) / "workspace"),
                project_id="project.rh",
                canonical_authority={
                    "source_class": "synthetic_fixture",
                    "canonical_state_sha256": "a" * 64,
                    "canonical_schema_version": 2,
                },
                actor="pre-card11-a1-gate",
            )
            lease = store.claim_writer(
                owner="pre-card11-a1-gate",
                creation_basis="disposable gate test",
                **_preconditions(store),
            )
            package = package_purported_complete_route(
                project_id=store.project_id,
                canonical_authority_digest=str(
                    store.read_metadata()["canonical_authority_digest"]
                ),
                artifact_digest=_sha256(b"unverified complete route"),
                artifact_byte_length=len(b"unverified complete route"),
                media_type="text/markdown",
                claimed_scope=("bridge:source-to-stieltjes",),
                candidate_id="candidate.1",
                uncertainty_code="unverified_candidate",
            )
            closure_digest = _sha256(b"missing closure")
            scope = (
                package.ids.intake_id,
                package.ids.evidence_id,
                "bridge:source-to-stieltjes",
                "candidate.1",
            )
            bundle = prepare_alert_bundle(
                AlertEvent(
                    alert_id=package.ids.alert_id,
                    alert_class=AlertClass.A1,
                    project_id=store.project_id,
                    trigger_digest=package.package_digest,
                    scope=scope,
                    summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                    closure_digest=closure_digest,
                    sensitive_reference=SensitiveRecordReference(
                        reference_id=package.ids.evidence_id,
                        content_digest=package.artifact_digest,
                        closure_digest=closure_digest,
                    ),
                )
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "Evidence head is absent",
            ):
                _apply_authorized(
                    store=store,
                    family=RevisionCommandFamily.OPERATOR,
                    source=bundle,
                    lease=lease,
                    command_id="command:pre-card11:a1-before-evidence",
                    actor="pre-card11-a1-gate",
                    command_kind="persist_alert_bundle",
                    request={
                        "alert_bundle_digest": _sha256(
                            canonical_json_bytes(bundle.to_mapping())
                        )
                    },
                    writes=(),
                    auxiliary_writes=_alert_writes(bundle),
                    result={"accepted": True, "canonical_effect": "none"},
                    authorization={"scope": "disposable-pre-card11-only"},
                    **_preconditions(store),
                )
            with store._connection(read_only=True) as connection:
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM alert_event WHERE alert_id = ?",
                        (package.ids.alert_id,),
                    ).fetchone()
                )

    def test_complete_route_a1_must_preserve_exact_package_scope(self) -> None:
        authority = {
            "source_class": "synthetic_fixture",
            "canonical_state_sha256": "a" * 64,
            "canonical_schema_version": 2,
        }
        with tempfile.TemporaryDirectory(prefix="rh-pre11-a1-scope-") as raw:
            store = WorkspaceStore.initialize(
                WorkspacePaths.from_root(Path(raw) / "workspace"),
                project_id="project.rh",
                canonical_authority=authority,
                actor="pre-card11-a1-scope",
            )
            lease = store.claim_writer(
                owner="pre-card11-a1-scope",
                creation_basis="disposable scope test",
                **_preconditions(store),
            )
            package, exact_bundle = self._commit_complete_route(
                store=store,
                lease=lease,
                canonical_authority=authority,
                ordinal=901,
            )
            forged_bundle = prepare_alert_bundle(
                AlertEvent(
                    alert_id=exact_bundle.event.alert_id,
                    alert_class=exact_bundle.event.alert_class,
                    project_id=store.project_id,
                    trigger_digest=exact_bundle.event.trigger_digest,
                    scope=(package.ids.intake_id, package.ids.evidence_id),
                    summary_code=exact_bundle.event.summary_code,
                    closure_digest=exact_bundle.event.closure_digest,
                    sensitive_reference=exact_bundle.event.sensitive_reference,
                )
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "lacks its exact scope",
            ):
                _apply_authorized(
                    store=store,
                    family=RevisionCommandFamily.OPERATOR,
                    source=forged_bundle,
                    lease=lease,
                    command_id="command:pre-card11:a1-under-scoped",
                    actor="pre-card11-a1-scope",
                    command_kind="persist_alert_bundle",
                    request={
                        "alert_bundle_digest": _sha256(
                            canonical_json_bytes(forged_bundle.to_mapping())
                        )
                    },
                    writes=(),
                    auxiliary_writes=_alert_writes(forged_bundle),
                    result={"accepted": True, "canonical_effect": "none"},
                    authorization={"scope": "disposable-pre-card11-only"},
                    **_preconditions(store),
                )
            with store._connection(read_only=True) as connection:
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM alert_event WHERE alert_id = ?",
                        (package.ids.alert_id,),
                    ).fetchone()
                )

    def _commit_complete_route(
        self,
        *,
        store: WorkspaceStore,
        lease: object,
        canonical_authority: dict,
        ordinal: int,
    ):
        raw = f"unverified purported complete route replica {ordinal}".encode()
        package = package_purported_complete_route(
            project_id=store.project_id,
            canonical_authority_digest=str(
                store.read_metadata()["canonical_authority_digest"]
            ),
            artifact_digest=_sha256(raw),
            artifact_byte_length=len(raw),
            media_type="text/markdown",
            claimed_scope=("candidate:purported-complete", "bridge:source-to-stieltjes"),
            candidate_id="candidate.1",
            uncertainty_code="unverified_candidate",
        )
        intake = plan_purported_complete_route_intake(
            package,
            artifact_status=PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION,
        )
        cas = EvidenceCAS(store.paths)
        installed = cas.ingest_bytes(
            raw,
            original_name=f"purported-complete-{ordinal}.md",
            media_type="text/markdown",
            encoding="utf-8",
        )
        blob = replace(installed.record, availability_state="verified_available")
        evidence = EvidenceItemRevision(
            evidence_id=package.ids.evidence_id,
            revision=1,
            subtype="purported_complete_route",
            subject=package.evidence_subject(),
            exact_scope="unverified purported-complete-route preservation",
            rigor="unverified_claim",
            limitations=("not independently reviewed",),
            non_inferences=("does not establish either Hankel ladder or RH",),
            security_classification="sensitive",
            retention="retain",
            blob_roles=(("purported_complete_route_artifact", blob.sha256),),
            availability_state="verified_available",
        )
        evidence_digest = _sha256(canonical_json_bytes(evidence.to_payload()))
        provenance_payload = {
            "origin": {"source": "disposable-pre-card11-fixture"},
            "activity": {"kind": "preserve_before_a1"},
            "agent": {"id": "qualification"},
            "tool": {"id": "unittest"},
            "input": {"digest": blob.sha256},
            "transformation": {"kind": "none"},
            "custody": {"state": "sealed"},
        }
        provenance_id = f"provenance:purported-complete:{package.package_digest}"
        provenance_contract = {
            "provenance_id": provenance_id,
            "evidence_id": evidence.evidence_id,
            "evidence_revision": 1,
            **provenance_payload,
        }
        independence_payload = {
            "model": {"model": "fixture"},
            "exposure": {"context": "minimal"},
            "method": {"method": "integration"},
            "sources": [],
            "implementation": {"shared": False},
            "environment": {"kind": "temporary"},
            "correlation": {"known": []},
        }
        disclosure_id = f"independence:purported-complete:{package.package_digest}"
        disclosure_contract = {
            "disclosure_id": disclosure_id,
            "evidence_id": evidence.evidence_id,
            "evidence_revision": 1,
            **independence_payload,
        }
        dependency_id = f"dependency:purported-complete:{package.package_digest}"
        members = (
            ClosureMember(
                "evidence",
                evidence.evidence_id,
                1,
                evidence_digest,
                references=(
                    ClosureReference("blob", "blob", blob.sha256),
                    ClosureReference("provenance", "provenance", provenance_id, 1),
                    ClosureReference(
                        "independence_disclosure",
                        "independence_disclosure",
                        disclosure_id,
                        1,
                    ),
                    ClosureReference("dependency", "dependency", dependency_id, 1),
                ),
            ),
            ClosureMember("blob", blob.sha256, None, blob.sha256),
            ClosureMember(
                "provenance",
                provenance_id,
                1,
                _sha256(canonical_json_bytes(provenance_contract)),
            ),
            ClosureMember(
                "independence_disclosure",
                disclosure_id,
                1,
                _sha256(canonical_json_bytes(disclosure_contract)),
            ),
            ClosureMember(
                "dependency",
                dependency_id,
                1,
                _sha256(dependency_id.encode()),
            ),
        )
        closure = build_closure_manifest(
            closure_id=package.ids.closure_id,
            root=ClosureReference("evidence", "evidence", evidence.evidence_id, 1),
            members=members,
            blobs={blob.sha256: blob},
            cas=cas,
            canonical_pre_state=canonical_authority,
        )
        command_id = f"command:pre-card11:evidence:{ordinal}"
        _apply_authorized(
            store=store,
            family=RevisionCommandFamily.EVIDENCE,
            source=closure,
            lease=lease,
            command_id=command_id,
            actor="qualification.writer",
            command_kind="commit_verified_evidence_bundle",
            request={"closure_id": closure.closure_id},
            writes=(),
            auxiliary_writes=(
                AuxiliaryWrite(
                    AuxiliaryTable.BLOB,
                    {
                        "sha256": blob.sha256,
                        "byte_length": blob.length,
                        "media_type": blob.media_type,
                        "encoding": blob.encoding,
                        "integrity_state": "verified",
                        "availability_state": "verified_available",
                        "logical_cas_path": blob.logical_path,
                        "first_verified_at": blob.first_verified_at,
                        "last_verified_at": blob.last_verified_at,
                        "quarantine_state": "clear",
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                    {
                        "evidence_id": evidence.evidence_id,
                        "revision": 1,
                        "subtype": evidence.subtype,
                        "subject_json": dict(evidence.subject),
                        "exact_scope_json": {"scope": evidence.exact_scope},
                        "rigor": evidence.rigor,
                        "limitations_json": list(evidence.limitations),
                        "non_inferences_json": list(evidence.non_inferences),
                        "security_json": {
                            "classification": evidence.security_classification
                        },
                        "retention_json": {"policy": evidence.retention},
                        "availability_state": "verified_available",
                        "payload_digest": evidence_digest,
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_BLOB,
                    {
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": 1,
                        "ordinal": 0,
                        "role": "purported_complete_route_artifact",
                        "blob_sha256": blob.sha256,
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.PROVENANCE_EVENT,
                    {
                        "provenance_id": provenance_id,
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": 1,
                        **{
                            f"{key}_json": value
                            for key, value in provenance_payload.items()
                        },
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                    {
                        "disclosure_id": disclosure_id,
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": 1,
                        **{
                            f"{key}_json": value
                            for key, value in independence_payload.items()
                        },
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.CLOSURE_MANIFEST,
                    {
                        "closure_id": closure.closure_id,
                        "root_kind": closure.root.target_kind,
                        "root_digest": closure.manifest_sha256,
                        "members_json": [member.to_payload() for member in closure.members],
                        "contract_json": closure.to_payload(),
                    },
                ),
            ),
            evidence_head_advances=(
                EvidenceHeadAdvance(evidence.evidence_id, 1, evidence_digest),
            ),
            result={"accepted": True, "canonical_effect": "none"},
            authorization={"scope": "disposable-pre-card11-only"},
            **_preconditions(store),
        )
        authorization = {
            "actor": "qualification.reader",
            "purpose": "plan task-only A1 after exact preservation",
            "scope": {
                "closure_id": closure.closure_id,
                "evidence_id": evidence.evidence_id,
                "evidence_revision": 1,
                "role": "purported_complete_route_artifact",
            },
        }
        handle = store.issue_evidence_read_handle(
            cas=cas,
            closure_id=closure.closure_id,
            evidence_id=evidence.evidence_id,
            evidence_revision=1,
            role="purported_complete_route_artifact",
            authorization=authorization,
        )
        store.authorize_evidence_read(handle, cas=cas, authorization=authorization)
        self.assertEqual(
            cas.read_bytes(handle, store=store, authorization=authorization),
            raw,
        )
        a1_plan = plan_a1_after_verified_preservation(
            package,
            intake,
            handle,
            authorization=authorization,
        )
        return package, prepare_purported_complete_route_a1_bundle(
            project_id=store.project_id,
            plan=a1_plan,
        )

    def _qualification_readback(self, ordinal: int):
        def digest(label: str) -> str:
            return _sha256(f"{label}:{ordinal}".encode())

        custody = build_qualification_custody(
            case_id=f"case.rh.{ordinal}",
            configuration_digest=digest("configuration"),
            mode=QualificationCustodyMode.STRICT_EXTERNAL,
            master_digests=(digest("master"),),
            role_exposures=(
                QualificationExposureBinding(
                    actor_id=f"actor.curator.{ordinal}",
                    context_id=f"context.curator.{ordinal}",
                    role=QualificationRole.CURATOR,
                    exposure_digest=digest("curator"),
                ),
                QualificationExposureBinding(
                    actor_id=f"actor.worker.{ordinal}",
                    context_id=f"context.worker.{ordinal}",
                    role=QualificationRole.WORKER,
                    exposure_digest=digest("worker"),
                ),
            ),
            excluded_worker_horizon_digests=(digest("excluded"),),
            attestation_kind=QualificationAttestationKind.AUTHENTICATED_EXTERNAL,
            attestation_digest=digest("attestation"),
            attestation_ref=f"attestation.rh.{ordinal}",
        )
        arm = QualificationArmSpec(
            arm_id=f"arm.rh.{ordinal}",
            packet_digest=digest("packet"),
            context_digest=digest("context"),
            session_digest=digest("session"),
        )
        manifest = build_qualification_manifest(
            case_id=custody.case_id,
            configuration_digest=custody.configuration_digest,
            custody=custody,
            protocol_digest=digest("protocol"),
            selection_rule_digest=digest("selection"),
            reporting_contract_digest=digest("reporting"),
            arms=(arm,),
        )
        sealed = seal_arm_post_disposition(
            seal_arm_output(
                seal_arm_preselection(
                    manifest,
                    arm_id=arm.arm_id,
                    preselection_digest=digest("preselection"),
                ),
                output_digest=digest("output"),
            ),
            post_disposition_digest=digest("post-disposition"),
        )
        barrier = close_qualification_case_barrier(
            manifest,
            custody,
            (sealed,),
        )
        return qualification_readback(
            manifest=manifest,
            custody=custody,
            arm_seals=(sealed,),
            barrier=barrier,
            reveal_permit=issue_metadata_only_reveal_permit(barrier),
        )

    def _run_replica(self, ordinal: int) -> dict[str, object]:
        source_commit, _archive_bound = resolve_verified_test_source_commit(REPO_ROOT)
        canonical_result = load_canonical_snapshot(
            REPO_ROOT,
            source_commit=source_commit,
        )
        campaign_result = load_legacy_campaign_snapshot(
            REPO_ROOT,
            source_commit=source_commit,
        )
        self.assertTrue(canonical_result.ok, canonical_result.failure)
        self.assertTrue(campaign_result.ok, campaign_result.failure)
        canonical = canonical_result.value
        campaign = campaign_result.value
        canonical_before = canonical.authorized_path.read_bytes()
        campaign_before = campaign.campaign_path.read_bytes()
        proof_before = canonical_json_bytes(
            {
                "project": canonical.state["project"],
                "status_model": canonical.state["status_model"],
                "obligations": canonical.state["obligations"],
                "dag": canonical.state["dag"],
            }
        )

        with (
            tempfile.TemporaryDirectory(prefix=f"rh-pre11-{ordinal}-") as raw,
            _ExternalEffectGuard() as external_effects,
        ):
            parent = Path(raw).resolve()
            store = WorkspaceStore.initialize(
                WorkspacePaths.from_root(parent / "workspace"),
                project_id="project.rh",
                canonical_authority=canonical.authority_vector.to_mapping(),
                actor="pre-card11-qualification",
            )
            lease = store.claim_writer(
                owner="pre-card11-qualification",
                creation_basis="disposable replica",
                **_preconditions(store),
            )
            mission_result = validate_mission_bundle(mission_bundle_v3_document())
            self.assertTrue(mission_result.ok, mission_result.failure)
            mission = mission_result.value
            command_id = f"command:pre-card11:mission:{ordinal}"
            _apply_authorized(
                store=store,
                family=RevisionCommandFamily.MISSION,
                source=mission,
                lease=lease,
                command_id=command_id,
                actor="pre-card11-qualification",
                command_kind="persist_validated_inactive_topology",
                request={"bundle_digest": mission.digest_sha256},
                writes=_mission_writes(mission),
                auxiliary_writes=_reservation_writes(
                    mission,
                    command_id=command_id,
                ),
                result={"accepted": True, "canonical_effect": "none"},
                authorization={"scope": "disposable-pre-card11-only"},
                **_preconditions(store),
            )

            package, alert_bundle = self._commit_complete_route(
                store=store,
                lease=lease,
                canonical_authority=canonical.authority_vector.to_mapping(),
                ordinal=ordinal,
            )
            crash_gap = store.read_research_control_snapshot()
            self.assertTrue(
                crash_gap.projection.payload["a1_intake_incomplete"]["present"]
            )
            self.assertIn(
                "a1_intake_incomplete",
                crash_gap.projection.payload["zero_launch_reasons"],
            )

            _apply_authorized(
                store=store,
                family=RevisionCommandFamily.OPERATOR,
                source=alert_bundle,
                lease=lease,
                command_id=f"command:pre-card11:a1:{ordinal}",
                actor="pre-card11-qualification",
                command_kind="persist_alert_bundle",
                request={
                    "alert_bundle_digest": _sha256(
                        canonical_json_bytes(alert_bundle.to_mapping())
                    )
                },
                writes=(),
                auxiliary_writes=_alert_writes(alert_bundle),
                result={"accepted": True, "canonical_effect": "none"},
                authorization={"scope": "disposable-pre-card11-only"},
                **_preconditions(store),
            )
            snapshot = store.read_research_control_snapshot()
            self.assertFalse(
                snapshot.projection.payload["a1_intake_incomplete"]["present"]
            )
            self.assertIn("active_hold", snapshot.projection.payload["zero_launch_reasons"])
            self.assertTrue(
                all(
                    not item["launch_eligible"]
                    for item in snapshot.projection.payload["session_eligibility"]
                )
            )

            source = SourceRevisionBinding(
                project_id=snapshot.project_id,
                project_commit=snapshot.project_commit,
                writer_epoch=int(snapshot.current_writer_epoch or 0),
                root_digest=snapshot.root_digest,
                canonical_authority_digest=snapshot.canonical_authority_digest,
            )
            presentation = build_task_presentation_from_research_control_snapshot(
                snapshot=snapshot,
                source_revisions=source,
                generated_at="2026-08-06T12:00:00Z",
                proof_status=ProofStatusBinding(
                    RHProofStatus.INCOMPLETE,
                    snapshot.canonical_authority_digest,
                ),
            )
            admission = validate_inactive_attempt_admission(
                session_id="session.1",
                mission_bundle=mission,
                control_snapshot=snapshot,
            )
            recovery = derive_research_control_recovery_readback(snapshot)
            self.assertFalse(admission.ok)
            self.assertEqual(admission.failure.code, "attempt_control_blocked")
            self.assertFalse(recovery.dispatch_authorized)
            self.assertEqual(
                presentation.views[0].payload["research_control_projection_sha256"],
                snapshot.projection.digest_sha256,
            )

            collision = build_collision_evidence(
                left_candidate_id="candidate.1",
                right_candidate_id=f"candidate.replica.{ordinal}",
                declared_horizon_digest=_sha256(f"horizon:{ordinal}".encode()),
                identity=CollisionIdentity.LITERAL_DUPLICATE,
                target_restatement=TargetRestatementFinding.ABSENT,
            )
            permit = issue_literal_duplicate_merge_permit(
                collision,
                survivor_candidate_id="candidate.1",
                alias_candidate_id=f"candidate.replica.{ordinal}",
            )
            custody = self._qualification_readback(ordinal)
            expected_readback_keys = {
                "kind",
                "case_id",
                "configuration_digest",
                "manifest_digest",
                "custody_digest",
                "custody_mode",
                "arm_seal_digests",
                "barrier_digest",
                "metadata_reveal_permit_digest",
                "blinded_capability_eligible",
                "restricted_content_present",
                "actual_reveal_performed",
                "dispatch_authorized",
                "truth_validated",
                "proof_status",
                "mathematical_effect",
                "canonical_effect",
            }
            self.assertEqual(set(custody), expected_readback_keys)
            self.assertFalse(custody["actual_reveal_performed"])
            self.assertFalse(custody["restricted_content_present"])
            self.assertEqual(custody["mathematical_effect"], "none")
            self.assertEqual(package.canonical_effect, "none")
            root_identity = store.paths.root_identity
            workspace_bytes = sum(
                path.stat().st_size
                for path in store.paths.root.rglob("*")
                if path.is_file()
            )
            with store._connection(read_only=True) as connection:
                active_dispatch_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM outbox_intent"
                    ).fetchone()[0]
                )
                public_delivery_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM alert_delivery_intent "
                        "WHERE transport_kind <> 'task_only' OR lifecycle <> 'inactive'"
                    ).fetchone()[0]
                )
            benchmark_result_authority_present = bool(
                set(custody)
                & {
                    "benchmark_result",
                    "benchmark_verdict",
                    "restricted_master_answer",
                }
            )
            live_root_selected = not store.paths.root.is_relative_to(parent)
            _remove_tree(store.paths.root, owned_parent=parent)

        canonical_after = canonical.authorized_path.read_bytes()
        campaign_after = campaign.campaign_path.read_bytes()
        proof_after = canonical_json_bytes(
            {
                "project": canonical.state["project"],
                "status_model": canonical.state["status_model"],
                "obligations": canonical.state["obligations"],
                "dag": canonical.state["dag"],
            }
        )
        self.assertEqual(canonical_after, canonical_before)
        self.assertEqual(campaign_after, campaign_before)
        self.assertEqual(proof_after, proof_before)
        return {
            "root_identity": root_identity,
            "workspace_bytes": workspace_bytes,
            "source_commit": source_commit,
            "canonical_sha256": _sha256(canonical_after),
            "campaign_sha256": _sha256(campaign_after),
            "proof_sha256": _sha256(proof_after),
            "projection_sha256": snapshot.projection.digest_sha256,
            "merge_permit": permit.merge_kind,
            "active_dispatch_count": active_dispatch_count,
            "provider_call_count": len(external_effects.calls),
            "public_delivery_count": public_delivery_count,
            "restricted_content_present": custody["restricted_content_present"],
            "benchmark_result_authority_present": (
                benchmark_result_authority_present
            ),
            "live_root_selected": live_root_selected,
        }

    def test_pre_card11_repeats_three_times_with_zero_external_or_mathematical_effect(self) -> None:
        results = []
        elapsed_ms = []
        for ordinal in range(1, 4):
            started = time.perf_counter()
            results.append(self._run_replica(ordinal))
            elapsed_ms.append((time.perf_counter() - started) * 1000)

        self.assertEqual(len(results), 3)
        self.assertEqual(len({item["root_identity"] for item in results}), 3)
        self.assertEqual(len({item["canonical_sha256"] for item in results}), 1)
        self.assertEqual(len({item["campaign_sha256"] for item in results}), 1)
        self.assertEqual(len({item["proof_sha256"] for item in results}), 1)
        self.assertTrue(all(item["workspace_bytes"] > 0 for item in results))
        self.assertTrue(all(item["merge_permit"] == "literal_duplicate_identity_resolution" for item in results))
        self.assertTrue(all(item["active_dispatch_count"] == 0 for item in results))
        self.assertTrue(all(item["provider_call_count"] == 0 for item in results))
        self.assertTrue(all(item["public_delivery_count"] == 0 for item in results))
        self.assertTrue(
            all(not item["restricted_content_present"] for item in results)
        )
        self.assertTrue(
            all(
                not item["benchmark_result_authority_present"]
                for item in results
            )
        )
        self.assertTrue(all(not item["live_root_selected"] for item in results))
        self.assertLess(max(elapsed_ms), 30_000)


if __name__ == "__main__":
    unittest.main()
