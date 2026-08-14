from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
TEST_ROOT = Path(__file__).resolve().parent
for value in (PACKAGE_ROOT, TEST_ROOT):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.admission_contract import (  # noqa: E402
    ADMISSION_CASE_SCHEMA_REPO_PATH,
    ADMISSION_DECISION_SCHEMA_REPO_PATH,
    ADMISSION_REVIEW_SCHEMA_REPO_PATH,
    CANONICAL_COMMIT_RECEIPT_SCHEMA_REPO_PATH,
    issue_admission_decision_from_verified_output,
    validate_canonical_commit_receipt,
)
from research_core.attempt_contract import (  # noqa: E402
    ATTEMPT_RESULT_ENVELOPE_V4_SCHEMA_REPO_PATH,
    SESSION_EXECUTION_INTENT_V4_SCHEMA_REPO_PATH,
)
from research_core.candidate_contract import (  # noqa: E402
    CANDIDATE_REVISION_SCHEMA_REPO_PATH,
)
from research_core.canonical_snapshot import (  # noqa: E402
    AUTHORITY_DOCUMENT_PATHS,
    CANONICAL_STATE_REPO_PATH,
    VALIDATION_CONTRACT_REPO_PATHS,
    WORKBENCH_SCHEMA_REPO_PATH,
)
from research_core.canonical_state_transaction import (  # noqa: E402
    CANONICAL_STATE_TRANSACTION_LEASE_FORMAT,
    CANONICAL_STATE_TRANSACTION_LOCK_REPO_PATH,
    CanonicalStateTransactionError,
    apply_canonical_state_transaction,
    canonical_state_transaction_lease_scope,
)
from research_core.context_manifest import (  # noqa: E402
    CONTEXT_MANIFEST_SCHEMA_REPO_PATH,
)
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.mission_semantic_output import (  # noqa: E402
    RESEARCH_ADMISSION_CASE_OUTCOME_SCHEMA_REPO_PATH,
    RESEARCH_ADMISSION_DECISION_OUTCOME_SCHEMA_REPO_PATH,
    RESEARCH_ADMISSION_REVIEW_OUTCOME_SCHEMA_REPO_PATH,
    RESEARCH_SYNTHESIS_OUTCOME_SCHEMA_REPO_PATH,
)
from research_core.mission_model import (  # noqa: E402
    MissionTransitionKind,
    close_mission,
    issue_mission_state_transition,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_operation_lease import acquire_kernel_lease  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    _remove_tree,
    create_bound_backup,
    prepare_side_by_side_restore,
    verify_backup_set,
    verify_restored_workspace,
)
from research_core.workspace_store import WorkspaceIntegrityError  # noqa: E402
from research_core_test_support import (  # noqa: E402
    autonomous_loop_issued_admission_fixture,
    autonomous_loop_public_full_rh_admission_fixture,
    autonomous_loop_resolve_candidate_a1,
    resolve_verified_test_source_commit,
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _mirror_required_files(root: Path) -> None:
    relative_paths = {
        *VALIDATION_CONTRACT_REPO_PATHS,
        *AUTHORITY_DOCUMENT_PATHS.values(),
        WORKBENCH_SCHEMA_REPO_PATH,
        CANONICAL_STATE_REPO_PATH,
        CANDIDATE_REVISION_SCHEMA_REPO_PATH,
        CONTEXT_MANIFEST_SCHEMA_REPO_PATH,
        SESSION_EXECUTION_INTENT_V4_SCHEMA_REPO_PATH,
        ATTEMPT_RESULT_ENVELOPE_V4_SCHEMA_REPO_PATH,
        ADMISSION_CASE_SCHEMA_REPO_PATH,
        ADMISSION_REVIEW_SCHEMA_REPO_PATH,
        ADMISSION_DECISION_SCHEMA_REPO_PATH,
        CANONICAL_COMMIT_RECEIPT_SCHEMA_REPO_PATH,
        RESEARCH_ADMISSION_CASE_OUTCOME_SCHEMA_REPO_PATH,
        RESEARCH_ADMISSION_REVIEW_OUTCOME_SCHEMA_REPO_PATH,
        RESEARCH_ADMISSION_DECISION_OUTCOME_SCHEMA_REPO_PATH,
        RESEARCH_SYNTHESIS_OUTCOME_SCHEMA_REPO_PATH,
    }
    for relative in relative_paths:
        source = REPO_ROOT / relative
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


class CanonicalStateTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.live_target = REPO_ROOT / CANONICAL_STATE_REPO_PATH
        self.live_before = self.live_target.read_bytes()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        _mirror_required_files(self.root)
        self.target = self.root / CANONICAL_STATE_REPO_PATH
        self.prestate_bytes = self.target.read_bytes()
        (
            self.candidate,
            self.case,
            self.review,
            self.decision,
            self.successor_bytes,
        ) = autonomous_loop_issued_admission_fixture(self, repo_root=self.root)

    def tearDown(self) -> None:
        self.assertEqual(
            self.live_target.read_bytes(),
            self.live_before,
            "disposable transaction tests changed live canonical state",
        )

    def _full_rh_admission_fixture(self):
        admission = autonomous_loop_public_full_rh_admission_fixture(
            self,
            repo_root=self.root,
            resolve_a1=False,
        )
        self.assertEqual(admission.open_a1_binding.hold_lifecycle, "open")
        return (
            admission.fixture,
            admission.candidate,
            admission.case,
            list(admission.reviews),
            admission.decision_output,
            admission.open_a1_binding,
            admission.decision,
            admission.successor_bytes,
        )

    def test_exact_write_and_lost_reply_replay_converge_on_one_receipt(self) -> None:
        committed = apply_canonical_state_transaction(
            repo_root=self.root,
            decision=self.decision,
            successor_bytes=self.successor_bytes,
        )
        self.assertTrue(committed.wrote_bytes)
        self.assertFalse(committed.recovered_poststate)
        self.assertEqual(self.target.read_bytes(), self.successor_bytes)
        validated = validate_canonical_commit_receipt(
            deep_thaw(committed.receipt.document), repo_root=self.root
        )
        self.assertTrue(validated.ok, validated.failure)

        replayed = apply_canonical_state_transaction(
            repo_root=self.root,
            decision=self.decision,
            successor_bytes=self.successor_bytes,
        )
        self.assertFalse(replayed.wrote_bytes)
        self.assertTrue(replayed.recovered_poststate)
        self.assertEqual(
            replayed.receipt.digest_sha256,
            committed.receipt.digest_sha256,
        )
        self.assertEqual(
            deep_thaw(replayed.receipt.document),
            deep_thaw(committed.receipt.document),
        )

    def test_full_rh_decision_seals_open_a1_then_writer_requires_exact_resolution(
        self,
    ) -> None:
        (
            fixture,
            candidate,
            case,
            reviews,
            verified_decision,
            open_binding,
            decision,
            successor_bytes,
        ) = self._full_rh_admission_fixture()
        self.assertEqual(
            deep_thaw(decision.document["full_rh_a1_binding"]),
            open_binding.to_mapping(),
        )
        missing = issue_admission_decision_from_verified_output(
            verified_decision,
            candidate=candidate,
            case=case,
            reviews=reviews,
            repo_root=self.root,
        )
        self.assertFalse(missing.ok)
        self.assertEqual(missing.failure.code, "admission_a1_binding_missing")

        _outcome, resolved = autonomous_loop_resolve_candidate_a1(
            fixture,
            open_binding,
            decision=decision,
        )
        self.assertEqual(resolved.hold_lifecycle, "resolved")
        self.assertEqual(
            resolved.resolution_authorization[
                "resolution_authorization_digest"
            ],
            decision.digest_sha256,
        )
        resolved_before_decision = issue_admission_decision_from_verified_output(
            verified_decision,
            candidate=candidate,
            case=case,
            reviews=reviews,
            candidate_a1_binding=resolved,
            repo_root=self.root,
        )
        self.assertFalse(resolved_before_decision.ok)
        self.assertEqual(
            resolved_before_decision.failure.code,
            "admission_a1_binding_mismatch",
        )

        authority = fixture.store.read_canonical_authority_binding()
        transaction_store = type(fixture.store).open(
            fixture.store.paths,
            expected_project_id=fixture.store.project_id,
            expected_canonical_authority=deep_thaw(authority.authority_document),
        )
        decision = transaction_store.read_admission_decision(
            decision_id=decision.document["decision_id"],
            repo_root=self.root,
        )
        snapshot = transaction_store.read_mission_runtime_snapshot()
        closed = close_mission(snapshot.mission_bundle, "mission.1")
        self.assertTrue(closed.ok, closed.failure)
        assert closed.value is not None
        issued_close = issue_mission_state_transition(
            snapshot.mission_bundle,
            closed.value,
            transition_kind=MissionTransitionKind.CLOSE_MISSION,
            parameters={"mission_id": "mission.1"},
        )
        self.assertTrue(issued_close.ok, issued_close.failure)
        assert issued_close.value is not None
        self.assertIsNone(
            transaction_store.read_nonterminal_admission_canonical_transaction()
        )

        class LostReply(RuntimeError):
            pass

        guard_observed = False

        def crash_before_replace(stage, _details) -> None:
            nonlocal guard_observed
            if stage != "after_temporary_fsynced":
                return
            contender = sqlite3.connect(
                str(fixture.store.paths.database),
                timeout=0,
            )
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    contender.execute("BEGIN IMMEDIATE")
                guard_observed = True
            finally:
                contender.close()
            raise LostReply("before canonical replace")

        with self.assertRaisesRegex(LostReply, "before canonical replace"):
            transaction_store.advance_admission_canonical_transaction(
                decision,
                repo_root=self.root,
                lease=fixture.lease,
                actor="autonomous-admission-controller",
                mission_close_transition=issued_close.value,
                canonical_fault_hook=crash_before_replace,
            )
        self.assertTrue(guard_observed)
        pending = transaction_store.read_admission_canonical_transaction(
            decision_id=decision.document["decision_id"]
        )
        self.assertEqual(pending.lifecycle, "pending")
        self.assertEqual(
            transaction_store.read_nonterminal_admission_canonical_transaction().digest_sha256,
            pending.digest_sha256,
        )
        self.assertEqual(self.target.read_bytes(), self.prestate_bytes)

        transaction_columns = (
            "decision_id",
            "decision_digest",
            "case_id",
            "candidate_id",
            "candidate_revision",
            "candidate_digest",
            "mission_id",
            "mission_close_transition_digest",
            "intent_json",
            "intent_digest",
            "successor_json",
            "successor_digest",
            "canonical_pre_digest",
            "canonical_post_digest",
            "lifecycle",
            "receipt_json",
            "receipt_digest",
            "workspace_rebind_json",
            "workspace_rebind_digest",
            "canonical_effect",
            "created_at",
            "updated_at",
        )

        def transaction_row() -> dict[str, object]:
            connection = sqlite3.connect(str(fixture.store.paths.database))
            connection.row_factory = sqlite3.Row
            try:
                row = connection.execute(
                    "SELECT * FROM admission_canonical_transaction "
                    "WHERE transaction_id = ?",
                    (pending.transaction_id,),
                ).fetchone()
                assert row is not None
                return dict(row)
            finally:
                connection.close()

        def replace_transaction(values: dict[str, object]) -> None:
            connection = sqlite3.connect(str(fixture.store.paths.database))
            try:
                connection.execute(
                    "UPDATE admission_canonical_transaction SET "
                    + ", ".join(f"{column} = ?" for column in transaction_columns)
                    + " WHERE transaction_id = ?",
                    (
                        *(values[column] for column in transaction_columns),
                        pending.transaction_id,
                    ),
                )
                connection.commit()
            finally:
                connection.close()

        def durable_effect_state() -> tuple[object, ...]:
            connection = sqlite3.connect(str(fixture.store.paths.database))
            try:
                metadata = connection.execute(
                    "SELECT current_project_commit, current_root_digest, "
                    "canonical_authority_digest FROM workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                heads = tuple(
                    (
                        table,
                        tuple(
                            connection.execute(
                                f"SELECT object_id, revision, payload_digest FROM {table} "
                                "ORDER BY object_id"
                            )
                        ),
                    )
                    for table in (
                        "mission_head",
                        "branch_head",
                        "strategy_head",
                        "context_head",
                        "session_head",
                        "candidate_head",
                    )
                )
                return metadata, heads, self.target.read_bytes()
            finally:
                connection.close()

        def assert_corruption_fails_closed() -> None:
            before_effects = durable_effect_state()
            with self.assertRaises(WorkspaceIntegrityError):
                transaction_store.read_admission_canonical_transaction(
                    decision_id=decision.document["decision_id"]
                )
            with self.assertRaises(WorkspaceIntegrityError):
                transaction_store.read_nonterminal_admission_canonical_transaction()
            with self.assertRaises(WorkspaceIntegrityError):
                transaction_store.advance_admission_canonical_transaction(
                    decision,
                    repo_root=self.root,
                    lease=fixture.lease,
                    actor="autonomous-admission-controller",
                )
            self.assertEqual(durable_effect_state(), before_effects)

        persisted_pending = transaction_row()
        forged_close = deep_thaw(pending.intent)
        forged_close["mission_close_transition"]["parameters"][
            "mission_id"
        ] = "mission.forged"
        forged_close_bytes = canonical_json_bytes(forged_close)
        changed_close = dict(persisted_pending)
        changed_close.update(
            {
                "intent_json": forged_close_bytes.decode("utf-8"),
                "intent_digest": _sha256(forged_close_bytes),
            }
        )
        replace_transaction(changed_close)
        assert_corruption_fails_closed()
        replace_transaction(persisted_pending)

        forged_receipt = {"forged": "applied"}
        forged_receipt_bytes = canonical_json_bytes(forged_receipt)
        forged_applied = dict(persisted_pending)
        forged_applied.update(
            {
                "lifecycle": "applied",
                "receipt_json": forged_receipt_bytes.decode("utf-8"),
                "receipt_digest": _sha256(forged_receipt_bytes),
                "canonical_effect": "exact_authorized_delta",
            }
        )
        replace_transaction(forged_applied)
        assert_corruption_fails_closed()
        replace_transaction(persisted_pending)

        forged_rebind = {"forged": "rebound"}
        forged_rebind_bytes = canonical_json_bytes(forged_rebind)
        forged_rebound = dict(forged_applied)
        forged_rebound.update(
            {
                "lifecycle": "rebound",
                "workspace_rebind_json": forged_rebind_bytes.decode("utf-8"),
                "workspace_rebind_digest": _sha256(forged_rebind_bytes),
            }
        )
        replace_transaction(forged_rebound)
        assert_corruption_fails_closed()
        replace_transaction(persisted_pending)

        corrupt = sqlite3.connect(str(fixture.store.paths.database))
        try:
            corrupt.execute(
                "INSERT INTO admission_canonical_transaction("
                "transaction_id, decision_id, decision_digest, case_id, "
                "candidate_id, candidate_revision, candidate_digest, mission_id, "
                "mission_close_transition_digest, intent_json, intent_digest, "
                "successor_json, successor_digest, canonical_pre_digest, "
                "canonical_post_digest, lifecycle, receipt_json, receipt_digest, "
                "workspace_rebind_json, workspace_rebind_digest, canonical_effect, "
                "created_at, updated_at) "
                "SELECT 'canonical-txn:corrupt', 'decision.corrupt', ?, case_id, "
                "candidate_id, candidate_revision, candidate_digest, mission_id, ?, "
                "intent_json, ?, successor_json, successor_digest, "
                "canonical_pre_digest, canonical_post_digest, lifecycle, receipt_json, "
                "receipt_digest, workspace_rebind_json, workspace_rebind_digest, "
                "canonical_effect, created_at, updated_at "
                "FROM admission_canonical_transaction WHERE transaction_id = ?",
                (
                    "a" * 64,
                    "b" * 64,
                    "c" * 64,
                    pending.transaction_id,
                ),
            )
            corrupt.commit()
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "multiple nonterminal canonical Admission transactions",
            ):
                transaction_store.read_nonterminal_admission_canonical_transaction()
            corrupt.execute(
                "DELETE FROM admission_canonical_transaction "
                "WHERE transaction_id = 'canonical-txn:corrupt'"
            )
            corrupt.commit()
        finally:
            corrupt.close()

        def crash_after_replace(stage, _details) -> None:
            if stage == "after_replace":
                raise LostReply("after canonical replace")

        with self.assertRaisesRegex(LostReply, "after canonical replace"):
            transaction_store.advance_admission_canonical_transaction(
                decision,
                repo_root=self.root,
                lease=fixture.lease,
                actor="autonomous-admission-controller",
                canonical_fault_hook=crash_after_replace,
            )
        still_pending = transaction_store.read_admission_canonical_transaction(
            decision_id=decision.document["decision_id"]
        )
        self.assertEqual(still_pending.lifecycle, "pending")
        self.assertEqual(self.target.read_bytes(), successor_bytes)

        persist_receipt = transaction_store.persist_admission_canonical_receipt

        def lose_receipt_reply(*args, **kwargs):
            persist_receipt(*args, **kwargs)
            raise LostReply("after receipt commit")

        with (
            patch.object(
                transaction_store,
                "persist_admission_canonical_receipt",
                side_effect=lose_receipt_reply,
            ),
            self.assertRaisesRegex(LostReply, "after receipt commit"),
        ):
            transaction_store.advance_admission_canonical_transaction(
                decision,
                repo_root=self.root,
                lease=fixture.lease,
                actor="autonomous-admission-controller",
            )
        applied = transaction_store.read_admission_canonical_transaction(
            decision_id=decision.document["decision_id"]
        )
        self.assertEqual(applied.lifecycle, "applied")
        self.assertEqual(
            transaction_store.read_nonterminal_admission_canonical_transaction().digest_sha256,
            applied.digest_sha256,
        )

        persisted_applied = transaction_row()
        changed_receipt = deep_thaw(applied.receipt)
        changed_receipt["changed_pointers"] = ["/forged"]
        receipt_material = {
            key: value
            for key, value in changed_receipt.items()
            if key not in {"receipt_id", "contract_schema_sha256"}
        }
        changed_receipt["receipt_id"] = (
            "canonical-commit:" + _sha256(canonical_json_bytes(receipt_material))
        )
        changed_receipt_bytes = canonical_json_bytes(changed_receipt)
        changed_applied = dict(persisted_applied)
        changed_applied.update(
            {
                "receipt_json": changed_receipt_bytes.decode("utf-8"),
                "receipt_digest": _sha256(changed_receipt_bytes),
            }
        )
        replace_transaction(changed_applied)
        assert_corruption_fails_closed()
        replace_transaction(persisted_applied)

        complete_rebind = transaction_store.complete_admission_canonical_rebind

        def lose_rebind_reply(*args, **kwargs):
            complete_rebind(*args, **kwargs)
            raise LostReply("after rebind commit")

        with (
            patch.object(
                transaction_store,
                "complete_admission_canonical_rebind",
                side_effect=lose_rebind_reply,
            ),
            self.assertRaisesRegex(LostReply, "after rebind commit"),
        ):
            transaction_store.advance_admission_canonical_transaction(
                decision,
                repo_root=self.root,
                lease=fixture.lease,
                actor="autonomous-admission-controller",
            )
        committed = transaction_store.read_admission_canonical_transaction(
            decision_id=decision.document["decision_id"]
        )
        self.assertEqual(committed.lifecycle, "rebound")
        self.assertIsNone(
            transaction_store.read_nonterminal_admission_canonical_transaction()
        )

        persisted_rebound = transaction_row()
        changed_rebind = deep_thaw(committed.workspace_rebind)
        changed_rebind["mission_lifecycle"] = "forged"
        changed_rebind_bytes = canonical_json_bytes(changed_rebind)
        changed_rebound = dict(persisted_rebound)
        changed_rebound.update(
            {
                "workspace_rebind_json": changed_rebind_bytes.decode("utf-8"),
                "workspace_rebind_digest": _sha256(changed_rebind_bytes),
            }
        )
        replace_transaction(changed_rebound)
        assert_corruption_fails_closed()
        replace_transaction(persisted_rebound)
        self.assertEqual(
            committed.receipt["full_rh_a1_binding_digest"],
            open_binding.digest_sha256,
        )
        self.assertEqual(
            committed.receipt["full_rh_a1_resolution_digest"],
            resolved.resolution_digest,
        )
        rebound = transaction_store.read_mission_runtime_snapshot()
        self.assertEqual(
            rebound.mission_bundle.document["missions"][0]["lifecycle"],
            "closed",
        )
        self.assertEqual(
            rebound.canonical_state_sha256,
            decision.document["canonical_poststate"]["raw_sha256"],
        )
        integrity = transaction_store.verify_integrity()
        self.assertEqual(integrity.current_project_commit, committed.project_commit)
        self.assertEqual(
            integrity.current_root_digest,
            committed.root_digest,
        )

        rebind = deep_thaw(committed.workspace_rebind)
        historical_closure_id = str(
            candidate.document["evidence_closure"]["closure_id"]
        )
        current_metadata = transaction_store.read_metadata()
        source_commit, _archive_bound = resolve_verified_test_source_commit(REPO_ROOT)
        with patch(
            "research_core.workspace_recovery._git_head",
            return_value=source_commit,
        ):
            backup = create_bound_backup(
                store=transaction_store,
                cas=EvidenceCAS(transaction_store.paths),
                backup_id="post-rebind-historical-closure",
                authority_repo_root=self.root,
                closure_id=historical_closure_id,
            )
            self.addCleanup(
                _remove_tree,
                backup.path,
                owned_parent=transaction_store.paths.backups,
                ignore_errors=True,
            )
            verified_backup = verify_backup_set(backup.path)
            restored = prepare_side_by_side_restore(
                backup=verified_backup,
                authority_repo_root=self.root,
            )
            self.addCleanup(
                _remove_tree,
                restored.root,
                owned_parent=transaction_store.paths.recovery,
                ignore_errors=True,
            )
            verify_restored_workspace(restored)
        closure_authority_at_write = _sha256(
            canonical_json_bytes(
                deep_thaw(backup.manifest.closure.canonical_pre_state)
            )
        )
        self.assertEqual(
            closure_authority_at_write,
            rebind["workspace_prestate"]["canonical_authority_digest"],
        )
        self.assertEqual(
            backup.manifest.store.canonical_authority_digest,
            rebind["post_canonical_authority_digest"],
        )
        self.assertEqual(
            backup.manifest.store.canonical_authority_digest,
            current_metadata["canonical_authority_digest"],
        )
        self.assertNotEqual(
            closure_authority_at_write,
            backup.manifest.store.canonical_authority_digest,
        )
        self.assertEqual(
            verified_backup.manifest.manifest_sha256,
            backup.manifest.manifest_sha256,
        )
        self.assertFalse(restored.mission_auto_resume)
        self.assertFalse(restored.selected_live_root)

        reopened = type(transaction_store).open(transaction_store.paths)
        replay_decision = reopened.read_admission_decision(
            decision_id=decision.document["decision_id"],
            repo_root=self.root,
        )
        replayed = reopened.advance_admission_canonical_transaction(
            replay_decision,
            repo_root=self.root,
            lease=fixture.lease,
            actor="autonomous-admission-controller",
        )
        self.assertEqual(replayed.lifecycle, "rebound")
        self.assertEqual(
            replayed.digest_sha256,
            committed.digest_sha256,
        )

    def test_crash_before_replace_is_no_effect_then_retries_once(self) -> None:
        class InjectedCrash(RuntimeError):
            pass

        def crash(stage, _details) -> None:
            if stage == "after_temporary_fsynced":
                raise InjectedCrash("before replace")

        with self.assertRaisesRegex(InjectedCrash, "before replace"):
            apply_canonical_state_transaction(
                repo_root=self.root,
                decision=self.decision,
                successor_bytes=self.successor_bytes,
                fault_hook=crash,
            )
        self.assertEqual(self.target.read_bytes(), self.prestate_bytes)

        retried = apply_canonical_state_transaction(
            repo_root=self.root,
            decision=self.decision,
            successor_bytes=self.successor_bytes,
        )
        self.assertTrue(retried.wrote_bytes)
        self.assertEqual(self.target.read_bytes(), self.successor_bytes)

    def test_crash_after_replace_recovers_without_second_write(self) -> None:
        class LostReply(RuntimeError):
            pass

        def crash(stage, _details) -> None:
            if stage == "after_replace":
                raise LostReply("after replace")

        with self.assertRaisesRegex(LostReply, "after replace"):
            apply_canonical_state_transaction(
                repo_root=self.root,
                decision=self.decision,
                successor_bytes=self.successor_bytes,
                fault_hook=crash,
            )
        self.assertEqual(self.target.read_bytes(), self.successor_bytes)

        recovered = apply_canonical_state_transaction(
            repo_root=self.root,
            decision=self.decision,
            successor_bytes=self.successor_bytes,
        )
        self.assertFalse(recovered.wrote_bytes)
        self.assertTrue(recovered.recovered_poststate)

    def test_exact_byte_cas_rejects_concurrent_change_without_overwrite(self) -> None:
        concurrent_bytes = self.prestate_bytes + b"\n"

        def change_target(stage, _details) -> None:
            if stage == "after_temporary_fsynced":
                self.target.write_bytes(concurrent_bytes)

        with self.assertRaises(CanonicalStateTransactionError) as raised:
            apply_canonical_state_transaction(
                repo_root=self.root,
                decision=self.decision,
                successor_bytes=self.successor_bytes,
                fault_hook=change_target,
            )
        self.assertEqual(
            raised.exception.code,
            "canonical_transaction_compare_and_swap_failed",
        )
        self.assertEqual(self.target.read_bytes(), concurrent_bytes)

    def test_single_cross_process_lease_rejects_parallel_writer(self) -> None:
        lock_path = self.root / CANONICAL_STATE_TRANSACTION_LOCK_REPO_PATH
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with acquire_kernel_lease(
            lock_path,
            format_name=CANONICAL_STATE_TRANSACTION_LEASE_FORMAT,
            scope=deep_thaw(canonical_state_transaction_lease_scope()),
        ):
            with self.assertRaises(CanonicalStateTransactionError) as raised:
                apply_canonical_state_transaction(
                    repo_root=self.root,
                    decision=self.decision,
                    successor_bytes=self.successor_bytes,
                )
        self.assertEqual(raised.exception.code, "kernel_lease_busy")
        self.assertEqual(self.target.read_bytes(), self.prestate_bytes)

    def test_successor_bytes_and_fixed_target_are_not_caller_selectable(self) -> None:
        altered = self.successor_bytes + b"\n"
        with self.assertRaises(CanonicalStateTransactionError) as raised:
            apply_canonical_state_transaction(
                repo_root=self.root,
                decision=self.decision,
                successor_bytes=altered,
            )
        self.assertEqual(
            raised.exception.code,
            "canonical_transaction_poststate_mismatch",
        )
        self.assertEqual(self.target.read_bytes(), self.prestate_bytes)

        backup = self.target.with_name("research_state.real.json")
        self.target.rename(backup)
        try:
            os.symlink(backup, self.target)
        except (OSError, NotImplementedError):
            backup.rename(self.target)
            self.skipTest("symlink creation is unavailable on this host")
        with self.assertRaises(CanonicalStateTransactionError) as unsafe:
            apply_canonical_state_transaction(
                repo_root=self.root,
                decision=self.decision,
                successor_bytes=self.successor_bytes,
            )
        self.assertEqual(unsafe.exception.code, "canonical_transaction_path_unsafe")
        self.assertEqual(backup.read_bytes(), self.prestate_bytes)


if __name__ == "__main__":
    unittest.main()
