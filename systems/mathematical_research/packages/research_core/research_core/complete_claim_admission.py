"""Proof-neutral Admission values for one frozen complete-target Candidate.

The three immutable Evidence subtypes in this module are the Mathematical
Research-owned Admission plane. They preserve an exact Case, its independent
Review and any source-bound objection correction, and a role-disjoint Decision.  None of them changes canonical truth,
Strategy, Mission lifecycle, or public state.  An ``authorize_exact_delta``
decision only prepares the exact symmetric result binding consumed by the
separately authorized canonical writer.  A ``reject`` decision carries the
concrete material objections that defeat its exact frozen claim and resolves
only that Candidate A1 as independently invalidated; it does not rewrite the
Candidate or its immutable triage history.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from .candidate_a1_triage import CandidateA1Ref
from .evidence_store import EvidenceItemRevision
from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .scientific_target import RH, TARGETS, for_project


ADMISSION_CASE_EVIDENCE_SUBTYPE = "complete_claim_admission_case"
ADMISSION_REVIEW_EVIDENCE_SUBTYPE = "complete_claim_admission_review"
ADMISSION_DECISION_EVIDENCE_SUBTYPE = "complete_claim_admission_decision"
ADMISSION_CASE_EVIDENCE_ID_PREFIX = "evidence:complete-claim-admission-case:"
ADMISSION_REVIEW_EVIDENCE_ID_PREFIX = "evidence:complete-claim-admission-review:"
ADMISSION_DECISION_EVIDENCE_ID_PREFIX = "evidence:complete-claim-admission-decision:"

ADMISSION_REVIEWER_ROLE = "independent_complete_claim_admission_reviewer"
ADMISSION_ADMITTER_ROLE = "independent_complete_claim_admitter"
ADMISSION_REVIEW_NO_MATERIAL_OBJECTION = "no_material_objection"
ADMISSION_REVIEW_MATERIAL_OBJECTION = "material_objection"
ADMISSION_REVIEW_DISPOSITIONS = frozenset(
    {ADMISSION_REVIEW_NO_MATERIAL_OBJECTION, ADMISSION_REVIEW_MATERIAL_OBJECTION}
)
ADMISSION_DECISION_AUTHORIZE = "authorize_exact_delta"
ADMISSION_DECISION_REJECT = "reject"
ADMISSION_DECISION_DISPOSITIONS = frozenset(
    {ADMISSION_DECISION_AUTHORIZE, ADMISSION_DECISION_REJECT}
)

TERMINAL_RECONSTRUCTION_GUIDANCE = (
    "For a favorable complete-target Review, submit reconstruction with hypotheses, derivation, "
    "and conclusion. State your independent decisive inference. Put the exact retained sources "
    "of any cited calculation or derivation in cited_basis. For terminal authorization copy "
    "the applicable independent_admission_review item's reference.payload_sha256 from retrieve "
    "into verified_reconstruction. Explain in decision_basis why that derivation establishes "
    "the frozen claim, including its scope and hypotheses."
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_BASE_NON_INFERENCES = (
    "does not change Mission or Strategy state",
    "does not authorize public disclosure",
)
_CASE_REVIEW_NON_INFERENCES = (
    *_BASE_NON_INFERENCES,
    "does not change Candidate A1 state",
)
_DECISION_NON_INFERENCES = (
    *_BASE_NON_INFERENCES,
    "does not rewrite immutable Candidate A1 triage history",
)
_SECURITY = "workspace_internal"
_RETENTION = "mission_complete_claim_admission"


def _text(value: object, location: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{location} must be nonempty text")
    return value


def _positive(value: object, location: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{location} must be a positive integer")
    return value


def _digest(value: object, location: str) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{location} must be lowercase SHA-256")
    return value


def _closed(value: object, keys: frozenset[str], location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ValueError(f"{location} must have the exact closed shape")
    return value


def _texts(values: Sequence[str], location: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    normalized = tuple(_text(item, location) for item in values)
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{location} must not contain duplicates")
    return tuple(sorted(normalized))


@dataclass(frozen=True, slots=True, order=True)
class AdmissionOwnerRevisionRef:
    kind: str
    identity: str
    revision: int
    payload_sha256: str

    def __post_init__(self) -> None:
        if self.kind not in {"evidence", "context", "branch", "candidate"}:
            raise ValueError("Admission basis kind is unsupported")
        _text(self.identity, "Admission basis identity")
        _positive(self.revision, "Admission basis revision")
        _digest(self.payload_sha256, "Admission basis digest")

    def to_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "identity": self.identity,
            "revision": self.revision,
            "payload_sha256": self.payload_sha256,
        }

    @classmethod
    def from_payload(cls, value: object) -> "AdmissionOwnerRevisionRef":
        payload = _closed(
            value,
            frozenset({"kind", "identity", "revision", "payload_sha256"}),
            "Admission basis ref",
        )
        return cls(
            kind=payload["kind"],
            identity=payload["identity"],
            revision=payload["revision"],
            payload_sha256=payload["payload_sha256"],
        )


@dataclass(frozen=True, slots=True, order=True)
class AdmissionEvidenceRef:
    evidence_id: str
    revision: int
    payload_sha256: str

    def __post_init__(self) -> None:
        _text(self.evidence_id, "Admission Evidence identity")
        _positive(self.revision, "Admission Evidence revision")
        _digest(self.payload_sha256, "Admission Evidence digest")

    @property
    def retrieval_handle(self) -> str:
        return f"evidence:{self.evidence_id}@{self.revision}"

    def to_payload(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "revision": self.revision,
            "payload_sha256": self.payload_sha256,
        }

    @classmethod
    def from_payload(cls, value: object) -> "AdmissionEvidenceRef":
        payload = _closed(
            value,
            frozenset({"evidence_id", "revision", "payload_sha256"}),
            "Admission Evidence ref",
        )
        return cls(
            evidence_id=payload["evidence_id"],
            revision=payload["revision"],
            payload_sha256=payload["payload_sha256"],
        )


@dataclass(frozen=True, slots=True)
class AdmissionActorProvenance:
    role: str
    identity: str
    thread_id: str
    root_thread_id: str | None
    parent_thread_id: str | None
    assignment_id: str
    context_id: str
    context_revision: int
    context_digest_sha256: str
    grant_id: str
    grant_digest_sha256: str
    participant_binding: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.role not in {ADMISSION_REVIEWER_ROLE, ADMISSION_ADMITTER_ROLE}:
            raise ValueError("Admission actor role is unsupported")
        for location, value in (
            ("Admission actor identity", self.identity),
            ("Admission actor thread", self.thread_id),
            ("Admission assignment", self.assignment_id),
            ("Admission Context", self.context_id),
            ("Admission grant", self.grant_id),
        ):
            _text(value, location)
        _positive(self.context_revision, "Admission Context revision")
        _digest(self.context_digest_sha256, "Admission Context digest")
        _digest(self.grant_digest_sha256, "Admission grant digest")
        if self.participant_binding is None:
            _text(self.root_thread_id, "Admission root thread")
            _text(self.parent_thread_id, "Admission parent thread")
            if self.parent_thread_id != self.root_thread_id:
                raise ValueError("Admission actor must be a direct child of the root")
            if self.thread_id == self.root_thread_id:
                raise ValueError("Admission actor must be role-disjoint from the root")
        else:
            from .participant_formal import validated_formal_participant_binding
            bound = validated_formal_participant_binding(self.participant_binding)
            if self.root_thread_id is not None or self.parent_thread_id is not None:
                raise ValueError("managed Admission actor must not claim native child ancestry")
            if bound["native_thread_id"] != self.thread_id or bound["assignment_id"] != self.assignment_id:
                raise ValueError("Admission actor differs from its participant binding")
            object.__setattr__(self, "participant_binding", bound)

    def to_payload(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "identity": self.identity,
            "thread_id": self.thread_id,
            **({"child_lineage": {
                "root_thread_id": self.root_thread_id,
                "parent_thread_id": self.parent_thread_id,
                "assignment_id": self.assignment_id,
            }} if self.participant_binding is None else {
                "participant_binding": deep_thaw(self.participant_binding),
            }),
            "context_ref": {
                "context_id": self.context_id,
                "revision": self.context_revision,
                "digest_sha256": self.context_digest_sha256,
            },
            "grant_ref": {
                "grant_id": self.grant_id,
                "digest_sha256": self.grant_digest_sha256,
            },
        }

    @classmethod
    def from_payload(cls, value: object) -> "AdmissionActorProvenance":
        managed = isinstance(value, Mapping) and "participant_binding" in value
        payload = _closed(
            value,
            frozenset(
                {
                    "role",
                    "identity",
                    "thread_id",
                    "participant_binding" if managed else "child_lineage",
                    "context_ref",
                    "grant_ref",
                }
            ),
            "Admission actor",
        )
        if managed:
            from .participant_formal import validated_formal_participant_binding
            validated_formal_participant_binding(payload["participant_binding"])
        lineage = None if managed else _closed(
            payload["child_lineage"],
            frozenset({"root_thread_id", "parent_thread_id", "assignment_id"}),
            "Admission actor lineage",
        )
        context = _closed(
            payload["context_ref"],
            frozenset({"context_id", "revision", "digest_sha256"}),
            "Admission actor Context",
        )
        grant = _closed(
            payload["grant_ref"],
            frozenset({"grant_id", "digest_sha256"}),
            "Admission actor grant",
        )
        return cls(
            role=payload["role"],
            identity=payload["identity"],
            thread_id=payload["thread_id"],
            root_thread_id=None if managed else lineage["root_thread_id"],
            parent_thread_id=None if managed else lineage["parent_thread_id"],
            assignment_id=payload["participant_binding"]["assignment_id"] if managed else lineage["assignment_id"],
            participant_binding=payload["participant_binding"] if managed else None,
            context_id=context["context_id"],
            context_revision=context["revision"],
            context_digest_sha256=context["digest_sha256"],
            grant_id=grant["grant_id"],
            grant_digest_sha256=grant["digest_sha256"],
        )


@dataclass(frozen=True, slots=True, order=True)
class AdmissionMaterialObjection:
    exact_objection: str
    affected_scope: str
    materiality_basis: str

    def __post_init__(self) -> None:
        _text(self.exact_objection, "Admission objection")
        _text(self.affected_scope, "Admission objection scope")
        _text(self.materiality_basis, "Admission objection materiality")

    def to_payload(self) -> dict[str, str]:
        return {
            "exact_objection": self.exact_objection,
            "affected_scope": self.affected_scope,
            "materiality_basis": self.materiality_basis,
        }

    @classmethod
    def from_payload(cls, value: object) -> "AdmissionMaterialObjection":
        payload = _closed(
            value,
            frozenset({"exact_objection", "affected_scope", "materiality_basis"}),
            "Admission objection",
        )
        return cls(**payload)


@dataclass(frozen=True, slots=True)
class AdmissionObjectionResolution:
    """A source-bound answer to one indexed objection in the frozen prior Review."""

    objection_index: int
    resolution: str
    cited_basis: tuple[AdmissionOwnerRevisionRef, ...]

    def __post_init__(self) -> None:
        if type(self.objection_index) is not int or self.objection_index < 0:
            raise ValueError("objection_index must be a nonnegative integer")
        _text(self.resolution, "mathematical objection resolution")
        cited = _normalized_owner_refs(self.cited_basis, "objection resolution cited_basis")
        if not cited:
            raise ValueError("an objection resolution requires exact supporting sources")
        object.__setattr__(self, "cited_basis", cited)

    def to_payload(self) -> dict[str, Any]:
        return {
            "objection_index": self.objection_index,
            "resolution": self.resolution,
            "cited_basis": [ref.to_payload() for ref in self.cited_basis],
        }


def parse_objection_resolutions(
    rows: Sequence[Mapping[str, Any]],
    resolve_citation: Callable[[Mapping[str, Any]], AdmissionOwnerRevisionRef],
) -> tuple[AdmissionObjectionResolution, ...]:
    result = []
    for row in rows:
        row = _closed(
            row, frozenset({"objection_index", "resolution", "cited_basis"}),
            "Admission objection resolution",
        )
        result.append(AdmissionObjectionResolution(
            objection_index=row["objection_index"],
            resolution=row["resolution"],
            cited_basis=tuple(resolve_citation(item) for item in row["cited_basis"]),
        ))
    return tuple(result)


def _evidence_id(prefix: str, material: Mapping[str, Any]) -> str:
    return prefix + hashlib.sha256(canonical_json_bytes(material)).hexdigest()


def admission_case_evidence_id(project_id: str, candidate_ref: CandidateA1Ref) -> str:
    return _evidence_id(
        ADMISSION_CASE_EVIDENCE_ID_PREFIX,
        {
            "project_id": _text(project_id, "project_id"),
            "candidate_ref": candidate_ref.to_payload(),
        },
    )


def admission_review_evidence_id(
    case_ref: AdmissionEvidenceRef, prior_review_ref: AdmissionEvidenceRef | None = None,
) -> str:
    material = case_ref.to_payload()
    if prior_review_ref is not None:
        material = {"case_ref": material, "prior_review_ref": prior_review_ref.to_payload()}
    return _evidence_id(ADMISSION_REVIEW_EVIDENCE_ID_PREFIX, material)


def admission_decision_evidence_id(
    case_ref: AdmissionEvidenceRef, review_ref: AdmissionEvidenceRef
) -> str:
    return _evidence_id(
        ADMISSION_DECISION_EVIDENCE_ID_PREFIX,
        {"case_ref": case_ref.to_payload(), "review_ref": review_ref.to_payload()},
    )


def _normalized_owner_refs(
    values: Sequence[AdmissionOwnerRevisionRef],
    location: str = "source_closure",
) -> tuple[AdmissionOwnerRevisionRef, ...]:
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    refs = tuple(values)
    if any(type(item) is not AdmissionOwnerRevisionRef for item in refs):
        raise TypeError(f"{location} requires exact AdmissionOwnerRevisionRef values")
    if len(refs) != len(set(refs)):
        raise ValueError(f"{location} must not contain duplicates")
    return tuple(sorted(refs))


def _record_evidence(
    *,
    evidence_id: str,
    subtype: str,
    subject: Mapping[str, Any],
    exact_scope: str,
    rigor: str,
    limitations: tuple[str, ...],
    non_inferences: tuple[str, ...],
) -> EvidenceItemRevision:
    return EvidenceItemRevision(
        evidence_id=evidence_id,
        revision=1,
        subtype=subtype,
        subject=subject,
        exact_scope=exact_scope,
        rigor=rigor,
        limitations=limitations,
        non_inferences=non_inferences,
        security_classification=_SECURITY,
        retention=_RETENTION,
        blob_roles=(),
        availability_state="verified_available",
    )


def _verify_record_evidence(
    evidence: EvidenceItemRevision,
    *,
    evidence_id: str,
    subtype: str,
    subject: Mapping[str, Any],
    exact_scope: str,
    rigor: str,
    limitations: tuple[str, ...],
    non_inferences: tuple[str, ...],
    payload_digest: str,
) -> None:
    if evidence.evidence_id != evidence_id or evidence.revision != 1:
        raise ValueError("Admission Evidence identity or revision is stale")
    if evidence.subtype != subtype or canonical_json_bytes(
        evidence.subject
    ) != canonical_json_bytes(subject):
        raise ValueError("Admission Evidence subtype or subject is stale")
    if evidence.exact_scope != exact_scope or evidence.rigor != rigor:
        raise ValueError("Admission Evidence scope or rigor is stale")
    if evidence.limitations != limitations or evidence.non_inferences != non_inferences:
        raise ValueError("Admission Evidence limitations are stale")
    if (
        evidence.security_classification != _SECURITY
        or evidence.retention != _RETENTION
        or evidence.blob_roles
        or evidence.availability_state != "verified_available"
        or evidence.canonical_effect != "none"
    ):
        raise ValueError("Admission Evidence boundary is stale")
    expected = hashlib.sha256(canonical_json_bytes(evidence.to_payload())).hexdigest()
    if payload_digest != expected:
        raise ValueError("Admission Evidence payload digest is stale")


@dataclass(frozen=True, slots=True)
class AdmissionCaseRecord:
    evidence: EvidenceItemRevision
    project_id: str
    candidate_ref: CandidateA1Ref
    triage_ref: AdmissionEvidenceRef
    candidate_disposition: str
    exact_claim: str
    candidate_author_thread_id: str
    triage_reviewer_thread_id: str
    source_closure: tuple[AdmissionOwnerRevisionRef, ...]
    limitations: tuple[str, ...]
    non_inferences: tuple[str, ...]
    payload_digest: str

    def __post_init__(self) -> None:
        if self.candidate_disposition not in {"proof", "disproof"}:
            raise ValueError(
                "Admission Candidate disposition must be proof or disproof"
            )
        for location, value in (
            ("project_id", self.project_id),
            ("exact claim", self.exact_claim),
            ("Candidate author thread", self.candidate_author_thread_id),
            ("triage reviewer thread", self.triage_reviewer_thread_id),
        ):
            _text(value, location)
        closure = _normalized_owner_refs(self.source_closure)
        limitations = _texts(self.limitations, "limitations")
        non_inferences = _texts(self.non_inferences, "non_inferences")
        if any(item not in non_inferences for item in (*_CASE_REVIEW_NON_INFERENCES, for_project(self.project_id).truth_non_inference)):
            raise ValueError("Admission Case must preserve all non-inferences")
        object.__setattr__(self, "source_closure", closure)
        object.__setattr__(self, "limitations", limitations)
        object.__setattr__(self, "non_inferences", non_inferences)
        _verify_record_evidence(
            self.evidence,
            evidence_id=admission_case_evidence_id(self.project_id, self.candidate_ref),
            subtype=ADMISSION_CASE_EVIDENCE_SUBTYPE,
            subject=self.subject_payload(),
            exact_scope=f"Admission Case for exact Candidate {self.candidate_ref.candidate_id}@{self.candidate_ref.revision}:{self.candidate_ref.digest_sha256}",
            rigor="exact_admission_case_freeze",
            limitations=limitations,
            non_inferences=non_inferences,
            payload_digest=self.payload_digest,
        )

    def subject_payload(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "mission_id": self.candidate_ref.mission_id,
            "candidate_ref": self.candidate_ref.to_payload(),
            "triage_ref": self.triage_ref.to_payload(),
            "candidate_disposition": self.candidate_disposition,
            "exact_claim": self.exact_claim,
            "candidate_author_thread_id": self.candidate_author_thread_id,
            "triage_reviewer_thread_id": self.triage_reviewer_thread_id,
            "source_closure": [item.to_payload() for item in self.source_closure],
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "mission_effect": "none",
            "strategy_effect": "none",
            "public_effect": "none",
        }

    def verify_prepared(self) -> None:
        if type(self) is not AdmissionCaseRecord:
            raise ValueError("Admission Case subclasses have no authority")
        self.__post_init__()


def prepare_admission_case(
    *,
    project_id: str,
    candidate_ref: CandidateA1Ref,
    triage_ref: AdmissionEvidenceRef,
    candidate_disposition: str,
    exact_claim: str,
    candidate_author_thread_id: str,
    triage_reviewer_thread_id: str,
    source_closure: Sequence[AdmissionOwnerRevisionRef],
    limitations: Sequence[str] = (),
    non_inferences: Sequence[str] = (),
) -> AdmissionCaseRecord:
    closure = _normalized_owner_refs(source_closure)
    limits = _texts(limitations, "limitations")
    non = tuple(
        sorted(
            {
                *_texts(non_inferences, "non_inferences"),
                *_CASE_REVIEW_NON_INFERENCES, for_project(project_id).truth_non_inference,
            }
        )
    )
    subject = {
        "project_id": project_id,
        "mission_id": candidate_ref.mission_id,
        "candidate_ref": candidate_ref.to_payload(),
        "triage_ref": triage_ref.to_payload(),
        "candidate_disposition": candidate_disposition,
        "exact_claim": exact_claim,
        "candidate_author_thread_id": candidate_author_thread_id,
        "triage_reviewer_thread_id": triage_reviewer_thread_id,
        "source_closure": [item.to_payload() for item in closure],
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "mission_effect": "none",
        "strategy_effect": "none",
        "public_effect": "none",
    }
    evidence = _record_evidence(
        evidence_id=admission_case_evidence_id(project_id, candidate_ref),
        subtype=ADMISSION_CASE_EVIDENCE_SUBTYPE,
        subject=subject,
        exact_scope=f"Admission Case for exact Candidate {candidate_ref.candidate_id}@{candidate_ref.revision}:{candidate_ref.digest_sha256}",
        rigor="exact_admission_case_freeze",
        limitations=limits,
        non_inferences=non,
    )
    return AdmissionCaseRecord(
        evidence=evidence,
        project_id=project_id,
        candidate_ref=candidate_ref,
        triage_ref=triage_ref,
        candidate_disposition=candidate_disposition,
        exact_claim=exact_claim,
        candidate_author_thread_id=candidate_author_thread_id,
        triage_reviewer_thread_id=triage_reviewer_thread_id,
        source_closure=closure,
        limitations=limits,
        non_inferences=non,
        payload_digest=hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest(),
    )


@dataclass(frozen=True, slots=True)
class AdmissionReviewRecord:
    evidence: EvidenceItemRevision
    candidate_ref: CandidateA1Ref
    case_ref: AdmissionEvidenceRef
    reviewer: AdmissionActorProvenance
    disposition: str
    review_finding: str
    objections: tuple[AdmissionMaterialObjection, ...]
    cited_basis: tuple[AdmissionOwnerRevisionRef, ...]
    limitations: tuple[str, ...]
    non_inferences: tuple[str, ...]
    payload_digest: str
    prior_review_ref: AdmissionEvidenceRef | None = None
    objection_resolutions: tuple[AdmissionObjectionResolution, ...] = ()
    reconstruction: Mapping[str, str] | None = None

    @property
    def ref(self) -> AdmissionEvidenceRef:
        return AdmissionEvidenceRef(self.evidence.evidence_id, self.evidence.revision, self.payload_digest)

    def __post_init__(self) -> None:
        if self.reviewer.role != ADMISSION_REVIEWER_ROLE:
            raise ValueError("Admission Review requires the reviewer role")
        if self.disposition not in ADMISSION_REVIEW_DISPOSITIONS:
            raise ValueError("unsupported Admission Review disposition")
        _text(self.review_finding, "Admission review finding")
        if self.reconstruction is not None:
            if self.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION:
                raise ValueError("reconstruction belongs to a favorable complete-target Review")
            reconstruction = _closed(self.reconstruction, frozenset({"hypotheses", "derivation", "conclusion"}),
                                     "Admission reconstruction")
            for name, value in reconstruction.items():
                _text(value, f"Admission reconstruction {name}")
            object.__setattr__(self, "reconstruction", deep_freeze(reconstruction))
        objections = tuple(sorted(self.objections))
        if any(type(item) is not AdmissionMaterialObjection for item in objections):
            raise TypeError("Admission objections require exact values")
        if self.disposition == ADMISSION_REVIEW_NO_MATERIAL_OBJECTION and objections:
            raise ValueError("no_material_objection cannot carry objections")
        if self.disposition == ADMISSION_REVIEW_MATERIAL_OBJECTION and not objections:
            raise ValueError("material_objection requires a concrete objection")
        resolutions = tuple(self.objection_resolutions)
        if bool(resolutions) != (self.prior_review_ref is not None):
            raise ValueError("a corrected Review requires its exact prior Review and objection resolutions")
        if self.prior_review_ref is not None:
            if (type(self.prior_review_ref) is not AdmissionEvidenceRef
                or self.prior_review_ref.evidence_id != admission_review_evidence_id(self.case_ref)
                or self.prior_review_ref.revision != 1
                or self.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION):
                raise ValueError("correction must resolve the exact original Review with no remaining material objection")
            if any(type(row) is not AdmissionObjectionResolution for row in resolutions):
                raise TypeError("objection resolutions require exact values")
            resolutions = tuple(sorted(resolutions, key=lambda row: row.objection_index))
            if tuple(row.objection_index for row in resolutions) != tuple(range(len(resolutions))):
                raise ValueError("objection indices must be unique and contiguous from zero")
        object.__setattr__(self, "objection_resolutions", resolutions)
        cited = _normalized_owner_refs(self.cited_basis, "cited_basis")
        limits = _texts(self.limitations, "limitations")
        non = _texts(self.non_inferences, "non_inferences")
        if (any(item not in non for item in _CASE_REVIEW_NON_INFERENCES)
            or not any(target.truth_non_inference in non for target in TARGETS)):
            raise ValueError("Admission Review must preserve all non-inferences")
        object.__setattr__(self, "objections", objections)
        object.__setattr__(self, "cited_basis", cited)
        object.__setattr__(self, "limitations", limits)
        object.__setattr__(self, "non_inferences", non)
        _verify_record_evidence(
            self.evidence,
            evidence_id=admission_review_evidence_id(self.case_ref, self.prior_review_ref),
            subtype=ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
            subject=self.subject_payload(),
            exact_scope=f"independent Admission Review of {self.case_ref.evidence_id}@1:{self.case_ref.payload_sha256}",
            rigor="independent_exact_complete_claim_admission_review",
            limitations=limits,
            non_inferences=non,
            payload_digest=self.payload_digest,
        )

    def subject_payload(self) -> dict[str, Any]:
        return {
            "mission_id": self.candidate_ref.mission_id,
            "candidate_ref": self.candidate_ref.to_payload(),
            "case_ref": self.case_ref.to_payload(),
            "reviewer": self.reviewer.to_payload(),
            "disposition": self.disposition,
            "review_finding": self.review_finding,
            **({"reconstruction": deep_thaw(self.reconstruction)} if self.reconstruction is not None else {}),
            **({"prior_review_ref": self.prior_review_ref.to_payload(),
                "objection_resolutions": [row.to_payload() for row in self.objection_resolutions]}
               if self.prior_review_ref is not None else {}),
            "objections": [item.to_payload() for item in self.objections],
            "cited_basis": [item.to_payload() for item in self.cited_basis],
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "mission_effect": "none",
            "strategy_effect": "none",
            "public_effect": "none",
        }

    def verify_prepared(self) -> None:
        if type(self) is not AdmissionReviewRecord:
            raise ValueError("Admission Review subclasses have no authority")
        self.__post_init__()


def validate_objection_resolution(original_review: AdmissionReviewRecord, corrected_review: AdmissionReviewRecord) -> None:
    """Verify the exact review, case and coverage. Mathematical sufficiency belongs to the reviewer."""
    if (original_review.prior_review_ref is not None
        or original_review.disposition != ADMISSION_REVIEW_MATERIAL_OBJECTION
        or corrected_review.prior_review_ref != original_review.ref
        or corrected_review.case_ref != original_review.case_ref
        or corrected_review.candidate_ref != original_review.candidate_ref
        or len(corrected_review.objection_resolutions) != len(original_review.objections)):
        raise ValueError("correction must answer every objection in the exact prior Review of this Case")


def review_reconstruction_error(disposition: str, reconstruction: object) -> str | None:
    if disposition == ADMISSION_REVIEW_NO_MATERIAL_OBJECTION and reconstruction is None:
        return "A favorable complete-target Review requires reconstruction with hypotheses, derivation and conclusion."
    if disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION and reconstruction is not None:
        return "Only a favorable complete-target Review takes a reconstruction."
    return None


def decision_reconstruction_error(disposition: str, verified: str | None, review: AdmissionReviewRecord) -> str | None:
    if disposition != ADMISSION_DECISION_AUTHORIZE:
        return "Only terminal authorization takes verified_reconstruction." if verified is not None else None
    if review.reconstruction is None:
        return ("This Review does not contain an independent reconstruction. A favorable Review sealed before "
                "the new requirement remains readable. File a fresh complete Candidate revision preserving its "
                "mathematics so a reviewer can supply a reconstruction before a new terminal authorization.")
    if verified != review.payload_digest:
        return ("For terminal authorization retrieve the exact favorable Review, check its reconstruction and "
                "pass its reference.payload_sha256 in verified_reconstruction.")
    return None


def prepare_admission_review(
    *,
    candidate_ref: CandidateA1Ref,
    case_ref: AdmissionEvidenceRef,
    reviewer: AdmissionActorProvenance,
    disposition: str,
    review_finding: str,
    reconstruction: Mapping[str, str] | None = None,
    prior_review_ref: AdmissionEvidenceRef | None = None,
    objection_resolutions: Sequence[AdmissionObjectionResolution] = (),
    objections: Sequence[AdmissionMaterialObjection] = (),
    cited_basis: Sequence[AdmissionOwnerRevisionRef] = (),
    limitations: Sequence[str] = (),
    non_inferences: Sequence[str] = (),
    project_id: str = RH.project_id,
) -> AdmissionReviewRecord:
    resolutions = tuple(sorted(objection_resolutions, key=lambda row: row.objection_index))
    obs = tuple(sorted(objections))
    cited = _normalized_owner_refs(cited_basis, "cited_basis")
    limits = _texts(limitations, "limitations")
    non = tuple(
        sorted(
            {
                *_texts(non_inferences, "non_inferences"),
                *_CASE_REVIEW_NON_INFERENCES, for_project(project_id).truth_non_inference,
            }
        )
    )
    subject = {
        "mission_id": candidate_ref.mission_id,
        "candidate_ref": candidate_ref.to_payload(),
        "case_ref": case_ref.to_payload(),
        "reviewer": reviewer.to_payload(),
        "disposition": disposition,
        "review_finding": review_finding,
        **({"reconstruction": deep_thaw(reconstruction)} if reconstruction is not None else {}),
        **({"prior_review_ref": prior_review_ref.to_payload(),
            "objection_resolutions": [row.to_payload() for row in resolutions]}
           if prior_review_ref is not None else {}),
        "objections": [item.to_payload() for item in obs],
        "cited_basis": [item.to_payload() for item in cited],
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "mission_effect": "none",
        "strategy_effect": "none",
        "public_effect": "none",
    }
    evidence = _record_evidence(
        evidence_id=admission_review_evidence_id(case_ref, prior_review_ref),
        subtype=ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
        subject=subject,
        exact_scope=f"independent Admission Review of {case_ref.evidence_id}@1:{case_ref.payload_sha256}",
        rigor="independent_exact_complete_claim_admission_review",
        limitations=limits,
        non_inferences=non,
    )
    return AdmissionReviewRecord(
        evidence=evidence,
        candidate_ref=candidate_ref,
        case_ref=case_ref,
        reviewer=reviewer,
        disposition=disposition,
        review_finding=review_finding,
        reconstruction=reconstruction,
        prior_review_ref=prior_review_ref,
        objection_resolutions=resolutions,
        objections=obs,
        cited_basis=cited,
        limitations=limits,
        non_inferences=non,
        payload_digest=hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest(),
    )


@dataclass(frozen=True, slots=True)
class AdmissionDecisionRecord:
    evidence: EvidenceItemRevision
    candidate_ref: CandidateA1Ref
    case_ref: AdmissionEvidenceRef
    review_ref: AdmissionEvidenceRef
    admitter: AdmissionActorProvenance
    disposition: str
    decision_basis: str
    objections: tuple[AdmissionMaterialObjection, ...]
    cited_basis: tuple[AdmissionOwnerRevisionRef, ...]
    canonical_result_binding: Mapping[str, Any] | None
    limitations: tuple[str, ...]
    non_inferences: tuple[str, ...]
    payload_digest: str
    verified_reconstruction: str | None = None

    def __post_init__(self) -> None:
        if self.admitter.role != ADMISSION_ADMITTER_ROLE:
            raise ValueError("Admission Decision requires the admitter role")
        if self.disposition not in ADMISSION_DECISION_DISPOSITIONS:
            raise ValueError("unsupported Admission Decision disposition")
        _text(self.decision_basis, "Admission decision basis")
        if self.verified_reconstruction is not None and (
            self.disposition != ADMISSION_DECISION_AUTHORIZE
            or self.verified_reconstruction != self.review_ref.payload_sha256
        ):
            raise ValueError("verified_reconstruction must identify the exact Review of the authorized Case")
        objections = tuple(sorted(self.objections))
        if any(type(item) is not AdmissionMaterialObjection for item in objections):
            raise TypeError("Admission Decision objections require exact values")
        if self.disposition == ADMISSION_DECISION_AUTHORIZE and objections:
            raise ValueError("authorize_exact_delta cannot carry objections")
        if self.disposition == ADMISSION_DECISION_REJECT and not objections:
            raise ValueError(
                "reject requires a concrete material objection sufficient to "
                "defeat the exact frozen claim"
            )
        cited = _normalized_owner_refs(self.cited_basis, "cited_basis")
        if self.disposition == ADMISSION_DECISION_AUTHORIZE and cited:
            raise ValueError("authorize_exact_delta cannot carry cited basis")
        if self.disposition == ADMISSION_DECISION_REJECT and not cited:
            raise ValueError("reject requires exact Case-bounded cited basis")
        limits = _texts(self.limitations, "limitations")
        non = _texts(self.non_inferences, "non_inferences")
        if (any(item not in non for item in _DECISION_NON_INFERENCES)
            or not any(target.truth_non_inference in non for target in TARGETS)):
            raise ValueError("Admission Decision must preserve all non-inferences")
        binding = (
            None
            if self.canonical_result_binding is None
            else deep_thaw(self.canonical_result_binding)
        )
        if self.disposition == ADMISSION_DECISION_AUTHORIZE:
            if not isinstance(binding, Mapping) or set(binding) != {
                "target",
                "result",
                "candidate_disposition",
                "exact_claim",
                "candidate_ref",
                "case_ref",
                "review_ref",
            }:
                raise ValueError(
                    "authorize_exact_delta requires the exact canonical-result binding"
                )
            if binding["candidate_disposition"] not in {"proof", "disproof"}:
                raise ValueError("canonical-result Candidate disposition is invalid")
            expected_result = (
                "proved" if binding["candidate_disposition"] == "proof" else "disproved"
            )
            if (
                binding["target"] not in tuple(target.selector for target in TARGETS)
                or binding["result"] != expected_result
                or binding["candidate_ref"] != self.candidate_ref.to_payload()
                or binding["case_ref"] != self.case_ref.to_payload()
                or binding["review_ref"] != self.review_ref.to_payload()
            ):
                raise ValueError("canonical-result binding is stale")
            _text(binding["exact_claim"], "canonical-result exact claim")
        elif binding is not None:
            raise ValueError(
                "only authorize_exact_delta may prepare a canonical-result binding"
            )
        object.__setattr__(
            self,
            "canonical_result_binding",
            None if binding is None else deep_thaw(binding),
        )
        object.__setattr__(self, "objections", objections)
        object.__setattr__(self, "cited_basis", cited)
        object.__setattr__(self, "limitations", limits)
        object.__setattr__(self, "non_inferences", non)
        _verify_record_evidence(
            self.evidence,
            evidence_id=admission_decision_evidence_id(self.case_ref, self.review_ref),
            subtype=ADMISSION_DECISION_EVIDENCE_SUBTYPE,
            subject=self.subject_payload(),
            exact_scope=f"role-disjoint Admission Decision for {self.case_ref.evidence_id}@1:{self.case_ref.payload_sha256}",
            rigor="role_disjoint_exact_complete_claim_admission_decision",
            limitations=limits,
            non_inferences=non,
            payload_digest=self.payload_digest,
        )

    def subject_payload(self) -> dict[str, Any]:
        return {
            "mission_id": self.candidate_ref.mission_id,
            "candidate_ref": self.candidate_ref.to_payload(),
            "case_ref": self.case_ref.to_payload(),
            "review_ref": self.review_ref.to_payload(),
            "admitter": self.admitter.to_payload(),
            "disposition": self.disposition,
            "decision_basis": self.decision_basis,
            **({"verified_reconstruction": self.verified_reconstruction} if self.verified_reconstruction is not None else {}),
            "objections": [item.to_payload() for item in self.objections],
            "cited_basis": [item.to_payload() for item in self.cited_basis],
            "canonical_result_binding": deep_thaw(self.canonical_result_binding),
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "mission_effect": "none",
            "strategy_effect": "none",
            "public_effect": "none",
        }

    def verify_prepared(self) -> None:
        if type(self) is not AdmissionDecisionRecord:
            raise ValueError("Admission Decision subclasses have no authority")
        self.__post_init__()


def prepare_admission_decision(
    *,
    candidate_ref: CandidateA1Ref,
    case_ref: AdmissionEvidenceRef,
    review_ref: AdmissionEvidenceRef,
    admitter: AdmissionActorProvenance,
    disposition: str,
    decision_basis: str,
    verified_reconstruction: str | None = None,
    candidate_disposition: str,
    exact_claim: str,
    project_id: str = RH.project_id,
    objections: Sequence[AdmissionMaterialObjection] = (),
    cited_basis: Sequence[AdmissionOwnerRevisionRef] = (),
    limitations: Sequence[str] = (),
    non_inferences: Sequence[str] = (),
) -> AdmissionDecisionRecord:
    binding = None
    if disposition == ADMISSION_DECISION_AUTHORIZE:
        if candidate_disposition not in {"proof", "disproof"}:
            raise ValueError("Candidate disposition must be proof or disproof")
        binding = {
            "target": for_project(project_id).selector,
            "result": "proved" if candidate_disposition == "proof" else "disproved",
            "candidate_disposition": candidate_disposition,
            "exact_claim": _text(exact_claim, "exact claim"),
            "candidate_ref": candidate_ref.to_payload(),
            "case_ref": case_ref.to_payload(),
            "review_ref": review_ref.to_payload(),
        }
    obs = tuple(sorted(objections))
    cited = _normalized_owner_refs(cited_basis, "cited_basis")
    limits = _texts(limitations, "limitations")
    non = tuple(
        sorted(
            {
                *_texts(non_inferences, "non_inferences"),
                *_DECISION_NON_INFERENCES, for_project(project_id).truth_non_inference,
            }
        )
    )
    subject = {
        "mission_id": candidate_ref.mission_id,
        "candidate_ref": candidate_ref.to_payload(),
        "case_ref": case_ref.to_payload(),
        "review_ref": review_ref.to_payload(),
        "admitter": admitter.to_payload(),
        "disposition": disposition,
        "decision_basis": decision_basis,
        **({"verified_reconstruction": verified_reconstruction} if verified_reconstruction is not None else {}),
        "objections": [item.to_payload() for item in obs],
        "cited_basis": [item.to_payload() for item in cited],
        "canonical_result_binding": binding,
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "mission_effect": "none",
        "strategy_effect": "none",
        "public_effect": "none",
    }
    evidence = _record_evidence(
        evidence_id=admission_decision_evidence_id(case_ref, review_ref),
        subtype=ADMISSION_DECISION_EVIDENCE_SUBTYPE,
        subject=subject,
        exact_scope=f"role-disjoint Admission Decision for {case_ref.evidence_id}@1:{case_ref.payload_sha256}",
        rigor="role_disjoint_exact_complete_claim_admission_decision",
        limitations=limits,
        non_inferences=non,
    )
    return AdmissionDecisionRecord(
        evidence=evidence,
        candidate_ref=candidate_ref,
        case_ref=case_ref,
        review_ref=review_ref,
        admitter=admitter,
        disposition=disposition,
        decision_basis=decision_basis,
        verified_reconstruction=verified_reconstruction,
        objections=obs,
        cited_basis=cited,
        canonical_result_binding=binding,
        limitations=limits,
        non_inferences=non,
        payload_digest=hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest(),
    )


def _evidence_from_subject(
    evidence: EvidenceItemRevision, expected_subtype: str
) -> Mapping[str, Any]:
    if (
        type(evidence) is not EvidenceItemRevision
        or evidence.subtype != expected_subtype
    ):
        raise ValueError("Evidence is not the requested Admission subtype")
    return deep_thaw(evidence.subject)


def admission_case_from_evidence(evidence: EvidenceItemRevision) -> AdmissionCaseRecord:
    subject = _closed(
        _evidence_from_subject(evidence, ADMISSION_CASE_EVIDENCE_SUBTYPE),
        frozenset(
            {
                "project_id",
                "mission_id",
                "candidate_ref",
                "triage_ref",
                "candidate_disposition",
                "exact_claim",
                "candidate_author_thread_id",
                "triage_reviewer_thread_id",
                "source_closure",
                "canonical_effect",
                "mathematical_effect",
                "mission_effect",
                "strategy_effect",
                "public_effect",
            }
        ),
        "Admission Case subject",
    )
    candidate = CandidateA1Ref.from_payload(subject["candidate_ref"])
    if subject["mission_id"] != candidate.mission_id:
        raise ValueError("Admission Case Mission is stale")
    return AdmissionCaseRecord(
        evidence=evidence,
        project_id=subject["project_id"],
        candidate_ref=candidate,
        triage_ref=AdmissionEvidenceRef.from_payload(subject["triage_ref"]),
        candidate_disposition=subject["candidate_disposition"],
        exact_claim=subject["exact_claim"],
        candidate_author_thread_id=subject["candidate_author_thread_id"],
        triage_reviewer_thread_id=subject["triage_reviewer_thread_id"],
        source_closure=tuple(
            AdmissionOwnerRevisionRef.from_payload(item)
            for item in subject["source_closure"]
        ),
        limitations=evidence.limitations,
        non_inferences=evidence.non_inferences,
        payload_digest=hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest(),
    )


def admission_review_from_evidence(
    evidence: EvidenceItemRevision,
) -> AdmissionReviewRecord:
    raw = _evidence_from_subject(evidence, ADMISSION_REVIEW_EVIDENCE_SUBTYPE)
    correction_keys = {"prior_review_ref", "objection_resolutions"} if "prior_review_ref" in raw else set()
    subject = _closed(
        raw,
        frozenset(
            {
                *correction_keys, "mission_id",
                *({"reconstruction"} & raw.keys()),
                "candidate_ref",
                "case_ref",
                "reviewer",
                "disposition",
                "review_finding",
                "objections",
                "cited_basis",
                "canonical_effect",
                "mathematical_effect",
                "mission_effect",
                "strategy_effect",
                "public_effect",
            }
        ),
        "Admission Review subject",
    )
    return AdmissionReviewRecord(
        evidence=evidence,
        candidate_ref=CandidateA1Ref.from_payload(subject["candidate_ref"]),
        case_ref=AdmissionEvidenceRef.from_payload(subject["case_ref"]),
        reviewer=AdmissionActorProvenance.from_payload(subject["reviewer"]),
        prior_review_ref=AdmissionEvidenceRef.from_payload(subject["prior_review_ref"]) if correction_keys else None,
        objection_resolutions=parse_objection_resolutions(subject.get("objection_resolutions", ()), AdmissionOwnerRevisionRef.from_payload),
        disposition=subject["disposition"],
        review_finding=subject["review_finding"],
        reconstruction=subject.get("reconstruction"),
        objections=tuple(
            AdmissionMaterialObjection.from_payload(item)
            for item in subject["objections"]
        ),
        cited_basis=tuple(
            AdmissionOwnerRevisionRef.from_payload(item)
            for item in subject["cited_basis"]
        ),
        limitations=evidence.limitations,
        non_inferences=evidence.non_inferences,
        payload_digest=hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest(),
    )


def admission_decision_from_evidence(
    evidence: EvidenceItemRevision,
) -> AdmissionDecisionRecord:
    raw = _evidence_from_subject(evidence, ADMISSION_DECISION_EVIDENCE_SUBTYPE)
    subject = _closed(
        raw,
        frozenset(
            {
                "mission_id",
                "candidate_ref",
                "case_ref",
                "review_ref",
                "admitter",
                "disposition",
                "decision_basis",
                *({"verified_reconstruction"} & raw.keys()),
                "objections",
                "cited_basis",
                "canonical_result_binding",
                "canonical_effect",
                "mathematical_effect",
                "mission_effect",
                "strategy_effect",
                "public_effect",
            }
        ),
        "Admission Decision subject",
    )
    return AdmissionDecisionRecord(
        evidence=evidence,
        candidate_ref=CandidateA1Ref.from_payload(subject["candidate_ref"]),
        case_ref=AdmissionEvidenceRef.from_payload(subject["case_ref"]),
        review_ref=AdmissionEvidenceRef.from_payload(subject["review_ref"]),
        admitter=AdmissionActorProvenance.from_payload(subject["admitter"]),
        disposition=subject["disposition"],
        decision_basis=subject["decision_basis"],
        verified_reconstruction=subject.get("verified_reconstruction"),
        objections=tuple(
            AdmissionMaterialObjection.from_payload(item)
            for item in subject["objections"]
        ),
        cited_basis=tuple(
            AdmissionOwnerRevisionRef.from_payload(item)
            for item in subject["cited_basis"]
        ),
        canonical_result_binding=subject["canonical_result_binding"],
        limitations=evidence.limitations,
        non_inferences=evidence.non_inferences,
        payload_digest=hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest(),
    )


ADMISSION_RESERVED_SUBTYPES = frozenset(
    {
        ADMISSION_CASE_EVIDENCE_SUBTYPE,
        ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
        ADMISSION_DECISION_EVIDENCE_SUBTYPE,
    }
)
ADMISSION_RESERVED_PREFIXES = (
    ADMISSION_CASE_EVIDENCE_ID_PREFIX,
    ADMISSION_REVIEW_EVIDENCE_ID_PREFIX,
    ADMISSION_DECISION_EVIDENCE_ID_PREFIX,
)


__all__ = [
    name
    for name in globals()
    if name.startswith("ADMISSION_")
    or name.startswith("Admission")
    or name.startswith("admission_")
    or name.startswith("prepare_admission_")
]


def admission_lineage_authority_violation(
    *,
    case: AdmissionCaseRecord,
    review: AdmissionReviewRecord,
    decision: AdmissionDecisionRecord,
    candidate_ref: CandidateA1Ref,
    prior_review: AdmissionReviewRecord | None = None,
) -> str | None:
    """Return the first exact persisted Admission lineage-authority defect."""

    case_ref = AdmissionEvidenceRef(
        case.evidence.evidence_id,
        case.evidence.revision,
        case.payload_digest,
    )
    review_ref = AdmissionEvidenceRef(
        review.evidence.evidence_id,
        review.evidence.revision,
        review.payload_digest,
    )
    if case.candidate_ref != candidate_ref:
        return "Case Candidate differs"
    if review.candidate_ref != candidate_ref or review.case_ref != case_ref:
        return "Review lineage differs"
    if (
        decision.candidate_ref != candidate_ref
        or decision.case_ref != case_ref
        or decision.review_ref != review_ref
    ):
        return "Decision lineage differs"
    binding = decision.canonical_result_binding
    if binding is not None and (
        binding["target"] != for_project(case.project_id).selector
        or binding["candidate_disposition"] != case.candidate_disposition
        or binding["exact_claim"] != case.exact_claim
    ):
        return "Decision binding differs from the frozen project's complete claim"
    if decision.disposition == ADMISSION_DECISION_AUTHORIZE and (
        review.reconstruction is not None or decision.verified_reconstruction is not None
    ) and (review.reconstruction is None or decision.verified_reconstruction != review_ref.payload_sha256):
        return "Decision does not verify the reconstruction in the exact favorable Review"
    if review.prior_review_ref is not None:
        if prior_review is None:
            return "corrected Review lacks its exact prior Review"
        try:
            validate_objection_resolution(prior_review, review)
        except ValueError as exc:
            return str(exc)
    elif prior_review is not None:
        return "original Review cannot rely on another Review"
    excluded = {case.candidate_author_thread_id, case.triage_reviewer_thread_id}
    if len(excluded) != 2 or decision.admitter.thread_id in excluded:
        return "Admission actors are not disjoint from the exact Candidate lineage"
    reviewed_by = (review,) if prior_review is None else (prior_review, review)
    for item in reviewed_by:
        if item.reviewer.thread_id in excluded or item.reviewer.thread_id == decision.admitter.thread_id:
            return "Admission roles are not thread-disjoint from the exact Candidate lineage"
        if (item.reviewer.participant_binding is not None
            and decision.admitter.participant_binding is not None
            and item.reviewer.participant_binding["participant_id"] == decision.admitter.participant_binding["participant_id"]):
            return "Admission reviewer and admitter are the same participant across executions"
    return None
