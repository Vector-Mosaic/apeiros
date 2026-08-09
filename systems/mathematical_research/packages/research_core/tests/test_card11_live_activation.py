from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_APPROVAL_ROOT = (
    REPO_ROOT
    / "systems"
    / "workstation_control"
    / "packages"
    / "approval-core"
    / "python"
)
for candidate in (PACKAGE_ROOT, TEST_ROOT, WORKSTATION_APPROVAL_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.card11_activation import (  # noqa: E402
    CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
    Card11ActivationError,
    Card11LiveActivationAuthorizationEnvelope,
    Card11LiveActivationDescendantProof,
    _mint_card11_activation_permit,
    authorize_card11_preauthorized_live_activation,
    build_card11_live_activation_descendant_proof,
)
from research_core.canonical_snapshot import (  # noqa: E402
    load_legacy_campaign_snapshot_from_git_commit,
)
from research_core.card11_lifecycle import (  # noqa: E402
    Card11LifecycleError,
    classify_card11_bootstrap,
    create_card11_live_preauthorization_reference,
    load_card11_live_preauthorization_reference,
    reconstruct_card11_live_closeout_paths,
    verify_card11_live_closeout,
    verify_card11_live_preauthorization_reference,
)
from research_core.card11_qualification import (  # noqa: E402
    Card11LiveActivationResult,
    build_card11_live_authorization_envelope,
    execute_card11_live_activation,
)
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePathError,
    _issue_principal_attestation,
    _trusted_live_workspace_paths_from_base,
)
from research_core.workspace_recovery import _remove_tree  # noqa: E402
from research_core_test_support import bind_verified_card11_test_source  # noqa: E402
from workstation_approval_checkpoint import (  # noqa: E402
    Card11LiveDescendantProof as RealCard11LiveDescendantProof,
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class _LiveSubject:
    def __init__(self, values):
        self._values = dict(values)
        for key, value in values.items():
            snake = {
                "packetSha256": "packet_sha256",
                "planSha256": "plan_sha256",
                "sourceCommit": "source_commit",
                "hostPrincipalRef": "host_principal_ref",
                "expiresAt": "expires_at",
                "envelopeSha256": "envelope_sha256",
            }.get(key, key)
            setattr(self, snake, value)

    def to_api_dict(self):
        return dict(self._values)


class _LiveCapability:
    pass


class _LiveWorkstationProof:
    pass


class _ConsumedDescriptor:
    capability_id = "live-capability-1"
    request_id = "live-child-request-1"
    parent_request_id = "live-parent-request-1"
    terminal_checkpoint_sha256 = _sha256(b"child checkpoint")
    parent_terminal_checkpoint_sha256 = _sha256(b"parent checkpoint")
    descendant_proof_sha256 = _sha256(b"workstation proof")
    issued_at = "2026-08-06T12:00:00.000Z"
    expires_at = "2099-08-06T12:00:00.000Z"


class _LiveApprovalClient:
    def verify_card11_live_descendant_capability(self, *args):
        return _ConsumedDescriptor()

    def consume_card11_live_descendant_capability(self, *args):
        return _ConsumedDescriptor()


class Card11LiveActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.source_binding = cls.enterClassContext(
            bind_verified_card11_test_source(REPO_ROOT)
        )
        cls.source_commit = cls.source_binding.source_commit
        cls.exact_source = load_legacy_campaign_snapshot_from_git_commit(
            REPO_ROOT,
            cls.source_commit,
        )
        if not cls.exact_source.ok:
            raise AssertionError(cls.exact_source.failure)
        cls.enterClassContext(
            patch(
                "research_core.card11_qualification.load_legacy_campaign_snapshot",
                return_value=cls.exact_source,
            )
        )

    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="codex-card11-live-")).resolve()
        self.addCleanup(self._cleanup)
        self.principal = _issue_principal_attestation(
            {
                "host_name": "CARD11-LIVE-TEST-HOST",
                "principal_name": "card11-live-test-operator",
                "principal_sid": "S-1-5-21-card11-live-test",
                "session_id": 11,
                "process_id": os.getpid(),
            }
        )
        self._fresh_attestation_counter = 0

    def _cleanup(self) -> None:
        vector_root = self.base / "VectorMosaic"
        if vector_root.exists() or vector_root.is_symlink():
            _remove_tree(vector_root, owned_parent=self.base, ignore_errors=False)
        if self.base.exists():
            shutil.rmtree(self.base)

    def _resolver(self):
        return _trusted_live_workspace_paths_from_base(self.base)

    def _fresh_principal(self, *, session_id: int = 11):
        self._fresh_attestation_counter += 1
        issued_at = (
            "2098-08-06T12:00:"
            f"{self._fresh_attestation_counter:02d}.000Z"
        )
        with patch(
            "research_core.workspace_paths._utc_now",
            return_value=issued_at,
        ):
            return _issue_principal_attestation(
                {
                    "host_name": "CARD11-LIVE-TEST-HOST",
                    "principal_name": "card11-live-test-operator",
                    "principal_sid": "S-1-5-21-card11-live-test",
                    "session_id": session_id,
                    "process_id": os.getpid(),
                }
            )

    def _parent_plan_paths(self, operation_id="card11-live-test"):
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch("research_core.card11_qualification._verify_clean_worktree"):
            parent, plan, paths, _preview = build_card11_live_authorization_envelope(
                repo_root=REPO_ROOT,
                source_commit=self.source_commit,
                principal_attestation=self.principal,
                operation_id=operation_id,
            )
        create_card11_live_preauthorization_reference(
            paths=paths,
            parent=parent,
            plan=plan,
            approval_request_id="live-parent-request-1",
            parent_subject_digest=_sha256(b"live parent subject"),
            task_authorization_ref=(
                "codex-task:feedface-3483-72e4-bfa1-28ddc15899a8"
            ),
            task_directive_sha256=_sha256(b"approved live task directive"),
        )
        return parent, plan, paths

    def _subject_and_proof(self, parent, plan, paths, fresh_principal):
        subject = {
            "schemaVersion": 2,
            "kind": "card11_live_activation_packet",
            "packetSha256": plan.document["approval_packet_digest"],
            "planSha256": plan.digest_sha256,
            "sourceCommit": plan.document["source_commit"],
            "hostPrincipalRef": f"principal-attestation:{fresh_principal.sha256}",
            "command": "activate",
            "expiresAt": plan.document["expires_at"],
            "nonce": "card11.live.0123456789abcdef",
        }
        proof = build_card11_live_activation_descendant_proof(
            parent=parent,
            child_plan=plan,
            paths=paths,
            fresh_principal_attestation=fresh_principal,
            child_leaf_subject=subject,
        )
        return subject, proof

    def _permit(self, plan, fresh_principal):
        return _mint_card11_activation_permit(
            plan=plan,
            principal_attestation_digest=fresh_principal.sha256,
            approval_capability_digest=_sha256(b"live approval capability"),
            approval_checkpoint_ref=(
                "live-approval-checkpoint:live-parent-request-1:capability"
            ),
            permit_id=f"permit.live.{plan.document['operation_id']}",
        )

    def _verify_closeout(self, *, repo_root=REPO_ROOT, paths, operation_id):
        return verify_card11_live_closeout(
            repo_root=repo_root,
            paths=paths,
            operation_id=operation_id,
        )

    def _execute_completed_live(self, operation_id):
        _parent, plan, paths = self._parent_plan_paths(operation_id)
        fresh_principal = self._fresh_principal()
        permit = self._permit(plan, fresh_principal)
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch("research_core.card11_qualification._verify_clean_worktree"):
            execute_card11_live_activation(
                repo_root=REPO_ROOT,
                plan=plan,
                permit=permit,
                principal_attestation=fresh_principal,
            )
        return plan, paths

    def test_live_parent_plan_and_proof_are_distinct_and_exact(self) -> None:
        parent, plan, paths = self._parent_plan_paths()
        fresh_principal = self._fresh_principal()
        self.assertIs(type(parent), Card11LiveActivationAuthorizationEnvelope)
        self.assertEqual(plan.document["purpose"], "live_activation")
        self.assertEqual(
            plan.document["schema_version"],
            "mathematical_research.card11_activation_plan.v2",
        )
        self.assertEqual(
            plan.document["review_packet"]["schema_version"],
            "mathematical_research.card11_live_pre_activation_packet.v2",
        )
        self.assertEqual(
            plan.document["actor_role"], "task_explicit_agent_operator"
        )
        self.assertNotEqual(
            plan.document["principal_attestation_digest"],
            fresh_principal.sha256,
        )
        self.assertEqual(parent.document["exact_plan_sha256"], plan.digest_sha256)
        self.assertEqual(
            set(plan.document["review_packet"]["process_configuration"]["findings"]),
            {"protocol_validity", "hard_safety", "unresolved_objection"},
        )
        self.assertEqual(
            plan.document["review_packet"]["verification_and_readback"],
            {
                "exact_source_precheck": "required_before_authorization",
                "fresh_principal_attestation": "required_before_effect",
                "fresh_default_root_resolution": "required_before_effect",
                "post_closeout_source_recapture": "required",
                "operator_readback": "required_before_next_operation",
            },
        )
        self.assertTrue(parent.document["c11_h_authorized"])
        self.assertFalse(parent.document["c12_plus_authorized"])
        self.assertEqual(
            dict(parent.document["local_workspace_effect"]),
            CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
        )
        loaded_parent, loaded_plan, metadata = (
            load_card11_live_preauthorization_reference(
                paths=paths,
                operation_id=plan.document["operation_id"],
            )
        )
        self.assertEqual(loaded_parent.digest_sha256, parent.digest_sha256)
        self.assertEqual(loaded_plan.digest_sha256, plan.digest_sha256)
        self.assertEqual(metadata["approval_request_id"], "live-parent-request-1")
        self.assertEqual(
            classify_card11_bootstrap(
                paths, operation_id=plan.document["operation_id"]
            ).classification,
            "authorized_unstarted",
        )
        subject, proof = self._subject_and_proof(
            parent, plan, paths, fresh_principal
        )
        self.assertIs(type(proof), Card11LiveActivationDescendantProof)
        proof.verify_issued()
        reconstructed = Card11LiveActivationDescendantProof.from_document(
            proof.document
        )
        with self.assertRaisesRegex(
            Card11ActivationError, "was not issued by the Math builder"
        ):
            reconstructed.verify_issued()
        self.assertEqual(proof.document["child_leaf_subject"], subject)

    def test_live_descendant_rejects_changed_stable_session_identity(self) -> None:
        parent, plan, paths = self._parent_plan_paths(
            "card11-live-stable-identity"
        )
        changed_principal = self._fresh_principal(session_id=12)
        subject = {
            "schemaVersion": 2,
            "kind": "card11_live_activation_packet",
            "packetSha256": plan.document["approval_packet_digest"],
            "planSha256": plan.digest_sha256,
            "sourceCommit": plan.document["source_commit"],
            "hostPrincipalRef": (
                f"principal-attestation:{changed_principal.sha256}"
            ),
            "command": "activate",
            "expiresAt": plan.document["expires_at"],
            "nonce": "card11.live.changed.0123456789abcdef",
        }
        with self.assertRaisesRegex(
            Card11ActivationError, "principal differs from current OS identity"
        ):
            build_card11_live_activation_descendant_proof(
                parent=parent,
                child_plan=plan,
                paths=paths,
                fresh_principal_attestation=changed_principal,
                child_leaf_subject=subject,
            )

    def test_math_projection_uses_real_workstation_c11h_field(self) -> None:
        projected = RealCard11LiveDescendantProof(
            parent_request_id="live-parent-request-1",
            parent_envelope_sha256=_sha256(b"parent"),
            parent_plan_sha256=_sha256(b"plan"),
            descendant_packet_sha256=_sha256(b"packet"),
            descendant_plan_sha256=_sha256(b"plan"),
            source_commit="1" * 40,
            parent_host_principal_ref="card11-principal:test",
            descendant_host_principal_ref="principal-attestation:test",
            operation_id="card11-live-real-proof",
        )
        self.assertTrue(projected.c11h_authorized)
        self.assertFalse(hasattr(projected, "c11_h_authorized"))

    def test_live_authorizer_consumes_one_wcap3_and_rejects_replay(self) -> None:
        parent, plan, paths = self._parent_plan_paths("card11-live-authorizer")
        fresh_principal = self._fresh_principal()
        leaf_values, math_proof = self._subject_and_proof(
            parent, plan, paths, fresh_principal
        )
        stable_ref = parent.document["principal_ref"]
        parent_values = {
            "schemaVersion": 3,
            "kind": "card11_live_activation_preauthorization",
            "envelopeSha256": parent.digest_sha256,
            "planSha256": plan.digest_sha256,
            "sourceCommit": plan.document["source_commit"],
            "hostPrincipalRef": stable_ref,
            "command": "authorize_activate",
            "expiresAt": parent.document["expires_at"],
            "nonce": "card11.live.parent.0123456789abcdef",
        }
        parent_subject = _LiveSubject(parent_values)
        leaf_subject = _LiveSubject(leaf_values)
        projected = _LiveWorkstationProof()
        for name, value in {
            "parent_envelope_sha256": parent.digest_sha256,
            "parent_plan_sha256": plan.digest_sha256,
            "descendant_packet_sha256": plan.document["approval_packet_digest"],
            "descendant_plan_sha256": plan.digest_sha256,
            "source_commit": plan.document["source_commit"],
            "parent_host_principal_ref": stable_ref,
            "descendant_host_principal_ref": (
                f"principal-attestation:{fresh_principal.sha256}"
            ),
            "operation_id": plan.document["operation_id"],
            "retry_count": 0,
            "descendant_count": 1,
            "strictly_narrower": True,
            "live_activation_authorized": True,
            "c11h_authorized": True,
            "c12_plus_authorized": False,
            "local_workspace_effect": (
                "one_default_rh_pre_cutover_observer_activation"
            ),
            "provider_effect": "none",
            "public_effect": "none",
            "canonical_effect": "none",
            "coordination_effect": "none",
            "mathematical_effect": "none",
        }.items():
            setattr(projected, name, value)
        fake_module = types.SimpleNamespace(
            ApprovalBrokerClient=_LiveApprovalClient,
            Card11LiveActivationSubject=_LiveSubject,
            Card11LiveDescendantCapability=_LiveCapability,
            Card11LiveDescendantProof=_LiveWorkstationProof,
            Card11LivePreauthorizationSubject=_LiveSubject,
        )
        with patch.dict(sys.modules, {"workstation_approval_checkpoint": fake_module}):
            permit = authorize_card11_preauthorized_live_activation(
                parent=parent,
                plan=plan,
                principal_attestation=fresh_principal,
                approval_client=_LiveApprovalClient(),
                approval_capability=_LiveCapability(),
                parent_subject=parent_subject,
                approval_subject=leaf_subject,
                math_descendant_proof=math_proof,
                workstation_descendant_proof=projected,
                permit_id="permit.live.authorizer-test",
            )
            self.assertTrue(
                permit.approval_checkpoint_ref.startswith(
                    "live-approval-checkpoint:"
                )
            )
            with self.assertRaisesRegex(
                Card11ActivationError, "already consumed"
            ):
                authorize_card11_preauthorized_live_activation(
                    parent=parent,
                    plan=plan,
                    principal_attestation=fresh_principal,
                    approval_client=_LiveApprovalClient(),
                    approval_capability=_LiveCapability(),
                    parent_subject=parent_subject,
                    approval_subject=leaf_subject,
                    math_descendant_proof=math_proof,
                    workstation_descendant_proof=projected,
                    permit_id="permit.live.authorizer-test-replay",
                )

    def test_live_execution_is_truthful_retained_and_no_retry(self) -> None:
        parent, plan, paths = self._parent_plan_paths("card11-live-execute")
        fresh_principal = self._fresh_principal()
        permit = self._permit(plan, fresh_principal)
        verify_card11_live_preauthorization_reference(
            paths=paths,
            parent=parent,
            plan=plan,
            permit=permit,
        )
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch("research_core.card11_qualification._verify_clean_worktree"):
            result = execute_card11_live_activation(
                repo_root=REPO_ROOT,
                plan=plan,
                permit=permit,
                principal_attestation=fresh_principal,
            )
        self.assertIs(type(result), Card11LiveActivationResult)
        self.assertEqual(
            result.readback_body.document["schema_version"],
            "mathematical_research.card11_readback_body.v2",
        )
        self.assertEqual(
            dict(result.readback_body.document["local_workspace_effect"]),
            CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
        )
        self.assertEqual(
            result.closeout_receipt["operation_purpose"], "live_activation"
        )
        self.assertRegex(
            result.closeout_receipt["preauthorization_reference_digest"],
            r"^[0-9a-f]{64}$",
        )
        self.assertRegex(
            result.closeout_receipt["authorization_reference_digest"],
            r"^[0-9a-f]{64}$",
        )
        paths = self._resolver()
        operation = paths.control.for_operation(plan.document["operation_id"])
        self.assertTrue(operation.authorization_reference.is_file())
        self.assertEqual(
            classify_card11_bootstrap(
                paths, operation_id=plan.document["operation_id"]
            ).classification,
            "completed",
        )
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch("research_core.card11_qualification._verify_clean_worktree"):
            with self.assertRaisesRegex(Exception, "authorized-unstarted"):
                execute_card11_live_activation(
                    repo_root=REPO_ROOT,
                    plan=plan,
                    permit=permit,
                    principal_attestation=fresh_principal,
                )

    def test_fresh_postcreation_paths_reconstruct_immutable_closeout_binding(
        self,
    ) -> None:
        plan, original_paths = self._execute_completed_live(
            "card11-live-fresh-closeout"
        )
        current_paths = self._resolver()
        self.assertFalse(current_paths.root_observed_absent)
        self.assertIsNotNone(current_paths.direct_parent_identity)

        with patch(
            "research_core.card11_lifecycle.resolve_trusted_live_workspace_paths",
            return_value=current_paths,
        ):
            reconstructed = reconstruct_card11_live_closeout_paths(
                operation_id=plan.document["operation_id"]
            )

        self.assertTrue(reconstructed.root_observed_absent)
        self.assertEqual(
            reconstructed.direct_parent_identity,
            original_paths.direct_parent_identity,
        )
        verified = self._verify_closeout(
            paths=reconstructed,
            operation_id=plan.document["operation_id"],
        )
        self.assertEqual(verified.classification, "completed")

    def test_fresh_closeout_path_reconstruction_rejects_drift_and_tampering(
        self,
    ) -> None:
        plan, _original_paths = self._execute_completed_live(
            "card11-live-fresh-path-gates"
        )
        operation_id = str(plan.document["operation_id"])
        current_paths = self._resolver()
        self.assertIsNotNone(current_paths.direct_parent_identity)
        mismatched_paths = replace(
            current_paths,
            known_folder_base_identity="0" * 64,
        )
        with patch(
            "research_core.card11_lifecycle.resolve_trusted_live_workspace_paths",
            return_value=mismatched_paths,
        ):
            with self.assertRaises(Card11LifecycleError) as caught:
                reconstruct_card11_live_closeout_paths(operation_id=operation_id)
        self.assertEqual(
            caught.exception.code,
            "card11_live_closeout_historical_path_invalid",
        )

        operation = current_paths.control.for_operation(operation_id)
        original_preauthorization = operation.preauthorization_reference.read_bytes()
        tampered = json.loads(original_preauthorization)
        tampered["direct_parent_identity"] = current_paths.direct_parent_identity
        tampered["direct_parent_expected_absent"] = False
        operation.preauthorization_reference.write_text(
            json.dumps(tampered, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        try:
            with patch(
                "research_core.card11_lifecycle.resolve_trusted_live_workspace_paths",
                return_value=current_paths,
            ):
                with self.assertRaises(Card11LifecycleError) as caught:
                    reconstruct_card11_live_closeout_paths(
                        operation_id=operation_id
                    )
            self.assertEqual(
                caught.exception.code,
                "card11_live_closeout_historical_path_invalid",
            )
        finally:
            operation.preauthorization_reference.write_bytes(
                original_preauthorization
            )

    def test_fresh_closeout_rejects_reparse_operation_chain(self) -> None:
        plan, _original_paths = self._execute_completed_live(
            "card11-live-operation-reparse"
        )
        operation_id = str(plan.document["operation_id"])
        current_paths = self._resolver()
        operation_root = current_paths.control.for_operation(operation_id).root

        def reject_operation_reparse(path):
            if Path(path) == operation_root:
                raise WorkspacePathError("synthetic operation reparse point")
            return Path(path).resolve()

        with patch(
            "research_core.card11_lifecycle.resolve_trusted_live_workspace_paths",
            return_value=current_paths,
        ), patch(
            "research_core.card11_lifecycle.validate_workspace_root",
            side_effect=reject_operation_reparse,
        ):
            with self.assertRaises(Card11LifecycleError) as caught:
                reconstruct_card11_live_closeout_paths(operation_id=operation_id)
        self.assertEqual(
            caught.exception.code,
            "card11_live_closeout_operation_path_invalid",
        )

    def test_live_closeout_rejects_exact_commit_authority_binding_mismatch(
        self,
    ) -> None:
        plan, paths = self._execute_completed_live(
            "card11-live-source-binding-mismatch"
        )
        source = self.exact_source.value
        assert source is not None
        mismatched_vector = replace(
            source.authority_vector,
            status_sha256="0" * 64,
        )
        mismatched_canonical = replace(
            source.canonical_snapshot,
            authority_vector=mismatched_vector,
        )
        mismatched_source = replace(
            source,
            canonical_snapshot=mismatched_canonical,
            authority_vector=mismatched_vector,
        )
        mismatched_result = replace(
            self.exact_source,
            value=mismatched_source,
            authority_vector=mismatched_vector,
        )
        with patch(
            "research_core.card11_lifecycle."
            "load_legacy_campaign_snapshot_from_git_commit",
            return_value=mismatched_result,
        ):
            with self.assertRaises(Card11LifecycleError) as caught:
                self._verify_closeout(
                    paths=paths,
                    operation_id=plan.document["operation_id"],
                )
        self.assertEqual(
            caught.exception.code,
            "card11_live_closeout_source_binding_mismatch",
        )

    def test_live_closeout_verifier_rejects_persisted_chain_tampering(self) -> None:
        _parent, plan, paths = self._parent_plan_paths(
            "card11-live-closeout-tamper"
        )
        fresh_principal = self._fresh_principal()
        permit = self._permit(plan, fresh_principal)
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch("research_core.card11_qualification._verify_clean_worktree"):
            execute_card11_live_activation(
                repo_root=REPO_ROOT,
                plan=plan,
                permit=permit,
                principal_attestation=fresh_principal,
            )
        verified = self._verify_closeout(
            paths=paths,
            operation_id=plan.document["operation_id"],
        )
        self.assertEqual(verified.classification, "completed")
        operation = paths.control.for_operation(plan.document["operation_id"])

        preauthorization_bytes = operation.preauthorization_reference.read_bytes()
        operation.preauthorization_reference.unlink()
        with self.assertRaises(Card11LifecycleError):
            self._verify_closeout(
                paths=paths,
                operation_id=plan.document["operation_id"],
            )
        operation.preauthorization_reference.write_bytes(preauthorization_bytes)

        authorization_bytes = operation.authorization_reference.read_bytes()
        operation.authorization_reference.unlink()
        with self.assertRaises(Card11LifecycleError):
            self._verify_closeout(
                paths=paths,
                operation_id=plan.document["operation_id"],
            )
        operation.authorization_reference.write_bytes(authorization_bytes)

        closeout_bytes = operation.closeout.read_bytes()
        tampered_closeout = json.loads(closeout_bytes)
        tampered_closeout["preauthorization_reference_digest"] = "0" * 64
        operation.closeout.write_text(
            json.dumps(tampered_closeout, separators=(",", ":"), sort_keys=True),
            encoding="utf-8",
        )
        with self.assertRaises(Card11LifecycleError):
            self._verify_closeout(
                paths=paths,
                operation_id=plan.document["operation_id"],
            )
        operation.closeout.write_bytes(closeout_bytes)

        with sqlite3.connect(paths.workspace.database) as connection:
            connection.execute(
                "UPDATE workspace_metadata SET lifecycle = 'active' "
                "WHERE singleton = 1"
            )
            connection.commit()
        connection.close()
        with self.assertRaises(Exception):
            self._verify_closeout(
                paths=paths,
                operation_id=plan.document["operation_id"],
            )
        with sqlite3.connect(paths.workspace.database) as connection:
            connection.execute(
                "UPDATE workspace_metadata SET lifecycle = 'quiesced' "
                "WHERE singleton = 1"
            )
            connection.commit()
        connection.close()

        backup_root = (
            paths.workspace.backups / f"card11-{plan.document['operation_id']}"
        )
        _remove_tree(
            backup_root,
            owned_parent=paths.workspace.backups,
            ignore_errors=False,
        )
        with self.assertRaises(Exception):
            self._verify_closeout(
                paths=paths,
                operation_id=plan.document["operation_id"],
            )

    def test_live_closeout_verifier_requires_real_canonical_repository(self) -> None:
        plan, paths = self._execute_completed_live("card11-live-missing-source")
        fake_repo = self.base / "fake-repository"
        fake_repo.mkdir()
        with self.assertRaises(Card11LifecycleError) as caught:
            self._verify_closeout(
                repo_root=fake_repo,
                paths=paths,
                operation_id=plan.document["operation_id"],
            )
        self.assertEqual(caught.exception.code, "card11_live_closeout_source_invalid")

    def test_live_closeout_verifier_rejects_released_lease_tampering(self) -> None:
        plan, paths = self._execute_completed_live("card11-live-lease-tamper")
        operation_id = plan.document["operation_id"]
        operation = paths.control.for_operation(operation_id)
        lock_path = paths.control.activation_lock
        original_lock = lock_path.read_bytes()
        original_closeout = operation.closeout.read_bytes()
        original_started = operation.started.read_bytes()

        self._verify_closeout(paths=paths, operation_id=operation_id)

        original_metadata = json.loads(original_lock)
        mutations = (
            {**original_metadata, "lifecycle": "held", "released_at": None},
            {**original_metadata, "lease_id": "lease-" + "0" * 32},
            {**original_metadata, "trusted_base_identity": "0" * 64},
            {**original_metadata, "released_at": "not-a-timestamp"},
            {
                **original_metadata,
                "predecessor_abandoned": True,
                "predecessor_lease_id": "lease-" + "1" * 32,
            },
        )
        for mutated in mutations:
            with self.subTest(mutated=mutated):
                lock_path.write_text(
                    json.dumps(mutated, sort_keys=True, separators=(",", ":")),
                    encoding="utf-8",
                )
                with self.assertRaises(Card11LifecycleError) as caught:
                    self._verify_closeout(paths=paths, operation_id=operation_id)
                self.assertEqual(
                    caught.exception.code, "card11_live_closeout_lease_not_released"
                )
                lock_path.write_bytes(original_lock)

        closeout = json.loads(original_closeout)
        closeout["lease_id"] = "lease-" + "2" * 32
        operation.closeout.write_text(
            json.dumps(closeout, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        with self.assertRaises(Card11LifecycleError) as caught:
            self._verify_closeout(paths=paths, operation_id=operation_id)
        self.assertEqual(caught.exception.code, "card11_live_closeout_lease_binding_invalid")
        operation.closeout.write_bytes(original_closeout)

        started = json.loads(original_started)
        started["lease_scope_digest"] = "3" * 64
        operation.started.write_text(
            json.dumps(started, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        with self.assertRaises(Card11LifecycleError) as caught:
            self._verify_closeout(paths=paths, operation_id=operation_id)
        self.assertEqual(caught.exception.code, "card11_live_closeout_lease_binding_invalid")
        operation.started.write_bytes(original_started)

    def test_live_closeout_verifier_rejects_busy_kernel_lease(self) -> None:
        plan, paths = self._execute_completed_live("card11-live-busy-lease")
        child = (
            "import os,sys; "
            "sys.path.insert(0,sys.argv[1]); "
            "from research_core.workspace_operation_lease import "
            "_lock_descriptor,_unlock_descriptor; "
            "fd=os.open(sys.argv[2],os.O_RDWR); "
            "_lock_descriptor(fd); print('ready',flush=True); "
            "sys.stdin.readline(); _unlock_descriptor(fd); os.close(fd)"
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-c",
                child,
                str(PACKAGE_ROOT),
                str(paths.control.activation_lock),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert process.stdout is not None
            self.assertEqual(process.stdout.readline().strip(), "ready")
            with self.assertRaises(Card11LifecycleError) as caught:
                self._verify_closeout(
                    paths=paths,
                    operation_id=plan.document["operation_id"],
                )
            self.assertEqual(
                caught.exception.code, "card11_live_closeout_lease_not_released"
            )
        finally:
            if process.stdin is not None:
                process.stdin.write("\n")
                process.stdin.flush()
            process.wait(timeout=10)
            stderr = process.stderr.read() if process.stderr is not None else ""
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            if process.returncode != 0:
                self.fail(f"lease holder failed: {stderr}")

    def test_live_failure_retains_blocked_root_and_cannot_retry(self) -> None:
        _parent, plan, _paths = self._parent_plan_paths("card11-live-failure")
        fresh_principal = self._fresh_principal()
        permit = self._permit(plan, fresh_principal)
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch(
            "research_core.card11_qualification._verify_clean_worktree"
        ), patch(
            "research_core.card11_qualification._administrative_source",
            side_effect=RuntimeError("injected live failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "injected live failure"):
                execute_card11_live_activation(
                    repo_root=REPO_ROOT,
                    plan=plan,
                    permit=permit,
                    principal_attestation=fresh_principal,
                )
        paths = self._resolver()
        state = classify_card11_bootstrap(
            paths, operation_id=plan.document["operation_id"]
        )
        self.assertFalse(state.accepted)
        self.assertNotEqual(state.classification, "absent")
        with patch(
            "research_core.card11_qualification.resolve_trusted_live_workspace_paths",
            side_effect=self._resolver,
        ), patch("research_core.card11_qualification._verify_clean_worktree"):
            with self.assertRaisesRegex(Exception, "authorized-unstarted"):
                execute_card11_live_activation(
                    repo_root=REPO_ROOT,
                    plan=plan,
                    permit=permit,
                    principal_attestation=fresh_principal,
                )


if __name__ == "__main__":
    unittest.main()
