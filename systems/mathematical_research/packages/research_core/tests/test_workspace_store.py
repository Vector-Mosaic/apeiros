from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.canonical_snapshot import CANONICAL_STATE_REPO_PATH  # noqa: E402
from research_core.attempt_contract import (  # noqa: E402
    inactive_inbox_record,
    issue_attempt_settlement_transition,
    validate_attempt_result_envelope,
    validate_session_execution_intent,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    EvidenceStoreError,
    VerifiedEvidenceReadHandle,
    build_closure_manifest,
    require_evidence_available,
)
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.mission_model import (  # noqa: E402
    MissionBundle,
    MissionStateTransitionCertificate,
    MissionTransitionKind,
    activate_planned_session,
    append_workstation_attempt_reference,
    close_mission,
    issue_mission_state_transition,
    session_plan_digest,
    settle_session_once,
    validate_mission_bundle,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    REQUIRED_TABLES,
    IdentityKind,
    RevisionRef,
    TypedWorkspaceId,
    canonical_payload,
    open_snapshot_connection,
    verify_schema,
)
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    CommandConflictError,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    RevisionWrite,
    StaleCommandError,
    StaleWriterError,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _attempt_auxiliary_projection,
    _issue_revision_command_authority,
)
from research_core.workspace_recovery import TakeoverPermit  # noqa: E402
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    CommandKind,
    prepare_alert_bundle,
    validate_command_against_state,
)
from research_core_test_support import (  # noqa: E402
    intent_document,
    mission_bundle_document,
    operator_command as operator_command_fixture,
    operator_state as operator_state_fixture,
    result_document,
)


class WorkspaceStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.paths = WorkspacePaths.from_root(Path(self.temporary.name) / "workspace")
        self.authority = {
            "source_class": "synthetic_fixture",
            "canonical_state_sha256": "a" * 64,
            "canonical_schema_version": 2,
        }
        self.evidence_read_authorization = {
            "actor_id": "reviewer.fixture",
            "capabilities": ["evidence.read"],
            "scope": {
                "project_id": "riemann_hypothesis",
                "purpose": "focused-test",
            },
        }
        self.canonical_path = (REPO_ROOT / CANONICAL_STATE_REPO_PATH).resolve()
        self.canonical_before = self.canonical_path.read_bytes()
        self.store = WorkspaceStore.initialize(
            self.paths,
            project_id="riemann_hypothesis",
            canonical_authority=self.authority,
            actor="fixture-author",
        )
        self.paths = self.store.paths
        self._command_preconditions = {}
        self._generic_command_sources = {}
        self._generic_latest_mission = None

    def tearDown(self) -> None:
        self.assertEqual(self.canonical_path.read_bytes(), self.canonical_before)

    @staticmethod
    def mission_id(value: str = "mission.1") -> TypedWorkspaceId:
        return TypedWorkspaceId(IdentityKind.MISSION, value)

    @staticmethod
    def _mission_source(
        _command_id: str,
        writes: tuple[RevisionWrite, ...] | list[RevisionWrite] = (),
    ) -> MissionBundle:
        validated = validate_mission_bundle(mission_bundle_document())
        if not validated.ok or validated.value is None:
            raise AssertionError(validated.failure)
        source = validated.value
        if writes:
            records = {
                IdentityKind.MISSION: source.document["missions"][0],
                IdentityKind.BRANCH: source.document["branches"][0],
                IdentityKind.STRATEGY: source.document["strategies"][0],
                IdentityKind.CONTEXT: source.document["contexts"][0],
                IdentityKind.SESSION: source.document["sessions"][0],
                IdentityKind.CANDIDATE: source.document["candidates"][0],
            }
            for write in writes:
                expected = records[write.object_id.kind]
                if canonical_payload(write.payload).sha256 != canonical_payload(
                    expected
                ).sha256:
                    raise AssertionError("test Mission write is not source-derived")
        return source

    @staticmethod
    def _mission_projection_writes(
        bundle: MissionBundle,
        *,
        expected_revision: int | None,
    ) -> tuple[RevisionWrite, ...]:
        records = (
            (IdentityKind.MISSION, "mission_id", bundle.document["missions"][0]),
            (IdentityKind.BRANCH, "branch_id", bundle.document["branches"][0]),
            (
                IdentityKind.STRATEGY,
                "strategy_id",
                bundle.document["strategies"][0],
            ),
            (IdentityKind.CONTEXT, "context_id", bundle.document["contexts"][0]),
            (IdentityKind.SESSION, "session_id", bundle.document["sessions"][0]),
            (
                IdentityKind.CANDIDATE,
                "candidate_id",
                bundle.document["candidates"][0],
            ),
        )
        return tuple(
            RevisionWrite(
                TypedWorkspaceId(kind, str(record[identity_key])),
                record,
                expected_revision=expected_revision,
                authorization={"basis": "fixture-only"},
            )
            for kind, identity_key, record in records
        )

    def _apply_authorized(
        self,
        *,
        family: RevisionCommandFamily,
        source: object,
        lease,
        **envelope,
    ):
        authority = _issue_revision_command_authority(
            family=family,
            source=source,
            project_id=self.store.project_id,
            root_identity=self.store.paths.root_identity,
            **envelope,
        )
        return self.store.apply_revision_command(
            lease=lease,
            command_authority=authority,
            **envelope,
        )

    def _write(
        self,
        lease,
        *,
        command_id: str = "cmd-001",
        object_id: TypedWorkspaceId | None = None,
        payload=None,
        expected_revision=None,
        expected_project_commit=None,
        actor: str = "coordinator",
    ):
        metadata = self.store.read_metadata()
        preconditions = self._command_preconditions.setdefault(
            command_id,
            (
                int(metadata["current_project_commit"])
                if expected_project_commit is None
                else expected_project_commit,
                str(metadata["current_root_digest"]),
                str(metadata["canonical_authority_digest"]),
            ),
        )
        requested_id = object_id or self.mission_id()
        cached = self._generic_command_sources.get(command_id)
        is_new_command = cached is None
        if cached is None:
            if self._generic_latest_mission is None:
                document = mission_bundle_document()
                document["reservations"] = []
                validated = validate_mission_bundle(document)
                if not validated.ok or validated.value is None:
                    raise AssertionError(validated.failure)
                source: MissionBundle | MissionStateTransitionCertificate = (
                    validated.value
                )
                after = validated.value
                command_kind = "persist_validated_inactive_topology"
                request = {"bundle_digest": after.digest_sha256}
            else:
                before = self._generic_latest_mission
                derived = close_mission(before, "mission.1")
                if not derived.ok or derived.value is None:
                    raise AssertionError(derived.failure)
                after = derived.value
                issued = issue_mission_state_transition(
                    before,
                    after,
                    transition_kind=MissionTransitionKind.CLOSE_MISSION,
                    parameters={"mission_id": "mission.1"},
                )
                if not issued.ok or issued.value is None:
                    raise AssertionError(issued.failure)
                source = issued.value
                command_kind = "mission_state_transition"
                request = {
                    "transition_digest": source.transition_sha256,
                    "before_mission_sha256": source.before_mission.digest_sha256,
                    "after_mission_sha256": source.after_mission.digest_sha256,
                    "transition_kind": source.transition_kind.value,
                }
            records = {
                IdentityKind.MISSION: ("mission_id", after.document["missions"][0]),
                IdentityKind.BRANCH: ("branch_id", after.document["branches"][0]),
                IdentityKind.STRATEGY: (
                    "strategy_id",
                    after.document["strategies"][0],
                ),
                IdentityKind.CONTEXT: (
                    "context_id",
                    after.document["contexts"][0],
                ),
                IdentityKind.SESSION: (
                    "session_id",
                    after.document["sessions"][0],
                ),
                IdentityKind.CANDIDATE: (
                    "candidate_id",
                    after.document["candidates"][0],
                ),
            }
            selected_kind = requested_id.kind
            writes = []
            for kind, (identity_key, source_record) in records.items():
                selected_id = TypedWorkspaceId(kind, str(source_record[identity_key]))
                current_head = self.store.get_head(selected_id)
                current_revision = (
                    None if current_head is None else current_head.reference.revision
                )
                if kind is selected_kind and expected_revision is not None:
                    current_revision = expected_revision
                writes.append(
                    RevisionWrite(
                        selected_id,
                        dict(source_record),
                        expected_revision=current_revision,
                        authorization={"basis": "fixture-only"},
                    )
                )
            cached = (source, after, command_kind, request, tuple(writes))
            self._generic_command_sources[command_id] = cached
        source, after, command_kind, request, writes = cached
        envelope = dict(
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=writes,
            result={
                "accepted": True,
                "fixture_variant": payload or {},
            },
            authorization={"scope": "disposable-root"},
            expected_project_commit=preconditions[0],
            expected_root_digest=preconditions[1],
            expected_canonical_authority_digest=preconditions[2],
        )
        outcome = self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=source,
            lease=lease,
            **envelope,
        )
        if is_new_command and not outcome.replayed:
            self._generic_latest_mission = after
        return outcome

    def _preconditions(self, store=None):
        selected = store or self.store
        metadata = selected.read_metadata()
        return {
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }

    def _claim(self, *, owner="coordinator", creation_basis="fixture", store=None):
        selected = store or self.store
        return selected.claim_writer(
            owner=owner,
            creation_basis=creation_basis,
            **self._preconditions(selected),
        )

    def test_forged_takeover_permit_cannot_reach_the_store(self):
        """The store accepts only permits issued by the recovery confirmation seam."""

        plan_payload = {
            "source_root_identity": self.paths.root_identity,
            "target_root_identity": self.paths.root_identity,
            "prior_epoch": None,
            "proposed_epoch": 1,
            "lifecycle": "takeover_pending",
            "canonical_effect": "none",
        }
        plan = SimpleNamespace(
            restored_root=self.paths.root,
            source_root_identity=self.paths.root_identity,
            target_root_identity=self.paths.root_identity,
            prior_epoch=None,
            proposed_epoch=1,
            lifecycle="takeover_pending",
            reconciliation=SimpleNamespace(blocks_takeover=False),
            to_payload=lambda: plan_payload,
        )
        plan.verify_issued = lambda: None
        with self.assertRaisesRegex(ValueError, "issued only"):
            TakeoverPermit(
                plan=plan,  # type: ignore[arg-type]
                command_id="takeover.close-fault",
                actor="recovery-writer",
                explicit=True,
                canonical_freshness_sha256="f" * 64,
                canonical_authority_root=REPO_ROOT,
            )

    def _commit_verified_evidence(self):
        cas = EvidenceCAS(self.paths)
        installed = cas.ingest_bytes(
            b"store-bound exact Evidence",
            original_name="evidence.txt",
            media_type="text/plain",
            encoding="utf-8",
        )
        committed_record = replace(
            installed.record,
            availability_state="verified_available",
        )
        evidence = EvidenceItemRevision(
            evidence_id="E-store",
            revision=1,
            subtype="derivation",
            subject={"candidate_id": "C-store"},
            exact_scope="disposable store integration",
            rigor="exact_symbolic",
            limitations=("fixture only",),
            non_inferences=("does not establish RH",),
            security_classification="internal",
            retention="retain",
            blob_roles=(("primary", committed_record.sha256),),
            availability_state="verified_available",
        )
        evidence_digest = hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest()
        provenance_contract = {
            "provenance_id": "P-store",
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "origin": {"source": "fixture"},
            "activity": {"kind": "seal"},
            "agent": {"id": "agent"},
            "tool": {"id": "unittest"},
            "input": {"digest": committed_record.sha256},
            "transformation": {"kind": "none"},
            "custody": {"state": "sealed"},
        }
        independence_contract = {
            "disclosure_id": "I-store",
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "model": {"model": "fixture"},
            "exposure": {"context": "minimal"},
            "method": {"method": "test"},
            "sources": [],
            "implementation": {"shared": False},
            "environment": {"kind": "temporary"},
            "correlation": {"known": []},
        }
        members = (
            ClosureMember(
                "candidate",
                "C-store",
                1,
                hashlib.sha256(b"candidate").hexdigest(),
                references=(
                    ClosureReference("evidence", "evidence", "E-store", 1),
                    ClosureReference("dependency", "dependency", "D-store", 1),
                ),
            ),
            ClosureMember(
                "evidence",
                "E-store",
                1,
                evidence_digest,
                references=(
                    ClosureReference(
                        "blob", "blob", committed_record.sha256
                    ),
                    ClosureReference(
                        "provenance", "provenance", "P-store", 1
                    ),
                    ClosureReference(
                        "independence_disclosure",
                        "independence_disclosure",
                        "I-store",
                        1,
                    ),
                ),
            ),
            ClosureMember(
                "provenance",
                "P-store",
                1,
                hashlib.sha256(canonical_json_bytes(provenance_contract)).hexdigest(),
            ),
            ClosureMember(
                "independence_disclosure",
                "I-store",
                1,
                hashlib.sha256(
                    canonical_json_bytes(independence_contract)
                ).hexdigest(),
            ),
            ClosureMember(
                "dependency", "D-store", 1, hashlib.sha256(b"dependency").hexdigest()
            ),
            ClosureMember(
                "blob", committed_record.sha256, None, committed_record.sha256
            ),
        )
        closure = build_closure_manifest(
            closure_id="CL-store",
            root=ClosureReference("candidate", "candidate", "C-store", 1),
            members=members,
            blobs={committed_record.sha256: committed_record},
            cas=cas,
            canonical_pre_state=self.authority,
        )
        lease = self._claim(owner="evidence-writer")
        self._apply_authorized(
            family=RevisionCommandFamily.EVIDENCE,
            source=closure,
            lease=lease,
            command_id="cmd-commit-evidence",
            actor="evidence-writer",
            command_kind="commit_verified_evidence_bundle",
            request={"closure_id": closure.closure_id},
            writes=[],
            auxiliary_writes=(
                AuxiliaryWrite(
                    AuxiliaryTable.BLOB,
                    {
                        "sha256": committed_record.sha256,
                        "byte_length": committed_record.length,
                        "media_type": committed_record.media_type,
                        "encoding": committed_record.encoding,
                        "integrity_state": "verified",
                        "availability_state": "verified_available",
                        "logical_cas_path": committed_record.logical_path,
                        "first_verified_at": committed_record.first_verified_at,
                        "last_verified_at": committed_record.last_verified_at,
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
                        "blob_sha256": committed_record.sha256,
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.PROVENANCE_EVENT,
                    {
                        "provenance_id": "P-store",
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": evidence.revision,
                        "origin_json": {"source": "fixture"},
                        "activity_json": {"kind": "seal"},
                        "agent_json": {"id": "agent"},
                        "tool_json": {"id": "unittest"},
                        "input_json": {"digest": committed_record.sha256},
                        "transformation_json": {"kind": "none"},
                        "custody_json": {"state": "sealed"},
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                    {
                        "disclosure_id": "I-store",
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": evidence.revision,
                        "model_json": {"model": "fixture"},
                        "exposure_json": {"context": "minimal"},
                        "method_json": {"method": "test"},
                        "sources_json": [],
                        "implementation_json": {"shared": False},
                        "environment_json": {"kind": "temporary"},
                        "correlation_json": {"known": []},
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
            ),
            evidence_head_advances=(
                EvidenceHeadAdvance(
                    evidence.evidence_id,
                    evidence.revision,
                    evidence_digest,
                ),
            ),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        handle = self.store.issue_evidence_read_handle(
            cas=cas,
            closure_id=closure.closure_id,
            evidence_id=evidence.evidence_id,
            evidence_revision=evidence.revision,
            role="primary",
            authorization=self.evidence_read_authorization,
        )
        return cas, installed, committed_record, evidence, closure, handle

    def test_explicit_initialization_creates_full_schema_and_profile(self) -> None:
        self.assertTrue(self.paths.database.is_file())
        self.assertTrue(self.paths.cas_sha256.is_dir())
        self.assertTrue(self.paths.staging.is_dir())
        self.assertTrue(self.paths.backups.is_dir())
        self.assertTrue(self.paths.recovery.is_dir())
        connection = open_snapshot_connection(self.paths.database)
        try:
            verification = verify_schema(connection)
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertTrue(REQUIRED_TABLES <= tables)
            self.assertTrue(verification.connection_profile.foreign_keys)
            self.assertEqual(verification.connection_profile.journal_mode, "wal")
            self.assertEqual(verification.connection_profile.synchronous, 2)
            self.assertGreater(verification.connection_profile.busy_timeout_ms, 0)
            self.assertFalse(verification.connection_profile.trusted_schema)
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE forbidden_public_mutation(value TEXT)")
        finally:
            connection.close()
        metadata = self.store.read_metadata()
        self.assertEqual(metadata["current_project_commit"], 0)
        self.assertEqual(metadata["lifecycle"], "offline")
        self.assertNotIn(str(self.paths.root), metadata["canonical_authority_json"])

    def test_typed_ids_revisions_and_payloads_are_closed_and_deterministic(self) -> None:
        first = canonical_payload({"b": [2, 1], "a": {"x": True}})
        second = canonical_payload({"a": {"x": True}, "b": [2, 1]})
        self.assertEqual(first.raw, second.raw)
        self.assertEqual(first.sha256, hashlib.sha256(first.raw).hexdigest())
        identity = TypedWorkspaceId(IdentityKind.CANDIDATE, "candidate.C-001")
        self.assertEqual(identity.key, "candidate:candidate.C-001")
        self.assertEqual(TypedWorkspaceId.parse(identity.key), identity)
        self.assertEqual(RevisionRef(identity, 3).key, "candidate:candidate.C-001@3")
        with self.assertRaises(ValueError):
            TypedWorkspaceId.parse("invented:value")
        with self.assertRaises(ValueError):
            TypedWorkspaceId(IdentityKind.MISSION, "contains space")
        with self.assertRaises(ValueError):
            RevisionRef(identity, 0)
        with self.assertRaises(ValueError):
            canonical_payload({"not_finite": float("nan")})

    def test_immutable_revision_head_commit_and_journal_round_trip(self) -> None:
        lease = self._claim()
        first = self._write(lease, expected_project_commit=0)
        self.assertFalse(first.replayed)
        self.assertEqual(first.project_commit, 1)
        self.assertIn("mission:mission.1@1", {head.key for head in first.changed_heads})
        connection = open_snapshot_connection(self.paths.database)
        try:
            journal = connection.execute(
                "SELECT auxiliary_writes_json, auxiliary_writes_digest "
                "FROM transition_journal WHERE command_id = 'cmd-001'"
            ).fetchone()
            self.assertEqual(journal["auxiliary_writes_json"], "[]")
            self.assertEqual(
                journal["auxiliary_writes_digest"],
                hashlib.sha256(b"[]").hexdigest(),
            )
        finally:
            connection.close()
        head = self.store.get_head(self.mission_id())
        assert head is not None
        self.assertEqual(head.reference.revision, 1)
        self.assertEqual(head.payload["lifecycle"], "active")

        second = self._write(
            lease,
            command_id="cmd-002",
            payload={"lifecycle": "paused", "canonical_effect": "none"},
            expected_revision=1,
            expected_project_commit=1,
        )
        self.assertEqual(second.project_commit, 2)
        old = self.store.get_revision(RevisionRef(self.mission_id(), 1))
        new = self.store.get_head(self.mission_id())
        assert old is not None and new is not None
        self.assertEqual(old.payload["lifecycle"], "active")
        self.assertEqual(new.payload["lifecycle"], "closed")
        self.assertEqual(new.predecessor_revision, 1)
        report = self.store.verify_integrity()
        self.assertEqual(report.revision_count, 12)
        self.assertEqual(report.command_count, 2)
        self.assertEqual(report.journal_count, 2)
        self.assertEqual(report.current_project_commit, 2)

    def test_duplicate_command_replays_and_changed_content_conflicts(self) -> None:
        lease = self._claim()
        first = self._write(lease)
        replay = self._write(lease)
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.project_commit, first.project_commit)
        self.assertEqual(replay.root_digest, first.root_digest)
        self.assertEqual(self.store.verify_integrity().command_count, 1)

        with self.assertRaises(CommandConflictError):
            self._write(
                lease,
                payload={"lifecycle": "changed", "canonical_effect": "none"},
            )
        with self.assertRaises(CommandConflictError):
            self._write(lease, actor="different-actor")

    def test_quiesced_writer_can_be_reacquired_with_contiguous_epoch_history(self) -> None:
        first = self._claim(owner="writer-one")
        self.store.release_writer(first, lifecycle="quiesced", **self._preconditions())
        second = self._claim(owner="writer-two", creation_basis="routine-restart")
        self.assertEqual(second.epoch, first.epoch + 1)
        self.assertEqual(self.store.verify_integrity().current_writer_epoch, second.epoch)

    def test_stale_project_root_head_and_writer_are_rejected(self) -> None:
        lease_one = self._claim(owner="writer-one")
        first = self._write(lease_one)
        with self.assertRaises(StaleCommandError):
            self._write(
                lease_one,
                command_id="cmd-stale-commit",
                object_id=TypedWorkspaceId(IdentityKind.BRANCH, "B-001"),
                expected_project_commit=0,
            )
        with self.assertRaises(StaleCommandError):
            self._write(
                lease_one,
                command_id="cmd-stale-head",
                expected_revision=7,
                expected_project_commit=1,
            )

        second_store = WorkspaceStore.open(
            self.paths,
            expected_project_id="riemann_hypothesis",
            expected_canonical_authority=self.authority,
        )
        with self.assertRaisesRegex(StaleWriterError, "activate_takeover"):
            second_store.claim_writer(
                owner="writer-two",
                creation_basis="unproven-takeover",
                expected_current_epoch=lease_one.epoch,
                **self._preconditions(second_store),
            )
        self.store.release_writer(
            lease_one,
            lifecycle="quiesced",
            **self._preconditions(),
        )
        lease_two = self._claim(owner="writer-two", store=second_store)
        self.assertGreater(lease_two.epoch, lease_one.epoch)
        with self.assertRaises(StaleWriterError):
            self._write(
                lease_one,
                command_id="cmd-fenced",
                object_id=TypedWorkspaceId(IdentityKind.BRANCH, "B-002"),
                expected_project_commit=1,
            )
        # A replay is read-only and remains exact even after its writer is fenced.
        replay = self._write(lease_two)
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.project_commit, first.project_commit)

    def test_failure_after_revision_and_journal_inserts_rolls_back_everything(self) -> None:
        lease = self._claim()
        with patch.object(
            self.store,
            "_insert_command_result",
            side_effect=sqlite3.OperationalError("database or disk is full"),
        ):
            with self.assertRaisesRegex(sqlite3.OperationalError, "disk is full"):
                self._write(lease)
        self.assertIsNone(self.store.get_head(self.mission_id()))
        report = self.store.verify_integrity()
        self.assertEqual(report.current_project_commit, 0)
        self.assertEqual(report.revision_count, 0)
        self.assertEqual(report.command_count, 0)
        self.assertEqual(report.journal_count, 0)

        retry = self._write(lease)
        self.assertFalse(retry.replayed)
        self.assertEqual(retry.project_commit, 1)

    def test_wal_writer_can_commit_while_snapshot_reader_is_open(self) -> None:
        lease = self._claim()
        reader = open_snapshot_connection(self.paths.database)
        try:
            reader.execute("BEGIN")
            self.assertEqual(
                reader.execute(
                    "SELECT current_project_commit FROM workspace_metadata WHERE singleton = 1"
                ).fetchone()[0],
                0,
            )
            outcome = self._write(lease)
            self.assertEqual(outcome.project_commit, 1)
            # The open reader retains its snapshot while a fresh read sees the commit.
            self.assertEqual(
                reader.execute(
                    "SELECT current_project_commit FROM workspace_metadata WHERE singleton = 1"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(self.store.read_metadata()["current_project_commit"], 1)
        finally:
            if reader.in_transaction:
                reader.execute("ROLLBACK")
            reader.close()

    def test_integrity_detects_payload_and_schema_tampering(self) -> None:
        lease = self._claim()
        self._write(lease)
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE mission_revision SET payload_json = ? WHERE object_id = ? AND revision = 1",
                ('{"forged":true}', "mission.1"),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "payload digest"):
            self.store.verify_integrity()

        # Use a second disposable store so schema drift is isolated from payload drift.
        other_paths = WorkspacePaths.from_root(Path(self.temporary.name) / "schema-drift")
        other = WorkspaceStore.initialize(
            other_paths,
            project_id="riemann_hypothesis",
            canonical_authority=self.authority,
            actor="fixture-author",
        )
        connection = sqlite3.connect(other_paths.database)
        try:
            connection.execute("CREATE TABLE unauthorized_parallel_state(id TEXT PRIMARY KEY)")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "schema object digest"):
            other.verify_integrity()

    def test_mission_snapshot_tampering_breaks_cas_root_and_integrity(self) -> None:
        lease = self._claim()
        self._write(lease, command_id="cmd-snapshot-genesis")
        connection = sqlite3.connect(self.paths.database)
        connection.row_factory = sqlite3.Row
        try:
            original = connection.execute(
                "SELECT * FROM mission_bundle_snapshot"
            ).fetchone()
            assert original is not None
            connection.execute(
                "UPDATE mission_bundle_snapshot SET source_kind = 'forged'"
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "Mission snapshot full-row digest mismatch",
        ):
            self.store.verify_integrity()

        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE mission_bundle_snapshot SET source_kind = ?, row_digest = ?",
                (original["source_kind"], original["row_digest"]),
            )
            connection.commit()
        finally:
            connection.close()
        self.store.verify_integrity()

        forged_document = mission_bundle_document()
        forged_document["reservations"] = []
        forged_document["authorizations"][0]["allowed_tools"].append("bash")
        forged = validate_mission_bundle(forged_document)
        self.assertTrue(forged.ok, forged.failure)
        forged_bundle = forged.value
        assert forged_bundle is not None
        forged_json = canonical_payload(deep_thaw(forged_bundle.document)).text
        forged_values = {
            "project_commit_no": int(original["project_commit_no"]),
            "project_id": str(original["project_id"]),
            "bundle_digest": forged_bundle.digest_sha256,
            "bundle_json": forged_json,
            "source_kind": str(original["source_kind"]),
            "created_at": str(original["created_at"]),
        }
        forged_row_digest = hashlib.sha256(
            canonical_json_bytes(
                {"table": "mission_bundle_snapshot", "values": forged_values}
            )
        ).hexdigest()
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE mission_bundle_snapshot SET bundle_digest = ?, "
                "bundle_json = ?, row_digest = ?",
                (
                    forged_bundle.digest_sha256,
                    forged_json,
                    forged_row_digest,
                ),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "current head root digest mismatch",
        ):
            self.store.verify_integrity()
        with self.assertRaises(StaleCommandError):
            self._write(
                lease,
                command_id="cmd-after-snapshot-forgery",
                expected_project_commit=1,
            )

    def test_open_never_repairs_or_migrates_a_damaged_history(self) -> None:
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute("DELETE FROM schema_migration")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(WorkspaceIntegrityError):
            WorkspaceStore.open(self.paths, expected_project_id="riemann_hypothesis")
        connection = sqlite3.connect(self.paths.database)
        try:
            count = connection.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)

    def test_closed_auxiliary_families_commit_atomically_and_replay(self) -> None:
        source = self._mission_source("cmd-aux-mission")
        lease = self._claim()
        identity_payloads = (
            (IdentityKind.MISSION, source.document["missions"][0]),
            (IdentityKind.BRANCH, source.document["branches"][0]),
            (IdentityKind.STRATEGY, source.document["strategies"][0]),
            (IdentityKind.CONTEXT, source.document["contexts"][0]),
            (IdentityKind.SESSION, source.document["sessions"][0]),
            (IdentityKind.CANDIDATE, source.document["candidates"][0]),
        )
        writes = tuple(
            RevisionWrite(
                TypedWorkspaceId(
                    kind,
                    str(
                        payload[
                            {
                                IdentityKind.MISSION: "mission_id",
                                IdentityKind.BRANCH: "branch_id",
                                IdentityKind.STRATEGY: "strategy_id",
                                IdentityKind.CONTEXT: "context_id",
                                IdentityKind.SESSION: "session_id",
                                IdentityKind.CANDIDATE: "candidate_id",
                            }[kind]
                        ]
                    ),
                ),
                payload,
            )
            for kind, payload in identity_payloads
        )
        reservations = tuple(
            AuxiliaryWrite(
                AuxiliaryTable.RESERVATION,
                {
                    "reservation_id": item["reservation_id"],
                    "mission_id": "mission.1",
                    "mission_revision": 1,
                    "session_id": item["session_id"],
                    "ceiling_json": {
                        "resource_kind": item["resource_kind"],
                        "amount": item["amount"],
                    },
                    "lifecycle": item["status"],
                    "command_id": "cmd-aux-mission",
                },
            )
            for item in source.document["reservations"]
        )
        preconditions = self._preconditions()
        outcome = self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=source,
            lease=lease,
            command_id="cmd-aux-mission",
            actor="coordinator",
            command_kind="persist_validated_inactive_topology",
            request={"bundle_digest": source.digest_sha256},
            writes=writes,
            auxiliary_writes=reservations,
            result={"accepted": True, "canonical_effect": "none"},
            **preconditions,
        )
        replay = self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=source,
            lease=lease,
            command_id="cmd-aux-mission",
            actor="coordinator",
            command_kind="persist_validated_inactive_topology",
            request={"bundle_digest": source.digest_sha256},
            writes=writes,
            auxiliary_writes=reservations,
            result={"accepted": True, "canonical_effect": "none"},
            **preconditions,
        )
        self.assertEqual(replay.project_commit, outcome.project_commit)
        self.assertEqual(replay.transition_digest, outcome.transition_digest)
        report = self.store.verify_integrity()
        self.assertEqual(report.current_project_commit, 1)
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM reservation").fetchone()[0],
                len(reservations),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM reservation_revision"
                ).fetchone()[0],
                len(reservations),
            )
        return

    def test_mission_transition_requires_issued_certificate_and_complete_projection(
        self,
    ) -> None:
        document = mission_bundle_document()
        document["sessions"][0]["lifecycle"] = "planned"
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        planned = validated.value
        assert planned is not None
        topology_writes = self._mission_projection_writes(
            planned,
            expected_revision=None,
        )
        reservations = tuple(
            AuxiliaryWrite(
                AuxiliaryTable.RESERVATION,
                {
                    "reservation_id": item["reservation_id"],
                    "mission_id": "mission.1",
                    "mission_revision": 1,
                    "session_id": item["session_id"],
                    "ceiling_json": {
                        "resource_kind": item["resource_kind"],
                        "amount": item["amount"],
                    },
                    "lifecycle": item["status"],
                    "command_id": "cmd-mission-topology",
                },
            )
            for item in planned.document["reservations"]
        )
        lease = self._claim()
        self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=planned,
            lease=lease,
            command_id="cmd-mission-topology",
            actor="coordinator",
            command_kind="persist_validated_inactive_topology",
            request={"bundle_digest": planned.digest_sha256},
            writes=topology_writes,
            auxiliary_writes=reservations,
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )

        forged_authority_document = deep_thaw(planned.document)
        forged_authority_document["authorizations"][0]["allowed_tools"].append(
            "bash"
        )
        forged_authority_before_result = validate_mission_bundle(
            forged_authority_document
        )
        self.assertTrue(
            forged_authority_before_result.ok,
            forged_authority_before_result.failure,
        )
        forged_authority_before = forged_authority_before_result.value
        assert forged_authority_before is not None
        forged_authority_after_result = activate_planned_session(
            forged_authority_before,
            "session.1",
            expected_session_revision=1,
        )
        self.assertTrue(
            forged_authority_after_result.ok,
            forged_authority_after_result.failure,
        )
        forged_authority_after = forged_authority_after_result.value
        assert forged_authority_after is not None
        forged_authority_issue = issue_mission_state_transition(
            forged_authority_before,
            forged_authority_after,
            transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
            parameters={
                "session_id": "session.1",
                "expected_session_revision": 1,
            },
        )
        self.assertTrue(forged_authority_issue.ok, forged_authority_issue.failure)
        forged_authority_certificate = forged_authority_issue.value
        assert forged_authority_certificate is not None
        with self.assertRaises(StaleCommandError):
            self._apply_authorized(
                family=RevisionCommandFamily.MISSION,
                source=forged_authority_certificate,
                lease=lease,
                command_id="cmd-mission-forged-authorization",
                actor="coordinator",
                command_kind="mission_state_transition",
                request={
                    "transition_digest": (
                        forged_authority_certificate.transition_sha256
                    ),
                    "before_mission_sha256": (
                        forged_authority_certificate.before_mission.digest_sha256
                    ),
                    "after_mission_sha256": (
                        forged_authority_certificate.after_mission.digest_sha256
                    ),
                    "transition_kind": (
                        forged_authority_certificate.transition_kind.value
                    ),
                },
                writes=self._mission_projection_writes(
                    forged_authority_after,
                    expected_revision=1,
                ),
                result={"accepted": True, "canonical_effect": "none"},
                **self._preconditions(),
            )

        activated_result = activate_planned_session(
            planned,
            "session.1",
            expected_session_revision=1,
        )
        self.assertTrue(activated_result.ok, activated_result.failure)
        activated = activated_result.value
        assert activated is not None
        issued = issue_mission_state_transition(
            planned,
            activated,
            transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
            parameters={
                "session_id": "session.1",
                "expected_session_revision": 1,
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        certificate = issued.value
        assert certificate is not None
        request = {
            "transition_digest": certificate.transition_sha256,
            "before_mission_sha256": certificate.before_mission.digest_sha256,
            "after_mission_sha256": certificate.after_mission.digest_sha256,
            "transition_kind": certificate.transition_kind.value,
        }
        transition_writes = self._mission_projection_writes(
            activated,
            expected_revision=1,
        )
        transitioned = self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=certificate,
            lease=lease,
            command_id="cmd-mission-activate",
            actor="coordinator",
            command_kind="mission_state_transition",
            request=request,
            writes=transition_writes,
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        self.assertEqual(transitioned.project_commit, 2)
        session_head = self.store.get_head(
            TypedWorkspaceId(IdentityKind.SESSION, "session.1")
        )
        assert session_head is not None
        self.assertEqual(session_head.payload["lifecycle"], "active")

        for case in ("omitted", "mutated"):
            forged_document = deep_thaw(activated.document)
            if case == "omitted":
                forged_document["reservations"] = []
            else:
                for reservation in forged_document["reservations"]:
                    reservation["status"] = "released"
            forged_before_result = validate_mission_bundle(forged_document)
            self.assertTrue(forged_before_result.ok, forged_before_result.failure)
            forged_before = forged_before_result.value
            assert forged_before is not None
            forged_after_result = close_mission(forged_before, "mission.1")
            self.assertTrue(forged_after_result.ok, forged_after_result.failure)
            forged_after = forged_after_result.value
            assert forged_after is not None
            forged_issue = issue_mission_state_transition(
                forged_before,
                forged_after,
                transition_kind=MissionTransitionKind.CLOSE_MISSION,
                parameters={"mission_id": "mission.1"},
            )
            self.assertTrue(forged_issue.ok, forged_issue.failure)
            forged_certificate = forged_issue.value
            assert forged_certificate is not None
            forged_request = {
                "transition_digest": forged_certificate.transition_sha256,
                "before_mission_sha256": (
                    forged_certificate.before_mission.digest_sha256
                ),
                "after_mission_sha256": (
                    forged_certificate.after_mission.digest_sha256
                ),
                "transition_kind": forged_certificate.transition_kind.value,
            }
            with self.assertRaises(StaleCommandError):
                self._apply_authorized(
                    family=RevisionCommandFamily.MISSION,
                    source=forged_certificate,
                    lease=lease,
                    command_id=f"cmd-mission-forged-{case}",
                    actor="coordinator",
                    command_kind="mission_state_transition",
                    request=forged_request,
                    writes=self._mission_projection_writes(
                        forged_after,
                        expected_revision=2,
                    ),
                    result={"accepted": True, "canonical_effect": "none"},
                    **self._preconditions(),
                )
        mission_head = self.store.get_head(self.mission_id())
        assert mission_head is not None
        self.assertEqual(mission_head.payload["lifecycle"], "active")

        with self.assertRaises(ValueError):
            self._apply_authorized(
                family=RevisionCommandFamily.MISSION,
                source=activated,
                lease=lease,
                command_id="cmd-mission-plain-source",
                actor="coordinator",
                command_kind="mission_state_transition",
                request=request,
                writes=self._mission_projection_writes(
                    activated,
                    expected_revision=2,
                ),
                result={"accepted": True, "canonical_effect": "none"},
                **self._preconditions(),
            )
        with self.assertRaises(ValueError):
            self._apply_authorized(
                family=RevisionCommandFamily.MISSION,
                source=certificate,
                lease=lease,
                command_id="cmd-mission-incomplete",
                actor="coordinator",
                command_kind="mission_state_transition",
                request=request,
                writes=transition_writes[:-1],
                result={"accepted": True, "canonical_effect": "none"},
                **self._preconditions(),
            )
        with self.assertRaises(StaleCommandError):
            self._apply_authorized(
                family=RevisionCommandFamily.MISSION,
                source=certificate,
                lease=lease,
                command_id="cmd-mission-stale-before",
                actor="coordinator",
                command_kind="mission_state_transition",
                request=request,
                writes=self._mission_projection_writes(
                    activated,
                    expected_revision=2,
                ),
                result={"accepted": True, "canonical_effect": "none"},
                **self._preconditions(),
            )

    def test_ordinary_evidence_read_requires_store_committed_verified_closure(self) -> None:
        cas = EvidenceCAS(self.paths)
        installed = cas.ingest_bytes(b"physical orphan", original_name="orphan.txt")
        self.assertEqual(installed.record.availability_state, "installed_pending_metadata")
        with self.assertRaises(EvidenceStoreError) as direct:
            cas.read_bytes(installed.record, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(direct.exception.code, "verified_handle_required")

        cas, _installed, committed, evidence, _closure, handle = (
            self._commit_verified_evidence()
        )
        self.assertIsInstance(handle, VerifiedEvidenceReadHandle)
        bundle = self.store.load_verified_closure_bundle(
            cas=cas,
            closure_id=handle.closure_id,
        )
        self.assertEqual(bundle.manifest.manifest_sha256, handle.closure_manifest_sha256)
        self.assertEqual(tuple(bundle.blob_records), (committed.sha256,))
        with self.assertRaises(EvidenceStoreError) as empty_issue_authorization:
            self.store.issue_evidence_read_handle(
                cas=cas,
                closure_id=handle.closure_id,
                evidence_id=handle.evidence_id,
                evidence_revision=handle.evidence_revision,
                role=handle.role,
                ordinal=handle.ordinal,
                authorization={},
            )
        self.assertEqual(
            empty_issue_authorization.exception.code,
            "evidence_read_authorization_required",
        )
        self.assertEqual(
            cas.read_bytes(
                handle,
                store=self.store,
                authorization=self.evidence_read_authorization,
            ),
            b"store-bound exact Evidence",
        )
        require_evidence_available(
            evidence,
            handle,
            cas,
            store=self.store,
            authorization=self.evidence_read_authorization,
        )
        reordered_authorization = {
            "scope": {
                "purpose": "focused-test",
                "project_id": "riemann_hypothesis",
            },
            "capabilities": ["evidence.read"],
            "actor_id": "reviewer.fixture",
        }
        self.assertEqual(
            cas.read_bytes(
                handle,
                store=self.store,
                authorization=reordered_authorization,
            ),
            b"store-bound exact Evidence",
        )
        with self.assertRaises(EvidenceStoreError) as missing_authorization:
            cas.read_bytes(handle, store=self.store)
        self.assertEqual(
            missing_authorization.exception.code,
            "evidence_read_authorization_required",
        )
        with self.assertRaises(EvidenceStoreError) as empty_authorization:
            cas.read_bytes(handle, store=self.store, authorization={})
        self.assertEqual(
            empty_authorization.exception.code,
            "evidence_read_authorization_required",
        )
        with self.assertRaises(EvidenceStoreError) as mismatched_authorization:
            cas.read_bytes(
                handle,
                store=self.store,
                authorization={
                    **self.evidence_read_authorization,
                    "actor_id": "another.reviewer",
                },
            )
        self.assertEqual(
            mismatched_authorization.exception.code,
            "evidence_read_authorization_mismatch",
        )
        fabricated = replace(handle, authorization_sha256="f" * 64)
        with self.assertRaises(EvidenceStoreError) as fabricated_error:
            cas.read_bytes(
                fabricated,
                store=self.store,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(
            fabricated_error.exception.code,
            "evidence_read_authorization_mismatch",
        )
        replaced = replace(handle)
        with self.assertRaises(EvidenceStoreError) as replaced_error:
            cas.read_bytes(
                replaced,
                store=self.store,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(
            replaced_error.exception.code,
            "evidence_read_handle_authority_invalid",
        )
        public_fields = (
            "project_id",
            "root_identity",
            "project_commit",
            "project_root_digest",
            "closure_id",
            "closure_manifest_sha256",
            "evidence_id",
            "evidence_revision",
            "role",
            "ordinal",
            "blob_sha256",
            "authorization_sha256",
            "canonical_effect",
        )
        directly_constructed = VerifiedEvidenceReadHandle(
            **{name: getattr(handle, name) for name in public_fields}
        )
        with self.assertRaises(EvidenceStoreError) as direct_error:
            cas.read_bytes(
                directly_constructed,
                store=self.store,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(
            direct_error.exception.code,
            "evidence_read_handle_authority_invalid",
        )

        class ForgedHandleSubclass(VerifiedEvidenceReadHandle):
            pass

        subclass_handle = ForgedHandleSubclass(
            **{name: getattr(handle, name) for name in public_fields}
        )
        with self.assertRaises(EvidenceStoreError) as subclass_error:
            cas.read_bytes(
                subclass_handle,
                store=self.store,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(subclass_error.exception.code, "verified_handle_required")
        tampered = replace(handle)
        object.__setattr__(tampered, "_issuance_tag", handle._issuance_tag)
        object.__setattr__(tampered, "role", "tampered")
        with self.assertRaises(EvidenceStoreError) as tampered_error:
            cas.read_bytes(
                tampered,
                store=self.store,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(
            tampered_error.exception.code,
            "evidence_read_handle_authority_invalid",
        )
        with self.assertRaises(EvidenceStoreError) as generic_record:
            cas.read_bytes(committed, store=self.store)  # type: ignore[arg-type]
        self.assertEqual(generic_record.exception.code, "verified_handle_required")

        class FakeStore:
            @staticmethod
            def authorize_evidence_read(_handle, *, cas):
                del cas
                return committed

        with self.assertRaises(EvidenceStoreError) as fake_store:
            cas.read_bytes(
                handle,
                store=FakeStore(),  # type: ignore[arg-type]
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(fake_store.exception.code, "workspace_store_required")

        class FakeStoreSubclass(WorkspaceStore):
            def authorize_evidence_read(self, _handle, *, cas):
                del cas
                return committed

        fake_subclass = object.__new__(FakeStoreSubclass)
        with self.assertRaises(EvidenceStoreError) as fake_subclass_error:
            cas.read_bytes(
                handle,
                store=fake_subclass,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(
            fake_subclass_error.exception.code,
            "workspace_store_required",
        )

    def test_evidence_read_handle_rejects_missing_cas_bytes(self) -> None:
        cas, _installed, _committed, _evidence, _closure, handle = (
            self._commit_verified_evidence()
        )
        blob_path = cas.path_for_digest(handle.blob_sha256)
        blob_path.chmod(0o600)
        blob_path.unlink()
        with self.assertRaises(EvidenceStoreError) as missing:
            cas.read_bytes(
                handle,
                store=self.store,
                authorization=self.evidence_read_authorization,
            )
        self.assertEqual(missing.exception.code, "blob_missing")

    def test_generic_metadata_cannot_claim_verified_evidence_without_closure(self) -> None:
        cas = EvidenceCAS(self.paths)
        installed = cas.ingest_bytes(b"unclosed", original_name="unclosed.txt")
        committed = replace(installed.record, availability_state="verified_available")
        lease = self._claim(owner="untrusted-metadata-writer")
        evidence_source = EvidenceItemRevision(
            evidence_id="E-fabricated",
            revision=1,
            subtype="probe",
            subject={"candidate": "none"},
            exact_scope="fixture",
            rigor="diagnostic",
            limitations=(),
            non_inferences=("no proof effect",),
            security_classification="internal",
            retention="fixture",
            blob_roles=(("primary", committed.sha256),),
            availability_state="verified_available",
        )
        with self.assertRaisesRegex(
            ValueError,
            "cannot authorize unrelated metadata",
        ):
            self._apply_authorized(
                family=RevisionCommandFamily.EVIDENCE,
                source=evidence_source,
                lease=lease,
                command_id="cmd-fake-verified-evidence",
                actor="untrusted-metadata-writer",
                command_kind="evidence_revision",
                request={"evidence_id": "E-fabricated", "revision": 1},
                writes=[],
                auxiliary_writes=(
                    AuxiliaryWrite(
                        AuxiliaryTable.BLOB,
                        {
                            "sha256": committed.sha256,
                            "byte_length": committed.length,
                            "media_type": committed.media_type,
                            "encoding": committed.encoding,
                            "integrity_state": "verified",
                            "availability_state": "verified_available",
                            "logical_cas_path": committed.logical_path,
                            "first_verified_at": committed.first_verified_at,
                            "last_verified_at": committed.last_verified_at,
                            "quarantine_state": "clear",
                        },
                    ),
                    AuxiliaryWrite(
                        AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                        {
                            "evidence_id": "E-fabricated",
                            "revision": 1,
                            "subtype": "probe",
                            "subject_json": {"candidate": "none"},
                            "exact_scope_json": {"scope": "fixture"},
                            "rigor": "diagnostic",
                            "limitations_json": [],
                            "non_inferences_json": ["no proof effect"],
                            "security_json": {},
                            "retention_json": {},
                            "availability_state": "verified_available",
                            "payload_digest": hashlib.sha256(b"fabricated").hexdigest(),
                        },
                    ),
                ),
                result={"accepted": False},
                **self._preconditions(),
            )
        with self.store.snapshot_connection() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM blob").fetchone()[0], 0)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM evidence_item_revision").fetchone()[0],
                0,
            )

    def test_store_derived_orphan_inventory_and_disposition_are_non_executing(self) -> None:
        cas = EvidenceCAS(self.paths)
        staged = cas.stage_bytes(b"crash-window orphan", original_name="orphan.txt")

        def crash_after_install(phase, _staged, _destination):
            if phase == "after_install":
                raise RuntimeError("simulated metadata-boundary crash")

        with self.assertRaisesRegex(RuntimeError, "metadata-boundary"):
            cas.install(staged, fault_hook=crash_after_install)
        installed_path = cas.path_for_digest(staged.sha256)
        orphans = self.store.discover_evidence_orphans(cas)
        self.assertEqual(tuple(item.sha256 for item in orphans), (staged.sha256,))
        orphan = orphans[0]
        for action, boundary in (
            ("quarantine", "quarantine_command"),
            ("adopt", "writer_metadata_command"),
        ):
            disposition = self.store.plan_evidence_orphan_disposition(
                orphan,
                cas=cas,
                action=action,
            )
            self.assertFalse(disposition.executable)
            self.assertEqual(disposition.next_boundary, boundary)
            self.assertTrue(installed_path.exists())
        with self.assertRaises(ValueError):
            self.store.plan_evidence_orphan_disposition(
                orphan,
                cas=cas,
                action="authorized_removal",
            )
        removal = self.store.plan_evidence_orphan_disposition(
            orphan,
            cas=cas,
            action="authorized_removal",
            authorization_sha256=hashlib.sha256(b"human authorization").hexdigest(),
        )
        self.assertEqual(
            removal.next_boundary,
            "external_security_deletion_command",
        )
        self.assertFalse(removal.executable)
        self.assertTrue(installed_path.exists())
        self.assertFalse(hasattr(cas, "remove_orphan"))
        self.assertFalse(hasattr(cas, "delete_blob"))
        fabricated = replace(orphan, observed_project_commit=orphan.observed_project_commit + 1)
        with self.assertRaises(StaleCommandError):
            self.store.plan_evidence_orphan_disposition(
                fabricated,
                cas=cas,
                action="quarantine",
            )

    def test_incomplete_or_nonexact_operator_projection_is_rejected_before_write(self) -> None:
        lease = self._claim()
        before = self.store.read_metadata()["current_root_digest"]
        command = operator_command_fixture(CommandKind.ACKNOWLEDGE_ALERT)
        validation = validate_command_against_state(
            command,
            state=operator_state_fixture(),
        )
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id=command.payload["alert_id"],
                alert_class=AlertClass.C,
                project_id="project:riemann_hypothesis",
                trigger_digest="a" * 64,
                scope=("session:S-aux",),
                summary_code=AlertSummaryCode.RESEARCH_UPDATE_AVAILABLE,
                closure_digest=None,
            )
        )
        with self.assertRaisesRegex(ValueError, "complete typed-source projection"):
            self._apply_authorized(
                family=RevisionCommandFamily.OPERATOR,
                source=(command, validation, bundle),
                lease=lease,
                command_id=command.command_id,
                actor="coordinator",
                command_kind=command.kind.value,
                request=command.to_mapping(),
                writes=[],
                auxiliary_writes=[
                    AuxiliaryWrite(
                        AuxiliaryTable.ALERT_SCOPE,
                        {
                            "alert_id": bundle.event.alert_id,
                            "ordinal": 0,
                            "scope_kind": "typed_reference",
                            "scope_id": bundle.event.scope[0],
                        },
                    ),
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
                ],
                result={"accepted": False},
                **self._preconditions(),
            )
        report = self.store.verify_integrity()
        self.assertEqual(report.current_project_commit, 0)
        self.assertEqual(report.current_root_digest, before)
        connection = open_snapshot_connection(self.paths.database)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM alert_event").fetchone()[0], 0)
        finally:
            connection.close()

        with self.assertRaisesRegex(ValueError, "complete typed-source projection"):
            self._apply_authorized(
                family=RevisionCommandFamily.OPERATOR,
                source=(command, validation, bundle),
                lease=lease,
                command_id=command.command_id,
                actor="coordinator",
                command_kind=command.kind.value,
                request=command.to_mapping(),
                writes=[],
                auxiliary_writes=[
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
                            "canonical_effect": "write",
                        },
                    )
                ],
                result={},
                **self._preconditions(),
            )

    def test_nested_inputs_and_read_models_are_deeply_immutable(self) -> None:
        payload = {"nested": [{"value": 1}]}
        revision = RevisionWrite(self.mission_id("M-frozen"), payload)
        auxiliary_source = {"alert_id": "AL-frozen", "severity": "B", "summary_json": {"x": [1]}}
        auxiliary = AuxiliaryWrite(AuxiliaryTable.ALERT_EVENT, auxiliary_source)
        payload["nested"][0]["value"] = 9
        auxiliary_source["summary_json"]["x"].append(2)
        self.assertEqual(revision.payload["nested"][0]["value"], 1)
        self.assertEqual(auxiliary.values["summary_json"]["x"], (1,))
        with self.assertRaises(TypeError):
            revision.payload["nested"][0]["value"] = 3

        lease = self._claim()
        outcome = self._write(
            lease,
            command_id="cmd-frozen",
            object_id=self.mission_id(),
            payload={"nested": [{"value": 1}]},
        )
        head = self.store.get_head(self.mission_id())
        assert head is not None
        with self.assertRaises(TypeError):
            head.payload["strategy_ids"][0] = "forged"
        with self.assertRaises(TypeError):
            outcome.result["result"]["accepted"] = False

    def test_every_mutation_requires_complete_expected_state(self) -> None:
        with self.assertRaises(TypeError):
            self.store.claim_writer(owner="missing-state", creation_basis="fixture")
        lease = self._claim()
        with self.assertRaises(TypeError):
            self.store.release_writer(lease)
        with self.assertRaises(TypeError):
            self.store.apply_revision_command(
                lease=lease,
                command_id="cmd-missing-state",
                actor="coordinator",
                command_kind="fixture",
                request={},
                writes=[RevisionWrite(self.mission_id(), {"state": "draft"})],
                result={},
            )

    def test_full_writer_revision_and_commit_correspondence_tampering_is_detected(self) -> None:
        lease = self._claim()
        self._write(lease)
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE mission_revision SET created_actor='forged' "
                "WHERE object_id='mission.1'"
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "full-row digest"):
            self.store.verify_integrity()

        other = WorkspaceStore.initialize(
            WorkspacePaths.from_root(Path(self.temporary.name) / "writer-tamper"),
            project_id="riemann_hypothesis",
            canonical_authority=self.authority,
            actor="fixture-author",
        )
        metadata = other.read_metadata()
        other.claim_writer(
            owner="writer",
            creation_basis="fixture",
            expected_project_commit=0,
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(metadata["canonical_authority_digest"]),
        )
        connection = sqlite3.connect(other.paths.database)
        try:
            connection.execute("UPDATE writer_epoch SET owner='forged'")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "writer epoch row digest"):
            other.verify_integrity()

    def test_complete_command_envelope_is_idempotency_bound(self) -> None:
        lease = self._claim()
        self._write(lease, command_id="cmd-envelope")
        with self.assertRaises(CommandConflictError):
            self._write(
                lease,
                command_id="cmd-envelope",
                actor="another-coordinator",
                payload={"different": True},
            )

    def test_evidence_heads_require_typed_expected_head_advancement(self) -> None:
        lease = self._claim()

        def evidence_revision(revision: int):
            source = EvidenceItemRevision(
                evidence_id="E-head",
                revision=revision,
                subtype="fixture",
                subject={"id": "C-1"},
                exact_scope="test",
                rigor="diagnostic",
                limitations=(),
                non_inferences=("no proof effect",),
                security_classification="internal",
                retention="fixture",
                blob_roles=(),
                availability_state="pending_closure",
            )
            digest = hashlib.sha256(
                canonical_json_bytes(source.to_payload())
            ).hexdigest()
            write = AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": "E-head",
                    "revision": revision,
                    "subtype": "fixture",
                    "subject_json": {"id": "C-1"},
                    "exact_scope_json": {"scope": "test"},
                    "rigor": "diagnostic",
                    "limitations_json": [],
                    "non_inferences_json": ["no proof effect"],
                    "security_json": {"classification": "internal"},
                    "retention_json": {"policy": "fixture"},
                    "availability_state": "pending_closure",
                    "payload_digest": digest,
                },
            )
            return source, write, digest

        first_source, first_write, first_digest = evidence_revision(1)
        second_source, second_write, second_digest = evidence_revision(2)
        first_pre = self._preconditions()
        self._apply_authorized(
            family=RevisionCommandFamily.EVIDENCE,
            source=first_source,
            lease=lease,
            command_id="cmd-evidence-1",
            actor="coordinator",
            command_kind="evidence_revision",
            request={"evidence_id": "E-head", "revision": 1},
            writes=[],
            auxiliary_writes=[first_write],
            evidence_head_advances=[EvidenceHeadAdvance("E-head", 1, first_digest)],
            result={"accepted": True},
            **first_pre,
        )
        self._apply_authorized(
            family=RevisionCommandFamily.EVIDENCE,
            source=second_source,
            lease=lease,
            command_id="cmd-evidence-2",
            actor="coordinator",
            command_kind="evidence_revision",
            request={"evidence_id": "E-head", "revision": 2},
            writes=[],
            auxiliary_writes=[second_write],
            evidence_head_advances=[
                EvidenceHeadAdvance(
                    "E-head", 2, second_digest, expected_revision=1,
                    expected_payload_digest=first_digest,
                )
            ],
            result={"accepted": True},
            **self._preconditions(),
        )
        with self.store.snapshot_connection() as connection:
            head = connection.execute(
                "SELECT revision, payload_digest FROM evidence_item_head WHERE evidence_id='E-head'"
            ).fetchone()
        self.assertEqual((head["revision"], head["payload_digest"]), (2, second_digest))
        self.store.verify_integrity()

    def test_attempt_authority_rejects_forged_settlement_and_lifecycle(self) -> None:
        mission_result = validate_mission_bundle(mission_bundle_document())
        self.assertTrue(mission_result.ok, mission_result.failure)
        intent_result = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        )
        self.assertTrue(intent_result.ok, intent_result.failure)
        attempt_result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent_result.value
        )
        self.assertTrue(attempt_result.ok, attempt_result.failure)
        intent = intent_result.value
        attempt = attempt_result.value
        bound = append_workstation_attempt_reference(
            mission_result.value, intent, attempt
        )
        self.assertTrue(bound.ok, bound.failure)
        reservation_ids = tuple(
            item["reservation_id"] for item in bound.value.document["reservations"]
        )
        settled = settle_session_once(
            bound.value,
            intent,
            attempt,
            settlement_id="settlement.authority-test",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(settled.ok, settled.failure)
        transition_result = issue_attempt_settlement_transition(
            mission_result.value,
            settled.value,
            intent,
            attempt,
            settlement_id="settlement.authority-test",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(transition_result.ok, transition_result.failure)
        transition = transition_result.value
        reference = settled.value.document["attempt_references"][0]
        settlement = settled.value.document["settlements"][0]
        mission = settled.value.document["missions"][0]
        inbox = inactive_inbox_record(attempt)
        command_id = "command.authority-test"
        rows = [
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
                    "attempt_id": reference["attempt_id"],
                    "session_id": reference["session_id"],
                    "session_revision": reference["session_revision"],
                    "intent_digest": reference["intent_sha256"],
                    "result_digest": reference["result_envelope_sha256"],
                    "observed_lifecycle": reference["observed_lifecycle"],
                    "settlement_state": attempt.document["settlement_state"],
                    "unknown_effect": False,
                },
            ),
            *(
                AuxiliaryWrite(
                    AuxiliaryTable.RESERVATION,
                    {
                        "reservation_id": reservation["reservation_id"],
                        "mission_id": mission["mission_id"],
                        "mission_revision": mission["revision"],
                        "session_id": reservation["session_id"],
                        "ceiling_json": {
                            "resource_kind": reservation["resource_kind"],
                            "amount": reservation["amount"],
                        },
                        "lifecycle": reservation["status"],
                        "command_id": command_id,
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
                    "settlement_id": settlement["settlement_id"],
                    "session_id": settlement["session_id"],
                    "session_revision": settlement["session_revision"],
                    "attempt_references_json": [settlement["attempt_id"]],
                    "charge_basis_json": {
                        "reservation_ids": list(settlement["reservation_ids"])
                    },
                    "release_conversion_json": {
                        key: deep_thaw(value)
                        for key, value in settlement.items()
                        if key
                        not in {
                            "settlement_id",
                            "session_id",
                            "session_revision",
                            "reservation_ids",
                        }
                    },
                    "command_id": command_id,
                },
            ),
        ]
        envelope = {
            "project_id": self.store.project_id,
            "root_identity": self.store.paths.root_identity,
            "command_id": command_id,
            "actor": "coordinator",
            "command_kind": "attempt_state_transition",
            "request": {
                "intent": intent.digest_sha256,
                "result": attempt.digest_sha256,
            },
            "writes": tuple(
                RevisionWrite(
                    TypedWorkspaceId(kind, record[identity_field]),
                    deep_thaw(record),
                    expected_revision=1,
                )
                for kind, records, identity_field in (
                    (IdentityKind.MISSION, settled.value.document["missions"], "mission_id"),
                    (IdentityKind.SESSION, settled.value.document["sessions"], "session_id"),
                )
                for record in records
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            "auxiliary_writes": tuple(rows),
            "expected_project_commit": 0,
            "expected_root_digest": str(
                self.store.read_metadata()["current_root_digest"]
            ),
            "expected_canonical_authority_digest": str(
                self.store.read_metadata()["canonical_authority_digest"]
            ),
        }
        _issue_revision_command_authority(
            family=RevisionCommandFamily.ATTEMPT,
            source=transition,
            **envelope,
        )

        forged_lifecycle = list(rows)
        values = deep_thaw(forged_lifecycle[1].values)
        values["observed_lifecycle"] = "unknown"
        forged_lifecycle[1] = AuxiliaryWrite(
            AuxiliaryTable.ATTEMPT_REFERENCE, values
        )
        with self.assertRaisesRegex(ValueError, "exact typed-source projection"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.ATTEMPT,
                source=transition,
                **{**envelope, "auxiliary_writes": tuple(forged_lifecycle)},
            )

        forged_settlement = list(rows)
        values = deep_thaw(forged_settlement[-1].values)
        values["release_conversion_json"]["outcome"] = "failed"
        forged_settlement[-1] = AuxiliaryWrite(
            AuxiliaryTable.SESSION_SETTLEMENT, values
        )
        with self.assertRaisesRegex(ValueError, "exact typed-source projection"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.ATTEMPT,
                source=transition,
                **{**envelope, "auxiliary_writes": tuple(forged_settlement)},
            )

    def test_raw_attempt_ingress_then_sealed_settlement_requires_exact_source_and_reuses_rows(
        self,
    ) -> None:
        mission_result = validate_mission_bundle(mission_bundle_document())
        self.assertTrue(mission_result.ok, mission_result.failure)
        mission = mission_result.value
        assert mission is not None
        lease = self._claim()
        topology_command_id = "command.attempt-replay.topology"
        self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=mission,
            lease=lease,
            command_id=topology_command_id,
            actor="coordinator",
            command_kind="persist_validated_inactive_topology",
            request={"bundle_digest": mission.digest_sha256},
            writes=self._mission_projection_writes(
                mission,
                expected_revision=None,
            ),
            auxiliary_writes=tuple(
                AuxiliaryWrite(
                    AuxiliaryTable.RESERVATION,
                    {
                        "reservation_id": reservation["reservation_id"],
                        "mission_id": mission.document["missions"][0]["mission_id"],
                        "mission_revision": mission.document["missions"][0]["revision"],
                        "session_id": reservation["session_id"],
                        "ceiling_json": {
                            "resource_kind": reservation["resource_kind"],
                            "amount": reservation["amount"],
                        },
                        "lifecycle": reservation["status"],
                        "command_id": topology_command_id,
                    },
                )
                for reservation in mission.document["reservations"]
            ),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )

        intent_result = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        )
        self.assertTrue(intent_result.ok, intent_result.failure)
        intent = intent_result.value
        assert intent is not None
        attempt_result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(attempt_result.ok, attempt_result.failure)
        attempt = attempt_result.value
        assert attempt is not None

        def attempt_rows(source: object, command_id: str) -> tuple[AuxiliaryWrite, ...]:
            return tuple(
                AuxiliaryWrite(table, values)
                for (table, _identity), values in _attempt_auxiliary_projection(
                    source,
                    command_id=command_id,
                ).items()
            )

        ingress_command_id = "command.attempt-replay.ingress"
        self._apply_authorized(
            family=RevisionCommandFamily.ATTEMPT,
            source=(intent, attempt),
            lease=lease,
            command_id=ingress_command_id,
            actor="coordinator",
            command_kind="persist_inactive_attempt_result",
            request={"intent": intent.digest_sha256, "result": attempt.digest_sha256},
            writes=(),
            auxiliary_writes=attempt_rows((intent, attempt), ingress_command_id),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )

        bound = append_workstation_attempt_reference(mission, intent, attempt)
        self.assertTrue(bound.ok, bound.failure)
        reservation_ids = tuple(
            reservation["reservation_id"]
            for reservation in bound.value.document["reservations"]
        )
        settled = settle_session_once(
            bound.value,
            intent,
            attempt,
            settlement_id="settlement.attempt-replay",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(settled.ok, settled.failure)
        transition_result = issue_attempt_settlement_transition(
            mission,
            settled.value,
            intent,
            attempt,
            settlement_id="settlement.attempt-replay",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(transition_result.ok, transition_result.failure)
        transition = transition_result.value
        assert transition is not None
        settlement_command_id = "command.attempt-replay.settlement"
        settlement_envelope = {
            "command_id": settlement_command_id,
            "actor": "coordinator",
            "command_kind": "attempt_state_transition",
            "request": {
                "intent": intent.digest_sha256,
                "result": attempt.digest_sha256,
            },
            "writes": tuple(
                RevisionWrite(
                    TypedWorkspaceId(kind, str(record[identity_key])),
                    record,
                    expected_revision=1,
                )
                for kind, collection, identity_key in (
                    (IdentityKind.MISSION, "missions", "mission_id"),
                    (IdentityKind.SESSION, "sessions", "session_id"),
                )
                for record in settled.value.document[collection]
            ),
            "auxiliary_writes": attempt_rows(
                transition,
                settlement_command_id,
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        }

        forged_document = deep_thaw(mission.document)
        forged_authorization = next(
            authorization
            for authorization in forged_document["authorizations"]
            if authorization["authorization_id"]
            == forged_document["effective_authorization_id"]
        )
        forged_authorization["resource_ceilings"]["memory_mb"] += 1
        forged_mission_result = validate_mission_bundle(forged_document)
        self.assertTrue(forged_mission_result.ok, forged_mission_result.failure)
        forged_mission = forged_mission_result.value
        assert forged_mission is not None
        for collection in (
            "missions",
            "branches",
            "strategies",
            "contexts",
            "sessions",
            "candidates",
        ):
            self.assertEqual(
                forged_mission.document[collection],
                mission.document[collection],
            )
        forged_bound = append_workstation_attempt_reference(
            forged_mission,
            intent,
            attempt,
        )
        self.assertTrue(forged_bound.ok, forged_bound.failure)
        forged_settled = settle_session_once(
            forged_bound.value,
            intent,
            attempt,
            settlement_id="settlement.attempt-replay",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(forged_settled.ok, forged_settled.failure)
        forged_transition_result = issue_attempt_settlement_transition(
            forged_mission,
            forged_settled.value,
            intent,
            attempt,
            settlement_id="settlement.attempt-replay",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(
            forged_transition_result.ok,
            forged_transition_result.failure,
        )
        with self.assertRaisesRegex(
            StaleCommandError,
            "exact current store snapshot",
        ):
            self._apply_authorized(
                family=RevisionCommandFamily.ATTEMPT,
                source=forged_transition_result.value,
                lease=lease,
                **settlement_envelope,
            )
        self.assertEqual(self.store.read_metadata()["current_project_commit"], 2)

        reservation_id = reservation_ids[0]
        connection = sqlite3.connect(self.paths.database)
        try:
            original_ceiling = connection.execute(
                "SELECT ceiling_json FROM reservation WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()[0]
            changed_ceiling = {
                **loads_strict_json_object(str(original_ceiling)),
                "amount": (
                    loads_strict_json_object(str(original_ceiling))["amount"] + 1
                ),
            }
            connection.execute(
                "UPDATE reservation SET ceiling_json = ? WHERE reservation_id = ?",
                (
                    canonical_json_bytes(changed_ceiling).decode("utf-8"),
                    reservation_id,
                ),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(
            StaleCommandError,
            "durable Reservation state",
        ):
            self._apply_authorized(
                family=RevisionCommandFamily.ATTEMPT,
                source=transition,
                lease=lease,
                **settlement_envelope,
            )
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE reservation SET ceiling_json = ? WHERE reservation_id = ?",
                (original_ceiling, reservation_id),
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(self.store.read_metadata()["current_project_commit"], 2)

        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE outbox_intent SET envelope_digest = ? WHERE intent_id = ?",
                ("f" * 64, intent.document["intent_id"]),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(
            StaleCommandError,
            "immutable outbox_intent columns: envelope_digest",
        ):
            self._apply_authorized(
                family=RevisionCommandFamily.ATTEMPT,
                source=transition,
                lease=lease,
                **settlement_envelope,
            )
        self.assertEqual(self.store.read_metadata()["current_project_commit"], 2)

        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE outbox_intent SET envelope_digest = ? WHERE intent_id = ?",
                (intent.digest_sha256, intent.document["intent_id"]),
            )
            connection.commit()
        finally:
            connection.close()
        outcome = self._apply_authorized(
            family=RevisionCommandFamily.ATTEMPT,
            source=transition,
            lease=lease,
            **settlement_envelope,
        )
        self.assertEqual(outcome.project_commit, 3)
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM outbox_intent").fetchone()[0],
                1,
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM inbox_receipt").fetchone()[0],
                1,
            )
            attempt_row = connection.execute(
                "SELECT * FROM attempt_reference WHERE attempt_id = ?",
                (attempt.document["attempt_id"],),
            ).fetchone()
            self.assertEqual(
                attempt_row["settlement_state"],
                attempt.document["settlement_state"],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM session_settlement").fetchone()[0],
                1,
            )
        self.store.verify_integrity()

    def test_attempt_settlement_projects_only_its_session_reservation_vector(self) -> None:
        document = mission_bundle_document()
        effective = next(
            item
            for item in document["authorizations"]
            if item["authorization_id"] == document["effective_authorization_id"]
        )
        effective["resource_ceilings"]["session_count"] = 2
        second_session = deep_thaw(document["sessions"][0])
        second_session["session_id"] = "session.2"
        second_session["context_id"] = "context.2"
        second_session["planned_session_digest"] = session_plan_digest(second_session)
        second_context = deep_thaw(document["contexts"][0])
        second_context["context_id"] = "context.2"
        second_context["planned_session_digest"] = second_session[
            "planned_session_digest"
        ]
        document["sessions"].append(second_session)
        document["contexts"].append(second_context)
        first_reservations = tuple(deep_thaw(document["reservations"]))
        document["reservations"].extend(
            {
                **reservation,
                "reservation_id": f"{reservation['reservation_id']}.session-2",
                "session_id": "session.2",
            }
            for reservation in first_reservations
        )

        before = validate_mission_bundle(document)
        self.assertTrue(before.ok, before.failure)
        intent_result = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        )
        self.assertTrue(intent_result.ok, intent_result.failure)
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent_result.value
        )
        self.assertTrue(result.ok, result.failure)
        bound = append_workstation_attempt_reference(
            before.value, intent_result.value, result.value
        )
        self.assertTrue(bound.ok, bound.failure)
        target_ids = tuple(
            item["reservation_id"]
            for item in bound.value.document["reservations"]
            if item["session_id"] == intent_result.value.document["session_id"]
        )
        settled = settle_session_once(
            bound.value,
            intent_result.value,
            result.value,
            settlement_id="settlement.multi-session",
            reservation_ids=target_ids,
        )
        self.assertTrue(settled.ok, settled.failure)
        issued = issue_attempt_settlement_transition(
            before.value,
            settled.value,
            intent_result.value,
            result.value,
            settlement_id="settlement.multi-session",
            reservation_ids=target_ids,
        )
        self.assertTrue(issued.ok, issued.failure)

        projected = _attempt_auxiliary_projection(
            issued.value, command_id="command.multi-session-settlement"
        )
        reservation_rows = {
            identity: values
            for (table, identity), values in projected.items()
            if table is AuxiliaryTable.RESERVATION
        }
        self.assertEqual(set(reservation_rows), set(target_ids))
        self.assertTrue(
            all(values["session_id"] == "session.1" for values in reservation_rows.values())
        )
        self.assertTrue(
            all(
                item["status"] == "reserved" and item["attempt_id"] is None
                for item in issued.value.after_mission.document["reservations"]
                if item["session_id"] == "session.2"
            )
        )

    def test_commit_return_crash_is_durable_and_exactly_replayable(self) -> None:
        lease = self._claim()
        with patch.object(self.store, "_after_commit", side_effect=ConnectionError("lost reply")):
            with self.assertRaisesRegex(ConnectionError, "lost reply"):
                self._write(lease, command_id="cmd-lost-reply")
        self.assertEqual(self.store.verify_integrity().current_project_commit, 1)
        replay = self._write(lease, command_id="cmd-lost-reply")
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.project_commit, 1)

    def test_sustained_snapshot_readers_bound_wal_and_verified_backup_is_standalone(self) -> None:
        lease = self._claim()
        readers = [open_snapshot_connection(self.paths.database) for _ in range(3)]
        try:
            for reader in readers:
                reader.execute("BEGIN")
                reader.execute("SELECT current_project_commit FROM workspace_metadata").fetchone()
            for index in range(12):
                self._write(
                    lease,
                    command_id=f"cmd-wal-{index}",
                    object_id=TypedWorkspaceId(IdentityKind.CANDIDATE, f"C-wal-{index}"),
                    expected_revision=index if index else None,
                )
            checkpoint = self.store.checkpoint_wal(mode="PASSIVE", **self._preconditions())
            self.assertEqual(len(checkpoint), 3)
            self.assertLess(checkpoint[1], 10_000)
        finally:
            for reader in readers:
                if reader.in_transaction:
                    reader.execute("ROLLBACK")
                reader.close()
        self.store.checkpoint_wal(mode="TRUNCATE", **self._preconditions())
        self.store.release_writer(lease, lifecycle="quiesced", **self._preconditions())
        target = Path(self.temporary.name) / "standalone-backup.sqlite3"
        report = self.store.export_verified_backup(target)
        self.assertEqual(report.backup_sha256, hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertEqual(report.writer_epoch_high_watermark, lease.epoch)
        self.assertFalse(target.with_name(target.name + "-wal").exists())
        self.assertFalse(target.with_name(target.name + "-shm").exists())

    def test_postvalidation_reparse_probe_blocks_mutation_before_commit(self) -> None:
        metadata = self.store.read_metadata()
        with patch(
            "research_core.workspace_paths._is_reparse_point",
            side_effect=lambda value: Path(value) == self.paths.staging,
        ):
            with self.assertRaisesRegex(Exception, "plain directory"):
                self.store.claim_writer(
                    owner="blocked",
                    creation_basis="probe",
                    expected_project_commit=int(metadata["current_project_commit"]),
                    expected_root_digest=str(metadata["current_root_digest"]),
                    expected_canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )
        self.assertIsNone(self.store.read_metadata()["current_writer_epoch"])


if __name__ == "__main__":
    unittest.main()
