"""Proof-neutral candidate-collision identity and merge authorization.

Collision handling is part of the ordinary research substrate.  It records
whether two candidate identities are literally the same object, a known or
suspected mathematical variant, materially distinct, or unresolved.  Only an
exact literal duplicate may receive an identity-merge permit; no collision
finding establishes mathematical truth.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from .json_support import canonical_json_bytes


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_PERMIT_ISSUER_TOKEN = object()
_PERMIT_ISSUER_SECRET = os.urandom(32)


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
        if self.evidence_digest != _sha256(self.body_mapping()):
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
        if self._issuer_token is not _PERMIT_ISSUER_TOKEN:
            raise ValueError("collision merge permits must be process-issued")
        self._verify_evidence_binding()
        if not hmac.compare_digest(
            self._issuer_seal, _permit_issuer_seal(self, self._collision_evidence)
        ):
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
        self.__post_init__()


def _permit_issuer_seal(
    permit: CollisionMergePermit, evidence: CollisionEvidence | None
) -> str:
    if type(evidence) is not CollisionEvidence:
        return ""
    material = {
        "kind": "collision_merge_permit_issuance",
        "collision_evidence": evidence.to_mapping(),
        "literal_normalized_identity": {
            "identity": CollisionIdentity.LITERAL_DUPLICATE.value,
            "candidate_ids": sorted(
                (evidence.left_candidate_id, evidence.right_candidate_id)
            ),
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
        _PERMIT_ISSUER_SECRET,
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
    body = {
        "kind": "collision_evidence",
        "collision_id": collision_id,
        "left_candidate_id": left_candidate_id,
        "right_candidate_id": right_candidate_id,
        "declared_horizon_digest": declared_horizon_digest,
        "identity": identity.value,
        "target_restatement": target_restatement.value,
        "merge_eligible": identity is CollisionIdentity.LITERAL_DUPLICATE,
        "canonical_effect": "none",
    }
    return CollisionEvidence(
        collision_id=collision_id,
        left_candidate_id=left_candidate_id,
        right_candidate_id=right_candidate_id,
        declared_horizon_digest=declared_horizon_digest,
        identity=identity,
        target_restatement=target_restatement,
        evidence_digest=_sha256(body),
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
    values = {
        "collision_id": evidence.collision_id,
        "collision_evidence_digest": evidence.evidence_digest,
        "survivor_candidate_id": survivor_candidate_id,
        "alias_candidate_id": alias_candidate_id,
        "merge_kind": "literal_duplicate_identity_resolution",
        "canonical_effect": "none",
    }
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    permit = CollisionMergePermit(
        **values,
        _collision_evidence=evidence,
        _issuer_token=_PERMIT_ISSUER_TOKEN,
        _issuer_seal=_permit_issuer_seal(draft, evidence),
    )
    permit.verify_issued()
    return permit
