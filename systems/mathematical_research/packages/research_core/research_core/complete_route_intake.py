"""Fail-closed preservation for purported complete mathematical routes.

An incoming route that claims completeness is evidence, not proof.  This
module gives that evidence stable identities, requires preservation before an
urgent review alert may be planned, and binds the alert to a store-issued
Evidence read handle.  It performs no dispatch, Admission, or canonical write.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .evidence_store import VerifiedEvidenceReadHandle
from .json_support import canonical_json_bytes


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_ALLOWED_MEDIA_TYPES = frozenset(
    {"text/plain", "text/markdown", "application/pdf", "application/octet-stream"}
)
_ARTIFACT_ROLE = "purported_complete_route_artifact"


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _require_digest(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _require_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a stable typed identifier")
    return value


def _unique_ids(values: Sequence[str], label: str) -> tuple[str, ...]:
    result = tuple(values)
    if not result:
        raise ValueError(f"{label} cannot be empty")
    for value in result:
        _require_id(value, label)
    if len(set(result)) != len(result):
        raise ValueError(f"{label} must be unique")
    return result


class PurportedCompleteArtifactStatus(str, Enum):
    AVAILABLE_FOR_PRESERVATION = "available_for_preservation"
    QUARANTINED = "quarantined"


@dataclass(frozen=True, slots=True)
class PurportedCompleteRouteIds:
    package_digest: str
    intake_id: str
    evidence_id: str
    closure_id: str
    alert_id: str
    hold_id: str
    delivery_intent_id: str

    def __post_init__(self) -> None:
        _require_digest(self.package_digest, "package_digest")
        for value, label in (
            (self.intake_id, "intake_id"),
            (self.evidence_id, "evidence_id"),
            (self.closure_id, "closure_id"),
            (self.alert_id, "alert_id"),
            (self.hold_id, "hold_id"),
            (self.delivery_intent_id, "delivery_intent_id"),
        ):
            _require_id(value, label)

    def to_mapping(self) -> Mapping[str, str]:
        return {
            "package_digest": self.package_digest,
            "intake_id": self.intake_id,
            "evidence_id": self.evidence_id,
            "closure_id": self.closure_id,
            "alert_id": self.alert_id,
            "hold_id": self.hold_id,
            "delivery_intent_id": self.delivery_intent_id,
        }


def purported_complete_route_ids(package_digest: str) -> PurportedCompleteRouteIds:
    digest = _require_digest(package_digest, "package_digest")
    alert_id = f"alert:purported-complete:{digest}"
    return PurportedCompleteRouteIds(
        package_digest=digest,
        intake_id=f"intake:purported-complete:{digest}",
        evidence_id=f"evidence:purported-complete:{digest}",
        closure_id=f"closure:purported-complete:{digest}",
        alert_id=alert_id,
        hold_id=f"hold:{alert_id}",
        delivery_intent_id=f"delivery:{alert_id}",
    )


@dataclass(frozen=True, slots=True)
class PurportedCompleteRoutePackage:
    project_id: str
    canonical_authority_digest: str
    artifact_digest: str
    artifact_byte_length: int
    media_type: str
    claimed_scope: tuple[str, ...]
    candidate_id: str | None
    uncertainty_code: str
    package_digest: str
    security_classification: str = "sensitive"
    truth_validated: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.project_id, "project_id")
        _require_digest(self.canonical_authority_digest, "canonical_authority_digest")
        _require_digest(self.artifact_digest, "artifact_digest")
        if (
            isinstance(self.artifact_byte_length, bool)
            or not isinstance(self.artifact_byte_length, int)
            or self.artifact_byte_length < 1
        ):
            raise ValueError("artifact_byte_length must be positive")
        if self.media_type not in _ALLOWED_MEDIA_TYPES:
            raise ValueError("media_type is outside the closed intake set")
        object.__setattr__(
            self, "claimed_scope", _unique_ids(self.claimed_scope, "claimed_scope")
        )
        if self.candidate_id is not None:
            _require_id(self.candidate_id, "candidate_id")
        _require_id(self.uncertainty_code, "uncertainty_code")
        if self.security_classification != "sensitive":
            raise ValueError("purported complete routes default to sensitive")
        if self.truth_validated or self.canonical_effect != "none":
            raise ValueError(
                "complete-route packaging cannot validate truth or affect proof state"
            )
        if self.package_digest != _sha256(self.body_mapping()):
            raise ValueError("purported-complete package digest is stale")

    @property
    def ids(self) -> PurportedCompleteRouteIds:
        return purported_complete_route_ids(self.package_digest)

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "purported_complete_route_package",
            "project_id": self.project_id,
            "canonical_authority_digest": self.canonical_authority_digest,
            "artifact_digest": self.artifact_digest,
            "artifact_byte_length": self.artifact_byte_length,
            "media_type": self.media_type,
            "claimed_scope": list(self.claimed_scope),
            "candidate_id": self.candidate_id,
            "uncertainty_code": self.uncertainty_code,
            "security_classification": "sensitive",
            "packaging_validated": True,
            "truth_validated": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            **self.body_mapping(),
            "package_digest": self.package_digest,
            "ids": self.ids.to_mapping(),
        }

    def evidence_subject(self) -> Mapping[str, Any]:
        return {
            "kind": "purported_complete_route",
            "package_digest": self.package_digest,
            "intake_id": self.ids.intake_id,
            "candidate_id": self.candidate_id,
            "claimed_scope": list(self.claimed_scope),
            "artifact_digest": self.artifact_digest,
            "expected_alert_id": self.ids.alert_id,
            "expected_hold_id": self.ids.hold_id,
            "expected_delivery_intent_id": self.ids.delivery_intent_id,
        }


def package_purported_complete_route(
    *,
    project_id: str,
    canonical_authority_digest: str,
    artifact_digest: str,
    artifact_byte_length: int,
    media_type: str,
    claimed_scope: Sequence[str],
    uncertainty_code: str,
    candidate_id: str | None = None,
) -> PurportedCompleteRoutePackage:
    values = {
        "project_id": project_id,
        "canonical_authority_digest": canonical_authority_digest,
        "artifact_digest": artifact_digest,
        "artifact_byte_length": artifact_byte_length,
        "media_type": media_type,
        "claimed_scope": tuple(claimed_scope),
        "candidate_id": candidate_id,
        "uncertainty_code": uncertainty_code,
    }
    body = {
        "kind": "purported_complete_route_package",
        **values,
        "claimed_scope": list(values["claimed_scope"]),
        "security_classification": "sensitive",
        "packaging_validated": True,
        "truth_validated": False,
        "canonical_effect": "none",
    }
    return PurportedCompleteRoutePackage(
        **values, package_digest=_sha256(body)
    )


@dataclass(frozen=True, slots=True)
class PurportedCompleteRouteIntakePlan:
    package_digest: str
    ids: PurportedCompleteRouteIds
    artifact_status: PurportedCompleteArtifactStatus
    evidence_subject: Mapping[str, Any]
    ordered_steps: tuple[str, ...]
    a1_planning_allowed: bool
    fail_closed_reason: str | None
    plan_digest: str
    launch_allowed: bool = False
    truth_validated: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_digest(self.package_digest, "package_digest")
        if type(self.ids) is not PurportedCompleteRouteIds:
            raise TypeError("ids must be PurportedCompleteRouteIds")
        if self.ids.package_digest != self.package_digest:
            raise ValueError("intake IDs do not bind the package")
        expected = {
            PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION: (
                (
                    "install_artifact",
                    "commit_minimal_evidence_closure",
                    "persist_a1_alert_hold",
                ),
                False,
                None,
            ),
            PurportedCompleteArtifactStatus.QUARANTINED: (
                ("retain_quarantine",),
                False,
                "quarantined_artifact_cannot_enter_ordinary_evidence_closure",
            ),
        }.get(self.artifact_status)
        if expected is None or (
            self.ordered_steps,
            self.a1_planning_allowed,
            self.fail_closed_reason,
        ) != expected:
            raise ValueError("intake plan does not enforce preservation before A1")
        if self.launch_allowed or self.truth_validated or self.canonical_effect != "none":
            raise ValueError("intake planning is fail-closed and proof-neutral")
        if self.plan_digest != _sha256(self.body_mapping()):
            raise ValueError("intake plan digest is stale")
        object.__setattr__(
            self, "evidence_subject", MappingProxyType(dict(self.evidence_subject))
        )

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "purported_complete_route_intake_plan",
            "package_digest": self.package_digest,
            "ids": self.ids.to_mapping(),
            "artifact_status": self.artifact_status.value,
            "evidence_subject": dict(self.evidence_subject),
            "ordered_steps": list(self.ordered_steps),
            "a1_planning_allowed": self.a1_planning_allowed,
            "fail_closed_reason": self.fail_closed_reason,
            "launch_allowed": False,
            "truth_validated": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "plan_digest": self.plan_digest}


def plan_purported_complete_route_intake(
    package: PurportedCompleteRoutePackage,
    *,
    artifact_status: PurportedCompleteArtifactStatus,
) -> PurportedCompleteRouteIntakePlan:
    if type(package) is not PurportedCompleteRoutePackage:
        raise TypeError("package must be PurportedCompleteRoutePackage")
    expected = {
        PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION: (
            (
                "install_artifact",
                "commit_minimal_evidence_closure",
                "persist_a1_alert_hold",
            ),
            False,
            None,
        ),
        PurportedCompleteArtifactStatus.QUARANTINED: (
            ("retain_quarantine",),
            False,
            "quarantined_artifact_cannot_enter_ordinary_evidence_closure",
        ),
    }.get(artifact_status)
    if expected is None:
        raise TypeError("artifact_status must be typed")
    ordered_steps, allowed, reason = expected
    values = {
        "package_digest": package.package_digest,
        "ids": package.ids,
        "artifact_status": artifact_status,
        "evidence_subject": package.evidence_subject(),
        "ordered_steps": ordered_steps,
        "a1_planning_allowed": allowed,
        "fail_closed_reason": reason,
    }
    body = {
        "kind": "purported_complete_route_intake_plan",
        "package_digest": values["package_digest"],
        "ids": values["ids"].to_mapping(),
        "artifact_status": artifact_status.value,
        "evidence_subject": dict(values["evidence_subject"]),
        "ordered_steps": list(ordered_steps),
        "a1_planning_allowed": allowed,
        "fail_closed_reason": reason,
        "launch_allowed": False,
        "truth_validated": False,
        "canonical_effect": "none",
    }
    return PurportedCompleteRouteIntakePlan(
        **values, plan_digest=_sha256(body)
    )


@dataclass(frozen=True, slots=True)
class PurportedCompleteRouteA1Plan:
    package_digest: str
    ids: PurportedCompleteRouteIds
    closure_digest: str
    artifact_digest: str
    evidence_revision: int
    scope: tuple[str, ...]
    plan_digest: str
    alert_class: str = "A1"
    summary_code: str = "candidate_review_required"
    delivery_channel: str = "task_only"
    truth_validated: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_digest(self.package_digest, "package_digest")
        if (
            type(self.ids) is not PurportedCompleteRouteIds
            or self.ids.package_digest != self.package_digest
        ):
            raise ValueError("A1 plan IDs do not bind the package")
        _require_digest(self.closure_digest, "closure_digest")
        _require_digest(self.artifact_digest, "artifact_digest")
        if self.evidence_revision != 1:
            raise ValueError("initial purported-complete Evidence revision must be one")
        object.__setattr__(self, "scope", _unique_ids(self.scope, "scope"))
        if (
            self.alert_class != "A1"
            or self.summary_code != "candidate_review_required"
            or self.delivery_channel != "task_only"
            or self.truth_validated
            or self.canonical_effect != "none"
        ):
            raise ValueError("A1 planning cannot change alert, truth, or delivery semantics")
        if self.plan_digest != _sha256(self.body_mapping()):
            raise ValueError("A1 plan digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "purported_complete_route_a1_plan",
            "package_digest": self.package_digest,
            "ids": self.ids.to_mapping(),
            "closure_digest": self.closure_digest,
            "artifact_digest": self.artifact_digest,
            "evidence_revision": self.evidence_revision,
            "scope": list(self.scope),
            "alert_class": "A1",
            "summary_code": "candidate_review_required",
            "delivery_channel": "task_only",
            "sensitive_reference": {
                "reference_id": self.ids.evidence_id,
                "content_digest": self.artifact_digest,
                "closure_digest": self.closure_digest,
            },
            "truth_validated": False,
            "admission_invoked": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "plan_digest": self.plan_digest}


def plan_a1_after_verified_preservation(
    package: PurportedCompleteRoutePackage,
    intake_plan: PurportedCompleteRouteIntakePlan,
    handle: VerifiedEvidenceReadHandle,
    *,
    authorization: Mapping[str, Any],
) -> PurportedCompleteRouteA1Plan:
    if type(package) is not PurportedCompleteRoutePackage:
        raise TypeError("package must be PurportedCompleteRoutePackage")
    if type(intake_plan) is not PurportedCompleteRouteIntakePlan:
        raise TypeError("intake_plan must be typed")
    if intake_plan.package_digest != package.package_digest:
        raise ValueError("intake plan and package differ")
    if intake_plan.artifact_status is PurportedCompleteArtifactStatus.QUARANTINED:
        raise ValueError(
            "quarantined artifacts cannot produce an ordinary A1 closure plan"
        )
    if type(handle) is not VerifiedEvidenceReadHandle:
        raise TypeError("A1 planning requires an exact store-issued Evidence read handle")
    handle.verify_issued(authorization=authorization)
    ids = package.ids
    if (
        handle.project_id != package.project_id
        or handle.evidence_id != ids.evidence_id
        or handle.evidence_revision != 1
        or handle.closure_id != ids.closure_id
        or handle.blob_sha256 != package.artifact_digest
        or handle.role != _ARTIFACT_ROLE
    ):
        raise ValueError("verified preservation does not bind the exact intake package")
    scope = tuple(
        dict.fromkeys(
            (
                ids.intake_id,
                ids.evidence_id,
                *package.claimed_scope,
                *(() if package.candidate_id is None else (package.candidate_id,)),
            )
        )
    )
    body = {
        "kind": "purported_complete_route_a1_plan",
        "package_digest": package.package_digest,
        "ids": ids.to_mapping(),
        "closure_digest": handle.closure_manifest_sha256,
        "artifact_digest": handle.blob_sha256,
        "evidence_revision": handle.evidence_revision,
        "scope": list(scope),
        "alert_class": "A1",
        "summary_code": "candidate_review_required",
        "delivery_channel": "task_only",
        "sensitive_reference": {
            "reference_id": ids.evidence_id,
            "content_digest": handle.blob_sha256,
            "closure_digest": handle.closure_manifest_sha256,
        },
        "truth_validated": False,
        "admission_invoked": False,
        "canonical_effect": "none",
    }
    return PurportedCompleteRouteA1Plan(
        package_digest=package.package_digest,
        ids=ids,
        closure_digest=handle.closure_manifest_sha256,
        artifact_digest=handle.blob_sha256,
        evidence_revision=handle.evidence_revision,
        scope=scope,
        plan_digest=_sha256(body),
    )


def prepare_purported_complete_route_a1_bundle(
    *, project_id: str, plan: PurportedCompleteRouteA1Plan
):
    if type(plan) is not PurportedCompleteRouteA1Plan:
        raise TypeError("plan must be PurportedCompleteRouteA1Plan")
    _require_id(project_id, "project_id")
    from .workspace_commands import (
        AlertClass,
        AlertEvent,
        AlertSummaryCode,
        SensitiveRecordReference,
        prepare_alert_bundle,
    )

    bundle = prepare_alert_bundle(
        AlertEvent(
            alert_id=plan.ids.alert_id,
            alert_class=AlertClass.A1,
            project_id=project_id,
            trigger_digest=plan.package_digest,
            scope=plan.scope,
            summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
            closure_digest=plan.closure_digest,
            sensitive_reference=SensitiveRecordReference(
                reference_id=plan.ids.evidence_id,
                content_digest=plan.artifact_digest,
                closure_digest=plan.closure_digest,
            ),
        )
    )
    if (
        bundle.hold is None
        or bundle.hold.hold_id != plan.ids.hold_id
        or bundle.delivery_intent.delivery_intent_id
        != plan.ids.delivery_intent_id
    ):
        raise ValueError("existing A1 owner did not preserve canonical route IDs")
    return bundle
