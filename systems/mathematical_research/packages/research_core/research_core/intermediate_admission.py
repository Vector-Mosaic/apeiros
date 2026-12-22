"""Frozen intermediate mathematical Admission records.

An Evidence row retains the exact scientific input and attribution. Only the
separately identified publication, committed by the Store with its authorizing
Review or Decision and verified chain, is an effective intermediate claim revision.
The release baseline, historical revisions and terminal verdict are distinct.
"""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass, fields
from typing import Any, ClassVar, Mapping

from .candidate_a1_triage import CandidateA1Ref
from .candidate_revision import candidate_requires_a1
from .complete_claim_admission import (
    ADMISSION_ADMITTER_ROLE, ADMISSION_DECISION_AUTHORIZE, ADMISSION_DECISION_REJECT,
    ADMISSION_REVIEWER_ROLE, ADMISSION_REVIEW_MATERIAL_OBJECTION,
    ADMISSION_REVIEW_NO_MATERIAL_OBJECTION, AdmissionActorProvenance,
    AdmissionEvidenceRef, AdmissionMaterialObjection, AdmissionObjectionResolution,
    AdmissionOwnerRevisionRef,
)
from .evidence_store import EvidenceItemRevision
from .json_support import canonical_json_bytes
from .participant_authority import validated_participant_binding
from .proof_criteria import validate_criterion_scope
from .research_model import deep_freeze, deep_thaw
from .scientific_target import RH, for_project, for_selector


INTERMEDIATE_CASE_PREFIX = "evidence:intermediate-admission-case:"
INTERMEDIATE_REVIEW_PREFIX = "evidence:intermediate-admission-review:"
INTERMEDIATE_SECOND_JUDGMENT_PREFIX = "evidence:intermediate-second-judgment-request:"
INTERMEDIATE_DECISION_PREFIX = "evidence:intermediate-admission-decision:"
INTERMEDIATE_PUBLICATION_PREFIX = "ip:"
INTERMEDIATE_CASE_SUBTYPE = "intermediate_admission_case"
INTERMEDIATE_REVIEW_SUBTYPE = "intermediate_admission_review"
INTERMEDIATE_SECOND_JUDGMENT_SUBTYPE = "intermediate_second_judgment_request"
INTERMEDIATE_DECISION_SUBTYPE = "intermediate_admission_decision"
INTERMEDIATE_PUBLICATION_SUBTYPE = "intermediate_canonical_claim"
INTERMEDIATE_RESERVED_PREFIXES = (INTERMEDIATE_CASE_PREFIX, INTERMEDIATE_REVIEW_PREFIX,
                                  INTERMEDIATE_DECISION_PREFIX, INTERMEDIATE_SECOND_JUDGMENT_PREFIX)
INTERMEDIATE_RESERVED_SUBTYPES = frozenset({INTERMEDIATE_CASE_SUBTYPE, INTERMEDIATE_REVIEW_SUBTYPE,
                                           INTERMEDIATE_DECISION_SUBTYPE, INTERMEDIATE_PUBLICATION_SUBTYPE,
                                           INTERMEDIATE_SECOND_JUDGMENT_SUBTYPE})
INTERMEDIATE_CLAIM_KINDS = ("lemma", "mathematical_statement")


class IneligibleIntermediateClaimKind(ValueError):
    """A recognized Candidate kind whose record cannot serve as the frozen claim."""

    def __init__(self, kind: str) -> None:
        super().__init__("intermediate Admission requires a lemma or mathematical statement")
        self.kind = kind


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} requires nonempty text")
    return value


