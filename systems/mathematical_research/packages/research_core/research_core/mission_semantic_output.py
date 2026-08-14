"""Store-bound semantic output contracts for autonomous Mission Sessions.

Provider output is untrusted bytes.  This module accepts those bytes only after
the Workstation result, ordinary Evidence revision, closure, and CAS object are
the exact settled Session chain.  A validated output remains proof-neutral: it
may propose research state or a Strategy transition, but it cannot mutate the
Mission, canonical mathematics, or public state by itself.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .attempt_contract import (
    ResearchSessionExecutionIntent,
    validate_attempt_result_envelope,
    validate_frozen_intent_binding,
    validate_session_execution_intent,
)
from .evidence_store import EvidenceCAS
from .json_support import (
    canonical_json_bytes,
    loads_strict_json_object,
)
from .mission_model import (
    MissionBundle,
    session_plan_digest,
)
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations
from .workspace_store import WorkspaceStore


RESEARCH_SYNTHESIS_OUTCOME_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_synthesis_outcome.v1.schema.json"
)
RESEARCH_STRATEGY_DECISION_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_strategy_decision.v1.schema.json"
)
RESEARCH_ADMISSION_CASE_OUTCOME_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_admission_case_outcome.v1.schema.json"
)
RESEARCH_ADMISSION_REVIEW_OUTCOME_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_admission_review_outcome.v1.schema.json"
)
RESEARCH_ADMISSION_DECISION_OUTCOME_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_admission_decision_outcome.v1.schema.json"
)

_SYNTHESIS_KIND = "research_synthesis_outcome"
_STRATEGY_KIND = "research_strategy_decision"
_ADMISSION_CASE_KIND = "research_admission_case_outcome"
_ADMISSION_REVIEW_KIND = "research_admission_review_outcome"
_ADMISSION_DECISION_KIND = "research_admission_decision_outcome"
_SCHEMA_PATHS = {
    _SYNTHESIS_KIND: RESEARCH_SYNTHESIS_OUTCOME_SCHEMA_REPO_PATH,
    _STRATEGY_KIND: RESEARCH_STRATEGY_DECISION_SCHEMA_REPO_PATH,
    _ADMISSION_CASE_KIND: RESEARCH_ADMISSION_CASE_OUTCOME_SCHEMA_REPO_PATH,
    _ADMISSION_REVIEW_KIND: RESEARCH_ADMISSION_REVIEW_OUTCOME_SCHEMA_REPO_PATH,
    _ADMISSION_DECISION_KIND: RESEARCH_ADMISSION_DECISION_OUTCOME_SCHEMA_REPO_PATH,
}
_VERIFIED_OUTPUT_ISSUER_SECRET = os.urandom(32)
_VERIFIED_OUTPUT_ISSUER_TOKEN = object()


class MissionSemanticOutputError(ValueError):
    """Fail-closed semantic-output validation or Evidence-binding error."""

    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


@dataclass(frozen=True, slots=True)
class SemanticOutputContract:
    """Exact read-only schema material embedded into a rendered Context packet."""

    kind: str
    schema_repo_path: str
    schema_sha256: str
    schema_document: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.kind not in _SCHEMA_PATHS:
            raise ValueError("semantic output contract kind is unsupported")
        if self.schema_repo_path != _SCHEMA_PATHS[self.kind]:
            raise ValueError("semantic output contract path is stale")
        _require_sha256(self.schema_sha256, "schema_sha256")
        object.__setattr__(self, "schema_document", deep_freeze(self.schema_document))

    def to_mapping(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "output_kind": self.kind,
                "output_schema_repo_path": self.schema_repo_path,
                "output_schema_sha256": self.schema_sha256,
                "output_schema_document": deep_thaw(self.schema_document),
            }
        )


@dataclass(frozen=True, slots=True)
class ResearchSynthesisOutcome:
    """One strict, proof-neutral synthesis document; not yet trusted Evidence."""

    document: Mapping[str, Any]
    digest_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("research synthesis cannot claim mathematical authority")
        expected = hashlib.sha256(canonical_json_bytes(self.document)).hexdigest()
        if not hmac.compare_digest(self.digest_sha256, expected):
            raise ValueError("research synthesis digest does not match its document")


@dataclass(frozen=True, slots=True)
class ResearchStrategyDecision:
    """One strict autonomous Strategy proposal; it carries no transition power."""

    document: Mapping[str, Any]
    digest_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("Strategy output cannot claim mathematical authority")
        expected = hashlib.sha256(canonical_json_bytes(self.document)).hexdigest()
        if not hmac.compare_digest(self.digest_sha256, expected):
            raise ValueError("Strategy decision digest does not match its document")


@dataclass(frozen=True, slots=True)
class ResearchAdmissionCaseOutcome:
    """One autonomous Case proposal; canonical bindings are derived later."""

    document: Mapping[str, Any]
    digest_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("Admission Case output is proof-neutral")
        expected = hashlib.sha256(canonical_json_bytes(self.document)).hexdigest()
        if not hmac.compare_digest(self.digest_sha256, expected):
            raise ValueError("Admission Case outcome digest is stale")


@dataclass(frozen=True, slots=True)
class ResearchAdmissionReviewOutcome:
    """One autonomous review proposal; reviewer authority is derived later."""

    document: Mapping[str, Any]
    digest_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("Admission review output is proof-neutral")
        expected = hashlib.sha256(canonical_json_bytes(self.document)).hexdigest()
        if not hmac.compare_digest(self.digest_sha256, expected):
            raise ValueError("Admission review outcome digest is stale")


@dataclass(frozen=True, slots=True)
class ResearchAdmissionDecisionOutcome:
    """One autonomous disposition proposal; it cannot authorize a write."""

    document: Mapping[str, Any]
    digest_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("Admission decision output is proof-neutral")
        expected = hashlib.sha256(canonical_json_bytes(self.document)).hexdigest()
        if not hmac.compare_digest(self.digest_sha256, expected):
            raise ValueError("Admission decision outcome digest is stale")


SemanticOutput = (
    ResearchSynthesisOutcome
    | ResearchStrategyDecision
    | ResearchAdmissionCaseOutcome
    | ResearchAdmissionReviewOutcome
    | ResearchAdmissionDecisionOutcome
)


@dataclass(frozen=True, slots=True)
class VerifiedSessionSemanticOutput:
    """Issuer-sealed link from one semantic value to settled ordinary Evidence."""

    value: SemanticOutput
    mission_bundle_digest: str
    session_id: str
    session_plan_digest: str
    context_id: str
    context_digest: str
    context_manifest_sha256: str
    attempt_id: str
    result_digest: str
    finished_at: str
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    closure_id: str
    closure_digest: str
    blob_sha256: str
    blob_byte_length: int
    evidence_read_authorization_sha256: str
    observed_project_commit: int
    observed_root_digest: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"
    strategy_effect: str = "none"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.value) not in {
            ResearchSynthesisOutcome,
            ResearchStrategyDecision,
            ResearchAdmissionCaseOutcome,
            ResearchAdmissionReviewOutcome,
            ResearchAdmissionDecisionOutcome,
        }:
            raise TypeError("verified output requires an exact semantic value type")
        if self._issuer_token is not _VERIFIED_OUTPUT_ISSUER_TOKEN:
            raise ValueError("verified Session output must be issued by its loader")
        if self.evidence_revision < 1 or self.blob_byte_length < 0:
            raise ValueError("verified Session output revisions and length are invalid")
        if self.observed_project_commit < 0:
            raise ValueError("verified Session output commit is invalid")
        for label in (
            "mission_bundle_digest",
            "session_plan_digest",
            "context_digest",
            "context_manifest_sha256",
            "result_digest",
            "evidence_payload_digest",
            "closure_digest",
            "blob_sha256",
            "evidence_read_authorization_sha256",
            "observed_root_digest",
        ):
            _require_sha256(getattr(self, label), label)
        for label in (
            "session_id",
            "context_id",
            "attempt_id",
            "evidence_id",
            "closure_id",
        ):
            _require_text(getattr(self, label), label)
        _require_timestamp(self.finished_at, "finished_at")
        if any(
            value != "none"
            for value in (
                self.canonical_effect,
                self.mathematical_effect,
                self.strategy_effect,
            )
        ):
            raise ValueError("verified Session output is proof-neutral")
        expected = _verified_output_seal(self)
        if not hmac.compare_digest(self._issuer_seal, expected):
            raise ValueError("verified Session output issuer binding is stale")

    def verify_issued(self) -> None:
        """Recheck the process-local issuer seal and all immutable bindings."""

        self.__post_init__()


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_sha256(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return value


def _require_timestamp(value: Any, label: str) -> str:
    _require_text(value, label)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include a timezone")
    return value


def _failure(
    code: str,
    location: str,
    message: str,
) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _schema_bytes(
    repo_root: Path | str,
    kind: str,
) -> tuple[Path, bytes, Mapping[str, Any]]:
    try:
        relative = _SCHEMA_PATHS[kind]
    except KeyError:
        raise MissionSemanticOutputError(
            "semantic_output_kind_unsupported",
            "semantic_output.kind",
            "is not a supported Session output kind",
        ) from None
    root = Path(repo_root).resolve()
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise MissionSemanticOutputError(
            "semantic_output_schema_invalid",
            str(path),
            "schema path escapes the exact source root",
        ) from None
    try:
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeError, TypeError, ValueError) as exc:
        raise MissionSemanticOutputError(
            "semantic_output_schema_invalid",
            str(path),
            str(exc),
        ) from exc
    return path, raw, schema


def semantic_output_contract_digest(repo_root: Path | str, kind: str) -> str:
    """Return the SHA-256 of the exact versioned output-schema bytes."""

    _path, raw, _schema = _schema_bytes(repo_root, kind)
    return hashlib.sha256(raw).hexdigest()


def semantic_output_contract(
    repo_root: Path | str,
    kind: str,
) -> SemanticOutputContract:
    """Load one exact versioned output contract for Context rendering."""

    _path, raw, schema = _schema_bytes(repo_root, kind)
    return SemanticOutputContract(
        kind=kind,
        schema_repo_path=_SCHEMA_PATHS[kind],
        schema_sha256=hashlib.sha256(raw).hexdigest(),
        schema_document=schema,
    )


def _validate_schema(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
    kind: str,
) -> OperationResult[Any] | None:
    try:
        _path, _raw, schema = _schema_bytes(repo_root, kind)
    except MissionSemanticOutputError as exc:
        return _failure(exc.code, exc.location, exc.message)
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "semantic_output_contract_invalid",
            f"semantic_output.{location}",
            message,
        )
    return None


def validate_research_synthesis_outcome(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[ResearchSynthesisOutcome]:
    """Validate one strict synthesis value without granting it Evidence status."""

    if not isinstance(document, Mapping):
        return _failure(
            "semantic_output_contract_invalid",
            "semantic_output",
            "must be an object",
        )
    failed = _validate_schema(document, repo_root=repo_root, kind=_SYNTHESIS_KIND)
    if failed is not None:
        return failed
    disposition = document["disposition"]
    candidate = document["candidate"]
    refutation = document["refutation"]
    questions = document["open_questions"]
    no_result_reason = document["no_result_reason"]
    invalid = (
        disposition == "candidate_update"
        and (candidate is None or refutation is not None or no_result_reason is not None)
    ) or (
        disposition == "refutation"
        and (refutation is None or candidate is not None or no_result_reason is not None)
    ) or (
        disposition == "open_question"
        and (
            not questions
            or candidate is not None
            or refutation is not None
            or no_result_reason is not None
        )
    ) or (
        disposition == "no_result"
        and (
            no_result_reason is None
            or candidate is not None
            or refutation is not None
        )
    )
    if invalid:
        return _failure(
            "semantic_output_disposition_invalid",
            "semantic_output.disposition",
            "does not match its candidate, refutation, question, and no-result fields",
        )
    if candidate is not None:
        revision = int(candidate["revision"])
        previous_revision = candidate["previous_revision"]
        if (revision == 1 and previous_revision is not None) or (
            revision > 1 and previous_revision != revision - 1
        ):
            return _failure(
                "semantic_output_candidate_lineage_invalid",
                "semantic_output.candidate.previous_revision",
                "must bind the immediately preceding revision, or null at revision 1",
            )
        step_ids: set[str] = set()
        for index, step in enumerate(candidate["argument_steps"]):
            step_id = str(step["step_id"])
            if step_id in step_ids:
                return _failure(
                    "semantic_output_candidate_argument_invalid",
                    f"semantic_output.candidate.argument_steps[{index}].step_id",
                    "duplicates an earlier argument step",
                )
            missing = sorted(set(step["premise_refs"]) - step_ids)
            if missing:
                return _failure(
                    "semantic_output_candidate_argument_invalid",
                    f"semantic_output.candidate.argument_steps[{index}].premise_refs",
                    "contains a forward or unresolved step reference: "
                    + ",".join(missing),
                )
            step_ids.add(step_id)
        if any(
            item["kind"] != "evidence"
            for item in candidate["component_evidence_refs"]
        ):
            return _failure(
                "semantic_output_candidate_evidence_invalid",
                "semantic_output.candidate.component_evidence_refs",
                "component Evidence references must use kind evidence",
            )
        if candidate["proposed_lifecycle"] == "ready_for_independent_review" and any(
            candidate[key] for key in ("objections", "gaps", "circularity_risks")
        ):
            return _failure(
                "semantic_output_candidate_readiness_invalid",
                "semantic_output.candidate.proposed_lifecycle",
                "cannot claim review readiness while known objections, gaps, or circularity risks remain",
            )
    value = ResearchSynthesisOutcome(
        document=document,
        digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
    )
    return OperationResult(value=value)


def validate_research_strategy_decision(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[ResearchStrategyDecision]:
    """Validate one strict Strategy value without granting transition authority."""

    if not isinstance(document, Mapping):
        return _failure(
            "semantic_output_contract_invalid",
            "semantic_output",
            "must be an object",
        )
    failed = _validate_schema(document, repo_root=repo_root, kind=_STRATEGY_KIND)
    if failed is not None:
        return failed
    capsule = document["decision_capsule"]
    selected = capsule["selected_ready_unit"]
    reason = capsule["exact_no_unit_reason"]
    if (selected is None) == (reason is None):
        return _failure(
            "semantic_output_strategy_invalid",
            "semantic_output.decision_capsule",
            "must contain exactly one selected ready unit or exact no-unit reason",
        )
    value = ResearchStrategyDecision(
        document=document,
        digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
    )
    return OperationResult(value=value)


def validate_research_admission_review_outcome(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[ResearchAdmissionReviewOutcome]:
    """Validate reviewer content before the Admission owner derives identity."""

    if not isinstance(document, Mapping):
        return _failure(
            "semantic_output_contract_invalid",
            "semantic_output",
            "must be an object",
        )
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        kind=_ADMISSION_REVIEW_KIND,
    )
    if failed is not None:
        return failed
    objections = document["blocking_objections"]
    if (document["disposition"] == "supports") == bool(objections):
        return _failure(
            "semantic_output_admission_review_invalid",
            "semantic_output.disposition",
            "support requires no blocking objection; rejection requires at least one",
        )
    evidence_keys = {
        (item["kind"], item["id"], item["revision"], item["digest_sha256"])
        for item in document["evidence_refs"]
    }
    if any(item["kind"] != "evidence" for item in document["evidence_refs"]):
        return _failure(
            "semantic_output_admission_review_invalid",
            "semantic_output.evidence_refs",
            "review Evidence references must use kind evidence",
        )
    for objection in objections:
        if any(
            (item["kind"], item["id"], item["revision"], item["digest_sha256"])
            not in evidence_keys
            for item in objection["evidence_refs"]
        ):
            return _failure(
                "semantic_output_admission_review_invalid",
                f"semantic_output.blocking_objections.{objection['objection_id']}",
                "references Evidence outside the review basis",
            )
    value = ResearchAdmissionReviewOutcome(
        document=document,
        digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
    )
    return OperationResult(value=value)


def validate_research_admission_case_outcome(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[ResearchAdmissionCaseOutcome]:
    """Validate Case content without accepting provider-selected authority bytes."""

    if not isinstance(document, Mapping):
        return _failure(
            "semantic_output_contract_invalid",
            "semantic_output",
            "must be an object",
        )
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        kind=_ADMISSION_CASE_KIND,
    )
    if failed is not None:
        return failed
    if any(item["kind"] != "evidence" for item in document["evidence_refs"]):
        return _failure(
            "semantic_output_admission_case_invalid",
            "semantic_output.evidence_refs",
            "Admission Case Evidence references must use kind evidence",
        )
    evidence_keys = {
        (item["kind"], item["id"], item["revision"], item["digest_sha256"])
        for item in document["evidence_refs"]
    }
    objection_ids = [
        str(item["objection_id"]) for item in document["preexisting_objections"]
    ]
    if len(objection_ids) != len(set(objection_ids)):
        return _failure(
            "semantic_output_admission_case_invalid",
            "semantic_output.preexisting_objections",
            "objection identities must be unique",
        )
    for objection in document["preexisting_objections"]:
        resolution_refs = objection["resolution_evidence_refs"]
        if (objection["status"] == "resolved") != bool(resolution_refs):
            return _failure(
                "semantic_output_admission_case_invalid",
                f"semantic_output.preexisting_objections.{objection['objection_id']}",
                "resolved objections require Evidence and other states carry none",
            )
        if any(
            (item["kind"], item["id"], item["revision"], item["digest_sha256"])
            not in evidence_keys
            for item in resolution_refs
        ):
            return _failure(
                "semantic_output_admission_case_invalid",
                f"semantic_output.preexisting_objections.{objection['objection_id']}",
                "resolution references Evidence outside the proposed Case basis",
            )
    value = ResearchAdmissionCaseOutcome(
        document=document,
        digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
    )
    return OperationResult(value=value)


def validate_research_admission_decision_outcome(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[ResearchAdmissionDecisionOutcome]:
    """Validate disposition content before the Admission owner issues authority."""

    if not isinstance(document, Mapping):
        return _failure(
            "semantic_output_contract_invalid",
            "semantic_output",
            "must be an object",
        )
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        kind=_ADMISSION_DECISION_KIND,
    )
    if failed is not None:
        return failed
    reviews = document["review_refs"]
    roles = [str(item["review_role"]) for item in reviews]
    identities = [str(item["review_id"]) for item in reviews]
    if (
        roles != sorted(roles)
        or len(roles) != len(set(roles))
        or len(identities) != len(set(identities))
    ):
        return _failure(
            "semantic_output_admission_decision_invalid",
            "semantic_output.review_refs",
            "must contain unique reviews in deterministic review-role order",
        )
    rejected = any(item["disposition"] == "rejects" for item in reviews)
    disposition = document["disposition"]
    if disposition == "authorize_exact_delta" and rejected:
        return _failure(
            "semantic_output_admission_decision_invalid",
            "semantic_output.disposition",
            "cannot propose authorization while a supplied review rejects",
        )
    if disposition == "reject" and not rejected:
        return _failure(
            "semantic_output_admission_decision_invalid",
            "semantic_output.disposition",
            "rejection requires at least one rejecting review",
        )
    value = ResearchAdmissionDecisionOutcome(
        document=document,
        digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
    )
    return OperationResult(value=value)


def _record(
    bundle: MissionBundle,
    collection: str,
    identity_key: str,
    identity: str,
) -> Mapping[str, Any]:
    matches = [
        item
        for item in bundle.document[collection]
        if item[identity_key] == identity
    ]
    if len(matches) != 1:
        raise MissionSemanticOutputError(
            "semantic_output_mission_binding_invalid",
            f"mission_bundle.{collection}",
            f"does not contain exactly one {identity}",
        )
    return matches[0]


def _expected_kind(
    session: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> str:
    matches = [
        kind
        for kind in _SCHEMA_PATHS
        if semantic_output_contract_digest(repo_root, kind)
        == session["output_contract_sha256"]
    ]
    if len(matches) != 1:
        raise MissionSemanticOutputError(
            "semantic_output_contract_mismatch",
            "mission_session.output_contract_sha256",
            "does not identify exactly one registered semantic-output contract",
        )
    kind = matches[0]
    function = str(session["session_function"])
    permitted = (
        function == "strategy_work"
        if kind == _STRATEGY_KIND
        else function == "admission_case"
        if kind == _ADMISSION_CASE_KIND
        else function == "admission_review"
        if kind == _ADMISSION_REVIEW_KIND
        else function == "admission_decision"
        if kind == _ADMISSION_DECISION_KIND
        else function
        not in {
            "strategy_work",
            "admission_case",
            "admission_review",
            "admission_decision",
        }
    )
    if not permitted:
        raise MissionSemanticOutputError(
            "semantic_output_contract_mismatch",
            "mission_session.session_function",
            "is incompatible with the selected semantic-output contract",
        )
    return kind


def _validate_against_session(
    value: SemanticOutput,
    *,
    repo_root: Path | str,
    mission_bundle: MissionBundle,
    session: Mapping[str, Any],
    intent: ResearchSessionExecutionIntent,
) -> None:
    document = value.document
    expected_kind = _expected_kind(session, repo_root=repo_root)
    expected_contract = semantic_output_contract_digest(repo_root, expected_kind)
    comparisons = {
        "kind": expected_kind,
        "project_id": intent.document["project_id"],
        "mission_id": intent.document["mission_id"],
        "mission_revision": intent.document["mission_revision"],
        "session_id": intent.document["session_id"],
        "session_revision": intent.document["session_revision"],
        "context_id": intent.document["context_id"],
        "context_revision": intent.document["context_revision"],
        "output_contract_sha256": expected_contract,
    }
    for key, expected in comparisons.items():
        if document[key] != expected:
            raise MissionSemanticOutputError(
                "semantic_output_session_binding_invalid",
                f"semantic_output.{key}",
                "does not bind the exact dispatched Mission Session",
            )
    if intent.document["output_contract_sha256"] != expected_contract:
        raise MissionSemanticOutputError(
            "semantic_output_contract_mismatch",
            "execution_intent.output_contract_sha256",
            "does not bind the exact versioned semantic-output schema bytes",
        )
    if type(value) is ResearchSynthesisOutcome and document["candidate"] is not None:
        candidate = document["candidate"]
        if intent.document["branch_id"] is None:
            raise MissionSemanticOutputError(
                "semantic_output_candidate_binding_invalid",
                "semantic_output.candidate",
                "mission_support output cannot author a Branch-owned Candidate",
            )
        if candidate["branch_id"] != intent.document["branch_id"]:
            raise MissionSemanticOutputError(
                "semantic_output_candidate_binding_invalid",
                "semantic_output.candidate.branch_id",
                "does not bind the exact producing Branch",
            )
        revision = int(candidate["revision"])
        preceding = {
            (item["candidate_id"], int(item["revision"]))
            for item in intent.document["candidate_revisions"]
        }
        if revision > 1 and (
            candidate["candidate_id"], revision - 1
        ) not in preceding:
            raise MissionSemanticOutputError(
                "semantic_output_candidate_binding_invalid",
                "semantic_output.candidate.previous_revision",
                "does not revise an exact Candidate input to this Session",
            )
    if type(value) is ResearchStrategyDecision:
        if intent.document.get("schema_version") in {4, 5}:
            branch_inputs = [
                item
                for item in intent.document["input_references"]
                if item["kind"] == "branch"
            ]
            if len(branch_inputs) != 1:
                raise MissionSemanticOutputError(
                    "semantic_output_strategy_binding_invalid",
                    "execution_intent.input_references",
                    "strategy_work requires exactly one frozen Branch input",
                )
            branch_input = branch_inputs[0]
            branch = _record(
                mission_bundle,
                "branches",
                "branch_id",
                str(branch_input["identity"]),
            )
            if branch["revision"] != branch_input["revision"]:
                raise MissionSemanticOutputError(
                    "semantic_output_strategy_binding_invalid",
                    "execution_intent.input_references",
                    "strategy_work Branch input is stale",
                )
            strategy = _record(
                mission_bundle,
                "strategies",
                "strategy_id",
                str(branch["current_strategy_id"]),
            )
            expected_strategy = {
                "target_branch_id": branch["branch_id"],
                "target_branch_revision": branch["revision"],
                "target_strategy_id": strategy["strategy_id"],
                "target_strategy_revision": strategy["revision"],
            }
        else:
            expected_strategy = {
                "target_branch_id": intent.document["branch_id"],
                "target_branch_revision": intent.document["branch_revision"],
                "target_strategy_id": intent.document["strategy_id"],
                "target_strategy_revision": intent.document["strategy_revision"],
            }
        strategy_comparisons = {
            **expected_strategy,
        }
        for key, expected in strategy_comparisons.items():
            if document[key] != expected:
                raise MissionSemanticOutputError(
                    "semantic_output_strategy_binding_invalid",
                    f"semantic_output.{key}",
                    "does not bind the exact current Branch and Strategy heads",
                )


def _verified_output_material(value: VerifiedSessionSemanticOutput) -> Mapping[str, Any]:
    return {
        "value_type": type(value.value).__name__,
        "value_document": deep_thaw(value.value.document),
        "value_digest": value.value.digest_sha256,
        "mission_bundle_digest": value.mission_bundle_digest,
        "session_id": value.session_id,
        "session_plan_digest": value.session_plan_digest,
        "context_id": value.context_id,
        "context_digest": value.context_digest,
        "context_manifest_sha256": value.context_manifest_sha256,
        "attempt_id": value.attempt_id,
        "result_digest": value.result_digest,
        "finished_at": value.finished_at,
        "evidence_id": value.evidence_id,
        "evidence_revision": value.evidence_revision,
        "evidence_payload_digest": value.evidence_payload_digest,
        "closure_id": value.closure_id,
        "closure_digest": value.closure_digest,
        "blob_sha256": value.blob_sha256,
        "blob_byte_length": value.blob_byte_length,
        "evidence_read_authorization_sha256": (
            value.evidence_read_authorization_sha256
        ),
        "observed_project_commit": value.observed_project_commit,
        "observed_root_digest": value.observed_root_digest,
        "canonical_effect": value.canonical_effect,
        "mathematical_effect": value.mathematical_effect,
        "strategy_effect": value.strategy_effect,
    }


def _verified_output_seal(value: VerifiedSessionSemanticOutput) -> str:
    return hmac.new(
        _VERIFIED_OUTPUT_ISSUER_SECRET,
        canonical_json_bytes(_verified_output_material(value)),
        hashlib.sha256,
    ).hexdigest()


def load_verified_session_semantic_output(
    *,
    store: WorkspaceStore,
    cas: EvidenceCAS,
    mission_bundle: MissionBundle,
    session_id: str,
    repo_root: Path | str,
    actor: str = "mission-semantic-output",
) -> VerifiedSessionSemanticOutput:
    """Load one exact settled ``final_message`` as proof-neutral research input."""

    if type(store) is not WorkspaceStore or type(cas) is not EvidenceCAS:
        raise TypeError("exact WorkspaceStore and EvidenceCAS values are required")
    if cas.root != store.paths.root:
        raise MissionSemanticOutputError(
            "semantic_output_store_binding_invalid",
            "cas.root",
            "does not equal the owning WorkspaceStore root",
        )
    if type(mission_bundle) is not MissionBundle:
        raise TypeError("exact MissionBundle is required")
    _require_text(session_id, "session_id")
    _require_text(actor, "actor")
    current_bundle = store.read_mission_runtime_snapshot().mission_bundle
    if (
        mission_bundle.digest_sha256 != current_bundle.digest_sha256
        or canonical_json_bytes(mission_bundle.document)
        != canonical_json_bytes(current_bundle.document)
    ):
        raise MissionSemanticOutputError(
            "semantic_output_mission_binding_stale",
            "mission_bundle",
            "caller Mission is not the exact current WorkspaceStore Mission",
        )
    session = _record(current_bundle, "sessions", "session_id", session_id)
    missions = [
        item
        for item in current_bundle.document["missions"]
        if item["mission_id"] == session["mission_id"]
    ]
    if (
        len(missions) != 1
        or missions[0]["lifecycle"] != "active"
        or not missions[0]["effective"]
        or session["lifecycle"] != "active"
        or session["semantic_outcome_binding"] is not None
    ):
        raise MissionSemanticOutputError(
            "semantic_output_session_stale",
            "mission_bundle.sessions",
            "semantic output requires the current active Mission and one active, unbound source Session",
        )
    snapshot = store.read_mission_attempt_snapshot(session_id=session_id)
    if (
        snapshot.intent is None
        or snapshot.prepared_binding is None
        or snapshot.attempt_reference is None
        or snapshot.evidence_binding is None
        or snapshot.settlement is None
    ):
        raise MissionSemanticOutputError(
            "semantic_output_session_unsettled",
            "mission_attempt_snapshot",
            "requires the complete settled Session/Attempt/Evidence chain",
        )
    intent_result = validate_session_execution_intent(
        deep_thaw(snapshot.intent["envelope"]),
        repo_root=repo_root,
    )
    if not intent_result.ok or intent_result.value is None:
        assert intent_result.failure is not None
        raise MissionSemanticOutputError(
            intent_result.failure.code,
            intent_result.failure.location,
            intent_result.failure.message,
        )
    intent = intent_result.value
    scoped = validate_frozen_intent_binding(intent, mission_bundle)
    if not scoped.ok:
        assert scoped.failure is not None
        raise MissionSemanticOutputError(
            scoped.failure.code,
            scoped.failure.location,
            scoped.failure.message,
        )
    binding = snapshot.evidence_binding
    receipts = [
        item
        for item in snapshot.result_receipts
        if item["receipt_id"] == binding["result_receipt_id"]
        and item["envelope_digest"] == binding["result_digest"]
    ]
    if len(receipts) != 1:
        raise MissionSemanticOutputError(
            "semantic_output_result_binding_invalid",
            "mission_attempt_snapshot.result_receipts",
            "does not contain one Evidence-bound result envelope",
        )
    result_document = deep_thaw(receipts[0]["envelope"])
    validation_arguments = {
        "repo_root": repo_root,
        "intent": intent,
    }
    if result_document.get("termination_observation_contract") == (
        "wc.research_attempt_termination_observation.v2"
    ):
        if snapshot.persisted_result is None:
            raise MissionSemanticOutputError(
                "semantic_output_result_binding_invalid",
                "mission_attempt_snapshot.persisted_result",
                "current semantic output requires exact Store-owned result readback",
            )
        validation_arguments["_persisted_result_record"] = (
            snapshot.persisted_result
        )
    result_validation = validate_attempt_result_envelope(
        result_document,
        **validation_arguments,
    )
    if not result_validation.ok or result_validation.value is None:
        assert result_validation.failure is not None
        raise MissionSemanticOutputError(
            result_validation.failure.code,
            result_validation.failure.location,
            result_validation.failure.message,
        )
    result = result_validation.value
    if (
        result.document["lifecycle"] != "succeeded"
        or result.document["late"]
        or result.document["unknown_effect"]
        or result.document["settlement_state"] != "eligible"
    ):
        raise MissionSemanticOutputError(
            "semantic_output_result_ineligible",
            "attempt_result.lifecycle",
            "only an on-time known successful Attempt can supply semantic output",
        )
    is_current_result = result.document.get(
        "termination_observation_contract"
    ) == "wc.research_attempt_termination_observation.v2"
    if is_current_result:
        disposition = (
            snapshot.dispositions[-1] if snapshot.dispositions else None
        )
        settlement = snapshot.settlement
        if (
            snapshot.persisted_result is None
            or disposition is None
            or settlement is None
            or settlement["settlement_contract_version"] != 7
            or settlement["session_id"] != session_id
            or settlement["final_attempt_id"] != result.document["attempt_id"]
            or settlement["evidence_binding_id"] != binding["binding_id"]
            or disposition["attempt_id"] != result.document["attempt_id"]
            or disposition["result_digest"] != result.digest_sha256
            or disposition["action"] != "semantic_pending"
            or result.document["attempt_id"] not in session["attempt_refs"]
        ):
            raise MissionSemanticOutputError(
                "semantic_output_session_unsettled",
                "mission_attempt_snapshot.settlement",
                "current semantic output requires exact Store-owned settlement and semantic-pending disposition",
            )
    else:
        exact_settlements = [
            item
            for item in current_bundle.document["settlements"]
            if item["session_id"] == session_id
            and item["attempt_id"] == result.document["attempt_id"]
            and item["result_envelope_sha256"] == result.digest_sha256
            and item["outcome"] == "succeeded"
        ]
        if (
            len(exact_settlements) != 1
            or result.document["attempt_id"] not in session["attempt_refs"]
        ):
            raise MissionSemanticOutputError(
                "semantic_output_session_unsettled",
                "mission_bundle.settlements",
                "semantic output requires one exact successful Mission settlement",
            )
    artifacts = list(result.document["sealed_artifacts"])
    selected = [
        (index, item)
        for index, item in enumerate(artifacts)
        if item["name"] == "final_message"
    ]
    if len(selected) != 1:
        raise MissionSemanticOutputError(
            "semantic_output_artifact_invalid",
            "attempt_result.sealed_artifacts",
            "must contain exactly one Workstation-sealed final_message",
        )
    artifact_index, artifact = selected[0]
    authorization = {
        "actor_id": actor,
        "capabilities": ["evidence.read"],
        "scope": {
            "purpose": "mission_semantic_output_ingestion",
            "project_id": snapshot.project_id,
            "mission_id": intent.document["mission_id"],
            "session_id": session_id,
            "authorization_id": intent.document["authorization_id"],
            "authorization_digest": intent.document["authorization_digest"],
            "result_digest": result.digest_sha256,
        },
    }
    role = f"sealed_output.{artifact_index}.final_message"
    handle = store.issue_evidence_read_handle(
        cas=cas,
        closure_id=str(binding["closure_id"]),
        evidence_id=str(binding["evidence_id"]),
        evidence_revision=int(binding["evidence_revision"]),
        role=role,
        ordinal=artifact_index + 1,
        authorization=authorization,
    )
    raw = cas.read_bytes(handle, store=store, authorization=authorization)
    if (
        len(raw) != int(artifact["size_bytes"])
        or hashlib.sha256(raw).hexdigest() != artifact["sha256"]
        or handle.blob_sha256 != artifact["sha256"]
    ):
        raise MissionSemanticOutputError(
            "semantic_output_artifact_binding_changed",
            "semantic_output.final_message",
            "CAS bytes differ from the exact Workstation-sealed artifact",
        )
    try:
        document = loads_strict_json_object(raw)
    except (UnicodeError, TypeError, ValueError) as exc:
        raise MissionSemanticOutputError(
            "semantic_output_json_invalid",
            "semantic_output.final_message",
            str(exc),
        ) from exc
    expected_kind = _expected_kind(session, repo_root=repo_root)
    if expected_kind == _STRATEGY_KIND:
        validated = validate_research_strategy_decision(
            document,
            repo_root=repo_root,
        )
    elif expected_kind == _ADMISSION_CASE_KIND:
        validated = validate_research_admission_case_outcome(
            document,
            repo_root=repo_root,
        )
    elif expected_kind == _ADMISSION_REVIEW_KIND:
        validated = validate_research_admission_review_outcome(
            document,
            repo_root=repo_root,
        )
    elif expected_kind == _ADMISSION_DECISION_KIND:
        validated = validate_research_admission_decision_outcome(
            document,
            repo_root=repo_root,
        )
    else:
        validated = validate_research_synthesis_outcome(
            document,
            repo_root=repo_root,
        )
    if not validated.ok or validated.value is None:
        assert validated.failure is not None
        raise MissionSemanticOutputError(
            validated.failure.code,
            validated.failure.location,
            validated.failure.message,
        )
    value = validated.value
    _validate_against_session(
        value,
        repo_root=repo_root,
        mission_bundle=mission_bundle,
        session=session,
        intent=intent,
    )
    draft = object.__new__(VerifiedSessionSemanticOutput)
    values = {
        "value": value,
        "mission_bundle_digest": mission_bundle.digest_sha256,
        "session_id": session_id,
        "session_plan_digest": session_plan_digest(session),
        "context_id": str(intent.document["context_id"]),
        "context_digest": str(intent.document["context_digest"]),
        "context_manifest_sha256": str(session["context_manifest_sha256"]),
        "attempt_id": str(result.document["attempt_id"]),
        "result_digest": result.digest_sha256,
        "finished_at": str(result.document["finished_at"]),
        "evidence_id": str(binding["evidence_id"]),
        "evidence_revision": int(binding["evidence_revision"]),
        "evidence_payload_digest": str(binding["evidence_payload_digest"]),
        "closure_id": str(binding["closure_id"]),
        "closure_digest": str(binding["closure_digest"]),
        "blob_sha256": str(artifact["sha256"]),
        "blob_byte_length": int(artifact["size_bytes"]),
        "evidence_read_authorization_sha256": handle.authorization_sha256,
        "observed_project_commit": handle.project_commit,
        "observed_root_digest": handle.project_root_digest,
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
        "_issuer_token": _VERIFIED_OUTPUT_ISSUER_TOKEN,
    }
    for key, item in values.items():
        object.__setattr__(draft, key, item)
    object.__setattr__(draft, "_issuer_seal", _verified_output_seal(draft))
    draft.__post_init__()
    return draft
