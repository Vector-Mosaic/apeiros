from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.canonical_snapshot import load_legacy_campaign_snapshot  # noqa: E402
from research_core.card11_activation import (  # noqa: E402
    _issue_card11_activation_permit,
)
from research_core.card11_lifecycle import (  # noqa: E402
    Card11LifecycleError,
    classify_card11_bootstrap,
    create_card11_started_receipt,
    exchange_card11_provisioning_grant,
    prepare_card11_control_paths,
)
from research_core.card11_qualification import build_card11_disposable_plan  # noqa: E402
from research_core.workspace_operation_lease import (  # noqa: E402
    KernelLeaseError,
    acquire_kernel_lease,
)
from research_core.workspace_paths import _issue_principal_attestation  # noqa: E402
from research_core.workspace_recovery import _remove_tree  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    WorkspaceIntegrityError,
    WorkspaceStore,
)
from research_core_test_support import bind_verified_card11_test_source  # noqa: E402


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class Card11LifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.source_binding = cls.enterClassContext(
            bind_verified_card11_test_source(REPO_ROOT)
        )
        cls.source_commit = cls.source_binding.source_commit

    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="codex-card11-lifecycle-")).resolve()
        self.addCleanup(self._cleanup_base)
        self.principal = _issue_principal_attestation(
            {
                "host_name": "CARD11-LIFECYCLE-HOST",
                "principal_name": "card11-lifecycle-operator",
                "principal_sid": "S-1-5-21-card11-lifecycle",
                "session_id": 12,
                "process_id": os.getpid(),
            }
        )

    def _cleanup_base(self) -> None:
        vector_root = self.base / "VectorMosaic"
        if vector_root.exists() or vector_root.is_symlink():
            _remove_tree(vector_root, owned_parent=self.base, ignore_errors=False)
        if self.base.exists():
            shutil.rmtree(self.base)

    def _plan_and_permit(self, operation_id: str):
        with patch(
            "research_core.card11_qualification._verify_clean_worktree"
        ):
            plan, paths, _ = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=self.source_commit,
                disposable_base=self.base,
                principal_attestation=self.principal,
                operation_id=operation_id,
                execution_role="software_replica",
            )
        permit = _issue_card11_activation_permit(
            plan=plan,
            principal_attestation_digest=self.principal.sha256,
            approval_capability_digest=_sha256(b"lifecycle approval capability"),
            approval_checkpoint_ref="approval-checkpoint:software-test:lifecycle",
            permit_id=f"permit.software-test.{operation_id}",
        )
        return plan, paths, permit

    @staticmethod
    def _lease_scope(plan, paths) -> dict[str, str]:
        return {
            "project_id": str(plan.document["project_id"]),
            "trusted_base_identity": paths.known_folder_base_identity,
            "logical_root_suffix": paths.root_relative_suffix,
        }

    def test_permit_grant_and_lease_are_one_use_and_cross_lease_safe(self) -> None:
        operation_id = "card11.lifecycle.one-use"
        plan, paths, permit = self._plan_and_permit(operation_id)
        prepare_card11_control_paths(paths)
        lease = None
        with acquire_kernel_lease(
            paths.control.activation_lock,
            format_name="mathematical-research-card11-activation-v1",
            scope=self._lease_scope(plan, paths),
        ) as held:
            lease = held
            grant = create_card11_started_receipt(
                paths=paths,
                plan=plan,
                permit=permit,
                held_lease=held,
            )
            self.assertEqual(
                classify_card11_bootstrap(paths, operation_id=operation_id).classification,
                "incomplete_started_only",
            )
            with self.assertRaises(Card11LifecycleError) as permit_reuse:
                create_card11_started_receipt(
                    paths=paths,
                    plan=plan,
                    permit=permit,
                    held_lease=held,
                )
            self.assertEqual(permit_reuse.exception.code, "card11_operation_exists")

            wrong_lock = paths.control.root / "wrong-activation.lock"
            with acquire_kernel_lease(
                wrong_lock,
                format_name="mathematical-research-card11-wrong-lease-v1",
                scope={"purpose": "cross-lease-falsifier"},
            ) as wrong_lease:
                with self.assertRaises(Card11LifecycleError) as cross_lease:
                    exchange_card11_provisioning_grant(
                        grant=grant,
                        paths=paths,
                        plan=plan,
                        permit=permit,
                        held_lease=wrong_lease,
                    )
                self.assertEqual(cross_lease.exception.code, "card11_grant_unavailable")

            capability = exchange_card11_provisioning_grant(
                grant=grant,
                paths=paths,
                plan=plan,
                permit=permit,
                held_lease=held,
            )
            capability.verify_issued()
            with self.assertRaises(Card11LifecycleError) as grant_reuse:
                exchange_card11_provisioning_grant(
                    grant=grant,
                    paths=paths,
                    plan=plan,
                    permit=permit,
                    held_lease=held,
                )
            self.assertEqual(grant_reuse.exception.code, "card11_grant_unavailable")

        assert lease is not None
        with self.assertRaises(KernelLeaseError) as released_lease:
            lease.assert_held()
        self.assertEqual(released_lease.exception.code, "kernel_lease_not_held")

    def test_bootstrap_classifier_covers_absent_started_partial_and_unbound_root(self) -> None:
        operation_id = "card11.lifecycle.crash-states"
        plan, paths, permit = self._plan_and_permit(operation_id)
        self.assertEqual(
            classify_card11_bootstrap(paths, operation_id=operation_id).classification,
            "absent",
        )
        prepare_card11_control_paths(paths)
        with acquire_kernel_lease(
            paths.control.activation_lock,
            format_name="mathematical-research-card11-activation-v1",
            scope=self._lease_scope(plan, paths),
        ) as held:
            create_card11_started_receipt(
                paths=paths,
                plan=plan,
                permit=permit,
                held_lease=held,
            )
            self.assertEqual(
                classify_card11_bootstrap(paths, operation_id=operation_id).classification,
                "incomplete_started_only",
            )
            paths.workspace.root.mkdir(parents=True, exist_ok=False)
            self.assertEqual(
                classify_card11_bootstrap(paths, operation_id=operation_id).classification,
                "incomplete_partial_root",
            )

        self._cleanup_base()
        self.base.mkdir()
        second_plan, second_paths, _ = self._plan_and_permit(
            "card11.lifecycle.root-without-started"
        )
        del second_plan
        second_paths.workspace.root.mkdir(parents=True, exist_ok=False)
        self.assertEqual(
            classify_card11_bootstrap(
                second_paths,
                operation_id="card11.lifecycle.root-without-started",
            ).classification,
            "ambiguous_root_without_started",
        )

        self._cleanup_base()
        self.base.mkdir()
        orphan_id = "card11.lifecycle.operation-directory-only"
        _, orphan_paths, _ = self._plan_and_permit(orphan_id)
        prepare_card11_control_paths(orphan_paths)
        orphan_paths.control.for_operation(orphan_id).root.mkdir()
        orphan = classify_card11_bootstrap(orphan_paths, operation_id=orphan_id)
        self.assertEqual(orphan.classification, "incomplete_operation_directory")
        self.assertFalse(orphan.accepted)

    def test_initialized_root_without_closeout_is_blocked_incomplete(self) -> None:
        operation_id = "card11.lifecycle.initialized-no-closeout"
        plan, paths, permit = self._plan_and_permit(operation_id)
        prepare_card11_control_paths(paths)
        loaded = load_legacy_campaign_snapshot(
            REPO_ROOT,
            source_commit=self.source_commit,
        )
        self.assertTrue(loaded.ok, loaded.failure)
        snapshot = loaded.value
        assert snapshot is not None
        with acquire_kernel_lease(
            paths.control.activation_lock,
            format_name="mathematical-research-card11-activation-v1",
            scope=self._lease_scope(plan, paths),
        ) as held:
            grant = create_card11_started_receipt(
                paths=paths,
                plan=plan,
                permit=permit,
                held_lease=held,
            )
            provisioning = exchange_card11_provisioning_grant(
                grant=grant,
                paths=paths,
                plan=plan,
                permit=permit,
                held_lease=held,
            )
            store = WorkspaceStore.initialize_card11(
                paths.workspace,
                project_id=str(plan.document["project_id"]),
                canonical_authority=snapshot.authority_vector.to_mapping(),
                actor=str(plan.document["actor"]),
                activation_plan=plan,
                provisioning_capability=provisioning,
                held_lease=held,
            )
            workspace_snapshot = store.read_card11_workspace_snapshot()
            workspace_snapshot.verify_issued()
            self.assertEqual(workspace_snapshot.lifecycle, "offline")
            self.assertIsNone(workspace_snapshot.current_writer_epoch)
            self.assertTrue(
                all(
                    count == 0
                    for count in workspace_snapshot.launch_capable_record_counts.values()
                )
            )
            self.assertIn(
                "writer_not_claimed", workspace_snapshot.zero_launch_reasons
            )
            state = classify_card11_bootstrap(paths, operation_id=operation_id)
            self.assertEqual(state.classification, "initialized_incomplete")
            self.assertFalse(state.accepted)

        with acquire_kernel_lease(
            paths.control.activation_lock,
            format_name="mathematical-research-card11-activation-v1",
            scope=self._lease_scope(plan, paths),
        ) as replacement_lease:
            with self.assertRaises(WorkspaceIntegrityError):
                store.issue_card11_store_capability(
                    capability_kind="claim_writer",
                    held_lease=replacement_lease,
                )


if __name__ == "__main__":
    unittest.main()