def _sha(value: object, field: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{field} requires lowercase SHA-256")


def _claim_id(identity: object) -> str:
    if not isinstance(identity, str) or re.fullmatch(r"claim\.[A-Za-z0-9_.:-]{1,154}", identity) is None:
        raise ValueError("the intermediate identity must be a canonical claim ID")
    return identity


@dataclass(frozen=True, slots=True, order=True)
class ClaimRevisionRef:
    family: str
    identity: str
    revision: int
    payload_sha256: str

    def __post_init__(self) -> None:
        if self.family != "claims" or type(self.revision) is not int or self.revision < 0:
            raise ValueError("a claim revision names the claims family and a nonnegative revision")
        _claim_id(self.identity)
        _sha(self.payload_sha256, "claim revision")

    def to_payload(self) -> dict[str, Any]:
        return {"family": self.family, "identity": self.identity, "revision": self.revision,
                "payload_sha256": self.payload_sha256}

    @classmethod
    def from_payload(cls, value: object) -> ClaimRevisionRef:
        if not isinstance(value, Mapping) or set(value) != {"family", "identity", "revision", "payload_sha256"}:
            raise ValueError("invalid claim revision reference")
        return cls(**value)


def is_published_claim_id(evidence_id: str) -> bool:
    return re.fullmatch(r"ip:[A-Za-z0-9_-]{27}:claim\.[A-Za-z0-9_.:-]{1,154}", evidence_id) is not None


def published_claim_prefix(mission_id: str) -> str:
    # Leave room in the Store's 192-character Evidence ID for every 160-character
    # claim ID. The full Mission identity is checked in the authenticated record.
    mission = canonical_json_bytes(_text(mission_id, "mission_id"))
    namespace = base64.urlsafe_b64encode(hashlib.sha256(mission).digest()[:20]).decode("ascii").rstrip("=")
    return f"{INTERMEDIATE_PUBLICATION_PREFIX}{namespace}:"


def published_claim_id(mission_id: str, claim_id: str) -> str:
    return published_claim_prefix(mission_id) + _claim_id(claim_id)


def claim_id_from_published_evidence(mission_id: str, evidence_id: str) -> str:
    prefix = published_claim_prefix(mission_id)
    if not evidence_id.startswith(prefix):
        raise ValueError("Published Evidence belongs to another Mission")
    return _claim_id(evidence_id[len(prefix):])


def intermediate_review_id(case_ref: AdmissionEvidenceRef,
                           prior_review_ref: AdmissionEvidenceRef | None = None) -> str:
    return INTERMEDIATE_REVIEW_PREFIX + _digest({
        "case_ref": case_ref.to_payload(),
        "prior_review_ref": None if prior_review_ref is None else prior_review_ref.to_payload(),
    })


def intermediate_decision_id(case_ref: AdmissionEvidenceRef) -> str:
    return INTERMEDIATE_DECISION_PREFIX + _digest(case_ref.to_payload())


def intermediate_second_judgment_request_id(case_ref: AdmissionEvidenceRef) -> str:
    return INTERMEDIATE_SECOND_JUDGMENT_PREFIX + _digest(case_ref.to_payload())


# Every mathematical qualifier of the Candidate travels with the statement.
# Candidate custody, standing and attribution remain on its exact frozen ref.
_CLAIM_FIELDS = frozenset({
    "proposal_kind", "exact_statement", "mechanism", "scope_and_reach", "objects", "hypotheses",
    "domain", "quantifiers", "normalization", "argument_edges", "supporting_refs", "obligations",
    "gaps", "objections", "circularity_risks", "falsifiers", "discriminators", "limitations",
    "non_inferences", "genealogy",
})


def _qualified_claim(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) - _CLAIM_FIELDS:
        raise ValueError("unrecognized intermediate claim field")
    kind = value.get("proposal_kind")
    if kind not in INTERMEDIATE_CLAIM_KINDS:
        if kind in ("construction", "mechanism", "proof_architecture"):
            raise IneligibleIntermediateClaimKind(kind)
        raise ValueError("intermediate Admission requires a lemma or mathematical statement")
    _text(value.get("exact_statement"), "exact_statement")
    return deep_freeze(deep_thaw(value))


def candidate_claim(document: Mapping[str, Any]) -> Mapping[str, Any]:
    if ("complete_target_claim" in document or candidate_requires_a1(document)
            or type(document.get("schema_version")) is not int
            or document["schema_version"] not in {2, 3, 4, 5}):
        raise ValueError("intermediate Admission requires an exact supported non-A1 Candidate")
    return _qualified_claim({key: value for key, value in document.items() if key in _CLAIM_FIELDS})


def _array(value: object, field: str) -> tuple:
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{field} requires an array")
    return tuple(value)


def _typed_rows(value: object, row_type: type, field: str) -> tuple:
    rows = _array(value, field)
    if any(type(row) is not row_type for row in rows) or len(set(rows)) != len(rows):
        raise ValueError(f"{field} requires distinct {row_type.__name__} values")
    return rows


def _texts(value: object, field: str) -> tuple[str, ...]:
    return tuple(_text(item, field) for item in _array(value, field))


def _wire(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in value]
    if hasattr(value, "to_payload"):
        return value.to_payload()
    return deep_thaw(value)


def _check_evidence_ref(ref: AdmissionEvidenceRef, prefix: str) -> None:
    if (type(ref) is not AdmissionEvidenceRef or ref.revision != 1
            or not ref.evidence_id.startswith(prefix)):
        raise ValueError("formal reference differs from its expected intermediate record")
    _sha(ref.evidence_id[len(prefix):], "formal record identity")


def _check_actor(actor: AdmissionActorProvenance, role: str) -> None:
    if type(actor) is not AdmissionActorProvenance or actor.role != role or actor.participant_binding is None:
        raise ValueError("intermediate Admission needs the exact independently assigned participant")


def _check_claim_change(record: Any) -> None:
    if type(record.candidate_ref) is not CandidateA1Ref:
        raise ValueError("an exact Candidate revision is required")
    _text(record.project_id, "project_id")
    _text(record.change_basis, "change_basis")
    _claim_id(record.claim_id)
    target = for_project(record.project_id)
    if record.claim_id == target.claim_id:
        raise ValueError("the protected target cannot be published as an intermediate claim")
    _sha(record.baseline_authority_digest, "baseline authority")
    if record.expected_head is not None and (type(record.expected_head) is not ClaimRevisionRef
                                               or record.expected_head.identity != record.claim_id):
        raise ValueError("the predecessor must identify this exact claim")
    dependencies = _typed_rows(record.dependencies, ClaimRevisionRef, "dependencies")
    identities = {dep.identity for dep in dependencies}
    if record.claim_id in identities or len(identities) != len(dependencies):
        raise ValueError("claim dependencies must be distinct and exclude the claim itself")
    object.__setattr__(record, "dependencies", dependencies)
    object.__setattr__(record, "claim", _qualified_claim(record.claim))
    subjects = _texts(record.proof_criterion_subjects, "proof_criterion_subjects")
    if subjects:
        if target != RH:
            raise ValueError("the theta proof criterion belongs to the RH project")
        validate_criterion_scope(record.claim_id, subjects, record.claim, dependencies)
    object.__setattr__(record, "proof_criterion_subjects", subjects)


class _IntermediateRecord:
    """Canonical wire rendering and reconstruction for the closed typed records."""

    subtype: ClassVar[str]

    @property
    def mission_id(self) -> str:
        return self.candidate_ref.mission_id

    def subject_payload(self) -> dict[str, Any]:
        subject = {field.name: _wire(getattr(self, field.name)) for field in fields(self)}
        # Ordinary and pre-criterion records retain their exact original bytes.
        if subject.get("proof_criterion_subjects") == []:
            del subject["proof_criterion_subjects"]
        if subject.get("target_selector") == RH.selector:
            del subject["target_selector"]
        for name in ("second_judgment_reason", "review_policy"):
            if subject.get(name) is None:
                subject.pop(name, None)
        return {"mission_id": self.mission_id, **subject}

    @property
    def evidence(self) -> EvidenceItemRevision:
        if isinstance(self, (IntermediateCase, PublishedClaim)):
            target = for_project(self.project_id)
        else:
            target = for_selector(self.target_selector)
        boundary = ("No terminal RH verdict or public disclosure follows from this record." if target == RH
                    else "No terminal verdict or public disclosure follows from this record.")
        return EvidenceItemRevision(evidence_id=self.evidence_id, revision=self.revision, subtype=self.subtype,
            subject=self.subject_payload(), exact_scope=f"{self.subtype} for {self.mission_id}",
            rigor=self.subtype, limitations=tuple(getattr(self, "limitations", ())),
            non_inferences=(boundary, *getattr(self, "non_inferences", ())),
            security_classification="workspace_internal", retention="mission_intermediate_admission",
            blob_roles=(), availability_state="verified_available")

    @property
    def revision(self) -> int:
        return 1

    @property
    def payload_digest(self) -> str:
        return _digest(self.evidence.to_payload())

    @property
    def ref(self) -> AdmissionEvidenceRef:
        return AdmissionEvidenceRef(self.evidence_id, self.revision, self.payload_digest)

    def verify_prepared(self) -> None:
        if type(self) is not _RECORDS[self.subtype]:
            raise ValueError("only a closed intermediate record type can be prepared")
        self.__post_init__()

    @classmethod
    def from_evidence(cls, evidence: EvidenceItemRevision):
        if type(evidence) is not EvidenceItemRevision or evidence.subtype != cls.subtype:
            raise ValueError("Evidence subtype differs from requested intermediate record")
        subject = dict(evidence.subject)
        if cls in (IntermediateCase, PublishedClaim):
            subject.setdefault("proof_criterion_subjects", ())
        else:
            # Original RH Reviews and Decisions predate project-specific targets.
            subject.setdefault("target_selector", RH.selector)
        if cls in (IntermediateCase, IntermediateReview):
            subject.setdefault("second_judgment_reason", None)
        if cls is IntermediateReview:
            subject.setdefault("review_policy", None)
        if set(subject) != {"mission_id", *(field.name for field in fields(cls))}:
            raise ValueError("invalid intermediate Evidence subject fields")
        mission = subject.pop("mission_id")
        for key, converter in _REF_FIELDS.items():
            if key in subject and subject[key] is not None:
                subject[key] = converter(subject[key])
        for key, converter in _ROW_FIELDS.items():
            if key in subject:
                subject[key] = tuple(converter(item) for item in _array(subject[key], key))
        record = cls(**subject)
        if mission != record.mission_id or canonical_json_bytes(record.evidence.to_payload()) != canonical_json_bytes(evidence.to_payload()):
            raise ValueError("retained intermediate Evidence differs from its typed content")
        return record


@dataclass(frozen=True, slots=True)
class IntermediateCase(_IntermediateRecord):
    subtype: ClassVar[str] = INTERMEDIATE_CASE_SUBTYPE
    project_id: str
    candidate_ref: CandidateA1Ref
    opened_by: Mapping[str, str]
    baseline_authority_digest: str
    claim_id: str
    expected_head: ClaimRevisionRef | None
    dependencies: tuple[ClaimRevisionRef, ...]
    change_basis: str
    claim: Mapping[str, Any]
    source_closure: tuple[AdmissionOwnerRevisionRef, ...]
    contributors: tuple[Mapping[str, Any], ...]
    proof_criterion_subjects: tuple[str, ...] = ()
    second_judgment_reason: str | None = None

    def __post_init__(self) -> None:
        _check_claim_change(self)
        if self.second_judgment_reason is not None:
            if not for_project(self.project_id).single_review_intermediates:
                raise ValueError("This project already requires a separate intermediate judgment")
            _text(self.second_judgment_reason, "second_judgment_reason")
        object.__setattr__(self, "opened_by", validated_participant_binding(self.opened_by))
        object.__setattr__(self, "source_closure", _typed_rows(self.source_closure, AdmissionOwnerRevisionRef, "source_closure"))
        contributors = _array(self.contributors, "contributors")
        if not contributors:
            raise ValueError("a Case needs the actual Candidate contributor identities")
        for contributor in contributors:
            if not isinstance(contributor, Mapping) or set(contributor) != {"participant_id", "native_thread_id"}:
                raise ValueError("malformed Case contributor")
            _text(contributor["native_thread_id"], "contributor native_thread_id")
            if contributor["participant_id"] is not None:
                _text(contributor["participant_id"], "contributor participant_id")
        object.__setattr__(self, "contributors", deep_freeze(deep_thaw(contributors)))

    @property
    def evidence_id(self) -> str:
        # Changing the opener, explanatory prose or selected reviewer must
        # not reopen an identical Candidate against the same claim revision.
        return INTERMEDIATE_CASE_PREFIX + _digest({
            "project_id": self.project_id, "candidate_ref": self.candidate_ref.to_payload(),
            "claim_id": self.claim_id, "expected_head": _wire(self.expected_head),
            "baseline_authority_digest": self.baseline_authority_digest,
            **({"proof_criterion_subjects": self.proof_criterion_subjects} if self.proof_criterion_subjects else {}),
        })

    def check_independent_actor(self, actor: AdmissionActorProvenance) -> None:
        for contributor in (*self.contributors, self.opened_by):
            if (actor.thread_id == contributor["native_thread_id"] or
                    actor.participant_binding["participant_id"] == contributor["participant_id"]):
                raise ValueError("the intermediate formal actor contributed to its Candidate or Case")


@dataclass(frozen=True, slots=True)
class IntermediateSecondJudgmentRequest(_IntermediateRecord):
    """Role1's reason to reserve an already-open Case for independent admission."""
    subtype: ClassVar[str] = INTERMEDIATE_SECOND_JUDGMENT_SUBTYPE
    candidate_ref: CandidateA1Ref
    case_ref: AdmissionEvidenceRef
    requested_by: Mapping[str, str]
    second_judgment_reason: str
    target_selector: str

    def __post_init__(self) -> None:
        if (not for_selector(self.target_selector).single_review_intermediates
                or type(self.candidate_ref) is not CandidateA1Ref):
            raise ValueError("A second judgment request requires an eligible intermediate Candidate")
        _check_evidence_ref(self.case_ref, INTERMEDIATE_CASE_PREFIX)
        _text(self.second_judgment_reason, "second_judgment_reason")
        object.__setattr__(self, "requested_by", validated_participant_binding(self.requested_by))

    @property
    def evidence_id(self) -> str:
        return intermediate_second_judgment_request_id(self.case_ref)


@dataclass(frozen=True, slots=True)
class IntermediateReview(_IntermediateRecord):
    subtype: ClassVar[str] = INTERMEDIATE_REVIEW_SUBTYPE
    candidate_ref: CandidateA1Ref
    case_ref: AdmissionEvidenceRef
    reviewer: AdmissionActorProvenance
    disposition: str
    review_finding: str
    objections: tuple[AdmissionMaterialObjection, ...] = ()
    cited_basis: tuple[AdmissionOwnerRevisionRef, ...] = ()
    limitations: tuple[str, ...] = ()
    non_inferences: tuple[str, ...] = ()
    prior_review_ref: AdmissionEvidenceRef | None = None
    objection_resolutions: tuple[AdmissionObjectionResolution, ...] = ()
    target_selector: str = RH.selector
    review_policy: str | None = None
    second_judgment_reason: str | None = None

    def __post_init__(self) -> None:
        target = for_selector(self.target_selector)
        if self.review_policy is not None and (not target.single_review_intermediates or self.review_policy != "single_review"):
            raise ValueError("Unknown intermediate Review policy for this project")
        if self.second_judgment_reason is not None:
            if self.review_policy != "single_review":
                raise ValueError("Only a single-review policy can request a second judgment")
            _text(self.second_judgment_reason, "second_judgment_reason")
        if type(self.candidate_ref) is not CandidateA1Ref:
            raise ValueError("Review requires its exact Candidate")
        _check_evidence_ref(self.case_ref, INTERMEDIATE_CASE_PREFIX)
        _check_actor(self.reviewer, ADMISSION_REVIEWER_ROLE)
        _text(self.review_finding, "review_finding")
        if self.disposition not in {ADMISSION_REVIEW_MATERIAL_OBJECTION, ADMISSION_REVIEW_NO_MATERIAL_OBJECTION}:
            raise ValueError("invalid intermediate Review disposition")
        if (self.disposition == ADMISSION_REVIEW_MATERIAL_OBJECTION) != bool(self.objections):
            raise ValueError("Review disposition must agree with its actual objections")
        if self.prior_review_ref is not None:
            _check_evidence_ref(self.prior_review_ref, INTERMEDIATE_REVIEW_PREFIX)
            if self.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION:
                raise ValueError("a succeeding Review must resolve the prior material objections")
        if (self.prior_review_ref is not None) != bool(self.objection_resolutions):
            raise ValueError("a succeeding Review must answer the prior material objections")
        object.__setattr__(self, "objections", _typed_rows(self.objections, AdmissionMaterialObjection, "objections"))
        object.__setattr__(self, "cited_basis", _typed_rows(self.cited_basis, AdmissionOwnerRevisionRef, "cited_basis"))
        object.__setattr__(self, "objection_resolutions", _typed_rows(self.objection_resolutions, AdmissionObjectionResolution, "objection_resolutions"))
        object.__setattr__(self, "limitations", _texts(self.limitations, "limitations"))
        object.__setattr__(self, "non_inferences", _texts(self.non_inferences, "non_inferences"))

    @property
    def evidence_id(self) -> str:
        return intermediate_review_id(self.case_ref, self.prior_review_ref)

    def check_prior_review(self, prior: IntermediateReview) -> None:
        if (type(prior) is not IntermediateReview or self.prior_review_ref != prior.ref
                or self.target_selector != prior.target_selector
                or self.case_ref != prior.case_ref or self.candidate_ref != prior.candidate_ref
                or prior.prior_review_ref is not None or prior.disposition != ADMISSION_REVIEW_MATERIAL_OBJECTION
                or self.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION):
            raise ValueError("the prior Review must concern this exact unresolved Case")
        indices = sorted(answer.objection_index for answer in self.objection_resolutions)
        if indices != list(range(len(prior.objections))):
            raise ValueError("the succeeding Review must address every prior objection exactly once")


def second_judgment_reason(case: IntermediateCase, reviews, request=None) -> str | None:
    if request is not None:
        return request.second_judgment_reason
    return case.second_judgment_reason or next(
        (r.second_judgment_reason for r in reversed(reviews) if r.second_judgment_reason), None)


def requires_separate_decision(case: IntermediateCase, reviews, request=None) -> bool:
    # Older Reviews were commissioned under the two-officer process. This
    # preserves that commitment even if a successor resolves an objection.
    return (not for_project(case.project_id).single_review_intermediates
            or any(review.review_policy is None for review in reviews)
            or second_judgment_reason(case, reviews, request) is not None)


@dataclass(frozen=True, slots=True)
class IntermediateDecision(_IntermediateRecord):
    subtype: ClassVar[str] = INTERMEDIATE_DECISION_SUBTYPE
    candidate_ref: CandidateA1Ref
    case_ref: AdmissionEvidenceRef
    review_ref: AdmissionEvidenceRef
    admitter: AdmissionActorProvenance
    disposition: str
    decision_basis: str
    objections: tuple[AdmissionMaterialObjection, ...] = ()
    cited_basis: tuple[AdmissionOwnerRevisionRef, ...] = ()
    limitations: tuple[str, ...] = ()
    non_inferences: tuple[str, ...] = ()
    target_selector: str = RH.selector

    def __post_init__(self) -> None:
        for_selector(self.target_selector)
        if type(self.candidate_ref) is not CandidateA1Ref:
            raise ValueError("Decision requires its exact Candidate")
        _check_evidence_ref(self.case_ref, INTERMEDIATE_CASE_PREFIX)
        _check_evidence_ref(self.review_ref, INTERMEDIATE_REVIEW_PREFIX)
        _check_actor(self.admitter, ADMISSION_ADMITTER_ROLE)
        _text(self.decision_basis, "decision_basis")
        if self.disposition not in {ADMISSION_DECISION_AUTHORIZE, ADMISSION_DECISION_REJECT}:
            raise ValueError("invalid intermediate Decision disposition")
        if (self.disposition == ADMISSION_DECISION_REJECT) != bool(self.objections):
            raise ValueError("Decision disposition must agree with its actual objections")
        if self.disposition == ADMISSION_DECISION_REJECT and not self.cited_basis:
            raise ValueError("a rejecting Decision must cite its exact mathematical basis")
        object.__setattr__(self, "objections", _typed_rows(self.objections, AdmissionMaterialObjection, "objections"))
        object.__setattr__(self, "cited_basis", _typed_rows(self.cited_basis, AdmissionOwnerRevisionRef, "cited_basis"))
        object.__setattr__(self, "limitations", _texts(self.limitations, "limitations"))
        object.__setattr__(self, "non_inferences", _texts(self.non_inferences, "non_inferences"))

    @property
    def evidence_id(self) -> str:
        return intermediate_decision_id(self.case_ref)


@dataclass(frozen=True, slots=True)
class PublishedClaim(_IntermediateRecord):
    subtype: ClassVar[str] = INTERMEDIATE_PUBLICATION_SUBTYPE
    project_id: str
    candidate_ref: CandidateA1Ref
    case_ref: AdmissionEvidenceRef
    review_ref: AdmissionEvidenceRef
    decision_ref: AdmissionEvidenceRef | None
    baseline_authority_digest: str
    claim_id: str
    expected_head: ClaimRevisionRef | None
    dependencies: tuple[ClaimRevisionRef, ...]
    change_basis: str
    claim: Mapping[str, Any]
    review_limitations: tuple[str, ...]
    review_non_inferences: tuple[str, ...]
    decision_limitations: tuple[str, ...]
    decision_non_inferences: tuple[str, ...]
    proof_criterion_subjects: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _check_claim_change(self)
        _check_evidence_ref(self.case_ref, INTERMEDIATE_CASE_PREFIX)
        _check_evidence_ref(self.review_ref, INTERMEDIATE_REVIEW_PREFIX)
        if self.decision_ref is None:
            if (not for_project(self.project_id).single_review_intermediates
                    or self.decision_limitations or self.decision_non_inferences):
                raise ValueError("a direct publication requires a single-review policy and only the reviewer's qualifications")
        else:
            _check_evidence_ref(self.decision_ref, INTERMEDIATE_DECISION_PREFIX)
            if self.decision_ref.evidence_id != intermediate_decision_id(self.case_ref):
                raise ValueError("published claim does not identify the Decision for the frozen Case")
        for field in ("review_limitations", "review_non_inferences", "decision_limitations", "decision_non_inferences"):
            object.__setattr__(self, field, _texts(getattr(self, field), field))

    @property
    def evidence_id(self) -> str:
        return published_claim_id(self.mission_id, self.claim_id)

    @property
    def revision(self) -> int:
        return 1 if self.expected_head is None else self.expected_head.revision + 1

    @property
    def claim_ref(self) -> ClaimRevisionRef:
        return ClaimRevisionRef("claims", self.claim_id, self.revision, self.payload_digest)

    @classmethod
    def from_authorization(cls, case: IntermediateCase, review: IntermediateReview,
                           decision: IntermediateDecision | None) -> PublishedClaim:
        if type(case) is not IntermediateCase or type(review) is not IntermediateReview:
            raise ValueError("intermediate publication needs an exact Case and Review")
        case_ref = case.ref
        review_ref = review.ref
        if (review.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION
                or review.target_selector != for_project(case.project_id).selector
                or review.case_ref != case_ref or review.candidate_ref != case.candidate_ref):
            raise ValueError("intermediate publication requires a favorable Review on the same frozen Candidate")
        case.check_independent_actor(review.reviewer)
        if decision is None:
            if requires_separate_decision(case, (review,)):
                raise ValueError("this intermediate publication requires a separate Decision")
        else:
            if (type(decision) is not IntermediateDecision or decision.disposition != ADMISSION_DECISION_AUTHORIZE
                    or decision.target_selector != review.target_selector or decision.case_ref != case_ref
                    or decision.review_ref != review_ref or decision.candidate_ref != case.candidate_ref):
                raise ValueError("intermediate publication requires an authorizing chain on the same frozen Candidate")
            case.check_independent_actor(decision.admitter)
            if (review.reviewer.thread_id == decision.admitter.thread_id or
                    review.reviewer.participant_binding["participant_id"] == decision.admitter.participant_binding["participant_id"]):
                raise ValueError("an intermediate admitter cannot admit its own Review")
        return cls(project_id=case.project_id, candidate_ref=case.candidate_ref, case_ref=case_ref,
                   review_ref=review_ref, decision_ref=decision.ref if decision else None,
                   baseline_authority_digest=case.baseline_authority_digest, claim_id=case.claim_id,
                   expected_head=case.expected_head, dependencies=case.dependencies,
                   change_basis=case.change_basis, claim=case.claim, review_limitations=review.limitations,
                   review_non_inferences=review.non_inferences, decision_limitations=decision.limitations if decision else (),
                   decision_non_inferences=decision.non_inferences if decision else (), proof_criterion_subjects=case.proof_criterion_subjects)


def _resolution(value: object) -> AdmissionObjectionResolution:
    if not isinstance(value, Mapping) or set(value) != {"objection_index", "resolution", "cited_basis"}:
        raise ValueError("invalid intermediate objection resolution")
    return AdmissionObjectionResolution(value["objection_index"], value["resolution"],
        tuple(AdmissionOwnerRevisionRef.from_payload(ref) for ref in _array(value["cited_basis"], "resolution citations")))


_REF_FIELDS = {
    "candidate_ref": CandidateA1Ref.from_payload,
    "case_ref": AdmissionEvidenceRef.from_payload, "review_ref": AdmissionEvidenceRef.from_payload,
    "decision_ref": AdmissionEvidenceRef.from_payload, "prior_review_ref": AdmissionEvidenceRef.from_payload,
    "expected_head": ClaimRevisionRef.from_payload,
    "reviewer": AdmissionActorProvenance.from_payload, "admitter": AdmissionActorProvenance.from_payload,
}
_ROW_FIELDS = {
    "dependencies": ClaimRevisionRef.from_payload, "source_closure": AdmissionOwnerRevisionRef.from_payload,
    "cited_basis": AdmissionOwnerRevisionRef.from_payload, "objections": AdmissionMaterialObjection.from_payload,
    "objection_resolutions": _resolution,
}
_RECORDS = {kind.subtype: kind for kind in (IntermediateCase, IntermediateReview, IntermediateDecision,
                                           IntermediateSecondJudgmentRequest, PublishedClaim)}


def intermediate_from_evidence(evidence: EvidenceItemRevision) -> _IntermediateRecord:
    if type(evidence) is not EvidenceItemRevision or evidence.subtype not in _RECORDS:
        raise ValueError("not a reserved intermediate Admission record")
    return _RECORDS[evidence.subtype].from_evidence(evidence)
