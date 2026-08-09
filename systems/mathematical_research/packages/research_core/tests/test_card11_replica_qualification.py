from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
APPROVAL_ROOT = (
    REPO_ROOT
    / "systems"
    / "workstation_control"
    / "packages"
    / "approval-core"
    / "python"
)
for candidate in (PACKAGE_ROOT, TEST_ROOT, APPROVAL_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.card11_activation import (  # noqa: E402
    Card11ActivationError,
    Card11ActivationPlan,
    _issue_card11_activation_permit,
    authorize_card11_disposable_qualification,
    authorize_card11_preauthorized_disposable_qualification,
    build_card11_qualification_descendant_proof,
)
from research_core.card11_qualification import (  # noqa: E402
    build_card11_disposable_plan,
    build_card11_qualification_authorization_envelope,
    execute_card11_disposable_qualification,
)
from research_core.card11_lifecycle import (  # noqa: E402
    compose_card11_activation_readback,
)
from research_core.card11_replica_qualification import (  # noqa: E402
    Card11ReplicaEvidence,
    Card11ReplicaQualificationError,
    Card11ReplicaSetValidation,
    build_card11_replica_template,
    execute_next_card11_replica,
    preregister_card11_replica_cohort,
    validate_card11_replica_set,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.workspace_paths import _issue_principal_attestation  # noqa: E402
from research_core.workspace_recovery import _remove_tree  # noqa: E402
from research_core_test_support import bind_verified_card11_test_source  # noqa: E402
from workstation_approval_checkpoint import (  # noqa: E402
    ApprovalBrokerClient,
    ApprovalPacketSubject,
    Card11DescendantProof,
    Card11PreauthorizationSubject,
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class Card11ReplicaQualificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.source_binding = cls.enterClassContext(
            bind_verified_card11_test_source(REPO_ROOT)
        )
        cls.parent = Path(tempfile.mkdtemp(prefix="codex-card11-replicas-")).resolve()
        cls.principal = _issue_principal_attestation(
            {
                "host_name": "CARD11-REPLICA-TEST-HOST",
                "principal_name": "card11-replica-test-operator",
                "principal_sid": "S-1-5-21-card11-replica-test",
                "session_id": 11,
                "process_id": os.getpid(),
            }
        )
        plans_and_paths = tuple(cls._build_replica(index) for index in (1, 2, 3))
        cls.preregistration = preregister_card11_replica_cohort(
            cohort_id="card11-test-cohort",
            plans_and_paths=plans_and_paths,
            attempt_journal_path=cls.parent / "card11-test-cohort-attempts.jsonl",
        )
        cls.manifest = cls.preregistration.manifest
        cls.evidence = tuple(
            cls._execute_replica(index, plan, paths)
            for index, (plan, paths) in enumerate(plans_and_paths, start=1)
        )

    @classmethod
    def tearDownClass(cls) -> None:
        for base in getattr(cls, "bases", ()):
            vector_root = base / "VectorMosaic"
            if vector_root.exists() or vector_root.is_symlink():
                _remove_tree(vector_root, owned_parent=base, ignore_errors=False)
        for journal_path in cls.parent.glob("*.jsonl"):
            journal_path.chmod(stat.S_IWRITE | stat.S_IREAD)
        if getattr(cls, "parent", None) and cls.parent.exists():
            shutil.rmtree(cls.parent)
        super().tearDownClass()

    @classmethod
    def _build_replica(cls, index: int):
        base = cls.parent / f"replica-{index}"
        base.mkdir()
        cls.bases = (*getattr(cls, "bases", ()), base)
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            plan, paths, _preview = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=cls.source_binding.source_commit,
                disposable_base=base,
                principal_attestation=cls.principal,
                operation_id=f"card11.replica.{index}",
                execution_role="software_replica",
            )
        return plan, paths

    @classmethod
    def _execute_replica(cls, index: int, plan, paths) -> Card11ReplicaEvidence:
        permit = _issue_card11_activation_permit(
            plan=plan,
            principal_attestation_digest=cls.principal.sha256,
            approval_capability_digest=_sha256(f"approval-{index}".encode()),
            approval_checkpoint_ref=(
                f"approval-checkpoint:software-test:replica-{index}"
            ),
            permit_id=f"permit.software-test.{plan.document['operation_id']}",
        )
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            evidence = execute_next_card11_replica(
                repo_root=REPO_ROOT,
                preregistration=cls.preregistration,
                permit=permit,
                principal_attestation=cls.principal,
            )
        if type(evidence) is not Card11ReplicaEvidence or evidence.replica_index != index:
            raise AssertionError("software wrapper returned the wrong replica evidence")
        return evidence

    def _fresh_unexecuted_cohort(self, label: str):
        bases = tuple(self.parent / f"{label}-replica-{index}" for index in (1, 2, 3))
        for base in bases:
            base.mkdir()
        type(self).bases = (*type(self).bases, *bases)
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            built = tuple(
                build_card11_disposable_plan(
                    repo_root=REPO_ROOT,
                    source_commit=self.source_binding.source_commit,
                    disposable_base=base,
                    principal_attestation=self.principal,
                    operation_id=f"card11.{label}.{index}",
                    execution_role="software_replica",
                )
                for index, base in enumerate(bases, start=1)
            )
        preregistration = preregister_card11_replica_cohort(
            cohort_id=f"card11-{label}",
            plans_and_paths=tuple((item[0], item[1]) for item in built),
            attempt_journal_path=self.parent / f"{label}-attempts.jsonl",
        )
        permits = tuple(
            _issue_card11_activation_permit(
                plan=plan,
                principal_attestation_digest=self.principal.sha256,
                approval_capability_digest=_sha256(
                    f"{label}-approval-{index}".encode()
                ),
                approval_checkpoint_ref=(
                    f"approval-checkpoint:software-test:{label}-{index}"
                ),
                permit_id=f"permit.software-test.{plan.document['operation_id']}",
            )
            for index, (plan, _paths, _preview) in enumerate(built, start=1)
        )
        return bases, built, preregistration, permits

    def test_preregisters_before_execution_and_validates_retained_roots(self) -> None:
        validation = validate_card11_replica_set(
            self.preregistration, self.evidence
        )
        self.assertEqual(
            validation.document["status"],
            "validated_preregistered_software_cohort_only",
        )
        self.assertEqual(
            self.manifest.document["schema_version"],
            "mathematical_research.card11_replica_cohort_manifest.v2",
        )
        self.assertEqual(
            validation.document["schema_version"],
            "mathematical_research.card11_replica_set_validation.v2",
        )
        self.assertEqual(validation.document["replica_count"], 3)
        self.assertEqual(validation.document["execution_role"], "software_replica")
        self.assertEqual(
            validation.document["retained_status"],
            "present_and_quiesced_at_validation",
        )
        self.assertEqual(
            validation.document["attempt_evidence"][
                "exact_registered_operations_observed_per_base"
            ],
            1,
        )
        self.assertIs(validation.document["c11_g_qualified"], False)
        self.assertIs(validation.document["c11_h_authorized"], False)
        for effect in (
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            self.assertEqual(validation.document[effect], "none")
        self.assertEqual(
            validation.document["attempt_evidence"]["journal_event_count"], 8
        )

    def test_root_specific_plans_share_one_frozen_template(self) -> None:
        templates = tuple(
            build_card11_replica_template(item.plan) for item in self.evidence
        )
        self.assertEqual(len({item.digest_sha256 for item in templates}), 1)
        self.assertEqual(len({item.plan.digest_sha256 for item in self.evidence}), 3)

    def test_rejects_any_replica_count_other_than_three(self) -> None:
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            validate_card11_replica_set(self.preregistration, self.evidence[:2])
        self.assertEqual(raised.exception.code, "card11_replica_count_invalid")

    def test_rejects_slot_substitution_or_reordering(self) -> None:
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            validate_card11_replica_set(
                self.preregistration,
                (self.evidence[1], self.evidence[0], self.evidence[2]),
            )
        self.assertEqual(raised.exception.code, "card11_replica_slot_mismatch")

    def test_rejects_permit_from_another_concrete_plan(self) -> None:
        cross_bound = replace(self.evidence[1], permit=self.evidence[0].permit)
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            validate_card11_replica_set(
                self.preregistration,
                (self.evidence[0], cross_bound, self.evidence[2]),
            )
        self.assertEqual(
            raised.exception.code, "card11_replica_permit_binding_mismatch"
        )

    def test_rejects_preserved_authority_that_differs_from_plan(self) -> None:
        original = self.evidence[0]
        readback_document = original.result.readback_body.to_mapping(
            include_digest=False
        )
        readback_document["canonical_before_sha256"] = "f" * 64
        readback_document["canonical_after_sha256"] = "f" * 64
        readback = compose_card11_activation_readback(readback_document)
        closeout = dict(original.result.closeout_receipt)
        closeout.pop("receipt_sha256")
        closeout["readback_body"] = readback.to_mapping(include_digest=False)
        closeout["readback_body_digest"] = readback.digest_sha256
        closeout["receipt_sha256"] = _sha256(canonical_json_bytes(closeout))
        result = replace(
            original.result,
            readback_body=readback,
            closeout_receipt=closeout,
        )
        tampered = replace(original, result=result)
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            validate_card11_replica_set(
                self.preregistration,
                (tampered, self.evidence[1], self.evidence[2]),
            )
        self.assertEqual(
            raised.exception.code, "card11_replica_closeout_binding_mismatch"
        )

    def test_rejects_extra_retained_operation(self) -> None:
        operations = self.evidence[1].paths.control.operations
        extra = operations / "card11.unregistered.extra"
        extra.mkdir()
        try:
            with self.assertRaises(Card11ReplicaQualificationError) as raised:
                validate_card11_replica_set(self.preregistration, self.evidence)
            self.assertEqual(
                raised.exception.code, "card11_replica_operation_inventory_invalid"
            )
        finally:
            extra.rmdir()

    def test_rejects_tampered_retained_closeout_bytes(self) -> None:
        operation = self.evidence[2].paths.control.for_operation(
            self.evidence[2].plan.document["operation_id"]
        )
        raw = operation.closeout.read_bytes()
        operation.closeout.write_bytes(raw.replace(b'"completed"', b'"completeX"', 1))
        try:
            with self.assertRaises(Card11ReplicaQualificationError):
                validate_card11_replica_set(self.preregistration, self.evidence)
        finally:
            operation.closeout.write_bytes(raw)

    def test_template_digest_detects_invariant_plan_drift(self) -> None:
        original = self.evidence[2].plan
        changed = original.to_mapping(include_digest=False)
        changed["capacity_policy"]["maximum_root_bytes"] += 1
        changed["review_packet"]["owned_resources_cost_and_retention"][
            "capacity_policy"
        ]["maximum_root_bytes"] += 1
        changed["approval_packet_digest"] = _sha256(
            canonical_json_bytes(changed["review_packet"])
        )
        drifted = Card11ActivationPlan.from_document(changed)
        self.assertNotEqual(
            build_card11_replica_template(original).digest_sha256,
            build_card11_replica_template(drifted).digest_sha256,
        )
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            validate_card11_replica_set(
                self.preregistration,
                (
                    self.evidence[0],
                    self.evidence[1],
                    replace(self.evidence[2], plan=drifted),
                ),
            )
        self.assertEqual(raised.exception.code, "card11_replica_slot_mismatch")

    def test_rejects_recalculated_digest_manifest_rewrite(self) -> None:
        changed = self.manifest.to_mapping(include_digest=False)
        changed["execution_policy"]["attempt_budget_per_slot"] = 99
        forged = replace(
            self.manifest,
            document=changed,
            digest_sha256=_sha256(canonical_json_bytes(changed)),
        )
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            forged.verify_issued()
        self.assertEqual(raised.exception.code, "card11_replica_manifest_forged")

    def test_validation_result_cannot_be_caller_issued_or_overclaim(self) -> None:
        valid = validate_card11_replica_set(self.preregistration, self.evidence)
        changed = valid.to_mapping(include_digest=False)
        changed["c11_g_qualified"] = True
        changed["c11_h_authorized"] = True
        changed["mathematical_effect"] = "proved_rh"
        with self.assertRaises(TypeError):
            Card11ReplicaSetValidation(
                changed,
                _sha256(canonical_json_bytes(changed)),
                _issuer=object(),
            )
        forged = replace(
            valid,
            document=changed,
            digest_sha256=_sha256(canonical_json_bytes(changed)),
        )
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            forged.verify_issued()
        self.assertEqual(raised.exception.code, "card11_replica_validation_forged")

        retired = valid.to_mapping(include_digest=False)
        retired["schema_version"] = (
            "mathematical_research.card11_replica_set_validation.v1"
        )
        with self.assertRaisesRegex(ValueError, "unsupported Card11 replica-set"):
            replace(
                valid,
                document=retired,
                digest_sha256=_sha256(canonical_json_bytes(retired)),
            )

    def test_private_issuer_rejects_owner_role_and_bad_names(self) -> None:
        base = self.parent / "owner-role-rejection"
        base.mkdir()
        self.bases = (*self.bases, base)
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            plan, _paths, _preview = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=self.source_binding.source_commit,
                disposable_base=base,
                principal_attestation=self.principal,
                operation_id="card11.owner.private-issuer-rejection",
                execution_role="owner_boundary_dry_run",
            )
        with self.assertRaises(Card11ActivationError) as raised:
            _issue_card11_activation_permit(
                plan=plan,
                principal_attestation_digest=self.principal.sha256,
                approval_capability_digest=_sha256(b"not-owner-proof"),
                approval_checkpoint_ref="approval-checkpoint:software-test:wrong-role",
                permit_id="permit.software-test.wrong-role",
            )
        self.assertEqual(
            raised.exception.code, "card11_software_permit_role_forbidden"
        )
        with self.assertRaises(Card11ActivationError) as bad_name:
            _issue_card11_activation_permit(
                plan=self.evidence[0].plan,
                principal_attestation_digest=self.principal.sha256,
                approval_capability_digest=_sha256(b"bad-name"),
                approval_checkpoint_ref="approval-checkpoint:not-software",
                permit_id="permit.not-software",
            )
        self.assertEqual(
            bad_name.exception.code, "card11_software_authority_name_invalid"
        )

    def test_public_owner_authorizer_consumes_checkpoint_and_issues_owner_permit(
        self,
    ) -> None:
        base = self.parent / "owner-authorizer-success"
        base.mkdir()
        self.bases = (*self.bases, base)
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            plan, _paths, _preview = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=self.source_binding.source_commit,
                disposable_base=base,
                principal_attestation=self.principal,
                operation_id="card11.owner.authorizer-success",
                execution_role="owner_boundary_dry_run",
            )
        subject = ApprovalPacketSubject(
            packet_sha256=plan.document["approval_packet_digest"],
            source_commit=plan.document["source_commit"],
            host_principal_ref=f"principal-attestation:{self.principal.sha256}",
            expires_at=plan.document["expires_at"],
            nonce="card11-owner-auth-nonce",
        )
        client = ApprovalBrokerClient("http://127.0.0.1:4010", "test-secret")
        capability_id = "feedface-2106-17b5-12fa-012e424b5ceb"
        request_id = "card11-owner-auth-request"
        token = f"wcap1.{capability_id}.{'A' * 43}"

        def descriptor(state: str, consumed_at: str | None) -> dict[str, object]:
            return {
                "capabilityId": capability_id,
                "requestId": request_id,
                "subject": subject.to_api_dict(),
                "terminalCheckpointSha256": "8" * 64,
                "issuedAt": plan.document["created_at"],
                "expiresAt": subject.expires_at,
                "state": state,
                "consumedAt": consumed_at,
            }

        responses = (
            {"capability": {**descriptor("issued", None), "capabilityToken": token}},
            {"capability": descriptor("issued", None)},
            {
                "capability": descriptor(
                    "consumed",
                    plan.document["created_at"],
                )
            },
        )
        with patch.object(client, "_post_json", side_effect=responses):
            capability = client.issue_card11_checkpoint_capability(
                request_id,
                subject,
            )
            permit = authorize_card11_disposable_qualification(
                plan=plan,
                principal_attestation=self.principal,
                approval_client=client,
                approval_capability=capability,
                approval_subject=subject,
                permit_id="permit.card11-owner-authorizer-success",
            )
        permit.verify_issued()
        self.assertTrue(capability.consumed)
        self.assertEqual(permit.actor_role, "local_owner_operator")
        self.assertFalse(permit.permit_id.startswith("permit.software-test."))

    def test_preauthorized_owner_authorizer_consumes_one_strict_descendant(
        self,
    ) -> None:
        base = self.parent / "owner-preauthorized-authorizer-success"
        base.mkdir()
        self.bases = (*self.bases, base)
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            parent, parent_paths, _parent_preview = (
                build_card11_qualification_authorization_envelope(
                    repo_root=REPO_ROOT,
                    source_commit=self.source_binding.source_commit,
                    disposable_base=base,
                    principal_attestation=self.principal,
                    authorization_id="card11-preauthorization-owner-test",
                    validity_minutes=120,
                )
            )
            plan, paths, _preview = build_card11_disposable_plan(
                repo_root=REPO_ROOT,
                source_commit=self.source_binding.source_commit,
                disposable_base=base,
                principal_attestation=self.principal,
                operation_id="card11.owner.preauthorized-authorizer-success",
                execution_role="owner_boundary_dry_run",
            )
        self.assertEqual(parent_paths, paths)
        parent_subject = Card11PreauthorizationSubject(
            envelope_sha256=parent.digest_sha256,
            source_commit=plan.document["source_commit"],
            host_principal_ref=parent.document["principal_ref"],
            expires_at=parent.document["expires_at"],
            nonce="card11-parent-owner-auth-nonce",
        )
        subject = ApprovalPacketSubject(
            packet_sha256=plan.document["approval_packet_digest"],
            source_commit=plan.document["source_commit"],
            host_principal_ref=f"principal-attestation:{self.principal.sha256}",
            expires_at=plan.document["expires_at"],
            nonce="card11-owner-descendant-auth-nonce",
        )
        math_proof = build_card11_qualification_descendant_proof(
            parent=parent,
            plan=plan,
            principal_attestation=self.principal,
            paths=paths,
            child_leaf_subject=subject.to_api_dict(),
        )
        reconstructed_math_proof = type(math_proof).from_document(
            math_proof.document
        )
        self.assertEqual(
            reconstructed_math_proof.to_mapping(), math_proof.to_mapping()
        )
        with self.assertRaisesRegex(
            Card11ActivationError, "not issued by the live Math builder"
        ):
            reconstructed_math_proof.verify_issued()
        request_id = "approval.card11-owner-preauthorization-test"
        workstation_proof = Card11DescendantProof(
            parent_request_id=request_id,
            parent_envelope_sha256=parent.digest_sha256,
            descendant_packet_sha256=plan.document["approval_packet_digest"],
            descendant_plan_sha256=plan.digest_sha256,
            source_commit=plan.document["source_commit"],
            parent_host_principal_ref=parent.document["principal_ref"],
            descendant_host_principal_ref=(
                f"principal-attestation:{self.principal.sha256}"
            ),
            operation_id=plan.document["operation_id"],
        )
        proof_sha256 = _sha256(
            json.dumps(
                workstation_proof.to_api_dict(),
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        )
        client = ApprovalBrokerClient("http://127.0.0.1:4010", "test-secret")
        capability_id = "feedface-f366-186b-1476-39a2fe9e0d6c"
        token = f"wcap2.{capability_id}.{'B' * 43}"

        def descriptor(state: str, consumed_at: str | None) -> dict[str, object]:
            return {
                "capabilityId": capability_id,
                "requestId": request_id,
                "parentRequestId": request_id,
                "subject": subject.to_api_dict(),
                "parentSubject": parent_subject.to_api_dict(),
                "terminalCheckpointSha256": "8" * 64,
                "parentTerminalCheckpointSha256": "8" * 64,
                "descendantProofSha256": proof_sha256,
                "issuedAt": plan.document["created_at"],
                "expiresAt": subject.expires_at,
                "state": state,
                "consumedAt": consumed_at,
            }

        responses = (
            {"capability": {**descriptor("issued", None), "capabilityToken": token}},
            {"capability": descriptor("issued", None)},
            {
                "capability": descriptor(
                    "consumed",
                    plan.document["created_at"],
                )
            },
        )
        with patch.object(client, "_post_json", side_effect=responses) as post:
            capability = client.issue_card11_descendant_capability(
                request_id,
                parent_subject,
                subject,
                workstation_proof,
            )
            with self.assertRaisesRegex(
                Card11ActivationError, "not issued by the live Math builder"
            ):
                authorize_card11_preauthorized_disposable_qualification(
                    parent=parent,
                    plan=plan,
                    principal_attestation=self.principal,
                    approval_client=client,
                    approval_capability=capability,
                    parent_subject=parent_subject,
                    approval_subject=subject,
                    math_descendant_proof=reconstructed_math_proof,
                    workstation_descendant_proof=workstation_proof,
                    permit_id="permit.card11-owner-reconstructed-proof",
                )
            self.assertFalse(capability.consumed)
            self.assertFalse(paths.workspace.root.exists())
            self.assertEqual(post.call_count, 1)
            wrong_parent_document = parent.to_mapping(include_digest=False)
            wrong_parent_document["authorization_id"] = (
                "card11-preauthorization-wrong-parent"
            )
            wrong_parent = type(parent).from_document(wrong_parent_document)
            with self.assertRaisesRegex(
                Card11ActivationError, "does not bind the exact Math parent envelope"
            ):
                authorize_card11_preauthorized_disposable_qualification(
                    parent=wrong_parent,
                    plan=plan,
                    principal_attestation=self.principal,
                    approval_client=client,
                    approval_capability=capability,
                    parent_subject=parent_subject,
                    approval_subject=subject,
                    math_descendant_proof=math_proof,
                    workstation_descendant_proof=workstation_proof,
                    permit_id="permit.card11-owner-wrong-parent",
                )
            self.assertFalse(capability.consumed)
            self.assertFalse(paths.workspace.root.exists())
            self.assertEqual(post.call_count, 1)

            source_parent_document = parent.to_mapping(include_digest=False)
            source_parent_document["source_bindings"]["source_commit"] = "f" * 40
            source_parent = type(parent).from_document(source_parent_document)
            source_parent_subject = Card11PreauthorizationSubject(
                envelope_sha256=source_parent.digest_sha256,
                source_commit=source_parent.document["source_bindings"]["source_commit"],
                host_principal_ref=source_parent.document["principal_ref"],
                expires_at=source_parent.document["expires_at"],
                nonce=parent_subject.nonce,
            )

            path_parent_document = parent.to_mapping(include_digest=False)
            path_parent_document["path_scope"]["relative_root_suffix"] += "/tampered"
            path_parent = type(parent).from_document(path_parent_document)
            path_parent_subject = Card11PreauthorizationSubject(
                envelope_sha256=path_parent.digest_sha256,
                source_commit=path_parent.document["source_bindings"]["source_commit"],
                host_principal_ref=path_parent.document["principal_ref"],
                expires_at=path_parent.document["expires_at"],
                nonce=parent_subject.nonce,
            )

            def plan_with_resource_tamper(
                resource: str,
                field: str,
                value: object,
            ) -> Card11ActivationPlan:
                changed = plan.to_mapping(include_digest=False)
                changed[resource][field] = value
                changed["review_packet"]["owned_resources_cost_and_retention"][
                    resource
                ] = changed[resource]
                changed["approval_packet_digest"] = _sha256(
                    canonical_json_bytes(changed["review_packet"])
                )
                return Card11ActivationPlan.from_document(changed)

            retention_plan = plan_with_resource_tamper(
                "retention_policy",
                "policy",
                "retain_complete_restore_tested_generation_tampered",
            )
            capacity_plan = plan_with_resource_tamper(
                "capacity_policy",
                "maximum_root_bytes",
                plan.document["capacity_policy"]["maximum_root_bytes"] + 1,
            )
            projection = replace(
                workstation_proof,
                operation_id=f"{workstation_proof.operation_id}.tampered",
            )
            tamper_cases = (
                (
                    "source",
                    source_parent,
                    plan,
                    source_parent_subject,
                    workstation_proof,
                    "child plan source differs",
                ),
                (
                    "path",
                    path_parent,
                    plan,
                    path_parent_subject,
                    workstation_proof,
                    "child plan path differs",
                ),
                (
                    "retention",
                    parent,
                    retention_plan,
                    parent_subject,
                    workstation_proof,
                    "child retention policy differs",
                ),
                (
                    "capacity",
                    parent,
                    capacity_plan,
                    parent_subject,
                    workstation_proof,
                    "child capacity policy widens",
                ),
                (
                    "projection",
                    parent,
                    plan,
                    parent_subject,
                    projection,
                    "projection differs",
                ),
            )
            for (
                label,
                case_parent,
                case_plan,
                case_parent_subject,
                case_projection,
                message,
            ) in tamper_cases:
                with self.subTest(tamper=label), self.assertRaisesRegex(
                    Card11ActivationError,
                    message,
                ):
                    authorize_card11_preauthorized_disposable_qualification(
                        parent=case_parent,
                        plan=case_plan,
                        principal_attestation=self.principal,
                        approval_client=client,
                        approval_capability=capability,
                        parent_subject=case_parent_subject,
                        approval_subject=subject,
                        math_descendant_proof=math_proof,
                        workstation_descendant_proof=case_projection,
                        permit_id=f"permit.card11-owner-{label}-tamper",
                    )
                self.assertFalse(capability.consumed)
                self.assertFalse(paths.workspace.root.exists())
                self.assertEqual(post.call_count, 1)

            permit = authorize_card11_preauthorized_disposable_qualification(
                parent=parent,
                plan=plan,
                principal_attestation=self.principal,
                approval_client=client,
                approval_capability=capability,
                parent_subject=parent_subject,
                approval_subject=subject,
                math_descendant_proof=math_proof,
                workstation_descendant_proof=workstation_proof,
                permit_id="permit.card11-owner-preauthorized-authorizer-success",
            )
        permit.verify_issued()
        self.assertTrue(capability.consumed)
        self.assertEqual(permit.actor_role, "local_owner_operator")
        with self.assertRaisesRegex(Exception, "already consumed"):
            authorize_card11_preauthorized_disposable_qualification(
                parent=parent,
                plan=plan,
                principal_attestation=self.principal,
                approval_client=client,
                approval_capability=capability,
                parent_subject=parent_subject,
                approval_subject=subject,
                math_descendant_proof=math_proof,
                workstation_descendant_proof=workstation_proof,
                permit_id="permit.card11-owner-preauthorized-replay",
            )

    def test_preregistration_persists_external_journal_before_effect(self) -> None:
        bases, _built, preregistration, _permits = self._fresh_unexecuted_cohort(
            "pre-effect-journal"
        )
        raw_lines = preregistration.journal.path.read_bytes().splitlines()
        self.assertEqual(len(raw_lines), 1)
        self.assertTrue(all(not (base / "VectorMosaic").exists() for base in bases))
        self.assertTrue(
            all(
                not preregistration.journal.path.is_relative_to(base)
                for base in bases
            )
        )

    def test_rejects_journal_inside_disposable_base(self) -> None:
        bases = tuple(
            self.parent / f"inside-journal-replica-{index}" for index in (1, 2, 3)
        )
        for base in bases:
            base.mkdir()
        type(self).bases = (*type(self).bases, *bases)
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            built = tuple(
                build_card11_disposable_plan(
                    repo_root=REPO_ROOT,
                    source_commit=self.source_binding.source_commit,
                    disposable_base=base,
                    principal_attestation=self.principal,
                    operation_id=f"card11.inside-journal.{index}",
                    execution_role="software_replica",
                )
                for index, base in enumerate(bases, start=1)
            )
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            preregister_card11_replica_cohort(
                cohort_id="inside-journal",
                plans_and_paths=tuple((item[0], item[1]) for item in built),
                attempt_journal_path=bases[0] / "attempts.jsonl",
            )
        self.assertEqual(
            raised.exception.code, "card11_replica_journal_path_invalid"
        )

    def test_direct_software_execution_requires_journal_start_pre_effect(self) -> None:
        bases, built, _preregistration, permits = self._fresh_unexecuted_cohort(
            "direct-execution-block"
        )
        plan, paths, _preview = built[0]
        with patch("research_core.card11_qualification._verify_clean_worktree"):
            with self.assertRaises(Card11ReplicaQualificationError) as raised:
                execute_card11_disposable_qualification(
                    repo_root=REPO_ROOT,
                    paths=paths,
                    plan=plan,
                    permit=permits[0],
                    principal_attestation=self.principal,
                )
        self.assertEqual(raised.exception.code, "card11_replica_start_required")
        self.assertFalse((bases[0] / "VectorMosaic").exists())

    def test_failed_replica_seals_cohort_and_blocks_replacement(self) -> None:
        _bases, _built, preregistration, permits = self._fresh_unexecuted_cohort(
            "failure-stop"
        )
        with patch(
            "research_core.card11_replica_qualification."
            "execute_card11_disposable_qualification",
            side_effect=RuntimeError("bounded-test-failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "bounded-test-failure"):
                execute_next_card11_replica(
                    repo_root=REPO_ROOT,
                    preregistration=preregistration,
                    permit=permits[0],
                    principal_attestation=self.principal,
                )
        self.assertFalse(
            stat.S_IMODE(preregistration.journal.path.stat().st_mode) & stat.S_IWUSR
        )
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            execute_next_card11_replica(
                repo_root=REPO_ROOT,
                preregistration=preregistration,
                permit=permits[0],
                principal_attestation=self.principal,
            )
        self.assertEqual(raised.exception.code, "card11_replica_start_forbidden")

    def test_completed_journal_rejects_tamper_and_fourth_start(self) -> None:
        raw = self.preregistration.journal.path.read_bytes()
        self.preregistration.journal.path.chmod(stat.S_IWRITE | stat.S_IREAD)
        self.preregistration.journal.path.write_bytes(raw + b"{}\n")
        try:
            with self.assertRaises(Card11ReplicaQualificationError):
                validate_card11_replica_set(self.preregistration, self.evidence)
        finally:
            self.preregistration.journal.path.write_bytes(raw)
            self.preregistration.journal.path.chmod(stat.S_IREAD)
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            execute_next_card11_replica(
                repo_root=REPO_ROOT,
                preregistration=self.preregistration,
                permit=self.evidence[-1].permit,
                principal_attestation=self.principal,
            )
        self.assertEqual(raised.exception.code, "card11_replica_start_forbidden")

    def test_preregistration_rejects_post_execution_roots(self) -> None:
        with self.assertRaises(Card11ReplicaQualificationError) as raised:
            preregister_card11_replica_cohort(
                cohort_id="postselected-cohort",
                plans_and_paths=tuple((item.plan, item.paths) for item in self.evidence),
                attempt_journal_path=self.parent / "postselected-attempts.jsonl",
            )
        self.assertEqual(raised.exception.code, "card11_replica_slot_not_fresh")

    def test_z_rejects_temporarily_missing_retained_root(self) -> None:
        root = self.evidence[0].paths.workspace.root
        held = root.with_name(f"{root.name}-held-for-missing-root-test")
        root.rename(held)
        try:
            with self.assertRaises(Exception):
                validate_card11_replica_set(self.preregistration, self.evidence)
        finally:
            held.rename(root)


if __name__ == "__main__":
    unittest.main()
