from __future__ import annotations

import ast
import copy
import hashlib
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
TESTS_ROOT = Path(__file__).resolve().parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from research_core.admission_preparation import (  # noqa: E402
    prepare_admission_case,
    simulate_admission_case,
)
from research_core.attempt_contract import (  # noqa: E402
    inactive_inbox_record,
    inactive_outbox_record,
    issue_attempt_settlement_transition,
    validate_attempt_result_envelope,
    validate_attempt_timing_against_mission,
    validate_intent_against_mission,
    validate_session_execution_intent,
)
from research_core.campaign_compatibility import observe_campaign  # noqa: E402
from research_core.canonical_snapshot import (  # noqa: E402
    load_canonical_snapshot,
    load_legacy_campaign_snapshot,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    EvidenceStoreError,
    build_closure_manifest,
)
from research_core.json_support import canonical_json_bytes, loads_strict_json  # noqa: E402
from research_core.mission_model import (  # noqa: E402
    append_workstation_attempt_reference,
    settle_session_once,
    validate_mission_bundle,
)
from research_core.operator_views import (  # noqa: E402
    ProofStatusBinding,
    RHProofStatus,
    SourceRevisionBinding,
    build_attention_view,
    build_task_presentation_from_control_snapshot,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    AuthenticatedPrincipal,
    CommandEnvelope,
    CommandKind,
    CommandTarget,
    OpenHold,
    OperatorRole,
    OperatorStateSnapshot,
    prepare_alert_bundle,
    validate_command_against_state,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    _remove_tree,
    create_bound_backup,
    prepare_side_by_side_restore,
    verify_restored_workspace,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    RevisionWrite,
    WorkspaceStore,
    _issue_revision_command_authority,
)
from research_core_test_support import (  # noqa: E402
    TestSourceBindingError,
    admission_canonical_before,
    admission_case_document as case_document,
    intent_document,
    mission_bundle_document,
    resolve_verified_test_source_commit,
    result_document,
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _preconditions(store: WorkspaceStore) -> dict[str, object]:
    metadata = store.read_metadata()
    return {
        "expected_project_commit": int(metadata["current_project_commit"]),
        "expected_root_digest": str(metadata["current_root_digest"]),
        "expected_canonical_authority_digest": str(
            metadata["canonical_authority_digest"]
        ),
    }


def _tree_bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


def _apply_authorized_revision(
    *,
    store: WorkspaceStore,
    family: RevisionCommandFamily,
    source: object,
    **envelope,
):
    authority_envelope = {
        key: value for key, value in envelope.items() if key != "lease"
    }
    authority = _issue_revision_command_authority(
        family=family,
        source=source,
        project_id=store.project_id,
        root_identity=store.paths.root_identity,
        **authority_envelope,
    )
    return store.apply_revision_command(
        command_authority=authority,
        **envelope,
    )


def _persist_verified_evidence(
    *,
    store: WorkspaceStore,
    cas: EvidenceCAS,
    lease,
    canonical_authority,
):
    installed = cas.ingest_bytes(
        b"Card 10 disposable exact Evidence",
        original_name="card10-evidence.txt",
        media_type="text/plain",
        encoding="utf-8",
    )
    if installed.record.availability_state != "installed_pending_metadata":
        raise AssertionError("physical CAS installation must remain pending metadata")
    with unittest.TestCase().assertRaises((EvidenceStoreError, TypeError, AttributeError)):
        cas.read_bytes(installed.record, store=store)  # type: ignore[arg-type]

    committed_blob = replace(
        installed.record,
        availability_state="verified_available",
    )
    evidence = EvidenceItemRevision(
        evidence_id="evidence.card10",
        revision=1,
        subtype="derivation",
        subject={"candidate_id": "candidate.1"},
        exact_scope="inactive Card 10 disposable qualification",
        rigor="exact_symbolic",
        limitations=("software fixture only",),
        non_inferences=("does not establish either Hankel ladder or RH",),
        security_classification="internal",
        retention="retain",
        blob_roles=(("primary", committed_blob.sha256),),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(canonical_json_bytes(evidence.to_payload()))
    provenance_payload = {
        "origin": {"source": "card10-disposable"},
        "activity": {"kind": "seal"},
        "agent": {"id": "qualification"},
        "tool": {"id": "unittest"},
        "input": {"digest": committed_blob.sha256},
        "transformation": {"kind": "none"},
        "custody": {"state": "sealed"},
    }
    provenance_contract = {
        "provenance_id": "provenance.card10",
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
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
    independence_contract = {
        "disclosure_id": "independence.card10",
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        **independence_payload,
    }
    members = (
        ClosureMember(
            "candidate",
            "candidate.1",
            1,
            _sha256(b"candidate.1@1"),
            references=(
                ClosureReference(
                    "evidence", "evidence", evidence.evidence_id, evidence.revision
                ),
                ClosureReference(
                    "dependency", "dependency", "dependency.card10", 1
                ),
            ),
        ),
        ClosureMember(
            "evidence",
            evidence.evidence_id,
            evidence.revision,
            evidence_digest,
            references=(
                ClosureReference("blob", "blob", committed_blob.sha256),
                ClosureReference(
                    "provenance", "provenance", "provenance.card10", 1
                ),
                ClosureReference(
                    "independence_disclosure",
                    "independence_disclosure",
                    "independence.card10",
                    1,
                ),
            ),
        ),
        ClosureMember(
            "provenance",
            "provenance.card10",
            1,
            _sha256(canonical_json_bytes(provenance_contract)),
        ),
        ClosureMember(
            "independence_disclosure",
            "independence.card10",
            1,
            _sha256(canonical_json_bytes(independence_contract)),
        ),
        ClosureMember(
            "dependency", "dependency.card10", 1, _sha256(b"dependency.card10@1")
        ),
        ClosureMember("blob", committed_blob.sha256, None, committed_blob.sha256),
    )
    closure = build_closure_manifest(
        closure_id="closure.card10",
        root=ClosureReference("candidate", "candidate", "candidate.1", 1),
        members=members,
        blobs={committed_blob.sha256: committed_blob},
        cas=cas,
        canonical_pre_state=canonical_authority,
    )
    _apply_authorized_revision(
        store=store,
        family=RevisionCommandFamily.EVIDENCE,
        source=closure,
        lease=lease,
        command_id="command.card10.evidence",
        actor="qualification.writer",
        command_kind="commit_verified_evidence_bundle",
        request={"closure_id": closure.closure_id},
        writes=(),
        auxiliary_writes=(
            AuxiliaryWrite(
                AuxiliaryTable.BLOB,
                {
                    "sha256": committed_blob.sha256,
                    "byte_length": committed_blob.length,
                    "media_type": committed_blob.media_type,
                    "encoding": committed_blob.encoding,
                    "integrity_state": "verified",
                    "availability_state": "verified_available",
                    "logical_cas_path": committed_blob.logical_path,
                    "first_verified_at": committed_blob.first_verified_at,
                    "last_verified_at": committed_blob.last_verified_at,
                    "quarantine_state": "clear",
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": evidence.evidence_id,
                    "revision": evidence.revision,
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
                    "evidence_revision": evidence.revision,
                    "ordinal": 0,
                    "role": "primary",
                    "blob_sha256": committed_blob.sha256,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.PROVENANCE_EVENT,
                {
                    "provenance_id": "provenance.card10",
                    "evidence_id": evidence.evidence_id,
                    "evidence_revision": evidence.revision,
                    **{f"{key}_json": value for key, value in provenance_payload.items()},
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                {
                    "disclosure_id": "independence.card10",
                    "evidence_id": evidence.evidence_id,
                    "evidence_revision": evidence.revision,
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
            EvidenceHeadAdvance(
                evidence.evidence_id,
                evidence.revision,
                evidence_digest,
            ),
        ),
        result={"accepted": True, "canonical_effect": "none"},
        authorization={"scope": "card10-disposable-only"},
        **_preconditions(store),
    )
    read_authorization = {
        "actor": "qualification.reader",
        "purpose": "Card 10 exact disposable Evidence readback",
        "scope": {
            "closure_id": closure.closure_id,
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "role": "primary",
        },
    }
    handle = store.issue_evidence_read_handle(
        cas=cas,
        closure_id=closure.closure_id,
        evidence_id=evidence.evidence_id,
        evidence_revision=evidence.revision,
        role="primary",
        authorization=read_authorization,
    )
    store.authorize_evidence_read(
        handle, cas=cas, authorization=read_authorization
    )
    if (
        cas.read_bytes(
            handle,
            store=store,
            authorization=read_authorization,
        )
        != b"Card 10 disposable exact Evidence"
    ):
        raise AssertionError("committed Evidence readback differs")
    return closure


class InactiveWorkspaceIntegrationTests(unittest.TestCase):
    def test_exact_archive_source_identity_is_verified_without_git_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            attempt_root = Path(directory)
            source_root = attempt_root / "source"
            source_root.mkdir()
            payload_path = source_root / "payload.txt"
            payload_path.write_bytes(b"sealed source bytes")
            commit = "1" * 40
            manifest = {
                "schema_version": "wc.remote_compute_source_manifest.v1",
                "source_commit": commit,
                "entries": [
                    {
                        "path": "payload.txt",
                        "sha256": _sha256(payload_path.read_bytes()),
                    }
                ],
            }
            manifest_raw = canonical_json_bytes(manifest)
            (attempt_root / "source-manifest.json").write_bytes(manifest_raw)
            request = {
                "source_commit": commit,
                "source_delivery": "exact_pushed_commit_archive",
                "source_tree_manifest_sha256": _sha256(manifest_raw),
                "controller_worktree_included": False,
            }
            (attempt_root / "request.json").write_bytes(canonical_json_bytes(request))

            resolved, archive_bound = resolve_verified_test_source_commit(source_root)

            self.assertEqual(resolved, commit)
            self.assertTrue(archive_bound)

    def test_exact_archive_source_identity_rejects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            attempt_root = Path(directory)
            source_root = attempt_root / "source"
            source_root.mkdir()
            payload_path = source_root / "payload.txt"
            payload_path.write_bytes(b"sealed source bytes")
            commit = "2" * 40
            manifest = {
                "schema_version": "wc.remote_compute_source_manifest.v1",
                "source_commit": commit,
                "entries": [
                    {
                        "path": "payload.txt",
                        "sha256": _sha256(payload_path.read_bytes()),
                    }
                ],
            }
            manifest_raw = canonical_json_bytes(manifest)
            (attempt_root / "source-manifest.json").write_bytes(manifest_raw)
            (attempt_root / "request.json").write_bytes(
                canonical_json_bytes(
                    {
                        "source_commit": commit,
                        "source_delivery": "exact_pushed_commit_archive",
                        "source_tree_manifest_sha256": _sha256(manifest_raw),
                        "controller_worktree_included": False,
                    }
                )
            )
            payload_path.write_bytes(b"tampered source bytes")

            with self.assertRaises(TestSourceBindingError):
                resolve_verified_test_source_commit(source_root)

    def test_test_modules_do_not_import_other_test_modules(self) -> None:
        violations = []
        for path in sorted(TESTS_ROOT.glob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.ImportFrom) and node.module:
                    modules.append(node.module)
                elif isinstance(node, ast.Import):
                    modules.extend(alias.name for alias in node.names)
                for module in modules:
                    if module.startswith("test_") or ".tests.test_" in module:
                        violations.append(f"{path.name}:{node.lineno}:{module}")
        self.assertEqual(violations, [])

    def _run_disposable_scenario(self, ordinal: int) -> dict[str, object]:
        source_commit, archive_bound = resolve_verified_test_source_commit(REPO_ROOT)
        if archive_bound:
            with patch(
                "research_core.workspace_recovery._git_head",
                return_value=source_commit,
            ):
                return self._run_disposable_scenario_bound(ordinal, source_commit)
        return self._run_disposable_scenario_bound(ordinal, source_commit)

    def _run_disposable_scenario_bound(
        self,
        ordinal: int,
        source_commit: str,
    ) -> dict[str, object]:
        canonical_result = load_canonical_snapshot(
            REPO_ROOT,
            source_commit=source_commit,
        )
        self.assertTrue(canonical_result.ok, canonical_result.failure)
        canonical = canonical_result.value
        campaign_result = load_legacy_campaign_snapshot(
            REPO_ROOT,
            source_commit=source_commit,
        )
        self.assertTrue(campaign_result.ok, campaign_result.failure)
        campaign = campaign_result.value
        canonical_before = canonical.authorized_path.read_bytes()
        campaign_before = campaign.campaign_path.read_bytes()
        proof_projection_before = canonical_json_bytes(
            {
                "project": canonical.state["project"],
                "status_model": canonical.state["status_model"],
                "obligations": canonical.state["obligations"],
                "dag": canonical.state["dag"],
            }
        )

        with tempfile.TemporaryDirectory(prefix=f"rh-card10-{ordinal}-") as raw_root:
            disposable_parent = Path(raw_root).resolve()
            paths = WorkspacePaths.from_root(disposable_parent / "workspace")
            store = WorkspaceStore.initialize(
                paths,
                project_id="riemann_hypothesis",
                canonical_authority=canonical.authority_vector.to_mapping(),
                actor="qualification.fixture",
            )
            lease = store.claim_writer(
                owner="qualification.writer",
                creation_basis="inactive Card 10 disposable scenario",
                **_preconditions(store),
            )

            mission_result = validate_mission_bundle(mission_bundle_document())
            self.assertTrue(mission_result.ok, mission_result.failure)
            mission = mission_result.value
            identity_payloads = (
                (IdentityKind.MISSION, "mission.1", mission.document["missions"][0]),
                (IdentityKind.BRANCH, "branch.theta", mission.document["branches"][0]),
                (
                    IdentityKind.STRATEGY,
                    "strategy.theta.1",
                    mission.document["strategies"][0],
                ),
                (IdentityKind.CONTEXT, "context.1", mission.document["contexts"][0]),
                (IdentityKind.SESSION, "session.1", mission.document["sessions"][0]),
                (
                    IdentityKind.CANDIDATE,
                    "candidate.1",
                    mission.document["candidates"][0],
                ),
            )
            _apply_authorized_revision(
                store=store,
                family=RevisionCommandFamily.MISSION,
                source=mission,
                lease=lease,
                command_id="command.card10.topology",
                actor="qualification.writer",
                command_kind="persist_validated_inactive_topology",
                request={"bundle_digest": mission.digest_sha256},
                writes=tuple(
                    RevisionWrite(
                        TypedWorkspaceId(kind, identity),
                        deep_thaw(payload),
                        authorization={"basis": "validated synthetic qualification"},
                    )
                    for kind, identity, payload in identity_payloads
                ),
                auxiliary_writes=tuple(
                    AuxiliaryWrite(
                        AuxiliaryTable.RESERVATION,
                        {
                            "reservation_id": reservation["reservation_id"],
                            "mission_id": "mission.1",
                            "mission_revision": 1,
                            "session_id": reservation["session_id"],
                            "ceiling_json": {
                                "resource_kind": reservation["resource_kind"],
                                "amount": reservation["amount"],
                            },
                            "lifecycle": reservation["status"],
                            "command_id": "command.card10.topology",
                        },
                    )
                    for reservation in mission.document["reservations"]
                ),
                result={"accepted": True, "canonical_effect": "none"},
                authorization={"scope": "card10-disposable-only"},
                **_preconditions(store),
            )

            observation = observe_campaign(campaign)
            self.assertTrue(observation.ok, observation.failure)
            self.assertFalse(observation.value.shadow_mission["launch_allowed"])
            self.assertFalse(observation.value.shadow_mission["mutation_allowed"])
            self.assertEqual(
                observation.value.shadow_mission["coordination_owner"],
                "campaign_v4",
            )

            cas = EvidenceCAS(store.paths)
            closure = _persist_verified_evidence(
                store=store,
                cas=cas,
                lease=lease,
                canonical_authority=canonical.authority_vector.to_mapping(),
            )

            intent_result = validate_session_execution_intent(
                intent_document(),
                repo_root=REPO_ROOT,
            )
            self.assertTrue(intent_result.ok, intent_result.failure)
            intent = intent_result.value
            self.assertTrue(validate_intent_against_mission(intent, mission).ok)
            outbox = inactive_outbox_record(intent)
            self.assertFalse(outbox.delivery_allowed)

            attempt_result = validate_attempt_result_envelope(
                result_document(),
                repo_root=REPO_ROOT,
                intent=intent,
            )
            self.assertTrue(attempt_result.ok, attempt_result.failure)
            attempt = attempt_result.value
            self.assertTrue(
                validate_attempt_timing_against_mission(intent, attempt, mission).ok
            )
            inbox = inactive_inbox_record(attempt)
            self.assertFalse(inbox.delivery_allowed)
            bound = append_workstation_attempt_reference(mission, intent, attempt)
            self.assertTrue(bound.ok, bound.failure)
            reservation_ids = tuple(
                item["reservation_id"]
                for item in bound.value.document["reservations"]
            )
            settled = settle_session_once(
                bound.value,
                intent,
                attempt,
                settlement_id="settlement.card10",
                reservation_ids=reservation_ids,
            )
            self.assertTrue(settled.ok, settled.failure)
            replay = settle_session_once(
                settled.value,
                intent,
                attempt,
                settlement_id="settlement.card10.replay",
                reservation_ids=reservation_ids,
            )
            self.assertFalse(replay.ok)
            transition_result = issue_attempt_settlement_transition(
                mission,
                settled.value,
                intent,
                attempt,
                settlement_id="settlement.card10",
                reservation_ids=reservation_ids,
            )
            self.assertTrue(transition_result.ok, transition_result.failure)
            settlement_transition = transition_result.value
            settled_mission = settled.value.document["missions"][0]
            settled_attempt = settled.value.document["attempt_references"][0]
            settled_record = settled.value.document["settlements"][0]

            _apply_authorized_revision(
                store=store,
                family=RevisionCommandFamily.ATTEMPT,
                source=settlement_transition,
                lease=lease,
                command_id="command.card10.attempt",
                actor="qualification.writer",
                command_kind="attempt_state_transition",
                request={"intent": intent.digest_sha256, "result": attempt.digest_sha256},
                writes=tuple(
                    RevisionWrite(
                        TypedWorkspaceId(kind, record[identity_field]),
                        deep_thaw(record),
                        expected_revision=1,
                    )
                    for kind, records, identity_field in (
                        (
                            IdentityKind.MISSION,
                            settled.value.document["missions"],
                            "mission_id",
                        ),
                        (
                            IdentityKind.SESSION,
                            settled.value.document["sessions"],
                            "session_id",
                        ),
                    )
                    for record in records
                ),
                auxiliary_writes=(
                    AuxiliaryWrite(
                        AuxiliaryTable.OUTBOX_INTENT,
                        {
                            "intent_id": intent.document["intent_id"],
                            "session_id": intent.document["session_id"],
                            "session_revision": intent.document["session_revision"],
                            "envelope_digest": intent.digest_sha256,
                            "envelope_json": deep_thaw(intent.document),
                        },
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.ATTEMPT_REFERENCE,
                        {
                            "attempt_id": settled_attempt["attempt_id"],
                            "session_id": settled_attempt["session_id"],
                            "session_revision": settled_attempt["session_revision"],
                            "intent_digest": settled_attempt["intent_sha256"],
                            "result_digest": settled_attempt[
                                "result_envelope_sha256"
                            ],
                            "observed_lifecycle": settled_attempt[
                                "observed_lifecycle"
                            ],
                            "settlement_state": attempt.document["settlement_state"],
                            "unknown_effect": False,
                        },
                    ),
                    *(
                        AuxiliaryWrite(
                            AuxiliaryTable.RESERVATION,
                            {
                                "reservation_id": reservation["reservation_id"],
                                "mission_id": settled_mission["mission_id"],
                                "mission_revision": settled_mission["revision"],
                                "session_id": reservation["session_id"],
                                "ceiling_json": {
                                    "resource_kind": reservation["resource_kind"],
                                    "amount": reservation["amount"],
                                },
                                "lifecycle": reservation["status"],
                                "command_id": "command.card10.attempt",
                            },
                        )
                        for reservation in settled.value.document["reservations"]
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.INBOX_RECEIPT,
                        {
                            "receipt_id": inbox.record_id,
                            "attempt_id": attempt.document["attempt_id"],
                            "envelope_digest": attempt.digest_sha256,
                            "envelope_json": deep_thaw(attempt.document),
                        },
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.SESSION_SETTLEMENT,
                        {
                            "settlement_id": settled_record["settlement_id"],
                            "session_id": settled_record["session_id"],
                            "session_revision": settled_record["session_revision"],
                            "attempt_references_json": [settled_record["attempt_id"]],
                            "charge_basis_json": {
                                "reservation_ids": list(
                                    settled_record["reservation_ids"]
                                )
                            },
                            "release_conversion_json": {
                                key: deep_thaw(value)
                                for key, value in settled_record.items()
                                if key
                                not in {
                                    "settlement_id",
                                    "session_id",
                                    "session_revision",
                                    "reservation_ids",
                                }
                            },
                            "command_id": "command.card10.attempt",
                        },
                    ),
                ),
                result={"accepted": True, "strategy_effect": "none"},
                authorization={"scope": "inactive-envelope-persistence"},
                **_preconditions(store),
            )

            admission_source = admission_canonical_before()
            admission_original = copy.deepcopy(admission_source)
            admission_document = case_document()
            admission_document["evidence_refs"] = [
                {
                    "kind": "evidence",
                    "id": "evidence.card10",
                    "revision": 1,
                }
            ]
            admission_document["review_bindings"][0]["evidence_refs"] = copy.deepcopy(
                admission_document["evidence_refs"]
            )
            blocked_document = copy.deepcopy(admission_document)
            blocked_document["review_bindings"][0]["status"] = "pending"
            blocked_preparation = prepare_admission_case(blocked_document)
            self.assertTrue(blocked_preparation.ok, blocked_preparation.failure)
            blocked_simulation = simulate_admission_case(
                blocked_preparation.value,
                admission_source,
            )
            self.assertFalse(blocked_simulation.ok)
            self.assertEqual(admission_source, admission_original)
            prepared = prepare_admission_case(admission_document)
            self.assertTrue(prepared.ok, prepared.failure)
            simulated = simulate_admission_case(prepared.value, admission_source)
            self.assertTrue(simulated.ok, simulated.failure)
            self.assertFalse(simulated.value.canonical_write_performed)
            self.assertEqual(admission_source, admission_original)
            closure_bundle = store.load_verified_closure_bundle(
                cas=cas,
                closure_id=closure.closure_id,
            )

            _apply_authorized_revision(
                store=store,
                family=RevisionCommandFamily.ADMISSION,
                source=(prepared.value, simulated.value, closure_bundle),
                lease=lease,
                command_id="command.card10.admission-preparation",
                actor="qualification.writer",
                command_kind="persist_admission_preparation_only",
                request={"case_digest": prepared.value.digest_sha256},
                writes=(),
                auxiliary_writes=(
                    AuxiliaryWrite(
                        AuxiliaryTable.ADMISSION_CASE_PREPARATION,
                        {
                            "case_id": prepared.value.document["case_id"],
                            "subject_json": deep_thaw(
                                prepared.value.document["candidate_ref"]
                            ),
                            "evidence_closure_digest": (
                                closure_bundle.manifest.manifest_sha256
                            ),
                            "delta_preview_digest": _sha256(
                                canonical_json_bytes(
                                    prepared.value.document["proposed_delta"]
                                )
                            ),
                            "delta_preview_json": {
                                "changed_pointers": simulated.value.changed_pointers,
                                "simulation_only": True,
                            },
                            "lifecycle": "prepared",
                        },
                    ),
                ),
                result={"accepted": True, "canonical_effect": "none"},
                authorization={"scope": "preparation-only"},
                **_preconditions(store),
            )

            metadata = store.read_metadata()
            source_binding = SourceRevisionBinding(
                project_id="project.rh",
                project_commit=int(metadata["current_project_commit"]),
                writer_epoch=lease.epoch,
                root_digest=str(metadata["current_root_digest"]),
                canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
            )
            a2_bundle = prepare_alert_bundle(
                AlertEvent(
                    alert_id="alert.card10.a2",
                    alert_class=AlertClass.A2,
                    project_id=store.project_id,
                    trigger_digest=closure.manifest_sha256,
                    scope=("evidence.card10",),
                    summary_code=AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
                    closure_digest=closure.manifest_sha256,
                ),
                dependency_scope=("candidate.1",),
            )
            a1_bundle = prepare_alert_bundle(
                AlertEvent(
                    alert_id="alert.card10.a1",
                    alert_class=AlertClass.A1,
                    project_id="project.rh",
                    trigger_digest=closure.manifest_sha256,
                    scope=("candidate.1",),
                    summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                    closure_digest=closure.manifest_sha256,
                )
            )
            diagnostic_bundle = prepare_alert_bundle(
                AlertEvent(
                    alert_id="alert.card10.d",
                    alert_class=AlertClass.D,
                    project_id="project.rh",
                    trigger_digest=closure.manifest_sha256,
                    scope=("attempt.1",),
                    summary_code=AlertSummaryCode.DIAGNOSTIC_RECORDED,
                    closure_digest=None,
                )
            )
            attention = build_attention_view(
                source_revisions=source_binding,
                generated_at="2026-08-04T18:00:00Z",
                open_alerts=(a1_bundle, diagnostic_bundle, a2_bundle),
            )
            self.assertEqual(
                [item["alert_class"] for item in attention.payload["urgent"]],
                ["A2", "A1"],
            )
            self.assertNotIn("D", str(attention.payload))

            alert_bundle_digest = _sha256(
                canonical_json_bytes(a2_bundle.to_mapping())
            )
            _apply_authorized_revision(
                store=store,
                family=RevisionCommandFamily.OPERATOR,
                source=a2_bundle,
                lease=lease,
                command_id="command.card10.alert-origin",
                actor="qualification.writer",
                command_kind="persist_alert_bundle",
                request={"alert_bundle_digest": alert_bundle_digest},
                writes=(),
                auxiliary_writes=(
                    AuxiliaryWrite(
                        AuxiliaryTable.ALERT_EVENT,
                        {
                            "alert_id": a2_bundle.event.alert_id,
                            "severity": a2_bundle.event.alert_class.value,
                            "summary_json": {
                                "summary_code": a2_bundle.event.summary_code.value,
                                "trigger_digest": a2_bundle.event.trigger_digest,
                                "closure_digest": a2_bundle.event.closure_digest,
                            },
                        },
                    ),
                    *(
                        AuxiliaryWrite(
                            AuxiliaryTable.ALERT_SCOPE,
                            {
                                "alert_id": a2_bundle.event.alert_id,
                                "ordinal": index,
                                "scope_kind": "typed_reference",
                                "scope_id": scope_id,
                            },
                        )
                        for index, scope_id in enumerate(a2_bundle.event.scope)
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.HOLD,
                        {
                            "hold_id": a2_bundle.hold.hold_id,
                            "alert_id": a2_bundle.event.alert_id,
                            "exact_scope_json": list(a2_bundle.hold.scope),
                            "lifecycle": "open",
                        },
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.ALERT_DELIVERY_INTENT,
                        {
                            "delivery_intent_id": (
                                a2_bundle.delivery_intent.delivery_intent_id
                            ),
                            "alert_id": a2_bundle.event.alert_id,
                            "transport_kind": a2_bundle.delivery_intent.channel,
                        },
                    ),
                ),
                result={
                    "alert_originated": True,
                    "hold_id": a2_bundle.hold.hold_id,
                    "delivery_status": "inactive_not_dispatched",
                    "canonical_effect": "none",
                    "mathematical_effect": "none",
                },
                authorization={"scope": "inactive-operator-qualification"},
                **_preconditions(store),
            )

            persisted_control = store.read_operator_control_snapshot()
            self.assertEqual(len(persisted_control.alerts), 1)
            self.assertEqual(len(persisted_control.delivery_intents), 1)
            self.assertEqual(len(persisted_control.holds), 1)
            self.assertEqual(persisted_control.acknowledgements, ())
            self.assertEqual(persisted_control.resolutions, ())
            self.assertFalse(persisted_control.holds[0]["resolved"])

            source_binding = SourceRevisionBinding(
                project_id=persisted_control.project_id,
                project_commit=persisted_control.project_commit,
                writer_epoch=lease.epoch,
                root_digest=persisted_control.root_digest,
                canonical_authority_digest=(
                    persisted_control.canonical_authority_digest
                ),
            )
            persisted_presentation = build_task_presentation_from_control_snapshot(
                snapshot=persisted_control,
                source_revisions=source_binding,
                generated_at="2026-08-04T18:00:01Z",
                proof_status=ProofStatusBinding(
                    RHProofStatus.INCOMPLETE,
                    persisted_control.canonical_authority_digest,
                ),
            )
            persisted_alert = persisted_presentation.views[1].payload["urgent"][0]
            self.assertEqual(persisted_alert["alert_class"], "A2")
            self.assertFalse(persisted_alert["acknowledged"])
            self.assertEqual(persisted_alert["hold_status"], "held")

            target = CommandTarget("alert", a2_bundle.event.alert_id, 1)
            current_authorization = deep_thaw(
                mission.document["authorizations"][1]
            )
            principal = AuthenticatedPrincipal(
                principal_id="principal.research operator",
                role=OperatorRole.HUMAN_OWNER,
                authentication_context_digest="f" * 64,
                permitted_kinds=(CommandKind.ACKNOWLEDGE_ALERT,),
            )
            persisted_alert_row = persisted_control.alerts[0]
            persisted_hold_row = persisted_control.holds[0]
            open_hold = OpenHold(
                hold_id=str(persisted_hold_row["hold_id"]),
                alert_id=str(persisted_alert_row["alert_id"]),
                alert_class=AlertClass(str(persisted_alert_row["severity"])),
                target=target,
                scope=tuple(str(item) for item in persisted_hold_row["exact_scope"]),
                closure_digest=str(
                    persisted_alert_row["summary"]["closure_digest"]
                ),
            )
            operator_state = OperatorStateSnapshot(
                project_id="project.rh",
                writer_epoch=lease.epoch,
                project_commit=source_binding.project_commit,
                root_digest=source_binding.root_digest,
                canonical_authority_digest=source_binding.canonical_authority_digest,
                mission_id="mission.1",
                mission_revision=1,
                authorization_revision=2,
                control_revision=2,
                current_views=(persisted_presentation.digest_sha256,),
                current_targets=(target,),
                open_holds=(open_hold,),
                current_authorization=current_authorization,
            )
            operator_command = CommandEnvelope(
                command_id="command.card10.operator",
                principal=principal,
                kind=CommandKind.ACKNOWLEDGE_ALERT,
                project_id="project.rh",
                writer_epoch=lease.epoch,
                expected_project_commit=source_binding.project_commit,
                expected_root_digest=source_binding.root_digest,
                canonical_authority_digest=source_binding.canonical_authority_digest,
                requested_effect=CommandKind.ACKNOWLEDGE_ALERT.value,
                payload={"alert_id": a2_bundle.event.alert_id},
                mission_id="mission.1",
                mission_revision=1,
                authorization_revision=2,
                control_revision=2,
                target=target,
                source_view_digest=persisted_presentation.digest_sha256,
            )
            operator_validation = validate_command_against_state(
                operator_command,
                state=operator_state,
            )
            self.assertTrue(operator_validation.accepted)
            self.assertFalse(operator_validation.writer_authority_granted)
            self.assertIsNone(operator_validation.resolved_hold_id)
            self.assertEqual(
                operator_validation.remaining_hold_ids,
                (a2_bundle.hold.hold_id,),
            )
            _apply_authorized_revision(
                store=store,
                family=RevisionCommandFamily.OPERATOR,
                source=(operator_command, operator_validation),
                lease=lease,
                command_id=operator_command.command_id,
                actor=principal.principal_id,
                command_kind=operator_command.kind.value,
                request=operator_command.to_mapping(),
                writes=(),
                auxiliary_writes=(
                    AuxiliaryWrite(
                        AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
                        {
                            "acknowledgement_id": (
                                f"ack:{operator_command.command_id}"
                            ),
                            "alert_id": a2_bundle.event.alert_id,
                            "principal_id": principal.principal_id,
                            "command_request_digest": operator_command.request_digest,
                        },
                    ),
                ),
                result={
                    "accepted_for_pre_writer_evaluation": True,
                    "writer_authority_granted": False,
                    "view_digest": persisted_presentation.digest_sha256,
                    "remaining_hold_ids": operator_validation.remaining_hold_ids,
                    "canonical_effect": "none",
                    "mathematical_effect": "none",
                },
                authorization={"scope": "inactive-operator-qualification"},
                **_preconditions(store),
            )

            acknowledged_control = store.read_operator_control_snapshot()
            self.assertEqual(len(acknowledged_control.acknowledgements), 1)
            self.assertEqual(
                acknowledged_control.acknowledgements[0]["alert_id"],
                a2_bundle.event.alert_id,
            )
            self.assertEqual(len(acknowledged_control.holds), 1)
            self.assertFalse(acknowledged_control.holds[0]["resolved"])
            self.assertEqual(acknowledged_control.resolutions, ())
            acknowledged_binding = SourceRevisionBinding(
                project_id=acknowledged_control.project_id,
                project_commit=acknowledged_control.project_commit,
                writer_epoch=lease.epoch,
                root_digest=acknowledged_control.root_digest,
                canonical_authority_digest=(
                    acknowledged_control.canonical_authority_digest
                ),
            )
            acknowledged_presentation = build_task_presentation_from_control_snapshot(
                snapshot=acknowledged_control,
                source_revisions=acknowledged_binding,
                generated_at="2026-08-04T18:00:02Z",
                proof_status=ProofStatusBinding(
                    RHProofStatus.INCOMPLETE,
                    acknowledged_control.canonical_authority_digest,
                ),
            )
            acknowledged_alert = acknowledged_presentation.views[1].payload["urgent"][0]
            self.assertTrue(acknowledged_alert["acknowledged"])
            self.assertEqual(acknowledged_alert["acknowledgement_count"], 1)
            self.assertFalse(acknowledged_alert["acknowledgement_is_resolution"])
            self.assertEqual(acknowledged_alert["hold_status"], "held")

            integrity = store.verify_integrity()
            self.assertGreaterEqual(integrity.revision_count, 6)
            self.assertGreaterEqual(integrity.command_count, 4)
            store.release_writer(
                lease,
                lifecycle="quiesced",
                **_preconditions(store),
            )
            backup = create_bound_backup(
                store=store,
                cas=cas,
                backup_id=f"card10-{ordinal}",
                authority_repo_root=REPO_ROOT,
                closure_id=closure.closure_id,
            )
            restored = prepare_side_by_side_restore(
                backup=backup,
                authority_repo_root=REPO_ROOT,
            )
            verify_restored_workspace(restored)
            self.assertFalse(restored.mission_auto_resume)
            self.assertEqual(restored.lifecycle.value, "verified_read_only")
            self.assertEqual(restored.reconciliation.unresolved_attempt_ids, ())
            self.assertEqual(restored.reconciliation.unknown_effect_attempt_ids, ())
            self.assertEqual(restored.reconciliation.late_result_ids, ())
            self.assertEqual(restored.reconciliation.unsettled_reservation_ids, ())
            self.assertFalse(restored.reconciliation.blocks_takeover)
            workspace_bytes = _tree_bytes(store.paths.root)

            with store.snapshot_connection() as connection:
                command_count = int(
                    connection.execute("SELECT COUNT(*) FROM command_result").fetchone()[0]
                )
                journal_count = int(
                    connection.execute("SELECT COUNT(*) FROM transition_journal").fetchone()[0]
                )
                evidence_count = int(
                    connection.execute("SELECT COUNT(*) FROM evidence_item_revision").fetchone()[0]
                )
                alert_count = int(
                    connection.execute("SELECT COUNT(*) FROM alert_event").fetchone()[0]
                )
                hold_count = int(
                    connection.execute("SELECT COUNT(*) FROM hold").fetchone()[0]
                )
                reservation_rows = tuple(
                    connection.execute(
                        "SELECT reservation_id, mission_id, mission_revision, session_id, "
                        "ceiling_json, lifecycle, command_id FROM reservation "
                        "ORDER BY reservation_id"
                    )
                )
                attempt_row = connection.execute(
                    "SELECT * FROM attempt_reference WHERE attempt_id = ?",
                    (settled_attempt["attempt_id"],),
                ).fetchone()
                settlement_row = connection.execute(
                    "SELECT * FROM session_settlement WHERE settlement_id = ?",
                    (settled_record["settlement_id"],),
                ).fetchone()
                active_dispatch_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM outbox_intent "
                        "WHERE lifecycle <> 'inactive'"
                    ).fetchone()[0]
                )
                public_delivery_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM alert_delivery_intent "
                        "WHERE lifecycle <> 'inactive' OR transport_kind <> 'task_only'"
                    ).fetchone()[0]
                )
                backup_count = 1
            self.assertEqual(len(reservation_rows), len(settled.value.document["reservations"]))
            persisted_reservations = {
                row["reservation_id"]: row for row in reservation_rows
            }
            for reservation in settled.value.document["reservations"]:
                persisted = persisted_reservations[reservation["reservation_id"]]
                self.assertEqual(
                    persisted["mission_id"], settled_mission["mission_id"]
                )
                self.assertEqual(
                    persisted["mission_revision"], settled_mission["revision"]
                )
                self.assertEqual(persisted["session_id"], reservation["session_id"])
                self.assertEqual(
                    loads_strict_json(persisted["ceiling_json"]),
                    {
                        "amount": reservation["amount"],
                        "resource_kind": reservation["resource_kind"],
                    },
                )
                self.assertEqual(persisted["lifecycle"], reservation["status"])
                self.assertEqual(persisted["command_id"], "command.card10.attempt")
            self.assertIsNotNone(attempt_row)
            self.assertEqual(attempt_row["session_id"], settled_attempt["session_id"])
            self.assertEqual(
                attempt_row["intent_digest"], settled_attempt["intent_sha256"]
            )
            self.assertEqual(
                attempt_row["result_digest"],
                settled_attempt["result_envelope_sha256"],
            )
            self.assertEqual(
                attempt_row["observed_lifecycle"],
                settled_attempt["observed_lifecycle"],
            )
            self.assertEqual(
                attempt_row["settlement_state"],
                attempt.document["settlement_state"],
            )
            self.assertEqual(attempt_row["unknown_effect"], 0)
            self.assertIsNotNone(settlement_row)
            self.assertEqual(
                loads_strict_json(settlement_row["attempt_references_json"]),
                [settled_record["attempt_id"]],
            )
            self.assertEqual(
                loads_strict_json(settlement_row["charge_basis_json"]),
                {"reservation_ids": list(settled_record["reservation_ids"])},
            )
            persisted_release = loads_strict_json(
                settlement_row["release_conversion_json"]
            )
            self.assertEqual(
                persisted_release["result_envelope_sha256"],
                settled_record["result_envelope_sha256"],
            )
            self.assertEqual(
                persisted_release["semantic_intent_sha256"],
                settled_record["semantic_intent_sha256"],
            )
            self.assertEqual(persisted_release["outcome"], settled_record["outcome"])
            workspace_root_identity = store.paths.root_identity
            live_root_selected = not store.paths.root.is_relative_to(disposable_parent)
            _remove_tree(store.paths.root, owned_parent=disposable_parent)

        canonical_after = canonical.authorized_path.read_bytes()
        campaign_after = campaign.campaign_path.read_bytes()
        proof_projection_after = canonical_json_bytes(
            {
                "project": canonical.state["project"],
                "status_model": canonical.state["status_model"],
                "obligations": canonical.state["obligations"],
                "dag": canonical.state["dag"],
            }
        )
        self.assertEqual(canonical_after, canonical_before)
        self.assertEqual(campaign_after, campaign_before)
        self.assertEqual(proof_projection_after, proof_projection_before)
        return {
            "root_identity": workspace_root_identity,
            "source_commit": source_commit,
            "canonical_sha256": _sha256(canonical_after),
            "campaign_sha256": _sha256(campaign_after),
            "proof_projection_sha256": _sha256(proof_projection_after),
            "active_dispatch_count": active_dispatch_count,
            "public_delivery_count": public_delivery_count,
            "live_root_selected": live_root_selected,
            "workspace_bytes": workspace_bytes,
            "observability": {
                "workspace_command": command_count,
                "transition_journal": journal_count,
                "evidence_ingest": evidence_count,
                "operator_alert": alert_count,
                "operator_hold": hold_count,
                "backup_restore": backup_count,
            },
        }

    def test_cards_1_to_10_repeat_on_disposable_roots_with_zero_external_effect(self) -> None:
        results = []
        elapsed_ms = []
        for ordinal in range(1, 4):
            started = time.perf_counter()
            results.append(self._run_disposable_scenario(ordinal))
            elapsed_ms.append((time.perf_counter() - started) * 1000)

        self.assertEqual(len(results), 3)
        self.assertTrue(all(value >= 0 for value in elapsed_ms))
        self.assertLess(max(elapsed_ms), 30_000)
        self.assertTrue(all(item["workspace_bytes"] > 0 for item in results))
        self.assertEqual(
            len({item["canonical_sha256"] for item in results}),
            1,
        )
        self.assertEqual(len({item["campaign_sha256"] for item in results}), 1)
        self.assertEqual(
            len({item["proof_projection_sha256"] for item in results}),
            1,
        )
        for item in results:
            self.assertEqual(item["active_dispatch_count"], 0)
            self.assertEqual(item["public_delivery_count"], 0)
            self.assertFalse(item["live_root_selected"])
            self.assertTrue(
                all(count >= 1 for count in item["observability"].values())
            )


if __name__ == "__main__":
    unittest.main()
