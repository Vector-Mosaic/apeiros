from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.card11_activation import (  # noqa: E402
    Card11ActivationPlan,
    Card11QualificationAuthorizationEnvelope,
    _issue_card11_activation_permit,
    build_card11_qualification_descendant_proof,
    stable_card11_principal_identity,
    stable_card11_principal_ref,
)
from research_core.canonical_snapshot import CANONICAL_STATE_REPO_PATH  # noqa: E402
from research_core.card11_lifecycle import classify_card11_bootstrap  # noqa: E402
from research_core.card11_qualification import (  # noqa: E402
    Card11QualificationError,
    _verify_clean_worktree,
    _verify_executing_checkout,
    build_card11_disposable_plan,
    build_card11_qualification_authorization_envelope,
)
from research_core.card11_replica_qualification import (  # noqa: E402
    execute_next_card11_replica,
    preregister_card11_replica_cohort,
)
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePaths,
    _issue_principal_attestation,
)
from research_core.workspace_recovery import (  # noqa: E402
    _remove_tree,
    prepare_side_by_side_restore,
    verify_backup_set,
    verify_restored_workspace,
)
from research_core.workspace_schema import open_snapshot_connection  # noqa: E402
from research_core.workspace_store import WorkspaceIntegrityError, WorkspaceStore  # noqa: E402
from research_core_test_support import (  # noqa: E402
    TestSourceBindingError,
    bind_verified_card11_test_source,
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class Card11QualificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.source_binding = cls.enterClassContext(
            bind_verified_card11_test_source(REPO_ROOT)
        )
        cls.source_commit = cls.source_binding.source_commit

    def setUp(self) -> None:
        self.parent = Path(
            tempfile.mkdtemp(prefix="codex-card11-qualification-")
        ).resolve()
        self.bases = tuple(self.parent / f"replica-{index}" for index in (1, 2, 3))
        for base in self.bases:
            base.mkdir()
        self.base = self.bases[0]
        self.addCleanup(self._cleanup_base)
        self.principal = _issue_principal_attestation(
            {
                "host_name": "CARD11-TEST-HOST",
                "principal_name": "card11-test-operator",
                "principal_sid": "S-1-5-21-card11-test",
                "session_id": 11,
                "process_id": os.getpid(),
            }
        )

    def _cleanup_base(self) -> None:
        for base in self.bases:
            vector_root = base / "VectorMosaic"
            if vector_root.exists() or vector_root.is_symlink():
                _remove_tree(vector_root, owned_parent=base, ignore_errors=False)
        if self.parent.exists():
            shutil.rmtree(self.parent)

    def _plan_and_permit(self, operation_id: str):
        with patch(
            "research_core.card11_qualification._verify_clean_worktree"
        ):
            built = tuple(
                build_card11_disposable_plan(
                    repo_root=REPO_ROOT,
                    source_commit=self.source_commit,
                    disposable_base=base,
                    principal_attestation=self.principal,
                    operation_id=(
                        operation_id
                        if index == 1
                        else f"{operation_id}.replica-{index}"
                    ),
                    execution_role="software_replica",
                )
                for index, base in enumerate(self.bases, start=1)
            )
        plan, paths, preview = built[0]
        preregistration = preregister_card11_replica_cohort(
            cohort_id=f"test-{operation_id}",
            plans_and_paths=tuple((item[0], item[1]) for item in built),
            attempt_journal_path=self.parent / f"{operation_id}-attempts.jsonl",
        )
        permit = _issue_card11_activation_permit(
            plan=plan,
            principal_attestation_digest=self.principal.sha256,
            approval_capability_digest=_sha256(b"test approval capability"),
            approval_checkpoint_ref="approval-checkpoint:software-test:card11",
            permit_id=f"permit.software-test.{operation_id}",
        )
        return plan, paths, preview, permit, preregistration

    def _parent_and_owner_child(self):
        parent_issued_at = datetime.fromisoformat(
            self.principal.issued_at.replace("Z", "+00:00")
        )
        child_issued_at = (parent_issued_at + timedelta(microseconds=1)).isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z")
        with patch(
            "research_core.workspace_paths._utc_now", return_value=child_issued_at
        ):
            child_principal = _issue_principal_attestation(
                {
                    "host_name": self.principal.host_name,
                    "principal_name": self.principal.principal_name,
                    "principal_sid": self.principal.principal_sid,
                    "session_id": self.principal.session_id,
                    "process_id": os.getpid(),
                }
            )
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            parent, parent_paths, _parent_preview = (
                build_card11_qualification_authorization_envelope(
                    repo_root=REPO_ROOT,
                    source_commit=self.source_commit,
                    disposable_base=self.base,
                    principal_attestation=self.principal,
                    authorization_id="card11-preauthorization-test",
                    validity_minutes=120,
                )
            )
            plan, paths, _preview = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=self.source_commit,
                disposable_base=self.base,
                principal_attestation=child_principal,
                operation_id="card11-qualification-preauthorized-test",
                validity_minutes=30,
                execution_role="owner_boundary_dry_run",
            )
        self.assertEqual(parent_paths, paths)
        subject = {
            "schemaVersion": 1,
            "kind": "card11_disposable_qualification_packet",
            "packetSha256": plan.document["approval_packet_digest"],
            "sourceCommit": plan.document["source_commit"],
            "hostPrincipalRef": f"principal-attestation:{child_principal.sha256}",
            "command": "qualify",
            "expiresAt": plan.document["expires_at"],
            "nonce": "card11.0123456789abcdef",
        }
        return parent, plan, paths, subject, child_principal

    def test_upfront_parent_is_finite_stable_identity_bound_and_non_executable(
        self,
    ) -> None:
        parent, plan, paths, subject, child_principal = self._parent_and_owner_child()
        document = parent.document
        self.assertEqual(document["approval_mode"], "planned_upfront_once")
        self.assertEqual(document["allowed_effect"]["maximum_child_operations"], 1)
        self.assertEqual(document["allowed_effect"]["maximum_retry_count"], 0)
        self.assertFalse(document["live_activation_authorized"])
        self.assertFalse(document["c11_h_authorized"])
        self.assertEqual(document["mathematical_effect"], "none")

        self.assertNotEqual(self.principal.sha256, child_principal.sha256)
        self.assertEqual(
            stable_card11_principal_ref(
                stable_card11_principal_identity(self.principal)
            ),
            stable_card11_principal_ref(
                stable_card11_principal_identity(child_principal)
            ),
        )

        proof = build_card11_qualification_descendant_proof(
            parent=parent,
            plan=plan,
            principal_attestation=child_principal,
            paths=paths,
            child_leaf_subject=subject,
        )
        self.assertEqual(proof.document["parent_envelope_sha256"], parent.digest_sha256)
        self.assertEqual(proof.document["child_operation_count"], 1)
        self.assertEqual(proof.document["retry_count"], 0)
        self.assertFalse(proof.document["c11_h_authorized"])

    def test_descendant_rejects_equality_widening_and_stale_source(self) -> None:
        parent, plan, paths, subject, child_principal = self._parent_and_owner_child()
        proof = build_card11_qualification_descendant_proof(
            parent=parent,
            plan=plan,
            principal_attestation=child_principal,
            paths=paths,
            child_leaf_subject=subject,
        )
        equal = deep_thaw(proof.document)
        equal["child_plan_sha256"] = parent.digest_sha256
        with self.assertRaisesRegex(ValueError, "cannot equal"):
            type(proof).from_document(equal)

        narrower_capacity = deep_thaw(parent.document)
        narrower_capacity["capacity_policy"]["maximum_root_bytes"] = 1
        capacity_parent = Card11QualificationAuthorizationEnvelope.from_document(
            narrower_capacity
        )
        with self.assertRaisesRegex(Exception, "capacity ceilings widen"):
            build_card11_qualification_descendant_proof(
                parent=capacity_parent,
                plan=plan,
                principal_attestation=child_principal,
                paths=paths,
                child_leaf_subject=subject,
            )

        stale = deep_thaw(parent.document)
        stale["source_bindings"]["source_commit"] = "f" * 40
        stale_parent = Card11QualificationAuthorizationEnvelope.from_document(stale)
        with self.assertRaisesRegex(Exception, "source differs"):
            build_card11_qualification_descendant_proof(
                parent=stale_parent,
                plan=plan,
                principal_attestation=child_principal,
                paths=paths,
                child_leaf_subject=subject,
            )

    def test_descendant_rejects_wrong_principal_actor_root_expiry_and_c11_h(
        self,
    ) -> None:
        parent, plan, paths, subject, child_principal = self._parent_and_owner_child()
        wrong_principal = _issue_principal_attestation(
            {
                "host_name": self.principal.host_name,
                "principal_name": self.principal.principal_name,
                "principal_sid": "S-1-5-21-wrong-card11-test",
                "session_id": self.principal.session_id,
                "process_id": os.getpid(),
            }
        )
        with self.assertRaisesRegex(Exception, "principal differs"):
            build_card11_qualification_descendant_proof(
                parent=parent,
                plan=plan,
                principal_attestation=wrong_principal,
                paths=paths,
                child_leaf_subject=subject,
            )

        forged_actor_document = deep_thaw(plan.document)
        forged_actor_document["actor"] = "forged-card11-actor"
        forged_actor = Card11ActivationPlan.from_document(forged_actor_document)
        with self.assertRaisesRegex(Exception, "principal differs"):
            build_card11_qualification_descendant_proof(
                parent=parent,
                plan=forged_actor,
                principal_attestation=child_principal,
                paths=paths,
                child_leaf_subject=subject,
            )

        with patch("research_core.card11_qualification._verify_clean_worktree"):
            _other_plan, other_paths, _preview = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=self.source_commit,
                disposable_base=self.bases[1],
                principal_attestation=child_principal,
                operation_id="card11-qualification-wrong-root",
                validity_minutes=30,
                execution_role="owner_boundary_dry_run",
            )
        with self.assertRaisesRegex(Exception, "path or physical identity differs"):
            build_card11_qualification_descendant_proof(
                parent=parent,
                plan=plan,
                principal_attestation=child_principal,
                paths=other_paths,
                child_leaf_subject=subject,
            )

        expired = deep_thaw(parent.document)
        old_created = datetime.now(timezone.utc) - timedelta(hours=2)
        expired["created_at"] = old_created.isoformat(timespec="milliseconds").replace(
            "+00:00", "Z"
        )
        expired["expires_at"] = (old_created + timedelta(hours=1)).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z")
        expired_parent = Card11QualificationAuthorizationEnvelope.from_document(expired)
        with self.assertRaisesRegex(Exception, "has expired"):
            build_card11_qualification_descendant_proof(
                parent=expired_parent,
                plan=plan,
                principal_attestation=child_principal,
                paths=paths,
                child_leaf_subject=subject,
            )

        c11_h = deep_thaw(parent.document)
        c11_h["c11_h_authorized"] = True
        with self.assertRaisesRegex(ValueError, "cannot authorize C11-H"):
            Card11QualificationAuthorizationEnvelope.from_document(c11_h)

    def test_complete_disposable_qualification_is_exact_and_proof_neutral(self) -> None:
        operation_id = "card11.qualification.complete"
        plan, paths, preview, permit, preregistration = self._plan_and_permit(
            operation_id
        )
        canonical_path = REPO_ROOT / CANONICAL_STATE_REPO_PATH
        campaign_path = REPO_ROOT / Path(*str(plan.document["campaign_path"]).split("/"))
        protocol_path = REPO_ROOT / Path(*str(plan.document["protocol_path"]).split("/"))
        authority_before = {
            "canonical": canonical_path.read_bytes(),
            "campaign": campaign_path.read_bytes(),
            "protocol": protocol_path.read_bytes(),
        }

        # The source checkout is intentionally dirty while this implementation
        # test is developed. The clean-check itself is exercised independently
        # below; accepted C11-G runs execute without this test-only patch.
        with patch(
            "research_core.card11_qualification._verify_clean_worktree"
        ) as clean_gate:
            evidence = execute_next_card11_replica(
                repo_root=REPO_ROOT,
                preregistration=preregistration,
                permit=permit,
                principal_attestation=self.principal,
            )
            result = evidence.result
        self.assertEqual(clean_gate.call_count, 2)

        self.assertEqual(result.bootstrap_classification, "completed")
        self.assertEqual(result.operation_id, operation_id)
        self.assertEqual(result.activation_plan_digest, plan.digest_sha256)
        self.assertEqual(
            plan.document["schema_version"],
            "mathematical_research.card11_activation_plan.v2",
        )
        self.assertEqual(
            preview["schema_version"],
            "mathematical_research.card11_review_envelope.v2",
        )
        self.assertEqual(
            preview["review_packet"]["schema_version"],
            "mathematical_research.card11_pre_activation_packet.v2",
        )
        self.assertEqual(
            preview["review_packet"]["live_activation_authorized"], False
        )
        self.assertEqual(
            preview["review_packet"]["safe_default"],
            "no_action_on_missing_rejected_expired_or_mismatched_approval",
        )
        self.assertIsNone(
            preview["review_packet"]["process_configuration"]["scalar_rollup"]
        )
        self.assertEqual(
            preview["packet_sha256"],
            _sha256(canonical_json_bytes(preview["review_packet"])),
        )
        self.assertEqual(
            set(preview["review_packet"]["process_configuration"]["findings"]),
            {
                "protocol_validity",
                "hard_safety",
                "unresolved_objection",
            },
        )
        self.assertEqual(
            preview["review_packet"]["verification_and_readback"],
            {
                "exact_source_precheck": "required_before_authorization",
                "fresh_principal_attestation": "required_before_effect",
                "fresh_disposable_root_resolution": "required_before_effect",
                "post_closeout_source_recapture": "required",
                "retained_readback": "required",
            },
        )
        self.assertEqual(
            (result.canonical_effect, result.coordination_effect, result.mathematical_effect),
            ("none", "none", "none"),
        )
        readback = result.readback_body.document
        for effect in (
            "provider_effect",
            "public_effect",
            "live_root_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            self.assertEqual(readback[effect], "none")
        self.assertEqual(readback["canonical_before_sha256"], readback["canonical_after_sha256"])
        self.assertEqual(readback["campaign_before_sha256"], readback["campaign_after_sha256"])
        self.assertEqual(readback["protocol_before_sha256"], readback["protocol_after_sha256"])
        self.assertEqual(
            authority_before,
            {
                "canonical": canonical_path.read_bytes(),
                "campaign": campaign_path.read_bytes(),
                "protocol": protocol_path.read_bytes(),
            },
        )

        current_workspace_paths = WorkspacePaths.from_root(paths.workspace.root)
        store = WorkspaceStore.open(
            current_workspace_paths,
            expected_project_id=str(plan.document["project_id"]),
        )
        snapshot = store.read_card11_workspace_snapshot()
        snapshot.verify_issued()
        self.assertEqual(snapshot.snapshot_sha256, result.source_snapshot_digest)
        self.assertEqual(snapshot.lifecycle, "quiesced")
        self.assertIsNone(snapshot.current_writer_epoch)
        self.assertEqual(snapshot.writer_epoch_high_watermark, 1)
        self.assertEqual(snapshot.project_commit, 1)
        self.assertEqual(snapshot.strategy_record_count, 0)
        self.assertFalse(any(snapshot.launch_capable_record_counts.values()))

        with closing(open_snapshot_connection(paths.workspace.database)) as connection:
            exact_import_tables = (
                "blob",
                "evidence_item_revision",
                "evidence_blob",
                "provenance_event",
                "independence_disclosure",
                "closure_manifest",
                "card11_activation_binding",
                "card11_campaign_observation",
            )
            self.assertEqual(
                sum(
                    int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                    for table in exact_import_tables
                ),
                8,
            )
            self.assertTrue(
                all(
                    int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) == 1
                    for table in exact_import_tables
                )
            )
            forbidden_tables = (
                "mission_revision",
                "branch_revision",
                "strategy_revision",
                "context_revision",
                "session_revision",
                "candidate_revision",
                "reservation",
                "attempt_reference",
                "outbox_intent",
                "inbox_receipt",
            )
            self.assertTrue(
                all(
                    int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) == 0
                    for table in forbidden_tables
                )
            )
            self.assertEqual(
                int(connection.execute("SELECT COUNT(*) FROM mission_bundle_snapshot").fetchone()[0]),
                0,
            )

        with self.assertRaises(WorkspaceIntegrityError):
            store.read_metadata()
        with self.assertRaises(WorkspaceIntegrityError):
            store.load_verified_closure_bundle(
                cas=EvidenceCAS(current_workspace_paths),
                closure_id=f"closure.{operation_id}",
            )

        backup_path = paths.workspace.backups / f"card11-{operation_id}"
        backup = verify_backup_set(backup_path)
        self.assertEqual(
            backup.manifest.takeover_classification,
            "inspection_only_card11_observer",
        )
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=REPO_ROOT,
            expected_transition_head=snapshot.transition_head_digest,
            minimum_project_commit_id=snapshot.project_commit,
        )
        verify_restored_workspace(restored)
        self.assertFalse(restored.selected_live_root)
        self.assertFalse(restored.mission_auto_resume)

        operation = paths.control.for_operation(operation_id)
        self.assertTrue(operation.started.is_file())
        self.assertTrue(operation.closeout.is_file())
        self.assertEqual(result.closeout_receipt["lifecycle"], "completed")
        self.assertEqual(
            result.closeout_receipt["readback_body_digest"],
            result.readback_body.digest_sha256,
        )
        final = classify_card11_bootstrap(paths, operation_id=operation_id)
        self.assertTrue(final.accepted)

        retained_restore = result.readback_body.document["retained_restore"]
        restore_root = paths.workspace.root.joinpath(
            *retained_restore["relative_path"].split("/")
        )
        _remove_tree(
            restore_root,
            owned_parent=paths.workspace.recovery,
            ignore_errors=False,
        )
        missing_restore = classify_card11_bootstrap(
            paths, operation_id=operation_id
        )
        self.assertFalse(missing_restore.accepted)
        self.assertEqual(
            missing_restore.classification, "ambiguous_unreadable_root"
        )

        self._cleanup_base()
        self.assertFalse(self.base.exists())

    def test_source_execution_requires_same_checkout_and_clean_worktree(self) -> None:
        if self.source_binding.archive_bound:
            with self.assertRaises(Card11QualificationError) as unbound:
                _verify_executing_checkout(REPO_ROOT)
            self.assertEqual(
                unbound.exception.code, "card11_executing_checkout_unbound"
            )
            self.source_binding.verify_card11_source(
                REPO_ROOT,
                source_commit=self.source_commit,
                relative_paths=(CANONICAL_STATE_REPO_PATH,),
            )
            with self.assertRaises(TestSourceBindingError):
                self.source_binding.verify_card11_source(
                    self.base,
                    source_commit=self.source_commit,
                    relative_paths=(CANONICAL_STATE_REPO_PATH,),
                )
            with self.assertRaises(TestSourceBindingError):
                self.source_binding.verify_card11_source(
                    REPO_ROOT,
                    source_commit="0" * 40,
                    relative_paths=(CANONICAL_STATE_REPO_PATH,),
                )
            with self.assertRaises(TestSourceBindingError):
                self.source_binding.verify_card11_source(
                    REPO_ROOT,
                    source_commit=self.source_commit,
                    relative_paths=("missing-card11-source",),
                )
        else:
            _verify_executing_checkout(REPO_ROOT)
            with self.assertRaises(Card11QualificationError) as mismatch:
                _verify_executing_checkout(self.base)
            self.assertEqual(
                mismatch.exception.code, "card11_executing_checkout_mismatch"
            )

        git_root = self.base / "dirty-git-root"
        git_root.mkdir()
        subprocess.run(
            ["git", "init", "--quiet", str(git_root)],
            check=True,
            capture_output=True,
        )
        (git_root / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        with self.assertRaises(Card11QualificationError) as dirty:
            _verify_clean_worktree(git_root)
        self.assertEqual(dirty.exception.code, "card11_worktree_not_clean")

        with patch(
            "research_core.card11_qualification._verify_clean_worktree"
        ):
            with self.assertRaises(Card11QualificationError) as in_repo:
                build_card11_disposable_plan(
                    repo_root=REPO_ROOT,
                    source_commit=self.source_commit,
                    disposable_base=REPO_ROOT,
                    principal_attestation=self.principal,
                    operation_id="card11.qualification.in-repo-root",
                )
        self.assertEqual(
            in_repo.exception.code, "card11_disposable_root_inside_repo"
        )

    def test_review_packet_is_semantically_bound_even_after_digest_recalculation(self) -> None:
        plan, _paths, preview, _permit, _preregistration = self._plan_and_permit(
            "card11.qualification.review-packet-binding"
        )
        self.assertEqual(
            deep_thaw(plan.document["review_packet"]),
            deep_thaw(preview["review_packet"]),
        )
        self.assertEqual(
            plan.document["approval_packet_digest"], preview["packet_sha256"]
        )

        tampered = plan.to_mapping(include_digest=False)
        tampered["review_packet"]["owned_resources_cost_and_retention"][
            "provider_cost"
        ] = "unbounded"
        tampered["approval_packet_digest"] = _sha256(
            canonical_json_bytes(tampered["review_packet"])
        )
        with self.assertRaisesRegex(
            ValueError, "review resources differ from the plan"
        ):
            Card11ActivationPlan.from_document(tampered)

        retired = plan.to_mapping(include_digest=False)
        retired["schema_version"] = "mathematical_research.card11_activation_plan.v1"
        with self.assertRaisesRegex(ValueError, "unsupported Card11 activation-plan schema"):
            Card11ActivationPlan.from_document(retired)


if __name__ == "__main__":
    unittest.main()
