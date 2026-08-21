from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptJournal,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    ResearchAttemptAdapter,
)

from research_core.canonical_snapshot import (  # noqa: E402
    CANONICAL_STATE_REPO_PATH,
    load_canonical_snapshot,
)
from research_core.attempt_contract import (  # noqa: E402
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
    loads_strict_json,
    loads_strict_json_object,
)
from research_core.mission_executive import (  # noqa: E402
    commit_executive_epoch,
    prepare_executive_epoch_record,
)
from research_core.mission_model import (  # noqa: E402
    MissionBundle,
    MissionFenceReason,
    MissionStateTransitionCertificate,
    MissionTransitionKind,
    activate_planned_session,
    append_workstation_attempt_reference,
    close_mission,
    fence_mission,
    issue_mission_state_transition,
    session_plan_digest,
    settle_session_once,
    validate_atomic_session_creation,
    validate_mission_bundle,
)
from research_core.mission_runtime import (  # noqa: E402
    BranchWorkSessionRequest,
    plan_and_activate_branch_work_session,
)
from research_core.observability import (  # noqa: E402
    CaptureWorkspaceObserver,
    EventKind,
    MetricKind,
    ObservationEnvironment,
)
from research_core.operator_views import (  # noqa: E402
    ProofStatusBinding,
    RHProofStatus,
    SourceRevisionBinding,
    build_task_presentation_from_control_snapshot,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_projections import project_autonomous_context  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    ACTIVE_BUSY_RETRY_POLICY,
    LEGACY_BOUNDED_BUSY_RETRY_POLICY,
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
    _AUXILIARY_SPECS,
    _PreparedAuxiliary,
    _REVISION_DIGEST_COLUMNS,
    _ValidatedTransitionJournalRow,
    _attempt_auxiliary_projection,
    _issue_revision_command_authority,
    _load_canonical_hold_scope,
    _load_current_mission_bundle_snapshot,
    _row_digest,
    _validated_persisted_closure_authority_at_write,
)
from research_core.workspace_recovery import TakeoverPermit  # noqa: E402
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    CommandKind,
    CommandTarget,
    prepare_alert_bundle,
    safe_alert_presentation,
    validate_operator_command,
)
from research_core_test_support import (  # noqa: E402
    autonomous_loop_compose_store_context,
    autonomous_loop_fake_provider_input_capability,
    current_attempt_reservations,
    current_single_attempt_policy,
    intent_document,
    mission_bundle_document,
    mission_runtime_bootstrap_document,
    operator_command as operator_command_fixture,
    result_document,
    refresh_pair,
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

    def test_persisted_hold_scopes_require_exact_canonical_id_sequences(self) -> None:
        invalid = {
            "empty": [],
            "blank": [""],
            "whitespace": [" "],
            "duplicate": ["scope:a", "scope:a"],
            "unsorted": ["scope:b", "scope:a"],
        }
        for label, scope in invalid.items():
            with self.subTest(label=label):
                with self.assertRaises(WorkspaceIntegrityError):
                    _load_canonical_hold_scope(
                        canonical_json_bytes(scope).decode("utf-8"),
                        label="persisted unresolved hold scope",
                    )

        candidate_scope = {"scope:a"}
        disjoint = _load_canonical_hold_scope(
            canonical_json_bytes(["scope:b"]).decode("utf-8"),
            label="A2 hold scope",
        )
        intersecting = _load_canonical_hold_scope(
            canonical_json_bytes(["scope:a", "scope:b"]).decode("utf-8"),
            label="A2 hold scope",
        )
        self.assertFalse(candidate_scope.intersection(disjoint))
        self.assertEqual(candidate_scope.intersection(intersecting), {"scope:a"})

    def test_canonical_stage_journal_requires_revision_and_exact_row(self) -> None:
        transaction_id = "canonical-txn:" + "a" * 64
        timestamp = "2026-08-09T00:00:00Z"
        spec = _AUXILIARY_SPECS[AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION]
        transaction = {column: None for column in spec.columns}
        transaction.update(
            {
                "transaction_id": transaction_id,
                "decision_id": "decision.fixture",
                "decision_digest": "a" * 64,
                "case_id": "case.fixture",
                "candidate_id": "candidate.fixture",
                "candidate_revision": 1,
                "candidate_digest": "b" * 64,
                "mission_id": "mission.fixture",
                "mission_close_transition_digest": "c" * 64,
                "intent_json": "{}",
                "intent_digest": hashlib.sha256(b"{}").hexdigest(),
                "successor_json": "{}",
                "successor_digest": hashlib.sha256(b"{}").hexdigest(),
                "canonical_pre_digest": "d" * 64,
                "canonical_post_digest": hashlib.sha256(b"{}").hexdigest(),
                "lifecycle": "rebound",
                "receipt_json": "{}",
                "receipt_digest": hashlib.sha256(b"{}").hexdigest(),
                "workspace_rebind_json": "{}",
                "workspace_rebind_digest": hashlib.sha256(b"{}").hexdigest(),
                "canonical_effect": "exact_authorized_delta",
                "created_at": timestamp,
                "updated_at": timestamp,
            }
        )
        auxiliary = [
            {
                "table": AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION.value,
                "primary_key": {"transaction_id": transaction_id},
                "row_digest": _row_digest(
                    AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION.value,
                    transaction,
                ),
            }
        ]
        auxiliary_bytes = canonical_json_bytes(auxiliary)
        before_record = {
            "mission_id": "mission.fixture",
            "revision": 1,
            "lifecycle": "active",
        }
        after_record = {
            "mission_id": "mission.fixture",
            "revision": 1,
            "lifecycle": "closed",
        }
        expected_changed_records = {
            "mission:mission.fixture": (before_record, after_record)
        }
        changed_heads = ["mission:mission.fixture@2"]
        advances_bytes = canonical_json_bytes([])
        authorization_bytes = canonical_json_bytes({})
        journal_body = {
            "sequence_no": 1,
            "project_id": self.store.project_id,
            "project_commit_no": 1,
            "command_id": "command.rebind.fixture",
            "command_kind": "complete_admission_canonical_rebind",
            "request_digest": "e" * 64,
            "actor": "fixture",
            "writer_epoch": 1,
            "changed_heads": changed_heads,
            "auxiliary_writes_digest": hashlib.sha256(auxiliary_bytes).hexdigest(),
            "evidence_head_advances_digest": hashlib.sha256(advances_bytes).hexdigest(),
            "authorization_digest": hashlib.sha256(authorization_bytes).hexdigest(),
            "canonical_effect": "exact_authorized_delta",
            "predecessor_digest": None,
            "created_at": timestamp,
        }
        journal_digest = hashlib.sha256(
            canonical_json_bytes(journal_body)
        ).hexdigest()
        journal = {
            **journal_body,
            "changed_heads_json": canonical_json_bytes(changed_heads).decode("utf-8"),
            "auxiliary_writes_json": auxiliary_bytes.decode("utf-8"),
            "authorization_json": authorization_bytes.decode("utf-8"),
            "evidence_head_advances_json": advances_bytes.decode("utf-8"),
            "digest_sha256": journal_digest,
        }
        commit = {
            "project_id": self.store.project_id,
            "root_digest": "f" * 64,
            "canonical_authority_digest": "0" * 64,
            "transition_head_digest": journal_digest,
            "command_id": "command.rebind.fixture",
        }
        result_document = {
            "result": {
                "accepted": True,
                "stage": "complete_admission_canonical_rebind",
                "canonical_effect": "exact_authorized_delta",
                "mathematical_effect": "none",
                "strategy_effect": "none",
            },
            "project_commit": 1,
            "root_digest": "f" * 64,
            "transition_digest": journal_digest,
            "changed_heads": changed_heads,
            "auxiliary_writes_digest": hashlib.sha256(auxiliary_bytes).hexdigest(),
            "evidence_head_advances_digest": hashlib.sha256(
                advances_bytes
            ).hexdigest(),
            "auxiliary_write_count": 1,
            "canonical_effect": "exact_authorized_delta",
        }
        result_bytes = canonical_json_bytes(result_document)
        result = {
            "request_digest": "e" * 64,
            "writer_epoch": 1,
            "project_commit_no": 1,
            "result_json": result_bytes.decode("utf-8"),
            "result_digest": hashlib.sha256(result_bytes).hexdigest(),
        }

        def revision_row(
            *,
            physical_revision: int,
            payload: dict[str, object],
            predecessor_revision: int | None,
        ) -> dict[str, object]:
            payload_bytes = canonical_json_bytes(payload)
            values = {
                "object_id": "mission.fixture",
                "revision": physical_revision,
                "payload_json": payload_bytes.decode("utf-8"),
                "payload_digest": hashlib.sha256(payload_bytes).hexdigest(),
                "predecessor_revision": predecessor_revision,
                "created_actor": "fixture",
                "created_session_id": None,
                "created_evidence_id": None,
                "authorization_json": "{}",
                "terminal_history_json": "{}",
                "created_at": timestamp,
            }
            return {
                **values,
                "row_digest": _row_digest("mission_revision", values),
            }

        revision_rows = {
            ("mission.fixture", 1): revision_row(
                physical_revision=1,
                payload=before_record,
                predecessor_revision=None,
            ),
            ("mission.fixture", 2): revision_row(
                physical_revision=2,
                payload=after_record,
                predecessor_revision=1,
            ),
        }

        class Rows(list):
            def fetchone(self):
                return self[0] if self else None

        class Connection:
            def execute(self, query, parameters):
                if "FROM transition_journal" in query:
                    return Rows([journal])
                if "FROM mission_revision" in query:
                    row = revision_rows.get(tuple(parameters))
                    return Rows([] if row is None else [row])
                if "FROM project_commit" in query:
                    return Rows([commit])
                if "FROM command_result" in query:
                    return Rows([result])
                raise AssertionError(query)

        connection = Connection()
        issued = self.store._admission_canonical_stage_journal(
            connection,
            row=transaction,
            command_kind="complete_admission_canonical_rebind",
            lifecycle="rebound",
            receipt={},
            rebind={},
            canonical_effect="exact_authorized_delta",
            expected_changed_records=expected_changed_records,
        )
        self.assertEqual(int(issued["project_commit_no"]), 1)

        original_changed_heads_json = journal["changed_heads_json"]
        journal["changed_heads_json"] = canonical_json_bytes(
            ["branch:branch.fixture@2", *changed_heads]
        ).decode("utf-8")
        with self.assertRaisesRegex(WorkspaceIntegrityError, "changed objects"):
            self.store._admission_canonical_stage_journal(
                connection,
                row=transaction,
                command_kind="complete_admission_canonical_rebind",
                lifecycle="rebound",
                receipt={},
                rebind={},
                canonical_effect="exact_authorized_delta",
                expected_changed_records=expected_changed_records,
            )
        journal["changed_heads_json"] = canonical_json_bytes([]).decode("utf-8")
        with self.assertRaisesRegex(WorkspaceIntegrityError, "changed objects"):
            self.store._admission_canonical_stage_journal(
                connection,
                row=transaction,
                command_kind="complete_admission_canonical_rebind",
                lifecycle="rebound",
                receipt={},
                rebind={},
                canonical_effect="exact_authorized_delta",
                expected_changed_records=expected_changed_records,
            )
        journal["changed_heads_json"] = canonical_json_bytes(
            ["mission:mission.fixture@3"]
        ).decode("utf-8")
        with self.assertRaisesRegex(WorkspaceIntegrityError, "does not prove"):
            self.store._admission_canonical_stage_journal(
                connection,
                row=transaction,
                command_kind="complete_admission_canonical_rebind",
                lifecycle="rebound",
                receipt={},
                rebind={},
                canonical_effect="exact_authorized_delta",
                expected_changed_records=expected_changed_records,
            )
        journal["changed_heads_json"] = original_changed_heads_json
        original_revision = revision_rows[("mission.fixture", 2)]
        wrong_predecessor = dict(original_revision)
        wrong_predecessor["predecessor_revision"] = 0
        wrong_predecessor["row_digest"] = _row_digest(
            "mission_revision",
            {
                column: wrong_predecessor[column]
                for column in _REVISION_DIGEST_COLUMNS
            },
        )
        revision_rows[("mission.fixture", 2)] = wrong_predecessor
        with self.assertRaisesRegex(WorkspaceIntegrityError, "does not prove"):
            self.store._admission_canonical_stage_journal(
                connection,
                row=transaction,
                command_kind="complete_admission_canonical_rebind",
                lifecycle="rebound",
                receipt={},
                rebind={},
                canonical_effect="exact_authorized_delta",
                expected_changed_records=expected_changed_records,
            )
        revision_rows[("mission.fixture", 2)] = original_revision
        with self.assertRaises(WorkspaceIntegrityError):
            self.store._admission_canonical_stage_journal(
                connection,
                row=transaction,
                command_kind="complete_admission_canonical_rebind",
                lifecycle="rebound",
                receipt={},
                rebind={},
                canonical_effect="exact_authorized_delta",
                expected_changed_records={},
            )
        changed_close = dict(transaction)
        changed_close["mission_close_transition_digest"] = "1" * 64
        with self.assertRaises(WorkspaceIntegrityError):
            self.store._admission_canonical_stage_journal(
                connection,
                row=changed_close,
                command_kind="complete_admission_canonical_rebind",
                lifecycle="rebound",
                receipt={},
                rebind={},
                canonical_effect="exact_authorized_delta",
                expected_changed_records=expected_changed_records,
            )

    def test_integrity_routes_mutable_canonical_transaction_through_stage_history(
        self,
    ) -> None:
        transaction_id = "canonical-txn:" + "a" * 64
        reference = {
            "table": AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION.value,
            "primary_key": {"transaction_id": transaction_id},
            "row_digest": "b" * 64,
        }

        def journal(command_kind: str, *, references=(reference,)):
            return _ValidatedTransitionJournalRow(
                row={"command_kind": command_kind},  # type: ignore[arg-type]
                changed_heads=(),
                auxiliary_writes=tuple(references),
                evidence_head_advances=(),
            )

        stages = (
            journal("persist_admission_canonical_intent"),
            journal("persist_admission_canonical_receipt"),
            journal("complete_admission_canonical_rebind"),
        )

        class Connection:
            def __init__(self, persisted_ids=(transaction_id,)):
                self.persisted_ids = persisted_ids

            def execute(self, query):
                if "SELECT transaction_id FROM admission_canonical_transaction" in query:
                    return [
                        {"transaction_id": persisted_id}
                        for persisted_id in self.persisted_ids
                    ]
                raise AssertionError(query)

        issued = object()
        for count, lifecycle in enumerate(("pending", "applied", "rebound"), start=1):
            with self.subTest(lifecycle=lifecycle), patch.object(
                self.store,
                "_admission_canonical_transaction_record_from_connection",
                return_value=issued,
            ) as exact_validator:
                validated = self.store._validated_admission_transactions_for_integrity(
                    Connection(),  # type: ignore[arg-type]
                    validated_journals=stages[:count],
                )
                self.assertIs(validated[transaction_id], issued)
                exact_validator.assert_called_once_with(
                    ANY,
                    transaction_id=transaction_id,
                    cas=None,
                    auxiliary_specs=ANY,
                    physical_closure_ids=None,
                )

        with self.assertRaisesRegex(WorkspaceIntegrityError, "ambiguous"):
            self.store._validated_admission_transactions_for_integrity(
                Connection(),  # type: ignore[arg-type]
                validated_journals=(journal("forged-stage-command"),),
            )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "ambiguous"):
            self.store._validated_admission_transactions_for_integrity(
                Connection(),  # type: ignore[arg-type]
                validated_journals=(
                    journal(
                        "persist_admission_canonical_intent",
                        references=(reference, {"table": "blob"}),
                    ),
                ),
            )
        malformed_reference = {
            **reference,
            "primary_key": {"transaction_id": ""},
        }
        with self.assertRaisesRegex(WorkspaceIntegrityError, "identity"):
            self.store._validated_admission_transactions_for_integrity(
                Connection(),  # type: ignore[arg-type]
                validated_journals=(
                    journal(
                        "persist_admission_canonical_intent",
                        references=(malformed_reference,),
                    ),
                ),
            )
        with self.assertRaisesRegex(WorkspaceIntegrityError, "journaled history"):
            self.store._validated_admission_transactions_for_integrity(
                Connection(persisted_ids=()),  # type: ignore[arg-type]
                validated_journals=(stages[0],),
            )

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
        collections = (
            (IdentityKind.MISSION, "missions", "mission_id"),
            (IdentityKind.BRANCH, "branches", "branch_id"),
            (IdentityKind.STRATEGY, "strategies", "strategy_id"),
            (IdentityKind.CONTEXT, "contexts", "context_id"),
            (IdentityKind.SESSION, "sessions", "session_id"),
            (IdentityKind.CANDIDATE, "candidates", "candidate_id"),
        )
        return tuple(
            RevisionWrite(
                TypedWorkspaceId(kind, str(record[identity_key])),
                record,
                expected_revision=expected_revision,
                authorization={"basis": "fixture-only"},
            )
            for kind, collection, identity_key in collections
            for record in bundle.document[collection]
        )

    @staticmethod
    def _alert_bundle_auxiliary_writes(bundle) -> tuple[AuxiliaryWrite, ...]:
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

    def _persist_operator_mission(
        self,
        lease,
        *,
        mission_control_revision: int = 2,
    ) -> MissionBundle:
        document = mission_bundle_document()
        document["project_id"] = self.store.project_id
        for collection in ("authorizations", "missions", "branches", "contexts", "sessions"):
            for record in document[collection]:
                record["project_id"] = self.store.project_id
        document["missions"][0]["control_revision"] = mission_control_revision
        refresh_pair(document["sessions"][0], document["contexts"][0])
        validated = validate_mission_bundle(document)
        if not validated.ok or validated.value is None:
            raise AssertionError(validated.failure)
        bundle = validated.value
        self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=bundle,
            lease=lease,
            command_id="command:operator-mission-topology",
            actor="fixture-author",
            command_kind="persist_validated_inactive_topology",
            request={"bundle_digest": bundle.digest_sha256},
            writes=self._mission_projection_writes(
                bundle,
                expected_revision=None,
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
                        "command_id": "command:operator-mission-topology",
                    },
                )
                for reservation in bundle.document["reservations"]
            ),
            result={"accepted": True, "canonical_effect": "none"},
            authorization={"scope": "operator-capability-fixture"},
            **self._preconditions(),
        )
        return bundle

    def test_store_issued_operator_capability_accepts_authorization_floor_below_head(
        self,
    ) -> None:
        lease = self._claim()
        bundle = self._persist_operator_mission(
            lease,
            mission_control_revision=3,
        )
        target = CommandTarget("mission", "mission.1", 1)
        capability, _ = self._operator_capability(target=target)
        self.assertEqual(capability.state.control_revision, 3)
        self.assertEqual(
            capability.state.current_authorization["control_revision"],
            2,
        )
        self.assertEqual(
            capability.state.mission_revision,
            bundle.document["missions"][0]["revision"],
        )

    def _operator_capability(self, *, target: CommandTarget):
        snapshot = self.store.read_operator_control_snapshot()
        source = SourceRevisionBinding(
            project_id=snapshot.project_id,
            project_commit=snapshot.project_commit,
            writer_epoch=int(snapshot.current_writer_epoch or 0),
            root_digest=snapshot.root_digest,
            canonical_authority_digest=snapshot.canonical_authority_digest,
        )
        presentation = build_task_presentation_from_control_snapshot(
            snapshot=snapshot,
            source_revisions=source,
            generated_at="2026-08-05T08:00:00Z",
            proof_status=ProofStatusBinding(
                RHProofStatus.INCOMPLETE,
                snapshot.canonical_authority_digest,
            ),
        )
        capability = self.store.issue_operator_command_capability(
            control_snapshot=snapshot,
            presentation=presentation,
            mission_id="mission.1",
            target=target,
        )
        return capability, presentation

    def _bound_operator_command(
        self,
        kind: CommandKind,
        *,
        capability,
        command_id: str,
        target: CommandTarget,
        payload=None,
    ):
        state = capability.state
        return operator_command_fixture(
            kind,
            command_id=command_id,
            project_id=state.project_id,
            writer_epoch=state.writer_epoch,
            expected_project_commit=state.project_commit,
            expected_root_digest=state.root_digest,
            canonical_authority_digest=state.canonical_authority_digest,
            mission_id=state.mission_id,
            mission_revision=state.mission_revision,
            authorization_revision=state.authorization_revision,
            control_revision=state.control_revision,
            target=target,
            source_view_digest=capability.source_view_digest,
            **({"payload": payload} if payload is not None else {}),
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

    def test_real_store_boundaries_emit_safe_observations_without_authority_effect(self):
        observer = CaptureWorkspaceObserver()
        self.store = WorkspaceStore.open(
            self.paths,
            observer=observer,
            observation_environment=ObservationEnvironment.CI,
        )
        lease = self._claim()
        outcome = self._write(lease, command_id="cmd-observation-001")
        replay = self._write(lease, command_id="cmd-observation-001")
        with self.assertRaises(CommandConflictError):
            self._write(
                lease,
                command_id="cmd-observation-001",
                actor="conflicting-observer-fixture",
            )
        report = self.store.verify_integrity()
        self.store.checkpoint_wal(mode="PASSIVE", **self._preconditions())
        self.store.export_verified_backup(self.paths.root.parent / "observed-backup.sqlite3")
        self.store.release_writer(
            lease,
            lifecycle="quiesced",
            **self._preconditions(),
        )

        self.assertEqual(outcome.project_commit, report.current_project_commit)
        self.assertTrue(replay.replayed)
        event_kinds = tuple(event.kind for event in observer.events)
        for expected in (
            EventKind.SQLITE_INTEGRITY_CHECKED,
            EventKind.WRITER_EPOCH_CHANGED,
            EventKind.WRITER_LIFECYCLE_CHANGED,
            EventKind.COMMAND_ACCEPTED,
            EventKind.COMMAND_REJECTED,
            EventKind.COMMAND_REPLAYED,
            EventKind.PROJECT_COMMITTED,
            EventKind.CONTEXT_STALENESS_CHANGED,
            EventKind.SQLITE_CHECKPOINTED,
            EventKind.BACKUP_CHANGED,
        ):
            self.assertIn(expected, event_kinds)
        self.assertIn(
            MetricKind.TRANSACTION_LATENCY_SECONDS,
            tuple(sample.kind for sample in observer.metrics),
        )
        self.assertIn(
            MetricKind.TRANSACTION_CONFLICT_TOTAL,
            tuple(sample.kind for sample in observer.metrics),
        )
        self.assertTrue(
            all(
                event.environment is ObservationEnvironment.CI
                for event in observer.events
            )
        )
        self.assertEqual(self.store.read_metadata()["current_project_commit"], 1)

    def test_failing_observer_cannot_break_writer_authority_or_integrity(self):
        class FailingObserver:
            def emit_event(self, event):
                raise RuntimeError("observer unavailable")

            def observe_metric(self, sample):
                raise RuntimeError("observer unavailable")

        self.store = WorkspaceStore.open(self.paths, observer=FailingObserver())
        lease = self._claim()
        outcome = self._write(lease, command_id="cmd-observer-failure-001")
        self.assertEqual(outcome.project_commit, 1)
        self.assertEqual(self.store.verify_integrity().current_project_commit, 1)
        self.store.release_writer(
            lease,
            lifecycle="quiesced",
            **self._preconditions(),
        )

    def test_lost_post_commit_acknowledgement_is_never_observed_as_rejection(self):
        observer = CaptureWorkspaceObserver()
        self.store = WorkspaceStore.open(
            self.paths,
            observer=observer,
            observation_environment=ObservationEnvironment.CI,
        )
        lease = self._claim()
        with patch.object(
            self.store,
            "_after_commit",
            side_effect=ConnectionError("lost reply"),
        ):
            with self.assertRaisesRegex(ConnectionError, "lost reply"):
                self._write(lease, command_id="cmd-observation-lost-ack-001")

        self.assertEqual(self.store.read_metadata()["current_project_commit"], 1)
        outcome_kinds = tuple(
            event.kind
            for event in observer.events
            if event.attributes.get("command_id")
            == "cmd-observation-lost-ack-001"
        )
        self.assertIn(EventKind.COMMAND_ACCEPTED, outcome_kinds)
        self.assertIn(EventKind.PROJECT_COMMITTED, outcome_kinds)
        self.assertNotIn(EventKind.COMMAND_REJECTED, outcome_kinds)

    def test_partial_wal_checkpoint_is_observed_as_busy_not_complete(self):
        observer = CaptureWorkspaceObserver()
        self.store = WorkspaceStore.open(
            self.paths,
            observer=observer,
            observation_environment=ObservationEnvironment.CI,
        )
        lease = self._claim()
        reader = sqlite3.connect(self.paths.database, isolation_level=None)
        try:
            reader.execute("BEGIN")
            reader.execute("SELECT current_project_commit FROM workspace_metadata").fetchone()
            self._write(lease, command_id="cmd-observation-wal-reader-001")
            result = self.store.checkpoint_wal(
                mode="PASSIVE",
                **self._preconditions(),
            )
        finally:
            reader.execute("ROLLBACK")
            reader.close()

        self.assertLess(result[2], result[1])
        checkpoint_events = tuple(
            event
            for event in observer.events
            if event.kind
            in {EventKind.SQLITE_BUSY, EventKind.SQLITE_CHECKPOINTED}
        )
        self.assertEqual(checkpoint_events[-1].kind, EventKind.SQLITE_BUSY)
        self.assertEqual(checkpoint_events[-1].attributes["status"], "partial")
        self.assertNotEqual(checkpoint_events[-1].kind, EventKind.SQLITE_CHECKPOINTED)

    def test_committed_effect_observations_cover_control_owner_families(self):
        observer = CaptureWorkspaceObserver()
        observed = WorkspaceStore.open(
            self.paths,
            observer=observer,
            observation_environment=ObservationEnvironment.CI,
        )
        prepared = (
            _PreparedAuxiliary(
                AuxiliaryTable.CLOSURE_MANIFEST,
                {"closure_id": "closure.1"},
                "a" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.RESERVATION,
                {"reservation_id": "reservation.1", "session_id": "session.1"},
                "b" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.SESSION_SETTLEMENT,
                {"settlement_id": "settlement.1", "session_id": "session.1"},
                "c" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.ATTEMPT_REFERENCE,
                {"attempt_id": "attempt.1"},
                "d" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.INBOX_RECEIPT,
                {"attempt_id": "attempt.1"},
                "e" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.ALERT_EVENT,
                {"alert_id": "alert.1"},
                "f" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.ALERT_SCOPE,
                {"alert_id": "alert.1"},
                "1" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.HOLD,
                {"hold_id": "hold.1"},
                "2" * 64,
            ),
            _PreparedAuxiliary(
                AuxiliaryTable.ALERT_DELIVERY_INTENT,
                {"delivery_intent_id": "delivery.1", "alert_id": "alert.1"},
                "3" * 64,
            ),
        )
        observed._observe_committed_effects(
            command_id="cmd-observation-families-001",
            project_commit=1,
            changed_heads=(
                RevisionRef(TypedWorkspaceId(IdentityKind.CONTEXT, "context.1"), 1),
            ),
            auxiliary_writes=prepared,
        )
        kinds = tuple(event.kind for event in observer.events)
        for expected in (
            EventKind.EVIDENCE_CLOSURE_CHECKED,
            EventKind.RESERVATION_CHANGED,
            EventKind.SETTLEMENT_CHANGED,
            EventKind.ATTEMPT_REFERENCE_CHANGED,
            EventKind.ATTEMPT_RECONCILED,
            EventKind.CONTEXT_STALENESS_CHANGED,
            EventKind.ALERT_CHANGED,
            EventKind.HOLD_CHANGED,
            EventKind.DELIVERY_INTENT_CHANGED,
        ):
            self.assertIn(expected, kinds)
        self.assertEqual(kinds.count(EventKind.ALERT_CHANGED), 1)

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

    def _commit_verified_evidence(self, *, append_followup_command: bool = False):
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
        if append_followup_command:
            self._write(lease, command_id="cmd-after-evidence")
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
            self.assertEqual(verification.connection_profile.busy_timeout_ms, 0)
            self.assertEqual(
                verification.connection_profile.busy_retry_policy,
                ACTIVE_BUSY_RETRY_POLICY,
            )
            self.assertFalse(verification.connection_profile.trusted_schema)
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE forbidden_public_mutation(value TEXT)")
        finally:
            connection.close()
        metadata = self.store.read_metadata()
        self.assertEqual(metadata["current_project_commit"], 0)
        self.assertEqual(metadata["lifecycle"], "offline")
        self.assertNotIn(str(self.paths.root), metadata["canonical_authority_json"])

    def test_sealed_snapshot_keeps_legacy_bounded_connection_compatibility(
        self,
    ) -> None:
        target = Path(self.temporary.name) / "legacy-profile-backup.sqlite3"
        self.store.export_verified_backup(target)
        connection = sqlite3.connect(target, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA synchronous = FULL")
            verification = verify_schema(connection, allow_sealed_delete=True)
        finally:
            connection.close()
        self.assertGreater(verification.connection_profile.busy_timeout_ms, 0)
        self.assertEqual(
            verification.connection_profile.busy_retry_policy,
            LEGACY_BOUNDED_BUSY_RETRY_POLICY,
        )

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

    def test_revision_command_authority_is_bound_to_physical_workspace_root(
        self,
    ) -> None:
        first_lease = self._claim()
        other_paths = WorkspacePaths.from_root(
            Path(self.temporary.name) / "other-workspace"
        )
        other_store = WorkspaceStore.initialize(
            other_paths,
            project_id=self.store.project_id,
            canonical_authority=self.authority,
            actor="fixture-author",
        )
        other_paths = other_store.paths
        other_metadata = other_store.read_metadata()
        other_lease = other_store.claim_writer(
            owner="coordinator",
            creation_basis="cross-root-regression",
            expected_project_commit=int(
                other_metadata["current_project_commit"]
            ),
            expected_root_digest=str(other_metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                other_metadata["canonical_authority_digest"]
            ),
        )
        first_preconditions = self._preconditions()
        other_metadata = other_store.read_metadata()
        other_preconditions = {
            "expected_project_commit": int(
                other_metadata["current_project_commit"]
            ),
            "expected_root_digest": str(other_metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                other_metadata["canonical_authority_digest"]
            ),
        }
        self.assertEqual(first_lease.epoch, other_lease.epoch)
        self.assertEqual(first_preconditions, other_preconditions)
        self.assertNotEqual(self.paths.root_identity, other_paths.root_identity)

        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:D:cross-root",
                alert_class=AlertClass.D,
                project_id=self.store.project_id,
                trigger_digest="f" * 64,
                scope=("session:cross-root",),
                summary_code=AlertSummaryCode.DIAGNOSTIC_RECORDED,
                closure_digest=None,
            )
        )
        command_id = "command:persist-alert:D:cross-root"
        request = {
            "alert_bundle_digest": hashlib.sha256(
                canonical_json_bytes(bundle.to_mapping())
            ).hexdigest()
        }
        auxiliary_writes = self._alert_bundle_auxiliary_writes(bundle)
        result = {"accepted": True, "canonical_effect": "none"}
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.OPERATOR,
            source=bundle,
            project_id=self.store.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request=request,
            writes=(),
            auxiliary_writes=auxiliary_writes,
            result=result,
            **first_preconditions,
        )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "another physical workspace root",
        ):
            other_store.apply_revision_command(
                lease=other_lease,
                command_authority=authority,
                command_id=command_id,
                actor="coordinator",
                command_kind="persist_alert_bundle",
                request=request,
                writes=(),
                auxiliary_writes=auxiliary_writes,
                result=result,
                **other_preconditions,
            )
        self.assertEqual(other_store.read_operator_control_snapshot().alerts, ())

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

    def test_warm_semantic_cache_cannot_mask_mission_snapshot_corruption(self) -> None:
        lease = self._claim()
        self._write(lease, command_id="cmd-warm-cache-snapshot")

        def load_current() -> None:
            connection = sqlite3.connect(self.paths.database)
            connection.row_factory = sqlite3.Row
            try:
                _load_current_mission_bundle_snapshot(
                    connection,
                    project_id=self.store.project_id,
                )
            finally:
                connection.close()

        # This read ensures the exact valid Mission bytes are already warm.
        load_current()
        connection = sqlite3.connect(self.paths.database)
        connection.row_factory = sqlite3.Row
        try:
            original_row = connection.execute(
                "SELECT * FROM mission_bundle_snapshot"
            ).fetchone()
        finally:
            connection.close()
        assert original_row is not None
        original = dict(original_row)
        digest_columns = (
            "project_commit_no",
            "project_id",
            "bundle_digest",
            "bundle_json",
            "source_kind",
            "created_at",
        )

        def replace_snapshot(*, row_digest: str | None = None, **changes) -> None:
            values = {column: original[column] for column in digest_columns}
            values.update(changes)
            exact_row_digest = row_digest or _row_digest(
                "mission_bundle_snapshot", values
            )
            connection = sqlite3.connect(self.paths.database)
            try:
                connection.execute(
                    "UPDATE mission_bundle_snapshot SET project_commit_no = ?, "
                    "project_id = ?, bundle_digest = ?, bundle_json = ?, "
                    "source_kind = ?, created_at = ?, row_digest = ?",
                    tuple(values[column] for column in digest_columns)
                    + (exact_row_digest,),
                )
                connection.commit()
            finally:
                connection.close()

        corruptions = (
            (
                "row",
                {"row_digest": "0" * 64},
                "full-row digest mismatch",
            ),
            (
                "payload",
                {"bundle_json": str(original["bundle_json"]) + " "},
                "payload/project binding is invalid",
            ),
            (
                "digest",
                {"bundle_digest": "1" * 64},
                "payload/project binding is invalid",
            ),
            (
                "project",
                {"project_id": "another-project"},
                "payload/project binding is invalid",
            ),
        )
        try:
            for label, changes, message in corruptions:
                with self.subTest(label=label):
                    replace_snapshot(**changes)
                    with self.assertRaisesRegex(WorkspaceIntegrityError, message):
                        load_current()
                    replace_snapshot()
                    load_current()
        finally:
            replace_snapshot()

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
        document["project_id"] = self.store.project_id
        for collection in ("authorizations", "missions", "branches"):
            for record in document[collection]:
                record["project_id"] = self.store.project_id
        document["sessions"][0]["project_id"] = self.store.project_id
        document["contexts"][0]["project_id"] = self.store.project_id
        document["sessions"][0]["lifecycle"] = "planned"
        document["sessions"][0]["candidate_revisions"] = []
        document["sessions"][0]["explicit_no_candidate"] = True
        document["candidates"] = []
        refresh_pair(document["sessions"][0], document["contexts"][0])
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
        control_snapshot = self.store.read_research_control_snapshot()
        forged_authority_issue = issue_mission_state_transition(
            forged_authority_before,
            forged_authority_after,
            transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
            parameters={
                "session_id": "session.1",
                "expected_session_revision": 1,
                "research_control_snapshot_sha256": control_snapshot.digest_sha256,
                "research_control_projection_sha256": (
                    control_snapshot.projection.digest_sha256
                ),
            },
            research_control_snapshot=control_snapshot,
        )
        self.assertFalse(forged_authority_issue.ok)
        self.assertEqual(
            forged_authority_issue.failure.code,
            "research_control_binding_stale",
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
                "research_control_snapshot_sha256": control_snapshot.digest_sha256,
                "research_control_projection_sha256": (
                    control_snapshot.projection.digest_sha256
                ),
            },
            research_control_snapshot=control_snapshot,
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

    def test_reasoned_mission_fence_persists_through_the_sole_writer(self) -> None:
        active_result = validate_mission_bundle(mission_bundle_document())
        self.assertTrue(active_result.ok, active_result.failure)
        active = active_result.value
        assert active is not None
        lease = self._claim()
        initial_reservations = tuple(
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
                    "command_id": "cmd-fence-topology",
                },
            )
            for item in active.document["reservations"]
        )
        self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=active,
            lease=lease,
            command_id="cmd-fence-topology",
            actor="coordinator",
            command_kind="persist_validated_inactive_topology",
            request={"bundle_digest": active.digest_sha256},
            writes=self._mission_projection_writes(active, expected_revision=None),
            auxiliary_writes=initial_reservations,
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        branches_before = canonical_json_bytes(active.document["branches"])
        candidates_before = canonical_json_bytes(active.document["candidates"])
        fenced_result = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:00:30+00:00",
        )
        self.assertTrue(fenced_result.ok, fenced_result.failure)
        fenced = fenced_result.value
        assert fenced is not None
        issued = issue_mission_state_transition(
            active,
            fenced,
            transition_kind=MissionTransitionKind.FENCE_MISSION,
            parameters={
                "mission_id": "mission.1",
                "expected_mission_revision": 1,
                "reason": "revoked",
                "effective_at": "2026-08-04T12:00:30+00:00",
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        certificate = issued.value
        assert certificate is not None
        fence_reservations = tuple(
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
                    "lifecycle": "held",
                    "command_id": "cmd-fence-revoked",
                },
            )
            for item in fenced.document["reservations"]
        )
        request = {
            "transition_digest": certificate.transition_sha256,
            "before_mission_sha256": active.digest_sha256,
            "after_mission_sha256": fenced.digest_sha256,
            "transition_kind": certificate.transition_kind.value,
        }
        preconditions = self._preconditions()
        outcome = self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=certificate,
            lease=lease,
            command_id="cmd-fence-revoked",
            actor="coordinator",
            command_kind="mission_state_transition",
            request=request,
            writes=self._mission_projection_writes(fenced, expected_revision=1),
            auxiliary_writes=fence_reservations,
            result={"accepted": True, "canonical_effect": "none"},
            **preconditions,
        )
        self.assertEqual(outcome.project_commit, 2)
        self.assertEqual(outcome.result["canonical_effect"], "none")
        mission_head = self.store.get_head(self.mission_id())
        session_head = self.store.get_head(
            TypedWorkspaceId(IdentityKind.SESSION, "session.1")
        )
        assert mission_head is not None and session_head is not None
        self.assertEqual(mission_head.payload["lifecycle"], "held")
        self.assertEqual(mission_head.payload["fence_reason"], "revoked")
        self.assertFalse(mission_head.payload["effective"])
        self.assertEqual(session_head.payload["lifecycle"], "held")
        self.assertEqual(canonical_json_bytes(fenced.document["branches"]), branches_before)
        self.assertEqual(canonical_json_bytes(fenced.document["candidates"]), candidates_before)
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                {str(row[0]) for row in connection.execute("SELECT lifecycle FROM reservation")},
                {"held"},
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM reservation_revision").fetchone()[0],
                2 * len(fenced.document["reservations"]),
            )
        replay = self._apply_authorized(
            family=RevisionCommandFamily.MISSION,
            source=certificate,
            lease=lease,
            command_id="cmd-fence-revoked",
            actor="coordinator",
            command_kind="mission_state_transition",
            request=request,
            writes=self._mission_projection_writes(fenced, expected_revision=1),
            auxiliary_writes=fence_reservations,
            result={"accepted": True, "canonical_effect": "none"},
            **preconditions,
        )
        self.assertTrue(replay.replayed)

    def test_parallel_ceiling_reservations_have_one_atomic_winner(self) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        canonical = loaded.value
        projected = project_autonomous_context(canonical)
        self.assertTrue(projected.ok, projected.failure)
        assert projected.value is not None
        paths = WorkspacePaths.from_root(
            Path(self.temporary.name) / "parallel-mission-runtime"
        )
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id="project.rh",
            canonical_snapshot=canonical,
            actor="parallel-ceiling-test",
        )
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner="parallel-ceiling-test",
            creation_basis="public-create-race",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        base_document = mission_runtime_bootstrap_document()
        base_document["contexts"] = []
        base_document["sessions"] = []
        base_document["reservations"] = []
        validated = validate_mission_bundle(base_document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            validated.value,
            lease=lease,
            command_id="parallel-ceiling.bootstrap",
            actor="parallel-ceiling-test",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        cas = EvidenceCAS(store.paths)
        epoch = prepare_executive_epoch_record(
            store,
            cas=cas,
            mission_id="mission.1",
            executive_epoch_id="epoch.parallel-ceiling.1",
            objective="Test atomic reservation-ceiling enforcement.",
            non_goals=("Do not produce mathematical conclusions.",),
            resource_limits={
                "allowed_network_scopes": [],
                "allowed_filesystem_scopes": ["disposable_workspace"],
                "allowed_effects": ["noncanonical_research_state"],
            },
            validation_criteria=("Exactly one competing reservation wins.",),
            stopping_conditions=("Stop after the atomic race is observed.",),
            goal_thread_id="goal-thread:parallel-ceiling",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-12T04:00:00Z",
        )
        committed_epoch = commit_executive_epoch(
            store,
            cas=cas,
            record=epoch,
            lease=lease,
            command_id="parallel-ceiling.open-epoch",
            actor="parallel-ceiling-test",
        )
        self.assertIsNotNone(committed_epoch.authority)
        backend = FakeProviderBackend()
        provider = FakeAttemptProvider(
            backend,
            input_capability=autonomous_loop_fake_provider_input_capability(),
        )
        adapter = ResearchAttemptAdapter(
            AttemptJournal(Path(self.temporary.name) / "parallel-attempts.sqlite"),
            [provider],
            source_verifier=FakeSourceVerifier(),
        )

        class CapturedCreate(RuntimeError):
            pass

        real_apply = store.apply_mission_state_transition
        commands = []

        def capture_create(certificate, **kwargs):
            if (
                certificate.transition_kind
                is MissionTransitionKind.CREATE_PLANNED_SESSION
            ):
                commands.append((certificate, kwargs))
                raise CapturedCreate()
            return real_apply(certificate, **kwargs)

        for suffix in ("a", "b"):
            composed = autonomous_loop_compose_store_context(
                store=store,
                canonical_snapshot=canonical,
                projections=projected.value,
                topology="branch_work",
                session_id=f"session.{suffix}",
                context_id=f"context.{suffix}",
                semantic_output_kind="research_synthesis_outcome",
                strategy_id="strategy.theta.1",
                program_revision="program.theta@1",
                provider_input_capability=provider.input_capability(
                    "fake-provider.v1",
                    "fake-model.v1",
                ),
                repo_root=REPO_ROOT,
            )
            reservations = current_attempt_reservations(
                identity_prefix=f"reservation.{suffix}",
                memory_mb=16384,
            )
            request = BranchWorkSessionRequest(
                composed_context=composed,
                resource_reservations=reservations,
                attempt_policy=current_single_attempt_policy(),
            )
            with patch.object(
                store,
                "apply_mission_state_transition",
                side_effect=capture_create,
            ):
                with self.assertRaises(CapturedCreate):
                    plan_and_activate_branch_work_session(
                        store,
                        adapter=adapter,
                        lease=lease,
                        canonical_snapshot=canonical,
                        projections=projected.value,
                        request=request,
                        actor="parallel-ceiling-test",
                    )
        self.assertEqual(len(commands), 2)

        barrier = threading.Barrier(2)

        def submit(item):
            certificate, kwargs = item
            barrier.wait(timeout=5)
            while True:
                try:
                    return real_apply(certificate, **kwargs)
                except sqlite3.OperationalError as exc:
                    error_code = getattr(exc, "sqlite_errorcode", None)
                    if (
                        not isinstance(error_code, int)
                        or error_code & 0xFF != sqlite3.SQLITE_BUSY
                    ):
                        raise
                    threading.Event().wait(0.001)

        outcomes = []
        failures = []
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(submit, item) for item in commands]
            for future in futures:
                try:
                    outcomes.append(future.result(timeout=30))
                except StaleCommandError as exc:
                    failures.append(exc)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(len(failures), 1)
        with store.snapshot_connection() as connection:
            reserved = tuple(
                connection.execute(
                    "SELECT reservation_id, session_id, ceiling_json FROM reservation"
                )
            )
        expected_vector = current_attempt_reservations(
            identity_prefix="reservation.expected",
            memory_mb=16384,
        )
        self.assertEqual(len(reserved), len(expected_vector))
        winner_sessions = {str(row["session_id"]) for row in reserved}
        self.assertEqual(len(winner_sessions), 1)
        winner_session = next(iter(winner_sessions))
        self.assertIn(winner_session, {"session.a", "session.b"})
        winner_suffix = winner_session.removeprefix("session.")
        self.assertEqual(
            {str(row["reservation_id"]) for row in reserved},
            {
                reservation_id
                for _kind, reservation_id, _amount in current_attempt_reservations(
                    identity_prefix=f"reservation.{winner_suffix}",
                    memory_mb=16384,
                )
            },
        )
        self.assertEqual(
            {
                ceiling["resource_kind"]: ceiling["amount"]
                for ceiling in (
                    loads_strict_json_object(str(row["ceiling_json"]))
                    for row in reserved
                )
            },
            {kind: amount for kind, _reservation_id, amount in expected_vector},
        )

        winner = outcomes[0]
        loser_certificate = next(
            certificate
            for certificate, kwargs in commands
            if kwargs["command_id"] != winner.command_id
        )
        winner_bundle = store.read_mission_runtime_snapshot().mission_bundle
        rebased_loser = validate_atomic_session_creation(
            deep_thaw(loser_certificate.parameters["creation"]),
            existing=winner_bundle,
        )
        self.assertFalse(rebased_loser.ok)
        assert rebased_loser.failure is not None
        self.assertEqual(rebased_loser.failure.code, "mission_accounting_invalid")
        store.verify_integrity()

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

    def test_closure_origin_is_exact_and_chain_anchored(self) -> None:
        cas, _installed, _committed, _evidence, closure, _handle = (
            self._commit_verified_evidence(append_followup_command=True)
        )
        with closing(sqlite3.connect(self.paths.database)) as connection:
            with connection:
                journal = connection.execute(
                    "SELECT project_commit_no, auxiliary_writes_json, "
                    "auxiliary_writes_digest FROM transition_journal "
                    "WHERE command_id = 'cmd-commit-evidence'"
                ).fetchone()
                assert journal is not None
                origin_commit = connection.execute(
                    "SELECT canonical_authority_digest FROM project_commit "
                    "WHERE commit_no = ?",
                    (int(journal[0]),),
                ).fetchone()
                assert origin_commit is not None

        persisted = self.store.load_verified_closure_bundle(
            cas=cas,
            closure_id=closure.closure_id,
        )
        self.assertEqual(
            persisted.manifest.manifest_sha256,
            closure.manifest_sha256,
        )
        with self.store.snapshot_connection() as connection:
            authority_at_write = _validated_persisted_closure_authority_at_write(
                connection,
                closure_id=closure.closure_id,
            )
        self.assertEqual(authority_at_write.closure_digest, closure.manifest_sha256)
        self.assertEqual(authority_at_write.project_commit_no, int(journal[0]))
        self.assertEqual(authority_at_write.command_id, "cmd-commit-evidence")
        self.assertEqual(authority_at_write.canonical_effect, "none")
        self.assertEqual(self.store.verify_integrity().current_project_commit, 2)

        with closing(sqlite3.connect(self.paths.database)) as connection:
            with connection:
                connection.execute(
                    "UPDATE project_commit SET canonical_authority_digest = ? "
                    "WHERE commit_no = ?",
                    ("f" * 64, int(journal[0])),
                )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "ordinary project commit changed canonical authority",
        ):
            self.store.verify_integrity()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "authority-at-write",
        ):
            self.store.load_verified_closure_bundle(
                cas=cas,
                closure_id=closure.closure_id,
            )
        with self.store.snapshot_connection() as connection:
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "authority-at-write",
            ):
                _validated_persisted_closure_authority_at_write(
                    connection,
                    closure_id=closure.closure_id,
                )

        with closing(sqlite3.connect(self.paths.database)) as connection:
            with connection:
                connection.execute(
                    "UPDATE project_commit SET canonical_authority_digest = ? "
                    "WHERE commit_no = ?",
                    (origin_commit[0], int(journal[0])),
                )
                auxiliary = loads_strict_json(str(journal[1]))
                closure_reference = next(
                    item
                    for item in auxiliary
                    if item["table"] == "closure_manifest"
                    and item["primary_key"] == {"closure_id": closure.closure_id}
                )
                closure_reference["row_digest"] = "f" * 64
                connection.execute(
                    "UPDATE transition_journal SET auxiliary_writes_json = ? "
                    "WHERE command_id = 'cmd-commit-evidence'",
                    (canonical_json_bytes(auxiliary).decode("utf-8"),),
                )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "transition journal",
        ):
            self.store.load_verified_closure_bundle(
                cas=cas,
                closure_id=closure.closure_id,
            )
        with self.store.snapshot_connection() as connection:
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "transition journal",
            ):
                _validated_persisted_closure_authority_at_write(
                    connection,
                    closure_id=closure.closure_id,
                )

        with closing(sqlite3.connect(self.paths.database)) as connection:
            with connection:
                connection.execute(
                    "UPDATE transition_journal SET auxiliary_writes_json = ?, "
                    "auxiliary_writes_digest = ? WHERE command_id = 'cmd-commit-evidence'",
                    (journal[1], journal[2]),
                )
        self.assertEqual(
            self.store.load_verified_closure_bundle(
                cas=cas,
                closure_id=closure.closure_id,
            ).manifest.manifest_sha256,
            closure.manifest_sha256,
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
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:C:item",
                alert_class=AlertClass.C,
                project_id="riemann_hypothesis",
                trigger_digest="a" * 64,
                scope=("session:S-aux",),
                summary_code=AlertSummaryCode.RESEARCH_UPDATE_AVAILABLE,
                closure_digest=None,
            )
        )
        with self.assertRaisesRegex(ValueError, "complete typed-source projection"):
            self._apply_authorized(
                family=RevisionCommandFamily.OPERATOR,
                source=bundle,
                lease=lease,
                command_id="command:persist-alert:incomplete",
                actor="coordinator",
                command_kind="persist_alert_bundle",
                request={
                    "alert_bundle_digest": hashlib.sha256(
                        canonical_json_bytes(bundle.to_mapping())
                    ).hexdigest()
                },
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
                source=bundle,
                lease=lease,
                command_id="command:persist-alert:nonexact",
                actor="coordinator",
                command_kind="persist_alert_bundle",
                request={
                    "alert_bundle_digest": hashlib.sha256(
                        canonical_json_bytes(bundle.to_mapping())
                    ).hexdigest()
                },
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

    def test_alert_commit_ambiguity_and_notification_failure_remain_safely_held(self) -> None:
        lease = self._claim()
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A1:item",
                alert_class=AlertClass.A1,
                project_id="riemann_hypothesis",
                trigger_digest="a" * 64,
                scope=("candidate:C1",),
                summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                closure_digest="b" * 64,
            )
        )
        self.assertIsNotNone(bundle.hold)
        source = bundle
        auxiliary = (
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
                AuxiliaryTable.ALERT_DELIVERY_INTENT,
                {
                    "delivery_intent_id": bundle.delivery_intent.delivery_intent_id,
                    "alert_id": bundle.event.alert_id,
                    "transport_kind": bundle.delivery_intent.channel,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.HOLD,
                {
                    "hold_id": bundle.hold.hold_id,
                    "alert_id": bundle.hold.alert_id,
                    "exact_scope_json": list(bundle.hold.scope),
                    "lifecycle": "open",
                },
            ),
        )
        request = {
            "alert_bundle_digest": hashlib.sha256(
                canonical_json_bytes(bundle.to_mapping())
            ).hexdigest()
        }
        preconditions = self._preconditions()
        envelope = dict(
            family=RevisionCommandFamily.OPERATOR,
            source=source,
            lease=lease,
            command_id="command:persist-alert:A1:item",
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request=request,
            writes=(),
            auxiliary_writes=auxiliary,
            result={"accepted": True, "canonical_effect": "none"},
            **preconditions,
        )

        with patch.object(
            self.store,
            "_insert_command_result",
            side_effect=sqlite3.OperationalError("database or disk is full"),
        ):
            with self.assertRaisesRegex(sqlite3.OperationalError, "disk is full"):
                self._apply_authorized(**envelope)
        empty = self.store.read_operator_control_snapshot()
        self.assertEqual(empty.alerts, ())
        self.assertEqual(empty.holds, ())
        self.assertEqual(empty.delivery_intents, ())

        with patch.object(
            self.store, "_after_commit", side_effect=ConnectionError("lost reply")
        ):
            with self.assertRaisesRegex(ConnectionError, "lost reply"):
                self._apply_authorized(**envelope)
        reopened = WorkspaceStore.open(
            self.paths,
            expected_project_id="riemann_hypothesis",
            expected_canonical_authority=self.authority,
        )
        snapshot = reopened.read_operator_control_snapshot()
        self.assertEqual(len(snapshot.alerts), 1)
        self.assertEqual(len(snapshot.delivery_intents), 1)
        self.assertEqual(snapshot.delivery_intents[0]["lifecycle"], "inactive")
        self.assertEqual(len(snapshot.holds), 1)
        self.assertEqual(snapshot.holds[0]["lifecycle"], "open")
        self.assertFalse(snapshot.holds[0]["resolved"])
        self.assertEqual(snapshot.resolutions, ())

        def failed_presentation(_packet) -> None:
            raise ConnectionError("task presentation unavailable")

        with self.assertRaisesRegex(ConnectionError, "presentation unavailable"):
            failed_presentation(safe_alert_presentation(bundle))
        still_held = reopened.read_operator_control_snapshot()
        self.assertEqual(still_held.holds, snapshot.holds)
        replay = self._apply_authorized(**envelope)
        self.assertTrue(replay.replayed)
        self.assertEqual(
            reopened.read_operator_control_snapshot().holds,
            snapshot.holds,
        )

    def test_persisted_operator_acknowledgement_cannot_resolve_a1(self) -> None:
        lease = self._claim()
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A1:item",
                alert_class=AlertClass.A1,
                project_id=self.store.project_id,
                trigger_digest="a" * 64,
                scope=("candidate:stored",),
                summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                closure_digest="a" * 64,
            )
        )
        assert bundle.hold is not None
        self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=bundle,
            lease=lease,
            command_id="command:persist-alert:A1:stored",
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request={
                "alert_bundle_digest": hashlib.sha256(
                    canonical_json_bytes(bundle.to_mapping())
                ).hexdigest()
            },
            writes=(),
            auxiliary_writes=self._alert_bundle_auxiliary_writes(bundle),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        self._persist_operator_mission(lease)

        alert_target = CommandTarget("alert", bundle.event.alert_id, 1)
        acknowledgement_capability, _ = self._operator_capability(
            target=alert_target
        )
        acknowledgement = self._bound_operator_command(
            CommandKind.ACKNOWLEDGE_ALERT,
            capability=acknowledgement_capability,
            command_id="command:acknowledge-alert:stored",
            target=alert_target,
        )
        acknowledgement_validation = validate_operator_command(
            acknowledgement,
            capability=acknowledgement_capability,
        )
        self.assertTrue(acknowledgement_validation.accepted)
        self.assertIsNone(acknowledgement_validation.resolved_hold_id)
        self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=(
                acknowledgement,
                acknowledgement_validation,
                acknowledgement_capability,
            ),
            lease=lease,
            command_id=acknowledgement.command_id,
            actor=acknowledgement.principal.principal_id,
            command_kind=acknowledgement.kind.value,
            request=acknowledgement.to_mapping(),
            writes=(),
            auxiliary_writes=(
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
                    {
                        "acknowledgement_id": f"ack:{acknowledgement.command_id}",
                        "alert_id": bundle.event.alert_id,
                        "principal_id": acknowledgement.principal.principal_id,
                        "command_request_digest": acknowledgement.request_digest,
                    },
                ),
            ),
            result={"accepted": True, "canonical_effect": "none"},
            authorization=deep_thaw(
                acknowledgement_capability.state.current_authorization
            ),
            **self._preconditions(),
        )
        acknowledged = self.store.read_operator_control_snapshot()
        self.assertEqual(len(acknowledged.acknowledgements), 1)
        self.assertFalse(acknowledged.holds[0]["resolved"])
        self.assertEqual(acknowledged.resolutions, ())

        acknowledgement_preconditions = {
            "expected_project_commit": acknowledgement_capability.state.project_commit,
            "expected_root_digest": acknowledgement_capability.state.root_digest,
            "expected_canonical_authority_digest": (
                acknowledgement_capability.state.canonical_authority_digest
            ),
        }
        replay = self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=(
                acknowledgement,
                acknowledgement_validation,
                acknowledgement_capability,
            ),
            lease=lease,
            command_id=acknowledgement.command_id,
            actor=acknowledgement.principal.principal_id,
            command_kind=acknowledgement.kind.value,
            request=acknowledgement.to_mapping(),
            writes=(),
            auxiliary_writes=(
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
                    {
                        "acknowledgement_id": f"ack:{acknowledgement.command_id}",
                        "alert_id": bundle.event.alert_id,
                        "principal_id": acknowledgement.principal.principal_id,
                        "command_request_digest": acknowledgement.request_digest,
                    },
                ),
            ),
            result={"accepted": True, "canonical_effect": "none"},
            authorization=deep_thaw(
                acknowledgement_capability.state.current_authorization
            ),
            **acknowledgement_preconditions,
        )
        self.assertTrue(replay.replayed)

        fresh_capability, _ = self._operator_capability(target=alert_target)
        conflicting_command = self._bound_operator_command(
            CommandKind.ACKNOWLEDGE_ALERT,
            capability=fresh_capability,
            command_id=acknowledgement.command_id,
            target=alert_target,
        )
        conflicting_validation = validate_operator_command(
            conflicting_command,
            capability=fresh_capability,
        )
        with self.assertRaises(CommandConflictError):
            self._apply_authorized(
                family=RevisionCommandFamily.OPERATOR,
                source=(
                    conflicting_command,
                    conflicting_validation,
                    fresh_capability,
                ),
                lease=lease,
                command_id=conflicting_command.command_id,
                actor=conflicting_command.principal.principal_id,
                command_kind=conflicting_command.kind.value,
                request=conflicting_command.to_mapping(),
                writes=(),
                auxiliary_writes=(
                    AuxiliaryWrite(
                        AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
                        {
                            "acknowledgement_id": (
                                f"ack:{conflicting_command.command_id}"
                            ),
                            "alert_id": bundle.event.alert_id,
                            "principal_id": (
                                conflicting_command.principal.principal_id
                            ),
                            "command_request_digest": (
                                conflicting_command.request_digest
                            ),
                        },
                    ),
                ),
                result={"accepted": True, "canonical_effect": "none"},
                authorization=deep_thaw(
                    fresh_capability.state.current_authorization
                ),
                **self._preconditions(),
            )

        still_held = self.store.read_operator_control_snapshot()
        self.assertFalse(still_held.holds[0]["resolved"])
        self.assertEqual(still_held.resolutions, ())

    def test_operator_capability_binds_outer_envelope_and_stales_after_commit(self) -> None:
        lease = self._claim()
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A1:binding",
                alert_class=AlertClass.A1,
                project_id=self.store.project_id,
                trigger_digest="a" * 64,
                scope=("candidate:binding",),
                summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                closure_digest="b" * 64,
            )
        )
        self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=bundle,
            lease=lease,
            command_id="command:persist-alert:A1:binding",
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request={
                "alert_bundle_digest": hashlib.sha256(
                    canonical_json_bytes(bundle.to_mapping())
                ).hexdigest()
            },
            writes=(),
            auxiliary_writes=self._alert_bundle_auxiliary_writes(bundle),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        second_bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A1:binding-two",
                alert_class=AlertClass.A1,
                project_id=self.store.project_id,
                trigger_digest="d" * 64,
                scope=("candidate:binding-two",),
                summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                closure_digest="e" * 64,
            )
        )
        self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=second_bundle,
            lease=lease,
            command_id="command:persist-alert:A1:binding-two",
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request={
                "alert_bundle_digest": hashlib.sha256(
                    canonical_json_bytes(second_bundle.to_mapping())
                ).hexdigest()
            },
            writes=(),
            auxiliary_writes=self._alert_bundle_auxiliary_writes(second_bundle),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        self._persist_operator_mission(lease)
        target = CommandTarget("alert", bundle.event.alert_id, 1)
        capability, _ = self._operator_capability(target=target)
        cross_target = CommandTarget("alert", second_bundle.event.alert_id, 1)
        cross_target_command = self._bound_operator_command(
            CommandKind.ACKNOWLEDGE_ALERT,
            capability=capability,
            command_id="command:acknowledge-alert:wrong-capability-target",
            target=cross_target,
            payload={"alert_id": second_bundle.event.alert_id},
        )
        cross_target_validation = validate_operator_command(
            cross_target_command,
            capability=capability,
        )
        self.assertFalse(cross_target_validation.accepted)
        self.assertEqual(
            cross_target_validation.reason_code,
            "capability_target_mismatch",
        )
        with self.assertRaisesRegex(ValueError, "accepted"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.OPERATOR,
                source=(
                    cross_target_command,
                    cross_target_validation,
                    capability,
                ),
                project_id=self.store.project_id,
                root_identity=self.paths.root_identity,
                command_id=cross_target_command.command_id,
                actor=cross_target_command.principal.principal_id,
                command_kind=cross_target_command.kind.value,
                request=cross_target_command.to_mapping(),
                writes=(),
                auxiliary_writes=(),
                result={"accepted": True, "canonical_effect": "none"},
                authorization=deep_thaw(
                    capability.state.current_authorization
                ),
                expected_project_commit=capability.state.project_commit,
                expected_root_digest=capability.state.root_digest,
                expected_canonical_authority_digest=(
                    capability.state.canonical_authority_digest
                ),
            )
        command = self._bound_operator_command(
            CommandKind.ACKNOWLEDGE_ALERT,
            capability=capability,
            command_id="command:acknowledge-alert:binding",
            target=target,
            payload={"alert_id": bundle.event.alert_id},
        )
        validation = validate_operator_command(command, capability=capability)
        authorization = deep_thaw(capability.state.current_authorization)
        acknowledgement = AuxiliaryWrite(
            AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
            {
                "acknowledgement_id": f"ack:{command.command_id}",
                "alert_id": bundle.event.alert_id,
                "principal_id": command.principal.principal_id,
                "command_request_digest": command.request_digest,
            },
        )
        envelope = {
            "source": (command, validation, capability),
            "root_identity": self.paths.root_identity,
            "command_id": command.command_id,
            "command_kind": command.kind.value,
            "request": command.to_mapping(),
            "writes": (),
            "auxiliary_writes": (acknowledgement,),
            "result": {"accepted": True, "canonical_effect": "none"},
            "authorization": authorization,
            "expected_project_commit": capability.state.project_commit,
            "expected_root_digest": capability.state.root_digest,
            "expected_canonical_authority_digest": (
                capability.state.canonical_authority_digest
            ),
        }
        with self.assertRaisesRegex(ValueError, "cross-project"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.OPERATOR,
                project_id="project:other",
                actor=command.principal.principal_id,
                **envelope,
            )
        with self.assertRaisesRegex(ValueError, "cross-project"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.OPERATOR,
                project_id=self.store.project_id,
                actor="principal:different",
                **envelope,
            )
        wrong_authorization = dict(authorization)
        wrong_authorization["authorization_id"] = "authorization:other"
        with self.assertRaisesRegex(ValueError, "current Mission authority"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.OPERATOR,
                project_id=self.store.project_id,
                actor=command.principal.principal_id,
                **{**envelope, "authorization": wrong_authorization},
            )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "was not issued",
        ):
            replace(capability, source_view_digest="f" * 64).verify_issued()

        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.OPERATOR,
            project_id=self.store.project_id,
            actor=command.principal.principal_id,
            **envelope,
        )
        diagnostic = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:D:intervening",
                alert_class=AlertClass.D,
                project_id=self.store.project_id,
                trigger_digest="c" * 64,
                scope=("session:intervening",),
                summary_code=AlertSummaryCode.DIAGNOSTIC_RECORDED,
                closure_digest=None,
            )
        )
        self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=diagnostic,
            lease=lease,
            command_id="command:persist-alert:D:intervening",
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request={
                "alert_bundle_digest": hashlib.sha256(
                    canonical_json_bytes(diagnostic.to_mapping())
                ).hexdigest()
            },
            writes=(),
            auxiliary_writes=self._alert_bundle_auxiliary_writes(diagnostic),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        with self.assertRaisesRegex(StaleCommandError, "project commit is stale"):
            self.store.apply_revision_command(
                lease=lease,
                command_authority=authority,
                command_id=command.command_id,
                actor=command.principal.principal_id,
                command_kind=command.kind.value,
                request=command.to_mapping(),
                writes=(),
                auxiliary_writes=(acknowledgement,),
                result={"accepted": True, "canonical_effect": "none"},
                authorization=authorization,
                expected_project_commit=capability.state.project_commit,
                expected_root_digest=capability.state.root_digest,
                expected_canonical_authority_digest=(
                    capability.state.canonical_authority_digest
                ),
            )
        self.assertEqual(
            self.store.read_operator_control_snapshot().acknowledgements,
            (),
        )

    def test_operator_capability_authority_rejects_a_new_active_writer_epoch(
        self,
    ) -> None:
        first_lease = self._claim()
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A1:writer-epoch",
                alert_class=AlertClass.A1,
                project_id=self.store.project_id,
                trigger_digest="a" * 64,
                scope=("candidate:writer-epoch",),
                summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                closure_digest="b" * 64,
            )
        )
        self._apply_authorized(
            family=RevisionCommandFamily.OPERATOR,
            source=bundle,
            lease=first_lease,
            command_id="command:persist-alert:A1:writer-epoch",
            actor="coordinator",
            command_kind="persist_alert_bundle",
            request={
                "alert_bundle_digest": hashlib.sha256(
                    canonical_json_bytes(bundle.to_mapping())
                ).hexdigest()
            },
            writes=(),
            auxiliary_writes=self._alert_bundle_auxiliary_writes(bundle),
            result={"accepted": True, "canonical_effect": "none"},
            **self._preconditions(),
        )
        self._persist_operator_mission(first_lease)
        target = CommandTarget("alert", bundle.event.alert_id, 1)
        capability, _ = self._operator_capability(target=target)
        command = self._bound_operator_command(
            CommandKind.ACKNOWLEDGE_ALERT,
            capability=capability,
            command_id="command:acknowledge-alert:writer-epoch",
            target=target,
            payload={"alert_id": bundle.event.alert_id},
        )
        validation = validate_operator_command(command, capability=capability)
        acknowledgement = AuxiliaryWrite(
            AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
            {
                "acknowledgement_id": f"ack:{command.command_id}",
                "alert_id": bundle.event.alert_id,
                "principal_id": command.principal.principal_id,
                "command_request_digest": command.request_digest,
            },
        )
        old_preconditions = {
            "expected_project_commit": capability.state.project_commit,
            "expected_root_digest": capability.state.root_digest,
            "expected_canonical_authority_digest": (
                capability.state.canonical_authority_digest
            ),
        }
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.OPERATOR,
            source=(command, validation, capability),
            project_id=self.store.project_id,
            root_identity=self.paths.root_identity,
            command_id=command.command_id,
            actor=command.principal.principal_id,
            command_kind=command.kind.value,
            request=command.to_mapping(),
            writes=(),
            auxiliary_writes=(acknowledgement,),
            result={"accepted": True, "canonical_effect": "none"},
            authorization=deep_thaw(capability.state.current_authorization),
            **old_preconditions,
        )
        self.store.release_writer(
            first_lease,
            lifecycle="quiesced",
            **self._preconditions(),
        )
        metadata = self.store.read_metadata()
        second_lease = self.store.claim_writer(
            owner="coordinator:replacement",
            creation_basis="operator-capability-writer-epoch-regression",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        with self.assertRaisesRegex(
            StaleWriterError,
            "capability writer epoch",
        ):
            self.store.apply_revision_command(
                lease=second_lease,
                command_authority=authority,
                command_id=command.command_id,
                actor=command.principal.principal_id,
                command_kind=command.kind.value,
                request=command.to_mapping(),
                writes=(),
                auxiliary_writes=(acknowledgement,),
                result={"accepted": True, "canonical_effect": "none"},
                authorization=deep_thaw(
                    capability.state.current_authorization
                ),
                **old_preconditions,
            )
        self.assertEqual(
            self.store.read_operator_control_snapshot().acknowledgements,
            (),
        )

    def test_acknowledgement_cannot_originate_an_absent_alert(self) -> None:
        lease = self._claim()
        self._persist_operator_mission(lease)
        with self.assertRaisesRegex(
            StaleCommandError,
            "target is not current persisted state",
        ):
            self._operator_capability(
                target=CommandTarget("alert", "alert:A1:item", 1)
            )
        snapshot = self.store.read_operator_control_snapshot()
        self.assertEqual(snapshot.alerts, ())
        self.assertEqual(snapshot.acknowledgements, ())
        self.assertEqual(snapshot.holds, ())

    def test_operator_control_read_is_one_pinned_sqlite_snapshot(self) -> None:
        class InterleavingStore(WorkspaceStore):
            injected = False

            def _metadata(self, connection):  # type: ignore[no-untyped-def]
                row = super()._metadata(connection)
                if not self.injected:
                    self.injected = True
                    writer = sqlite3.connect(self.paths.database, isolation_level=None)
                    try:
                        writer.execute("PRAGMA foreign_keys = ON")
                        writer.execute("BEGIN IMMEDIATE")
                        writer.execute(
                            "INSERT INTO alert_event(alert_id, severity, summary_json, "
                            "proof_neutral, created_at) VALUES (?, 'D', ?, 1, ?)",
                            (
                                "alert.interleaved",
                                canonical_json_bytes(
                                    {"summary_code": "interleaving_probe"}
                                ).decode("utf-8"),
                                "2026-08-04T20:00:00Z",
                            ),
                        )
                        writer.execute("COMMIT")
                    finally:
                        writer.close()
                return row

        reader = InterleavingStore(self.store.paths, self.store.project_id)
        snapshot = reader.read_operator_control_snapshot()

        # The insert committed after metadata was read, but it cannot appear
        # beside the older project-commit/root binding in the same result.
        self.assertEqual(snapshot.alerts, ())
        following = self.store.read_operator_control_snapshot()
        self.assertEqual(
            tuple(item["alert_id"] for item in following.alerts),
            ("alert.interleaved",),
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
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "writer epoch chain is not contiguous",
        ):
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
        command_id = "command.authority-test"
        rows = [
            AuxiliaryWrite(table, values)
            for (table, _identity), values in _attempt_auxiliary_projection(
                transition,
                command_id=command_id,
            ).items()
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

        reference_index = next(
            index
            for index, row in enumerate(rows)
            if row.table is AuxiliaryTable.ATTEMPT_REFERENCE
        )
        forged_lifecycle = list(rows)
        values = deep_thaw(forged_lifecycle[reference_index].values)
        values["observed_lifecycle"] = "unknown"
        forged_lifecycle[reference_index] = AuxiliaryWrite(
            AuxiliaryTable.ATTEMPT_REFERENCE, values
        )
        with self.assertRaisesRegex(ValueError, "exact typed-source projection"):
            _issue_revision_command_authority(
                family=RevisionCommandFamily.ATTEMPT,
                source=transition,
                **{**envelope, "auxiliary_writes": tuple(forged_lifecycle)},
            )

        settlement_index = next(
            index
            for index, row in enumerate(rows)
            if row.table is AuxiliaryTable.SESSION_SETTLEMENT
        )
        forged_settlement = list(rows)
        values = deep_thaw(forged_settlement[settlement_index].values)
        values["release_conversion_json"]["outcome"] = "failed"
        forged_settlement[settlement_index] = AuxiliaryWrite(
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
        refresh_pair(second_session, second_context)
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

    def test_verified_backup_accepts_active_writer_and_reports_only_copied_snapshot(self) -> None:
        lease = self._claim()
        self._write(
            lease,
            command_id="cmd-online-backup",
            object_id=TypedWorkspaceId(IdentityKind.CANDIDATE, "C-online-backup"),
        )
        target = Path(self.temporary.name) / "active-writer-backup.sqlite3"

        report = self.store.export_verified_backup(target)

        self.assertEqual(report.current_writer_epoch, lease.epoch)
        self.assertEqual(report.writer_epoch_high_watermark, lease.epoch)
        self.assertEqual(report.backup_sha256, hashlib.sha256(target.read_bytes()).hexdigest())
        copied = sqlite3.connect(target)
        copied.row_factory = sqlite3.Row
        try:
            copied_metadata = copied.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            self.assertIsNotNone(copied_metadata)
            self.assertEqual(report.project_commit, int(copied_metadata["current_project_commit"]))
            self.assertEqual(report.root_digest, str(copied_metadata["current_root_digest"]))
            self.assertEqual(report.current_writer_epoch, int(copied_metadata["current_writer_epoch"]))
        finally:
            copied.close()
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
