from __future__ import annotations

import copy
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.attempt_contract import (  # noqa: E402
    validate_inactive_attempt_admission,
)
from research_core.evidence_store import (  # noqa: E402
    ResolutionRequirementSatisfactionScope,
    ResolutionRequirementScope,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_model import (  # noqa: E402
    MissionBundle,
    MissionTransitionKind,
    apply_atomic_session_creation,
    issue_mission_state_transition,
    validate_atomic_session_creation,
    validate_mission_bundle,
)
from research_core.operator_views import (  # noqa: E402
    ProofStatusBinding,
    RHProofStatus,
    SourceRevisionBinding,
    build_task_presentation_from_research_control_snapshot,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    derive_research_control_recovery_readback,
)
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
)
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    RevisionCommandFamily,
    RevisionWrite,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _PreparedAuxiliary,
    _issue_revision_command_authority,
    _research_control_relation_records,
    _select_research_control_mission,
    _validate_resolution_relation_endpoints,
    validate_atomic_session_creation_against_research_control,
)
from research_core_test_support import (  # noqa: E402
    mission_runtime_bootstrap_document,
    mission_support_bundle_document,
    refresh_pair,
)


def _mission_projection_writes(bundle: MissionBundle) -> tuple[RevisionWrite, ...]:
    records = (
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
            record,
            expected_revision=None,
            authorization={"basis": "p11-d-focused-fixture"},
        )
        for collection, kind, identity_key in records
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
                "reservation_id": reservation["reservation_id"],
                "mission_id": sessions[str(reservation["session_id"])]["mission_id"],
                "mission_revision": sessions[str(reservation["session_id"])][
                    "mission_revision"
                ],
                "session_id": reservation["session_id"],
                "ceiling_json": {
                    "resource_kind": reservation["resource_kind"],
                    "amount": reservation["amount"],
                },
                "lifecycle": reservation["status"],
                "command_id": command_id,
            },
        )
        for reservation in bundle.document["reservations"]
    )


