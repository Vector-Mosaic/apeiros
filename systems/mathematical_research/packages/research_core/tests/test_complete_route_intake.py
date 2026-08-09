from __future__ import annotations

import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.complete_route_intake import (  # noqa: E402
    PurportedCompleteArtifactStatus,
    package_purported_complete_route,
    plan_a1_after_verified_preservation,
    plan_purported_complete_route_intake,
    prepare_purported_complete_route_a1_bundle,
    purported_complete_route_ids,
)
from research_core.evidence_store import (  # noqa: E402
    EvidenceStoreError,
    _issue_verified_evidence_read_handle,
)


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _package():
    return package_purported_complete_route(
        project_id="project.rh",
        canonical_authority_digest=_digest("authority"),
        artifact_digest=_digest("artifact"),
        artifact_byte_length=8192,
        media_type="text/markdown",
        claimed_scope=("scope.rh", "scope.bridge"),
        candidate_id="candidate.rh.001",
        uncertainty_code="unverified_candidate",
    )


class CompleteRouteIntakeTests(unittest.TestCase):
    def test_route_ids_are_canonical_and_package_is_proof_neutral(self) -> None:
        package = _package()
        self.assertEqual(package.ids, purported_complete_route_ids(package.package_digest))
        self.assertEqual(
            package.ids.delivery_intent_id,
            f"delivery:alert:purported-complete:{package.package_digest}",
        )
        self.assertEqual(package.evidence_subject()["intake_id"], package.ids.intake_id)
        self.assertFalse(package.truth_validated)
        self.assertEqual(package.canonical_effect, "none")
        with self.assertRaisesRegex(ValueError, "digest is stale"):
            replace(package, package_digest="f" * 64)

    def test_preservation_precedes_a1_and_quarantine_fails_closed(self) -> None:
        package = _package()
        available = plan_purported_complete_route_intake(
            package,
            artifact_status=PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION,
        )
        self.assertEqual(
            available.ordered_steps,
            (
                "install_artifact",
                "commit_minimal_evidence_closure",
                "persist_a1_alert_hold",
            ),
        )
        self.assertFalse(available.a1_planning_allowed)
        quarantined = plan_purported_complete_route_intake(
            package,
            artifact_status=PurportedCompleteArtifactStatus.QUARANTINED,
        )
        self.assertEqual(quarantined.ordered_steps, ("retain_quarantine",))
        self.assertIsNotNone(quarantined.fail_closed_reason)

        authorization = {"purpose": "complete-route-intake-test"}
        handle = _issue_verified_evidence_read_handle(
            authorization=authorization,
            project_id=package.project_id,
            root_identity="root.complete-route",
            project_commit=1,
            project_root_digest=_digest("project-root"),
            closure_id=package.ids.closure_id,
            closure_manifest_sha256=_digest("closure"),
            evidence_id=package.ids.evidence_id,
            evidence_revision=1,
            role="purported_complete_route_artifact",
            ordinal=0,
            blob_sha256=package.artifact_digest,
            canonical_effect="none",
        )
        with self.assertRaisesRegex(ValueError, "quarantined"):
            plan_a1_after_verified_preservation(
                package, quarantined, handle, authorization=authorization
            )

    def test_a1_requires_exact_store_issued_preservation(self) -> None:
        package = _package()
        intake = plan_purported_complete_route_intake(
            package,
            artifact_status=PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION,
        )
        authorization = {"purpose": "complete-route-intake-test"}
        handle = _issue_verified_evidence_read_handle(
            authorization=authorization,
            project_id=package.project_id,
            root_identity="root.complete-route",
            project_commit=1,
            project_root_digest=_digest("project-root"),
            closure_id=package.ids.closure_id,
            closure_manifest_sha256=_digest("closure"),
            evidence_id=package.ids.evidence_id,
            evidence_revision=1,
            role="purported_complete_route_artifact",
            ordinal=0,
            blob_sha256=package.artifact_digest,
            canonical_effect="none",
        )
        plan = plan_a1_after_verified_preservation(
            package, intake, handle, authorization=authorization
        )
        bundle = prepare_purported_complete_route_a1_bundle(
            project_id=package.project_id,
            plan=plan,
        )
        bundle.verify_issued()
        self.assertEqual(bundle.event.alert_id, package.ids.alert_id)
        self.assertEqual(bundle.hold.hold_id, package.ids.hold_id)
        self.assertEqual(bundle.delivery_intent.channel, "task_only")
        self.assertEqual(bundle.delivery_intent.status, "inactive_not_dispatched")

        with self.assertRaises(EvidenceStoreError):
            plan_a1_after_verified_preservation(
                package,
                intake,
                handle,
                authorization={"purpose": "wrong"},
            )


if __name__ == "__main__":
    unittest.main()
