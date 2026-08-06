"""Pure, proof-neutral discovery-fitness qualification contracts.

This module owns no storage, dispatch, reveal, Admission, or mathematical
authority.  It validates collision, custody, arm-seal, case-barrier, and
purported-complete-route planning metadata so the existing Evidence and
Operator owners can compose those values in a later integration slice.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import MISSING, dataclass, field, fields
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .evidence_store import VerifiedEvidenceReadHandle
from .json_support import canonical_json_bytes


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_OPAQUE_REF_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_FORBIDDEN_OPAQUE_TERMS = (
    "password",
    "passwd",
    "credential",
    "private_key",
    "api_key",
    "access_token",
    "bearer",
    "secret",
)
_ALLOWED_MEDIA_TYPES = frozenset(
    {"text/plain", "text/markdown", "application/pdf", "application/octet-stream"}
)
_PURPORTED_COMPLETE_ROLE = "purported_complete_route_artifact"
_COLLISION_MERGE_PERMIT_ISSUER_TOKEN = object()
_COLLISION_MERGE_PERMIT_ISSUER_SECRET = os.urandom(32)


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _digest_dataclass_body(
    contract_type: type[Any],
    values: Mapping[str, Any],
    *,
    digest_field: str,
) -> str:
    """Hash one body schema before its validated public value is constructed."""

    draft = object.__new__(contract_type)
    for item in fields(contract_type):
        if item.name in values:
            value = values[item.name]
        elif item.name == digest_field:
            value = "0" * 64
        elif item.default is not MISSING:
            value = item.default
        elif item.default_factory is not MISSING:
            value = item.default_factory()
        else:
            raise TypeError(f"missing digest-body field: {item.name}")
        object.__setattr__(draft, item.name, value)
    return _sha256(draft.body_mapping())


def _require_digest(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _require_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a stable typed identifier")
    return value


def _require_opaque_ref(value: str, label: str) -> str:
    _require_id(value, label)
    lowered = value.lower()
    if (
        not _OPAQUE_REF_RE.fullmatch(value)
        or "://" in value
        or "/" in value
        or "\\" in value
        or "@" in value
        or "=" in value
        or any(term in lowered for term in _FORBIDDEN_OPAQUE_TERMS)
    ):
        raise ValueError(f"{label} must be an opaque non-secret reference")
    return value


def _unique_ids(values: Iterable[str], label: str, *, nonempty: bool = True) -> tuple[str, ...]:
    result = tuple(values)
    if nonempty and not result:
        raise ValueError(f"{label} cannot be empty")
    for value in result:
        _require_id(value, label)
    if len(set(result)) != len(result):
        raise ValueError(f"{label} must be unique")
    return result


def _unique_digests(
    values: Iterable[str], label: str, *, nonempty: bool = True
) -> tuple[str, ...]:
    result = tuple(values)
    if nonempty and not result:
        raise ValueError(f"{label} cannot be empty")
    for value in result:
        _require_digest(value, label)
    if len(set(result)) != len(result):
        raise ValueError(f"{label} must be unique")
    return result


class CollisionIdentity(str, Enum):
    LITERAL_DUPLICATE = "literal_duplicate"
    SUSPECTED_NONTRIVIAL_EQUIVALENCE = "suspected_nontrivial_equivalence"
    KNOWN_VARIANT_WITHIN_DECLARED_HORIZON = "known_variant_within_declared_horizon"
    MATERIALLY_DISTINCT_WITHIN_DECLARED_HORIZON = (
        "materially_distinct_within_declared_horizon"
    )
    UNRESOLVED = "unresolved"


class TargetRestatementFinding(str, Enum):
    PRESENT = "target_restatement"
    ABSENT = "not_target_restatement"
    UNRESOLVED = "target_restatement_unresolved"


@dataclass(frozen=True, slots=True)
class CollisionEvidence:
    collision_id: str
    left_candidate_id: str
    right_candidate_id: str
    declared_horizon_digest: str
    identity: CollisionIdentity
    target_restatement: TargetRestatementFinding
    evidence_digest: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        for value, label in (
            (self.collision_id, "collision_id"),
            (self.left_candidate_id, "left_candidate_id"),
            (self.right_candidate_id, "right_candidate_id"),
        ):
            _require_id(value, label)
        if self.left_candidate_id == self.right_candidate_id:
            raise ValueError("collision candidates must be distinct identities")
        _require_digest(self.declared_horizon_digest, "declared_horizon_digest")
        if not isinstance(self.identity, CollisionIdentity):
            raise TypeError("identity must be CollisionIdentity")
        if not isinstance(self.target_restatement, TargetRestatementFinding):
            raise TypeError("target_restatement must be a separate typed finding")
        if self.canonical_effect != "none":
            raise ValueError("collision Evidence is proof-neutral")
        expected = _sha256(self.body_mapping())
        if self.evidence_digest != expected:
            raise ValueError("collision Evidence digest is stale")

    @property
    def merge_eligible(self) -> bool:
        return self.identity is CollisionIdentity.LITERAL_DUPLICATE

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "collision_evidence",
            "collision_id": self.collision_id,
            "left_candidate_id": self.left_candidate_id,
            "right_candidate_id": self.right_candidate_id,
            "declared_horizon_digest": self.declared_horizon_digest,
            "identity": self.identity.value,
            "target_restatement": self.target_restatement.value,
            "merge_eligible": self.merge_eligible,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "evidence_digest": self.evidence_digest}


@dataclass(frozen=True, slots=True)
class CollisionMergePermit:
    collision_id: str
    collision_evidence_digest: str
    survivor_candidate_id: str
    alias_candidate_id: str
    merge_kind: str = "literal_duplicate_identity_resolution"
    canonical_effect: str = "none"
    _collision_evidence: CollisionEvidence | None = field(
        default=None, repr=False, compare=False
    )
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        for value, label in (
            (self.collision_id, "collision_id"),
            (self.survivor_candidate_id, "survivor_candidate_id"),
            (self.alias_candidate_id, "alias_candidate_id"),
        ):
            _require_id(value, label)
        _require_digest(self.collision_evidence_digest, "collision_evidence_digest")
        if self.survivor_candidate_id == self.alias_candidate_id:
            raise ValueError("merge survivor and alias must differ")
        if self.merge_kind != "literal_duplicate_identity_resolution":
            raise ValueError("only literal-duplicate identity resolution is permitted")
        if self.canonical_effect != "none":
            raise ValueError("merge permits are proof-neutral inputs only")
        if self._issuer_token is not _COLLISION_MERGE_PERMIT_ISSUER_TOKEN:
            raise ValueError("collision merge permits must be process-issued")
        self._verify_evidence_binding()
        expected = _collision_merge_permit_issuer_seal(self, self._collision_evidence)
        if not hmac.compare_digest(self._issuer_seal, expected):
            raise ValueError("collision merge permit issuer binding is stale")

    def _verify_evidence_binding(self) -> None:
        evidence = self._collision_evidence
        if type(evidence) is not CollisionEvidence or not evidence.merge_eligible:
            raise ValueError("merge permit must retain exact literal-duplicate Evidence")
        if (
            self.collision_id != evidence.collision_id
            or self.collision_evidence_digest != evidence.evidence_digest
            or {self.survivor_candidate_id, self.alias_candidate_id}
            != {evidence.left_candidate_id, evidence.right_candidate_id}
        ):
            raise ValueError("merge permit does not bind the exact collision Evidence")

    def verify_issued(self) -> None:
        """Require exact process issuance over literal-duplicate Evidence."""

        if self._issuer_token is not _COLLISION_MERGE_PERMIT_ISSUER_TOKEN:
            raise ValueError("collision merge permits must be process-issued")
        self._verify_evidence_binding()
        expected = _collision_merge_permit_issuer_seal(self, self._collision_evidence)
        if not hmac.compare_digest(self._issuer_seal, expected):
            raise ValueError("collision merge permit issuer binding is stale")


def _collision_merge_permit_issuer_seal(
    permit: CollisionMergePermit,
    evidence: CollisionEvidence | None,
) -> str:
    if type(evidence) is not CollisionEvidence:
        return ""
    normalized_identity = tuple(
        sorted((evidence.left_candidate_id, evidence.right_candidate_id))
    )
    material = {
        "kind": "collision_merge_permit_issuance",
        "collision_evidence": evidence.to_mapping(),
        "literal_normalized_identity": {
            "identity": CollisionIdentity.LITERAL_DUPLICATE.value,
            "candidate_ids": list(normalized_identity),
        },
        "permit": {
            "collision_id": permit.collision_id,
            "collision_evidence_digest": permit.collision_evidence_digest,
            "survivor_candidate_id": permit.survivor_candidate_id,
            "alias_candidate_id": permit.alias_candidate_id,
            "merge_kind": permit.merge_kind,
            "canonical_effect": permit.canonical_effect,
        },
    }
    return hmac.new(
        _COLLISION_MERGE_PERMIT_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def build_collision_evidence(
    *,
    left_candidate_id: str,
    right_candidate_id: str,
    declared_horizon_digest: str,
    identity: CollisionIdentity,
    target_restatement: TargetRestatementFinding,
) -> CollisionEvidence:
    _require_id(left_candidate_id, "left_candidate_id")
    _require_id(right_candidate_id, "right_candidate_id")
    _require_digest(declared_horizon_digest, "declared_horizon_digest")
    if not isinstance(identity, CollisionIdentity):
        raise TypeError("identity must be CollisionIdentity")
    if not isinstance(target_restatement, TargetRestatementFinding):
        raise TypeError("target_restatement must be a separate typed finding")
    seed = {
        "left_candidate_id": left_candidate_id,
        "right_candidate_id": right_candidate_id,
        "declared_horizon_digest": declared_horizon_digest,
        "identity": identity.value,
        "target_restatement": target_restatement.value,
    }
    collision_id = f"collision:{_sha256(seed)}"
    values = dict(
        collision_id=collision_id,
        left_candidate_id=left_candidate_id,
        right_candidate_id=right_candidate_id,
        declared_horizon_digest=declared_horizon_digest,
        identity=identity,
        target_restatement=target_restatement,
    )
    return CollisionEvidence(
        **values,
        evidence_digest=_digest_dataclass_body(
            CollisionEvidence, values, digest_field="evidence_digest"
        ),
    )


def issue_literal_duplicate_merge_permit(
    evidence: CollisionEvidence,
    *,
    survivor_candidate_id: str,
    alias_candidate_id: str,
) -> CollisionMergePermit:
    if type(evidence) is not CollisionEvidence or not evidence.merge_eligible:
        raise ValueError("only literal_duplicate Evidence may enter merge handling")
    if {survivor_candidate_id, alias_candidate_id} != {
        evidence.left_candidate_id,
        evidence.right_candidate_id,
    }:
        raise ValueError("merge identities must equal the collision pair")
    draft = object.__new__(CollisionMergePermit)
    values = dict(
        collision_id=evidence.collision_id,
        collision_evidence_digest=evidence.evidence_digest,
        survivor_candidate_id=survivor_candidate_id,
        alias_candidate_id=alias_candidate_id,
        merge_kind="literal_duplicate_identity_resolution",
        canonical_effect="none",
    )
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    seal = _collision_merge_permit_issuer_seal(draft, evidence)
    permit = CollisionMergePermit(
        **values,
        _collision_evidence=evidence,
        _issuer_token=_COLLISION_MERGE_PERMIT_ISSUER_TOKEN,
        _issuer_seal=seal,
    )
    permit.verify_issued()
    return permit


class QualificationCustodyMode(str, Enum):
    STRICT_EXTERNAL = "strict_external"
    PROMPT_WITHHELD = "prompt_withheld"
    UNBLINDED = "unblinded"


class QualificationAttestationKind(str, Enum):
    AUTHENTICATED_EXTERNAL = "authenticated_external"
    HUMAN = "human"


class QualificationRole(str, Enum):
    CURATOR = "curator"
    KEY_VERIFIER = "key_verifier"
    DECISION_KEY_REVIEWER = "decision_key_reviewer"
    WORKER = "worker"
    COORDINATOR = "coordinator"
    ADJUDICATOR = "adjudicator"


@dataclass(frozen=True, slots=True)
class QualificationExposureBinding:
    actor_id: str
    context_id: str
    role: QualificationRole
    exposure_digest: str

    def __post_init__(self) -> None:
        _require_id(self.actor_id, "actor_id")
        _require_id(self.context_id, "context_id")
        if not isinstance(self.role, QualificationRole):
            raise TypeError("role must be QualificationRole")
        _require_digest(self.exposure_digest, "exposure_digest")

    def to_mapping(self) -> Mapping[str, str]:
        return {
            "actor_id": self.actor_id,
            "context_id": self.context_id,
            "role": self.role.value,
            "exposure_digest": self.exposure_digest,
        }


@dataclass(frozen=True, slots=True)
class QualificationCustody:
    """Validate custody declarations without authenticating external attestations."""

    case_id: str
    configuration_digest: str
    mode: QualificationCustodyMode
    master_digests: tuple[str, ...]
    attestation_kind: QualificationAttestationKind | None
    attestation_digest: str | None
    attestation_ref: str | None
    role_exposures: tuple[QualificationExposureBinding, ...]
    excluded_worker_horizon_digests: tuple[str, ...]
    custody_digest: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_digest(self.configuration_digest, "configuration_digest")
        if not isinstance(self.mode, QualificationCustodyMode):
            raise TypeError("mode must be QualificationCustodyMode")
        object.__setattr__(
            self, "master_digests", _unique_digests(self.master_digests, "master_digests")
        )
        object.__setattr__(
            self,
            "excluded_worker_horizon_digests",
            _unique_digests(
                self.excluded_worker_horizon_digests,
                "excluded_worker_horizon_digests",
            ),
        )
        if not self.role_exposures:
            raise ValueError("role_exposures cannot be empty")
        if any(type(item) is not QualificationExposureBinding for item in self.role_exposures):
            raise TypeError("role_exposures must be typed bindings")
        actor_roles: dict[str, set[QualificationRole]] = {}
        context_roles: dict[str, set[QualificationRole]] = {}
        identities: set[tuple[str, str, QualificationRole]] = set()
        for item in self.role_exposures:
            identity = (item.actor_id, item.context_id, item.role)
            if identity in identities:
                raise ValueError("role exposure bindings cannot be duplicated")
            identities.add(identity)
            actor_roles.setdefault(item.actor_id, set()).add(item.role)
            context_roles.setdefault(item.context_id, set()).add(item.role)
        if any(len(roles) > 1 for roles in actor_roles.values()):
            raise ValueError("one actor cannot occupy incompatible qualification roles")
        if any(len(roles) > 1 for roles in context_roles.values()):
            raise ValueError("one Context cannot occupy incompatible qualification roles")
        strict_fields = (
            self.attestation_kind,
            self.attestation_digest,
            self.attestation_ref,
        )
        if self.mode is QualificationCustodyMode.STRICT_EXTERNAL:
            if any(value is None for value in strict_fields):
                raise ValueError(
                    "strict_external requires typed external or human attestation metadata"
                )
            if not isinstance(self.attestation_kind, QualificationAttestationKind):
                raise TypeError("attestation_kind must be typed")
            _require_digest(str(self.attestation_digest), "attestation_digest")
            _require_opaque_ref(str(self.attestation_ref), "attestation_ref")
            strict_roles = {item.role for item in self.role_exposures}
            if not {QualificationRole.CURATOR, QualificationRole.WORKER}.issubset(
                strict_roles
            ):
                raise ValueError(
                    "strict_external requires separate CURATOR and WORKER bindings"
                )
            master_digests = set(self.master_digests)
            if any(
                item.role is QualificationRole.WORKER
                and item.exposure_digest in master_digests
                for item in self.role_exposures
            ):
                raise ValueError(
                    "strict_external WORKER exposure must exclude every master digest"
                )
        elif any(value is not None for value in strict_fields):
            raise ValueError("non-strict custody cannot claim an external attestation")
        if self.canonical_effect != "none":
            raise ValueError("qualification custody is proof-neutral")
        if self.custody_digest != _sha256(self.body_mapping()):
            raise ValueError("qualification custody digest is stale")

    @property
    def blinded_capability_eligible(self) -> bool:
        return self.mode is QualificationCustodyMode.STRICT_EXTERNAL

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "qualification_custody",
            "case_id": self.case_id,
            "configuration_digest": self.configuration_digest,
            "mode": self.mode.value,
            "master_digests": list(self.master_digests),
            "attestation_kind": (
                self.attestation_kind.value if self.attestation_kind else None
            ),
            "attestation_digest": self.attestation_digest,
            "attestation_ref": self.attestation_ref,
            "role_exposures": [item.to_mapping() for item in self.role_exposures],
            "excluded_worker_horizon_digests": list(
                self.excluded_worker_horizon_digests
            ),
            "blinded_capability_eligible": self.blinded_capability_eligible,
            "restricted_content_present": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "custody_digest": self.custody_digest}


def build_qualification_custody(
    *,
    case_id: str,
    configuration_digest: str,
    mode: QualificationCustodyMode,
    master_digests: Sequence[str],
    role_exposures: Sequence[QualificationExposureBinding],
    excluded_worker_horizon_digests: Sequence[str],
    attestation_kind: QualificationAttestationKind | None = None,
    attestation_digest: str | None = None,
    attestation_ref: str | None = None,
) -> QualificationCustody:
    values = dict(
        case_id=case_id,
        configuration_digest=configuration_digest,
        mode=mode,
        master_digests=tuple(master_digests),
        attestation_kind=attestation_kind,
        attestation_digest=attestation_digest,
        attestation_ref=attestation_ref,
        role_exposures=tuple(role_exposures),
        excluded_worker_horizon_digests=tuple(excluded_worker_horizon_digests),
    )
    return QualificationCustody(
        **values,
        custody_digest=_digest_dataclass_body(
            QualificationCustody, values, digest_field="custody_digest"
        ),
    )


@dataclass(frozen=True, slots=True)
class QualificationArmSpec:
    arm_id: str
    packet_digest: str
    context_digest: str
    session_digest: str

    def __post_init__(self) -> None:
        _require_id(self.arm_id, "arm_id")
        for value, label in (
            (self.packet_digest, "packet_digest"),
            (self.context_digest, "context_digest"),
            (self.session_digest, "session_digest"),
        ):
            _require_digest(value, label)

    def to_mapping(self) -> Mapping[str, str]:
        return {
            "arm_id": self.arm_id,
            "packet_digest": self.packet_digest,
            "context_digest": self.context_digest,
            "session_digest": self.session_digest,
        }


@dataclass(frozen=True, slots=True)
class QualificationManifest:
    case_id: str
    configuration_digest: str
    custody_digest: str
    protocol_digest: str
    selection_rule_digest: str
    reporting_contract_digest: str
    arms: tuple[QualificationArmSpec, ...]
    manifest_digest: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        for value, label in (
            (self.configuration_digest, "configuration_digest"),
            (self.custody_digest, "custody_digest"),
            (self.protocol_digest, "protocol_digest"),
            (self.selection_rule_digest, "selection_rule_digest"),
            (self.reporting_contract_digest, "reporting_contract_digest"),
        ):
            _require_digest(value, label)
        if not self.arms or any(type(item) is not QualificationArmSpec for item in self.arms):
            raise ValueError("manifest requires typed arms")
        if len({item.arm_id for item in self.arms}) != len(self.arms):
            raise ValueError("manifest arm IDs must be unique")
        if self.canonical_effect != "none":
            raise ValueError("qualification manifests are proof-neutral")
        if self.manifest_digest != _sha256(self.body_mapping()):
            raise ValueError("qualification manifest digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "qualification_manifest",
            "case_id": self.case_id,
            "configuration_digest": self.configuration_digest,
            "custody_digest": self.custody_digest,
            "protocol_digest": self.protocol_digest,
            "selection_rule_digest": self.selection_rule_digest,
            "reporting_contract_digest": self.reporting_contract_digest,
            "arms": [item.to_mapping() for item in self.arms],
            "dispatch_authorized": False,
            "actual_reveal_authorized": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "manifest_digest": self.manifest_digest}


def build_qualification_manifest(
    *,
    case_id: str,
    configuration_digest: str,
    custody: QualificationCustody,
    protocol_digest: str,
    selection_rule_digest: str,
    reporting_contract_digest: str,
    arms: Sequence[QualificationArmSpec],
) -> QualificationManifest:
    if type(custody) is not QualificationCustody:
        raise TypeError("custody must be QualificationCustody")
    if custody.case_id != case_id or custody.configuration_digest != configuration_digest:
        raise ValueError("manifest and custody case/configuration differ")
    values = dict(
        case_id=case_id,
        configuration_digest=configuration_digest,
        custody_digest=custody.custody_digest,
        protocol_digest=protocol_digest,
        selection_rule_digest=selection_rule_digest,
        reporting_contract_digest=reporting_contract_digest,
        arms=tuple(arms),
    )
    return QualificationManifest(
        **values,
        manifest_digest=_digest_dataclass_body(
            QualificationManifest, values, digest_field="manifest_digest"
        ),
    )


class QualificationArmStage(str, Enum):
    PRESELECTION_SEALED = "preselection_sealed"
    OUTPUT_SEALED = "output_sealed"
    POST_DISPOSITION_SEALED = "post_disposition_sealed"


@dataclass(frozen=True, slots=True)
class QualificationArmSeal:
    case_id: str
    arm_id: str
    manifest_digest: str
    configuration_digest: str
    custody_digest: str
    packet_digest: str
    context_digest: str
    session_digest: str
    preselection_digest: str
    output_digest: str | None
    post_disposition_digest: str | None
    stage: QualificationArmStage
    seal_digest: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_id(self.arm_id, "arm_id")
        for value, label in (
            (self.manifest_digest, "manifest_digest"),
            (self.configuration_digest, "configuration_digest"),
            (self.custody_digest, "custody_digest"),
            (self.packet_digest, "packet_digest"),
            (self.context_digest, "context_digest"),
            (self.session_digest, "session_digest"),
            (self.preselection_digest, "preselection_digest"),
        ):
            _require_digest(value, label)
        if self.output_digest is not None:
            _require_digest(self.output_digest, "output_digest")
        if self.post_disposition_digest is not None:
            _require_digest(self.post_disposition_digest, "post_disposition_digest")
        if not isinstance(self.stage, QualificationArmStage):
            raise TypeError("stage must be QualificationArmStage")
        expected_presence = {
            QualificationArmStage.PRESELECTION_SEALED: (False, False),
            QualificationArmStage.OUTPUT_SEALED: (True, False),
            QualificationArmStage.POST_DISPOSITION_SEALED: (True, True),
        }[self.stage]
        if (self.output_digest is not None, self.post_disposition_digest is not None) != expected_presence:
            raise ValueError("arm seal fields do not match its monotone stage")
        if self.canonical_effect != "none":
            raise ValueError("arm seals are proof-neutral")
        if self.seal_digest != _sha256(self.body_mapping()):
            raise ValueError("arm seal digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "qualification_arm_seal",
            "case_id": self.case_id,
            "arm_id": self.arm_id,
            "manifest_digest": self.manifest_digest,
            "configuration_digest": self.configuration_digest,
            "custody_digest": self.custody_digest,
            "packet_digest": self.packet_digest,
            "context_digest": self.context_digest,
            "session_digest": self.session_digest,
            "preselection_digest": self.preselection_digest,
            "output_digest": self.output_digest,
            "post_disposition_digest": self.post_disposition_digest,
            "stage": self.stage.value,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "seal_digest": self.seal_digest}


def _make_arm_seal(**values: Any) -> QualificationArmSeal:
    return QualificationArmSeal(
        **values,
        seal_digest=_digest_dataclass_body(
            QualificationArmSeal, values, digest_field="seal_digest"
        ),
    )


def seal_arm_preselection(
    manifest: QualificationManifest,
    *,
    arm_id: str,
    preselection_digest: str,
) -> QualificationArmSeal:
    if type(manifest) is not QualificationManifest:
        raise TypeError("manifest must be QualificationManifest")
    _require_digest(preselection_digest, "preselection_digest")
    arm = next((item for item in manifest.arms if item.arm_id == arm_id), None)
    if arm is None:
        raise ValueError("arm is outside the frozen qualification manifest")
    return _make_arm_seal(
        case_id=manifest.case_id,
        arm_id=arm.arm_id,
        manifest_digest=manifest.manifest_digest,
        configuration_digest=manifest.configuration_digest,
        custody_digest=manifest.custody_digest,
        packet_digest=arm.packet_digest,
        context_digest=arm.context_digest,
        session_digest=arm.session_digest,
        preselection_digest=preselection_digest,
        output_digest=None,
        post_disposition_digest=None,
        stage=QualificationArmStage.PRESELECTION_SEALED,
    )


def seal_arm_output(seal: QualificationArmSeal, *, output_digest: str) -> QualificationArmSeal:
    if type(seal) is not QualificationArmSeal or seal.stage is not QualificationArmStage.PRESELECTION_SEALED:
        raise ValueError("output may seal only after preselection")
    _require_digest(output_digest, "output_digest")
    values = dict(seal.body_mapping())
    values.pop("kind")
    values.pop("canonical_effect")
    values.update(output_digest=output_digest, stage=QualificationArmStage.OUTPUT_SEALED)
    return _make_arm_seal(**values)


def seal_arm_post_disposition(
    seal: QualificationArmSeal, *, post_disposition_digest: str
) -> QualificationArmSeal:
    if type(seal) is not QualificationArmSeal or seal.stage is not QualificationArmStage.OUTPUT_SEALED:
        raise ValueError("post-output disposition may seal only after output")
    _require_digest(post_disposition_digest, "post_disposition_digest")
    values = dict(seal.body_mapping())
    values.pop("kind")
    values.pop("canonical_effect")
    values.update(
        post_disposition_digest=post_disposition_digest,
        stage=QualificationArmStage.POST_DISPOSITION_SEALED,
    )
    return _make_arm_seal(**values)


@dataclass(frozen=True, slots=True)
class QualificationCaseBarrier:
    case_id: str
    manifest_digest: str
    configuration_digest: str
    custody_digest: str
    custody_mode: QualificationCustodyMode
    arm_seal_digests: tuple[str, ...]
    master_digests: tuple[str, ...]
    barrier_digest: str
    protocol_valid: bool = True
    actual_reveal_performed: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        for value, label in (
            (self.manifest_digest, "manifest_digest"),
            (self.configuration_digest, "configuration_digest"),
            (self.custody_digest, "custody_digest"),
        ):
            _require_digest(value, label)
        if not isinstance(self.custody_mode, QualificationCustodyMode):
            raise TypeError("custody_mode must be typed")
        object.__setattr__(
            self,
            "arm_seal_digests",
            _unique_digests(self.arm_seal_digests, "arm_seal_digests"),
        )
        object.__setattr__(
            self, "master_digests", _unique_digests(self.master_digests, "master_digests")
        )
        if not self.protocol_valid or self.actual_reveal_performed:
            raise ValueError("pre-Card-11 barrier cannot encode invalidity or actual reveal")
        if self.canonical_effect != "none":
            raise ValueError("case barriers are proof-neutral")
        if self.barrier_digest != _sha256(self.body_mapping()):
            raise ValueError("case barrier digest is stale")

    @property
    def blinded_capability_eligible(self) -> bool:
        return self.custody_mode is QualificationCustodyMode.STRICT_EXTERNAL

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "qualification_case_barrier",
            "case_id": self.case_id,
            "manifest_digest": self.manifest_digest,
            "configuration_digest": self.configuration_digest,
            "custody_digest": self.custody_digest,
            "custody_mode": self.custody_mode.value,
            "arm_seal_digests": list(self.arm_seal_digests),
            "master_digests": list(self.master_digests),
            "protocol_valid": True,
            "blinded_capability_eligible": self.blinded_capability_eligible,
            "actual_reveal_performed": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "barrier_digest": self.barrier_digest}


def close_qualification_case_barrier(
    manifest: QualificationManifest,
    custody: QualificationCustody,
    arm_seals: Sequence[QualificationArmSeal],
) -> QualificationCaseBarrier:
    if type(manifest) is not QualificationManifest or type(custody) is not QualificationCustody:
        raise TypeError("barrier requires typed manifest and custody")
    if (
        custody.case_id != manifest.case_id
        or custody.configuration_digest != manifest.configuration_digest
        or custody.custody_digest != manifest.custody_digest
    ):
        raise ValueError("barrier inputs disagree on case/configuration/custody")
    expected = {item.arm_id: item for item in manifest.arms}
    actual: dict[str, QualificationArmSeal] = {}
    for seal in arm_seals:
        if type(seal) is not QualificationArmSeal:
            raise TypeError("arm_seals must contain typed seals")
        if seal.arm_id in actual:
            raise ValueError("case barrier cannot contain duplicate arms")
        actual[seal.arm_id] = seal
    if set(actual) != set(expected):
        raise ValueError("case barrier requires the complete frozen arm set")
    for arm_id, seal in actual.items():
        arm = expected[arm_id]
        if seal.stage is not QualificationArmStage.POST_DISPOSITION_SEALED:
            raise ValueError("every arm must seal output and post-output disposition")
        if (
            seal.case_id != manifest.case_id
            or seal.manifest_digest != manifest.manifest_digest
            or seal.configuration_digest != manifest.configuration_digest
            or seal.custody_digest != manifest.custody_digest
            or seal.packet_digest != arm.packet_digest
            or seal.context_digest != arm.context_digest
            or seal.session_digest != arm.session_digest
        ):
            raise ValueError("arm seal does not bind the frozen manifest")
    values = dict(
        case_id=manifest.case_id,
        manifest_digest=manifest.manifest_digest,
        configuration_digest=manifest.configuration_digest,
        custody_digest=custody.custody_digest,
        custody_mode=custody.mode,
        arm_seal_digests=tuple(actual[item.arm_id].seal_digest for item in manifest.arms),
        master_digests=custody.master_digests,
    )
    return QualificationCaseBarrier(
        **values,
        barrier_digest=_digest_dataclass_body(
            QualificationCaseBarrier, values, digest_field="barrier_digest"
        ),
    )


@dataclass(frozen=True, slots=True)
class MetadataOnlyRevealPermit:
    case_id: str
    barrier_digest: str
    custody_mode: QualificationCustodyMode
    master_digests: tuple[str, ...]
    permit_digest: str
    content_available: bool = False
    actual_reveal_authorized: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_digest(self.barrier_digest, "barrier_digest")
        if not isinstance(self.custody_mode, QualificationCustodyMode):
            raise TypeError("custody_mode must be typed")
        object.__setattr__(
            self, "master_digests", _unique_digests(self.master_digests, "master_digests")
        )
        if self.content_available or self.actual_reveal_authorized:
            raise ValueError("pre-Card-11 permits are metadata-only and cannot reveal")
        if self.canonical_effect != "none":
            raise ValueError("metadata reveal permits are proof-neutral")
        if self.permit_digest != _sha256(self.body_mapping()):
            raise ValueError("metadata reveal permit digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "metadata_only_reveal_permit",
            "case_id": self.case_id,
            "barrier_digest": self.barrier_digest,
            "custody_mode": self.custody_mode.value,
            "master_digests": list(self.master_digests),
            "content_available": False,
            "actual_reveal_authorized": False,
            "canonical_effect": "none",
        }


def issue_metadata_only_reveal_permit(
    barrier: QualificationCaseBarrier,
) -> MetadataOnlyRevealPermit:
    if type(barrier) is not QualificationCaseBarrier:
        raise TypeError("barrier must be QualificationCaseBarrier")
    values = dict(
        case_id=barrier.case_id,
        barrier_digest=barrier.barrier_digest,
        custody_mode=barrier.custody_mode,
        master_digests=barrier.master_digests,
    )
    return MetadataOnlyRevealPermit(
        **values,
        permit_digest=_digest_dataclass_body(
            MetadataOnlyRevealPermit, values, digest_field="permit_digest"
        ),
    )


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
    """Return the one canonical ID derivation used by intake and projections."""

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
        if isinstance(self.artifact_byte_length, bool) or self.artifact_byte_length < 1:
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
            raise ValueError("complete-route packaging cannot validate truth or affect proof state")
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
        """Return sufficient committed metadata to rederive the intake identity."""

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
    values = dict(
        project_id=project_id,
        canonical_authority_digest=canonical_authority_digest,
        artifact_digest=artifact_digest,
        artifact_byte_length=artifact_byte_length,
        media_type=media_type,
        claimed_scope=tuple(claimed_scope),
        candidate_id=candidate_id,
        uncertainty_code=uncertainty_code,
    )
    return PurportedCompleteRoutePackage(
        **values,
        package_digest=_digest_dataclass_body(
            PurportedCompleteRoutePackage, values, digest_field="package_digest"
        ),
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
        if not isinstance(self.artifact_status, PurportedCompleteArtifactStatus):
            raise TypeError("artifact_status must be typed")
        expected = {
            PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION: (
                ("install_artifact", "commit_minimal_evidence_closure", "persist_a1_alert_hold"),
                False,
                None,
            ),
            PurportedCompleteArtifactStatus.QUARANTINED: (
                ("retain_quarantine",),
                False,
                "quarantined_artifact_cannot_enter_ordinary_evidence_closure",
            ),
        }[self.artifact_status]
        if (self.ordered_steps, self.a1_planning_allowed, self.fail_closed_reason) != expected:
            raise ValueError("intake plan does not enforce preservation before A1")
        if self.launch_allowed or self.truth_validated or self.canonical_effect != "none":
            raise ValueError("intake planning is fail-closed and proof-neutral")
        if self.plan_digest != _sha256(self.body_mapping()):
            raise ValueError("intake plan digest is stale")
        object.__setattr__(self, "evidence_subject", MappingProxyType(dict(self.evidence_subject)))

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
    if not isinstance(artifact_status, PurportedCompleteArtifactStatus):
        raise TypeError("artifact_status must be typed")
    ordered_steps, allowed, reason = {
        PurportedCompleteArtifactStatus.AVAILABLE_FOR_PRESERVATION: (
            ("install_artifact", "commit_minimal_evidence_closure", "persist_a1_alert_hold"),
            False,
            None,
        ),
        PurportedCompleteArtifactStatus.QUARANTINED: (
            ("retain_quarantine",),
            False,
            "quarantined_artifact_cannot_enter_ordinary_evidence_closure",
        ),
    }[artifact_status]
    values = dict(
        package_digest=package.package_digest,
        ids=package.ids,
        artifact_status=artifact_status,
        evidence_subject=package.evidence_subject(),
        ordered_steps=ordered_steps,
        a1_planning_allowed=allowed,
        fail_closed_reason=reason,
    )
    return PurportedCompleteRouteIntakePlan(
        **values,
        plan_digest=_digest_dataclass_body(
            PurportedCompleteRouteIntakePlan, values, digest_field="plan_digest"
        ),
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
        if type(self.ids) is not PurportedCompleteRouteIds or self.ids.package_digest != self.package_digest:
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
    """Plan A1 only after the existing Evidence owner issued a read handle."""

    if type(package) is not PurportedCompleteRoutePackage:
        raise TypeError("package must be PurportedCompleteRoutePackage")
    if type(intake_plan) is not PurportedCompleteRouteIntakePlan:
        raise TypeError("intake_plan must be typed")
    if intake_plan.package_digest != package.package_digest:
        raise ValueError("intake plan and package differ")
    if intake_plan.artifact_status is PurportedCompleteArtifactStatus.QUARANTINED:
        raise ValueError("quarantined artifacts cannot produce an ordinary A1 closure plan")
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
        or handle.role != _PURPORTED_COMPLETE_ROLE
    ):
        raise ValueError("verified preservation does not bind the exact intake package")
    scope = tuple(
        dict.fromkeys(
            (
                ids.intake_id,
                ids.evidence_id,
                *(package.claimed_scope),
                *(() if package.candidate_id is None else (package.candidate_id,)),
            )
        )
    )
    values = dict(
        package_digest=package.package_digest,
        ids=ids,
        closure_digest=handle.closure_manifest_sha256,
        artifact_digest=handle.blob_sha256,
        evidence_revision=handle.evidence_revision,
        scope=scope,
    )
    return PurportedCompleteRouteA1Plan(
        **values,
        plan_digest=_digest_dataclass_body(
            PurportedCompleteRouteA1Plan, values, digest_field="plan_digest"
        ),
    )


def prepare_purported_complete_route_a1_bundle(
    *,
    project_id: str,
    plan: PurportedCompleteRouteA1Plan,
):
    """Compose the typed preservation plan with the existing A1 owner.

    The returned bundle remains inactive and task-only.  This helper performs
    no persistence or delivery; the existing WorkspaceStore operator command
    remains the sole writer for the second command in the intake sequence.
    """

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


def qualification_readback(
    *,
    manifest: QualificationManifest,
    custody: QualificationCustody,
    arm_seals: Sequence[QualificationArmSeal] = (),
    barrier: QualificationCaseBarrier | None = None,
    reveal_permit: MetadataOnlyRevealPermit | None = None,
) -> Mapping[str, Any]:
    """Return a fixed proof-neutral digest readback with no restricted content."""

    if type(manifest) is not QualificationManifest or type(custody) is not QualificationCustody:
        raise TypeError("readback requires typed manifest and custody")
    if (
        manifest.case_id != custody.case_id
        or manifest.configuration_digest != custody.configuration_digest
        or manifest.custody_digest != custody.custody_digest
    ):
        raise ValueError("readback manifest and custody differ")
    expected_arms = {item.arm_id: item for item in manifest.arms}
    seen_arm_ids: set[str] = set()
    for seal in arm_seals:
        if type(seal) is not QualificationArmSeal:
            raise TypeError("readback arm seals must be typed")
        arm = expected_arms.get(seal.arm_id)
        if arm is None or seal.arm_id in seen_arm_ids:
            raise ValueError("readback arm seals do not match the frozen arm set")
        seen_arm_ids.add(seal.arm_id)
        if (
            seal.case_id != manifest.case_id
            or seal.manifest_digest != manifest.manifest_digest
            or seal.configuration_digest != manifest.configuration_digest
            or seal.custody_digest != custody.custody_digest
            or seal.packet_digest != arm.packet_digest
            or seal.context_digest != arm.context_digest
            or seal.session_digest != arm.session_digest
        ):
            raise ValueError("readback arm seal does not bind the frozen manifest")
    if barrier is not None:
        if type(barrier) is not QualificationCaseBarrier:
            raise ValueError("readback barrier does not bind the manifest")
        if (
            barrier.case_id != manifest.case_id
            or barrier.manifest_digest != manifest.manifest_digest
            or barrier.configuration_digest != manifest.configuration_digest
            or barrier.custody_digest != custody.custody_digest
            or barrier.custody_mode is not custody.mode
            or barrier.master_digests != custody.master_digests
        ):
            raise ValueError("readback barrier does not bind the manifest and custody")
        supplied_seal_digests = tuple(item.seal_digest for item in arm_seals)
        if supplied_seal_digests != barrier.arm_seal_digests:
            raise ValueError("readback arm seals differ from the exact ordered barrier seals")
        if any(
            item.stage is not QualificationArmStage.POST_DISPOSITION_SEALED
            for item in arm_seals
        ):
            raise ValueError("barrier readback requires post-disposition arm seals")
    if reveal_permit is not None and (
        barrier is None
        or type(reveal_permit) is not MetadataOnlyRevealPermit
        or reveal_permit.barrier_digest != barrier.barrier_digest
        or reveal_permit.case_id != manifest.case_id
        or reveal_permit.custody_mode is not custody.mode
        or reveal_permit.master_digests != custody.master_digests
    ):
        raise ValueError("readback reveal permit lacks its exact barrier")
    return MappingProxyType(
        {
            "kind": "qualification_readback",
            "case_id": manifest.case_id,
            "configuration_digest": manifest.configuration_digest,
            "manifest_digest": manifest.manifest_digest,
            "custody_digest": custody.custody_digest,
            "custody_mode": custody.mode.value,
            "arm_seal_digests": tuple(item.seal_digest for item in arm_seals),
            "barrier_digest": barrier.barrier_digest if barrier else None,
            "metadata_reveal_permit_digest": (
                reveal_permit.permit_digest if reveal_permit else None
            ),
            "blinded_capability_eligible": custody.blinded_capability_eligible,
            "restricted_content_present": False,
            "actual_reveal_performed": False,
            "dispatch_authorized": False,
            "truth_validated": False,
            "proof_status": "unverified",
            "mathematical_effect": "none",
            "canonical_effect": "none",
        }
    )
