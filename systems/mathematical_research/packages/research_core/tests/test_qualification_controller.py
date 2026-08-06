from __future__ import annotations

import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.evidence_store import (  # noqa: E402
    EvidenceStoreError,
    _issue_verified_evidence_read_handle,
)
from research_core.qualification_controller import (  # noqa: E402
    CollisionIdentity,
    CollisionMergePermit,
    PurportedCompleteArtifactStatus,
    QualificationArmSpec,
    QualificationArmStage,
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
    purported_complete_route_ids,
    qualification_readback,
    seal_arm_output,
    seal_arm_post_disposition,
    seal_arm_preselection,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class QualificationControllerTest(unittest.TestCase):
    def _custody(self, *, mode: QualificationCustodyMode = QualificationCustodyMode.STRICT_EXTERNAL):
        kwargs = {}
        if mode is QualificationCustodyMode.STRICT_EXTERNAL:
            kwargs = {
                "attestation_kind": QualificationAttestationKind.AUTHENTICATED_EXTERNAL,
                "attestation_digest": digest("attestation"),
                "attestation_ref": "attestation.rh.case01",
            }
        return build_qualification_custody(
            case_id="case.rh.001",
            configuration_digest=digest("configuration"),
            mode=mode,
            master_digests=(digest("master"),),
            role_exposures=(
                QualificationExposureBinding(
                    actor_id="actor.curator",
                    context_id="context.curator",
                    role=QualificationRole.CURATOR,
                    exposure_digest=digest("curator-exposure"),
                ),
                QualificationExposureBinding(
                    actor_id="actor.worker",
                    context_id="context.worker",
                    role=QualificationRole.WORKER,
                    exposure_digest=digest("worker-exposure"),
                ),
            ),
            excluded_worker_horizon_digests=(digest("excluded-history"),),
            **kwargs,
        )

    def _manifest(self):
        custody = self._custody()
        arms = tuple(
            QualificationArmSpec(
                arm_id=f"arm.{index}",
                packet_digest=digest(f"packet-{index}"),
                context_digest=digest(f"context-{index}"),
                session_digest=digest(f"session-{index}"),
            )
            for index in (1, 2)
        )
        manifest = build_qualification_manifest(
            case_id=custody.case_id,
            configuration_digest=custody.configuration_digest,
            custody=custody,
            protocol_digest=digest("protocol"),
            selection_rule_digest=digest("selection"),
            reporting_contract_digest=digest("reporting"),
            arms=arms,
        )
        return custody, manifest

    def _package(self):
        return package_purported_complete_route(
            project_id="project.rh",
            canonical_authority_digest=digest("authority"),
            artifact_digest=digest("artifact"),
            artifact_byte_length=8192,
            media_type="text/markdown",
            claimed_scope=("scope.rh", "scope.bridge"),
            candidate_id="candidate.rh.001",
            uncertainty_code="unverified_candidate",
        )

    def test_collision_identity_is_closed_and_only_literal_duplicate_merges(self):
        evidence = build_collision_evidence(
            left_candidate_id="candidate.left",
            right_candidate_id="candidate.right",
            declared_horizon_digest=digest("horizon"),
            identity=CollisionIdentity.LITERAL_DUPLICATE,
            target_restatement=TargetRestatementFinding.PRESENT,
        )
        self.assertTrue(evidence.merge_eligible)
        self.assertEqual(evidence.target_restatement.value, "target_restatement")
        permit = issue_literal_duplicate_merge_permit(
            evidence,
            survivor_candidate_id="candidate.left",
            alias_candidate_id="candidate.right",
        )
        self.assertEqual(permit.collision_evidence_digest, evidence.evidence_digest)
        permit.verify_issued()
        with self.assertRaisesRegex(ValueError, "process-issued"):
            CollisionMergePermit(
                collision_id=evidence.collision_id,
                collision_evidence_digest=evidence.evidence_digest,
                survivor_candidate_id="candidate.left",
                alias_candidate_id="candidate.right",
            )
        with self.assertRaisesRegex(ValueError, "issuer binding is stale"):
            replace(
                permit,
                survivor_candidate_id="candidate.right",
                alias_candidate_id="candidate.left",
            )

        nonliteral = build_collision_evidence(
            left_candidate_id="candidate.left",
            right_candidate_id="candidate.right",
            declared_horizon_digest=digest("horizon"),
            identity=CollisionIdentity.SUSPECTED_NONTRIVIAL_EQUIVALENCE,
            target_restatement=TargetRestatementFinding.ABSENT,
        )
        with self.assertRaises(ValueError):
            issue_literal_duplicate_merge_permit(
                nonliteral,
                survivor_candidate_id="candidate.left",
                alias_candidate_id="candidate.right",
            )

    def test_strict_custody_requires_opaque_attestation_and_role_separation(self):
        custody = self._custody()
        self.assertTrue(custody.blinded_capability_eligible)
        self.assertFalse(custody.to_mapping()["restricted_content_present"])

        with self.assertRaises(ValueError):
            build_qualification_custody(
                case_id="case.rh.001",
                configuration_digest=digest("configuration"),
                mode=QualificationCustodyMode.STRICT_EXTERNAL,
                master_digests=(digest("master"),),
                role_exposures=custody.role_exposures,
                excluded_worker_horizon_digests=(digest("excluded-history"),),
            )
        with self.assertRaises(ValueError):
            build_qualification_custody(
                case_id="case.rh.001",
                configuration_digest=digest("configuration"),
                mode=QualificationCustodyMode.STRICT_EXTERNAL,
                master_digests=(digest("master"),),
                role_exposures=custody.role_exposures,
                excluded_worker_horizon_digests=(digest("excluded-history"),),
                attestation_kind=QualificationAttestationKind.HUMAN,
                attestation_digest=digest("attestation"),
                attestation_ref="https://example.test/secret",
            )

        with self.assertRaisesRegex(ValueError, "CURATOR and WORKER"):
            build_qualification_custody(
                case_id="case.rh.001",
                configuration_digest=digest("configuration"),
                mode=QualificationCustodyMode.STRICT_EXTERNAL,
                master_digests=(digest("master"),),
                role_exposures=(custody.role_exposures[1],),
                excluded_worker_horizon_digests=(digest("excluded-history"),),
                attestation_kind=QualificationAttestationKind.AUTHENTICATED_EXTERNAL,
                attestation_digest=digest("attestation"),
                attestation_ref="attestation.rh.case01",
            )

        leaking_exposures = (
            custody.role_exposures[0],
            QualificationExposureBinding(
                actor_id="actor.worker.leaking",
                context_id="context.worker.leaking",
                role=QualificationRole.WORKER,
                exposure_digest=digest("master"),
            ),
        )
        with self.assertRaisesRegex(ValueError, "exclude every master digest"):
            build_qualification_custody(
                case_id="case.rh.001",
                configuration_digest=digest("configuration"),
                mode=QualificationCustodyMode.STRICT_EXTERNAL,
                master_digests=(digest("master"),),
                role_exposures=leaking_exposures,
                excluded_worker_horizon_digests=(digest("excluded-history"),),
                attestation_kind=QualificationAttestationKind.AUTHENTICATED_EXTERNAL,
                attestation_digest=digest("attestation"),
                attestation_ref="attestation.rh.case01",
            )

        conflicting = (
            custody.role_exposures[0],
            QualificationExposureBinding(
                actor_id="actor.curator",
                context_id="context.other",
                role=QualificationRole.WORKER,
                exposure_digest=digest("other-exposure"),
            ),
        )
        with self.assertRaises(ValueError):
            build_qualification_custody(
                case_id="case.rh.001",
                configuration_digest=digest("configuration"),
                mode=QualificationCustodyMode.PROMPT_WITHHELD,
                master_digests=(digest("master"),),
                role_exposures=conflicting,
                excluded_worker_horizon_digests=(digest("excluded-history"),),
            )

    def test_arm_stages_are_monotone_and_case_barrier_is_complete(self):
        custody, manifest = self._manifest()
        complete = []
        for arm in manifest.arms:
            pre = seal_arm_preselection(
                manifest, arm_id=arm.arm_id, preselection_digest=digest(f"pre-{arm.arm_id}")
            )
            self.assertEqual(pre.stage, QualificationArmStage.PRESELECTION_SEALED)
            output = seal_arm_output(pre, output_digest=digest(f"out-{arm.arm_id}"))
            with self.assertRaises(ValueError):
                seal_arm_output(output, output_digest=digest("second-output"))
            complete.append(
                seal_arm_post_disposition(
                    output, post_disposition_digest=digest(f"post-{arm.arm_id}")
                )
            )
        with self.assertRaises(ValueError):
            close_qualification_case_barrier(manifest, custody, complete[:1])

        barrier = close_qualification_case_barrier(manifest, custody, complete)
        permit = issue_metadata_only_reveal_permit(barrier)
        self.assertFalse(permit.content_available)
        self.assertFalse(permit.actual_reveal_authorized)
        readback = qualification_readback(
            manifest=manifest,
            custody=custody,
            arm_seals=complete,
            barrier=barrier,
            reveal_permit=permit,
        )
        self.assertEqual(readback["proof_status"], "unverified")
        self.assertEqual(readback["mathematical_effect"], "none")
        self.assertFalse(readback["actual_reveal_performed"])

        with self.assertRaisesRegex(ValueError, "exact ordered barrier seals"):
            qualification_readback(
                manifest=manifest,
                custody=custody,
                arm_seals=tuple(reversed(complete)),
                barrier=barrier,
            )

        foreign_custody = build_qualification_custody(
            case_id="case.rh.002",
            configuration_digest=custody.configuration_digest,
            mode=QualificationCustodyMode.STRICT_EXTERNAL,
            master_digests=(digest("foreign-master"),),
            role_exposures=(
                QualificationExposureBinding(
                    actor_id="actor.foreign.curator",
                    context_id="context.foreign.curator",
                    role=QualificationRole.CURATOR,
                    exposure_digest=digest("foreign-curator-exposure"),
                ),
                QualificationExposureBinding(
                    actor_id="actor.foreign.worker",
                    context_id="context.foreign.worker",
                    role=QualificationRole.WORKER,
                    exposure_digest=digest("foreign-worker-exposure"),
                ),
            ),
            excluded_worker_horizon_digests=(digest("foreign-excluded-history"),),
            attestation_kind=QualificationAttestationKind.AUTHENTICATED_EXTERNAL,
            attestation_digest=digest("foreign-attestation"),
            attestation_ref="attestation.rh.case02",
        )
        foreign_manifest = build_qualification_manifest(
            case_id=foreign_custody.case_id,
            configuration_digest=foreign_custody.configuration_digest,
            custody=foreign_custody,
            protocol_digest=manifest.protocol_digest,
            selection_rule_digest=manifest.selection_rule_digest,
            reporting_contract_digest=manifest.reporting_contract_digest,
            arms=manifest.arms,
        )
        foreign_pre = seal_arm_preselection(
            foreign_manifest,
            arm_id=foreign_manifest.arms[0].arm_id,
            preselection_digest=digest("foreign-pre"),
        )
        foreign_complete = seal_arm_post_disposition(
            seal_arm_output(foreign_pre, output_digest=digest("foreign-output")),
            post_disposition_digest=digest("foreign-post"),
        )
        with self.assertRaisesRegex(ValueError, "frozen manifest"):
            qualification_readback(
                manifest=manifest,
                custody=custody,
                arm_seals=(foreign_complete,),
            )

    def test_route_ids_are_canonical_and_subject_rederives_them(self):
        package = self._package()
        again = self._package()
        self.assertEqual(package.package_digest, again.package_digest)
        expected = purported_complete_route_ids(package.package_digest)
        self.assertEqual(package.ids, expected)
        self.assertEqual(
            expected.intake_id, f"intake:purported-complete:{package.package_digest}"
        )
        self.assertEqual(
            expected.delivery_intent_id,
            f"delivery:alert:purported-complete:{package.package_digest}",
        )
        subject = package.evidence_subject()
        self.assertEqual(subject["package_digest"], package.package_digest)
        self.assertEqual(subject["intake_id"], expected.intake_id)
        self.assertFalse(package.truth_validated)
        self.assertEqual(package.canonical_effect, "none")
        with self.assertRaises(ValueError):
            replace(package, package_digest=digest("tampered"))

    def test_intake_preserves_before_a1_and_quarantine_fails_closed(self):
        package = self._package()
        available = plan_purported_complete_route_intake(
            package,
            artifact_status=PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION,
        )
        self.assertEqual(
            available.ordered_steps,
            ("install_artifact", "commit_minimal_evidence_closure", "persist_a1_alert_hold"),
        )
        self.assertFalse(available.a1_planning_allowed)
        quarantined = plan_purported_complete_route_intake(
            package, artifact_status=PurportedCompleteArtifactStatus.QUARANTINED
        )
        self.assertEqual(quarantined.ordered_steps, ("retain_quarantine",))
        self.assertIsNotNone(quarantined.fail_closed_reason)

        authorization = {"purpose": "qualification-controller-test"}
        handle = _issue_verified_evidence_read_handle(
            authorization=authorization,
            project_id=package.project_id,
            root_identity="root.qualification",
            project_commit=1,
            project_root_digest=digest("project-root"),
            closure_id=package.ids.closure_id,
            closure_manifest_sha256=digest("closure"),
            evidence_id=package.ids.evidence_id,
            evidence_revision=1,
            role="purported_complete_route_artifact",
            ordinal=0,
            blob_sha256=package.artifact_digest,
            canonical_effect="none",
        )
        with self.assertRaises(ValueError):
            plan_a1_after_verified_preservation(
                package, quarantined, handle, authorization=authorization
            )

    def test_a1_plan_requires_exact_store_issued_preservation_handle(self):
        package = self._package()
        intake = plan_purported_complete_route_intake(
            package,
            artifact_status=PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION,
        )
        authorization = {"purpose": "qualification-controller-test"}
        values = dict(
            project_id=package.project_id,
            root_identity="root.qualification",
            project_commit=1,
            project_root_digest=digest("project-root"),
            closure_id=package.ids.closure_id,
            closure_manifest_sha256=digest("closure"),
            evidence_id=package.ids.evidence_id,
            evidence_revision=1,
            role="purported_complete_route_artifact",
            ordinal=0,
            blob_sha256=package.artifact_digest,
            canonical_effect="none",
        )
        handle = _issue_verified_evidence_read_handle(
            authorization=authorization, **values
        )
        plan = plan_a1_after_verified_preservation(
            package, intake, handle, authorization=authorization
        )
        self.assertEqual(plan.alert_class, "A1")
        self.assertEqual(plan.delivery_channel, "task_only")
        self.assertFalse(plan.truth_validated)
        self.assertEqual(plan.ids, package.ids)
        bundle = prepare_purported_complete_route_a1_bundle(
            project_id=package.project_id,
            plan=plan,
        )
        bundle.verify_issued()
        self.assertEqual(bundle.event.alert_id, package.ids.alert_id)
        self.assertEqual(bundle.hold.hold_id, package.ids.hold_id)
        self.assertEqual(
            bundle.delivery_intent.delivery_intent_id,
            package.ids.delivery_intent_id,
        )
        self.assertEqual(bundle.delivery_intent.channel, "task_only")
        self.assertEqual(bundle.delivery_intent.status, "inactive_not_dispatched")
        with self.assertRaises(EvidenceStoreError):
            plan_a1_after_verified_preservation(
                package, intake, handle, authorization={"purpose": "wrong"}
            )


if __name__ == "__main__":
    unittest.main()