class PreCard11ControlConsumerTests(unittest.TestCase):
    def _seed(
        self,
        document: dict,
    ) -> tuple[WorkspaceStore, object, MissionBundle]:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = WorkspaceStore.initialize(
            WorkspacePaths.from_root(Path(temporary.name) / "workspace"),
            project_id="project.rh",
            canonical_authority={
                "source_class": "synthetic_fixture",
                "canonical_state_sha256": "a" * 64,
                "canonical_schema_version": 2,
            },
            actor="p11-d-fixture",
        )
        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        bundle = validated.value
        assert bundle is not None
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner="p11-d-coordinator",
            creation_basis="focused-fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = store.read_metadata()
        command_id = "command:p11-d-initial-topology"
        envelope = {
            "command_id": command_id,
            "actor": "p11-d-coordinator",
            "command_kind": "persist_validated_inactive_topology",
            "request": {"bundle_digest": bundle.digest_sha256},
            "writes": _mission_projection_writes(bundle),
            "result": {"accepted": True, "canonical_effect": "none"},
            "auxiliary_writes": _reservation_writes(
                bundle,
                command_id=command_id,
            ),
            "authorization": {"scope": "focused-fixture"},
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.MISSION,
            source=bundle,
            project_id=store.project_id,
            root_identity=store.paths.root_identity,
            **envelope,
        )
        store.apply_revision_command(
            lease=lease,
            command_authority=authority,
            **envelope,
        )
        return store, lease, bundle

    @staticmethod
    def _planned_creation(document: dict) -> dict:
        session = copy.deepcopy(document["sessions"][0])
        context = copy.deepcopy(document["contexts"][0])
        session.update(
            {
                "session_id": "session.2",
                "context_id": "context.2",
                "lifecycle": "planned",
                "attempt_refs": [],
            }
        )
        context["context_id"] = "context.2"
        refresh_pair(session, context)
        return {
            "context": context,
            "session": session,
            "reservations": [
                {
                    "reservation_id": "reservation.session.2.vcpu",
                    "session_id": "session.2",
                    "resource_kind": "vcpu",
                    "amount": 1,
                    "status": "reserved",
                    "attempt_id": None,
                }
            ],
        }

    def test_store_operator_attempt_and_recovery_share_one_projection(self) -> None:
        store, _lease, bundle = self._seed(mission_runtime_bootstrap_document())
        snapshot = store.read_research_control_snapshot()
        snapshot.verify_issued()
        projection_sha256 = snapshot.projection.digest_sha256
        self.assertIn(
            "adapter_not_active",
            snapshot.projection.payload["zero_launch_reasons"],
        )

        source = SourceRevisionBinding(
            project_id=snapshot.project_id,
            project_commit=snapshot.project_commit,
            writer_epoch=int(snapshot.current_writer_epoch or 0),
            root_digest=snapshot.root_digest,
            canonical_authority_digest=snapshot.canonical_authority_digest,
        )
        proof = ProofStatusBinding(
            RHProofStatus.INCOMPLETE,
            snapshot.canonical_authority_digest,
        )
        packet = build_task_presentation_from_research_control_snapshot(
            snapshot=snapshot,
            source_revisions=source,
            generated_at="2026-08-06T12:00:00Z",
            proof_status=proof,
        )
        repeated = build_task_presentation_from_research_control_snapshot(
            snapshot=snapshot,
            source_revisions=source,
            generated_at="2026-08-06T12:00:00Z",
            proof_status=proof,
        )
        self.assertEqual(packet.to_mapping(), repeated.to_mapping())
        self.assertEqual(
            packet.views[0].payload["research_control_projection_sha256"],
            projection_sha256,
        )

        admission = validate_inactive_attempt_admission(
            session_id="session.1",
            mission_bundle=bundle,
            control_snapshot=snapshot,
        )
        self.assertTrue(admission.ok, admission.failure)
        self.assertEqual(
            admission.value.research_control_projection_sha256,
            projection_sha256,
        )
        self.assertFalse(admission.value.dispatch_authorized)

        recovery = derive_research_control_recovery_readback(snapshot)
        recovery.verify_issued()
        self.assertEqual(
            recovery.research_control_projection_sha256,
            projection_sha256,
        )
        self.assertFalse(recovery.mission_auto_resume)
        self.assertFalse(recovery.dispatch_authorized)

        forged = replace(snapshot, mission_bundle_sha256="b" * 64)
        with self.assertRaises(WorkspaceIntegrityError):
            build_task_presentation_from_research_control_snapshot(
                snapshot=forged,
                source_revisions=source,
                generated_at="2026-08-06T12:00:00Z",
                proof_status=proof,
            )

    def test_mission_support_is_admitted_without_branch_ownership(self) -> None:
        store, _lease, bundle = self._seed(mission_support_bundle_document())
        snapshot = store.read_research_control_snapshot()
        admission = validate_inactive_attempt_admission(
            session_id="session.1",
            mission_bundle=bundle,
            control_snapshot=snapshot,
        )
        self.assertTrue(admission.ok, admission.failure)
        self.assertEqual(admission.value.topology, "mission_support")
        self.assertEqual(admission.value.session_function, "source_work")

    def test_v3_atomic_transition_requires_exact_store_control_binding(self) -> None:
        document = mission_runtime_bootstrap_document()
        for authorization in document["authorizations"]:
            authorization["resource_ceilings"]["session_count"] = 3
        store, _lease, before = self._seed(document)
        snapshot = store.read_research_control_snapshot()
        payload = self._planned_creation(document)

        admitted = validate_atomic_session_creation_against_research_control(
            payload,
            existing=before,
            control_snapshot=snapshot,
        )
        self.assertTrue(admitted.ok, admitted.failure)
        admitted.value.verify_issued()
        after = apply_atomic_session_creation(before, admitted.value.creation)
        self.assertTrue(after.ok, after.failure)

        with self.assertRaises(TypeError):
            replace(
                admitted.value.creation,
                _research_control_snapshot={
                    "caller_authored": "resource accounting is not authority"
                },
            )

        forged_usage = copy.deepcopy(
            snapshot.to_mapping()["current_authorization_resource_usage"]
        )
        authorization_id = document["authorizations"][0]["authorization_id"]
        forged_usage[authorization_id]["disk_mb"] += 1
        forged_snapshot = replace(
            snapshot,
            current_authorization_resource_usage=forged_usage,
        )
        forged_admission = (
            validate_atomic_session_creation_against_research_control(
                payload,
                existing=before,
                control_snapshot=forged_snapshot,
            )
        )
        self.assertFalse(forged_admission.ok)
        self.assertEqual(
            forged_admission.failure.code,
            "research_control_binding_invalid",
        )

        stale_replay = validate_atomic_session_creation_against_research_control(
            payload,
            existing=after.value,
            control_snapshot=snapshot,
        )
        self.assertFalse(stale_replay.ok)
        self.assertEqual(
            stale_replay.failure.code,
            "research_control_binding_stale",
        )

        ordinary = validate_atomic_session_creation(payload, existing=before)
        self.assertTrue(ordinary.ok, ordinary.failure)
        pure_after = apply_atomic_session_creation(before, ordinary.value)
        self.assertTrue(pure_after.ok, pure_after.failure)
        self.assertEqual(pure_after.value.digest_sha256, after.value.digest_sha256)

        unbound = issue_mission_state_transition(
            before,
            after.value,
            transition_kind=MissionTransitionKind.CREATE_PLANNED_SESSION,
            parameters={"creation": payload},
        )
        self.assertFalse(unbound.ok)
        self.assertEqual(unbound.failure.code, "mission_contract_invalid")

        issued = issue_mission_state_transition(
            before,
            after.value,
            transition_kind=MissionTransitionKind.CREATE_PLANNED_SESSION,
            parameters={
                "creation": payload,
                "research_control_snapshot_sha256": snapshot.digest_sha256,
                "research_control_projection_sha256": (
                    snapshot.projection.digest_sha256
                ),
            },
            research_control_snapshot=snapshot,
        )
        self.assertTrue(issued.ok, issued.failure)
        issued.value.verify_issued()
        self.assertEqual(
            issued.value.parameters["research_control_projection_sha256"],
            snapshot.projection.digest_sha256,
        )

        wrong_digest = issue_mission_state_transition(
            before,
            after.value,
            transition_kind=MissionTransitionKind.CREATE_PLANNED_SESSION,
            parameters={
                "creation": payload,
                "research_control_snapshot_sha256": snapshot.digest_sha256,
                "research_control_projection_sha256": "f" * 64,
            },
            research_control_snapshot=snapshot,
        )
        self.assertFalse(wrong_digest.ok)
        self.assertEqual(wrong_digest.failure.code, "mission_transition_invalid")

    def test_canonical_rebind_marks_context_stale(self) -> None:
        document = mission_runtime_bootstrap_document()
        for record in (document["sessions"][0], document["contexts"][0]):
            record["canonical_baseline_sha256"] = "b" * 64
        refresh_pair(document["sessions"][0], document["contexts"][0])
        store, _lease, _bundle = self._seed(document)
        snapshot = store.read_research_control_snapshot()
        self.assertEqual(
            snapshot.projection.payload["context_freshness"][0]["status"],
            "stale",
        )
        self.assertIn(
            "head_advanced:canonical_baseline_sha256",
            snapshot.projection.payload["context_freshness"][0]["reasons"],
        )

    def test_ambiguous_missions_and_unrelated_requirements_fail_closed(self) -> None:
        with self.assertRaises(WorkspaceIntegrityError):
            _select_research_control_mission(
                {"missions": [{"effective": False}, {"effective": False}]}
            )

        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        connection.execute(
            "CREATE TABLE evidence_relation("
            "relation_id TEXT, source_evidence_id TEXT, source_revision INTEGER, "
            "target_evidence_id TEXT, target_revision INTEGER, relation_kind TEXT, "
            "scope_json TEXT)"
        )
        for relation_id, session_id in (
            ("requirement.current", "session.1"),
            ("requirement.unrelated", "session.other"),
        ):
            scope = ResolutionRequirementScope(
                session_id=session_id,
                requirement_kind="review",
                authored_trigger_basis={"reason": relation_id},
                subject_scope={"object": relation_id},
            )
            connection.execute(
                "INSERT INTO evidence_relation VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    relation_id,
                    f"evidence.source.{relation_id}",
                    1,
                    f"evidence.target.{relation_id}",
                    1,
                    "resolution_requirement",
                    canonical_json_bytes(scope.to_payload()).decode("utf-8"),
                ),
            )
            satisfaction = ResolutionRequirementSatisfactionScope(
                requirement_relation_id=relation_id
            )
            connection.execute(
                "INSERT INTO evidence_relation VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"satisfaction.{relation_id}",
                    f"evidence.consumer.{relation_id}",
                    1,
                    f"evidence.target.{relation_id}",
                    1,
                    "consumer_use",
                    canonical_json_bytes(satisfaction.to_payload()).decode("utf-8"),
                ),
            )
        requirements, satisfactions = _research_control_relation_records(
            connection,
            session_ids={"session.1"},
        )
        self.assertEqual(
            [item["requirement_id"] for item in requirements],
            ["requirement.current"],
        )
        self.assertEqual(
            [item["requirement_id"] for item in satisfactions],
            ["requirement.current"],
        )
        self.assertEqual(
            satisfactions[0]["target_evidence_ref"],
            "evidence.target.requirement.current@1",
        )
        self.assertEqual(
            satisfactions[0]["satisfaction_scope"]["requirement_relation_id"],
            "requirement.current",
        )

    @staticmethod
    def _relation_connection() -> sqlite3.Connection:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(
            "CREATE TABLE evidence_item_revision("
            "evidence_id TEXT, revision INTEGER, subtype TEXT, subject_json TEXT);"
            "CREATE TABLE evidence_relation("
            "relation_id TEXT, source_evidence_id TEXT, source_revision INTEGER, "
            "target_evidence_id TEXT, target_revision INTEGER, relation_kind TEXT, "
            "scope_json TEXT);"
            "CREATE TABLE session_settlement(session_id TEXT);"
        )
        return connection

    @staticmethod
    def _prepared_evidence(
        evidence_id: str,
        subtype: str,
        subject: dict[str, str],
    ) -> _PreparedAuxiliary:
        return _PreparedAuxiliary(
            table=AuxiliaryTable.EVIDENCE_ITEM_REVISION,
            values={
                "evidence_id": evidence_id,
                "revision": 1,
                "subtype": subtype,
                "subject_json": canonical_json_bytes(subject).decode("utf-8"),
            },
            row_digest="a" * 64,
        )

    @staticmethod
    def _prepared_relation(
        *,
        relation_id: str,
        source_id: str,
        target_id: str,
        relation_kind: str,
        scope: dict,
    ) -> _PreparedAuxiliary:
        return _PreparedAuxiliary(
            table=AuxiliaryTable.EVIDENCE_RELATION,
            values={
                "relation_id": relation_id,
                "source_evidence_id": source_id,
                "source_revision": 1,
                "target_evidence_id": target_id,
                "target_revision": 1,
                "relation_kind": relation_kind,
                "scope_json": canonical_json_bytes(scope).decode("utf-8"),
            },
            row_digest="b" * 64,
        )

    def test_writer_validates_requirement_endpoint_roles_and_settlement(self) -> None:
        connection = self._relation_connection()
        self.addCleanup(connection.close)
        connection.execute(
            "INSERT INTO session_settlement(session_id) VALUES (?)",
            ("session.1",),
        )
        scope = ResolutionRequirementScope(
            session_id="session.1",
            requirement_kind="review",
            authored_trigger_basis={"trigger": "counterexample"},
            subject_scope={"candidate_id": "candidate.1"},
        ).to_payload()
        valid = (
            self._prepared_evidence(
                "evidence.output",
                "session_output",
                {"session_id": "session.1"},
            ),
            self._prepared_evidence(
                "evidence.requirement",
                "resolution_requirement",
                {
                    "relation_id": "requirement.1",
                    "session_id": "session.1",
                    "requirement_kind": "review",
                },
            ),
            self._prepared_relation(
                relation_id="requirement.1",
                source_id="evidence.output",
                target_id="evidence.requirement",
                relation_kind="resolution_requirement",
                scope=scope,
            ),
        )
        _validate_resolution_relation_endpoints(connection, valid)

        wrong_source = list(valid)
        wrong_source[0] = self._prepared_evidence(
            "evidence.output",
            "derivation",
            {"session_id": "session.1"},
        )
        with self.assertRaisesRegex(ValueError, "exact Session output"):
            _validate_resolution_relation_endpoints(connection, wrong_source)

        wrong_target = list(valid)
        wrong_target[1] = self._prepared_evidence(
            "evidence.requirement",
            "resolution_requirement",
            {
                "relation_id": "requirement.other",
                "session_id": "session.1",
                "requirement_kind": "review",
            },
        )
        with self.assertRaisesRegex(ValueError, "target Evidence subject"):
            _validate_resolution_relation_endpoints(connection, wrong_target)

        self_target = list(valid)
        self_target[2] = self._prepared_relation(
            relation_id="requirement.1",
            source_id="evidence.output",
            target_id="evidence.output",
            relation_kind="resolution_requirement",
            scope=scope,
        )
        with self.assertRaisesRegex(ValueError, "must be distinct"):
            _validate_resolution_relation_endpoints(connection, self_target)

        connection.execute("DELETE FROM session_settlement")
        with self.assertRaisesRegex(Exception, "no persisted settlement"):
            _validate_resolution_relation_endpoints(connection, valid)

    def test_writer_requires_later_distinct_resolution_consumer(self) -> None:
        connection = self._relation_connection()
        self.addCleanup(connection.close)
        connection.execute(
            "INSERT INTO session_settlement(session_id) VALUES (?)",
            ("session.1",),
        )
        requirement_scope = ResolutionRequirementScope(
            session_id="session.1",
            requirement_kind="review",
            authored_trigger_basis={"trigger": "counterexample"},
            subject_scope={"candidate_id": "candidate.1"},
        ).to_payload()
        for evidence_id, subtype, subject in (
            (
                "evidence.output",
                "session_output",
                {"session_id": "session.1"},
            ),
            (
                "evidence.requirement",
                "resolution_requirement",
                {
                    "relation_id": "requirement.1",
                    "session_id": "session.1",
                    "requirement_kind": "review",
                },
            ),
        ):
            connection.execute(
                "INSERT INTO evidence_item_revision VALUES (?, 1, ?, ?)",
                (
                    evidence_id,
                    subtype,
                    canonical_json_bytes(subject).decode("utf-8"),
                ),
            )
        connection.execute(
            "INSERT INTO evidence_relation VALUES (?, ?, 1, ?, 1, ?, ?)",
            (
                "requirement.1",
                "evidence.output",
                "evidence.requirement",
                "resolution_requirement",
                canonical_json_bytes(requirement_scope).decode("utf-8"),
            ),
        )
        satisfaction_scope = ResolutionRequirementSatisfactionScope(
            requirement_relation_id="requirement.1"
        ).to_payload()
        resolver = self._prepared_evidence(
            "evidence.resolver",
            "independent_review",
            {"candidate_id": "candidate.1"},
        )
        valid = (
            resolver,
            self._prepared_relation(
                relation_id="satisfaction.1",
                source_id="evidence.resolver",
                target_id="evidence.requirement",
                relation_kind="consumer_use",
                scope=satisfaction_scope,
            ),
        )
        _validate_resolution_relation_endpoints(connection, valid)

        for forbidden_source in ("evidence.output", "evidence.requirement"):
            with self.subTest(forbidden_source=forbidden_source):
                forbidden = (
                    self._prepared_relation(
                        relation_id=f"satisfaction.{forbidden_source}",
                        source_id=forbidden_source,
                        target_id="evidence.requirement",
                        relation_kind="consumer_use",
                        scope=satisfaction_scope,
                    ),
                )
                with self.assertRaisesRegex(ValueError, "resolver must differ"):
                    _validate_resolution_relation_endpoints(connection, forbidden)

        wrong_target = (
            resolver,
            self._prepared_relation(
                relation_id="satisfaction.wrong-target",
                source_id="evidence.resolver",
                target_id="evidence.output",
                relation_kind="consumer_use",
                scope=satisfaction_scope,
            ),
        )
        with self.assertRaisesRegex(ValueError, "exact requirement Evidence"):
            _validate_resolution_relation_endpoints(connection, wrong_target)

        same_commit = (
            self._prepared_evidence(
                "evidence.output.same",
                "session_output",
                {"session_id": "session.1"},
            ),
            self._prepared_evidence(
                "evidence.requirement.same",
                "resolution_requirement",
                {
                    "relation_id": "requirement.same",
                    "session_id": "session.1",
                    "requirement_kind": "review",
                },
            ),
            self._prepared_relation(
                relation_id="requirement.same",
                source_id="evidence.output.same",
                target_id="evidence.requirement.same",
                relation_kind="resolution_requirement",
                scope=requirement_scope,
            ),
            self._prepared_relation(
                relation_id="satisfaction.same",
                source_id="evidence.resolver",
                target_id="evidence.requirement.same",
                relation_kind="consumer_use",
                scope=ResolutionRequirementSatisfactionScope(
                    requirement_relation_id="requirement.same"
                ).to_payload(),
            ),
        )
        with self.assertRaisesRegex(Exception, "later commit"):
            _validate_resolution_relation_endpoints(connection, same_commit)

    def test_writer_command_path_invokes_relation_endpoint_validation(self) -> None:
        with patch(
            "research_core.workspace_store._validate_resolution_relation_endpoints",
            wraps=_validate_resolution_relation_endpoints,
        ) as validator:
            self._seed(mission_runtime_bootstrap_document())
        validator.assert_called_once()


if __name__ == "__main__":
    unittest.main()
