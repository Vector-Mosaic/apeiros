"""Issuer-bound, non-authoritative semantic Candidate revisions.

Provider JSON may propose mathematical content, but it cannot assert author or
Evidence authority.  The sole constructor in this module accepts an exact
``VerifiedSessionSemanticOutput`` and derives every producer, Context, result,
Evidence, and closure binding from that issuer-sealed value.  Candidate
issuance never changes canonical mathematics or decides whether a statement is
true.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_semantic_output import (
    ResearchSynthesisOutcome,
    VerifiedSessionSemanticOutput,
)
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations


CANDIDATE_CONTRACT_VERSION = 1
CANDIDATE_REVISION_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "candidate_revision.v1.schema.json"
)

_RH_DIRECT_ASSERTION_RE = re.compile(
    r"(?:\b(?:prove[sd]?|disprove[sd]?|refute[sd]?|resolve[sd]?|"
    r"establish(?:es|ed)?)\b.{0,80}\b(?:rh|riemann hypothesis)\b)"
    r"|(?:\b(?:rh|riemann hypothesis)\b.{0,80}\b(?:holds|is (?:true|false|"
    r"valid)|has been (?:proved|disproved|refuted|resolved|established))\b)"
)
_RH_COMPLETE_SCOPE_RE = re.compile(
    r"\b(?:complete|full|global|unconditional)\b.{0,80}"
    r"\b(?:proof|disproof|resolution|theorem|rh|riemann hypothesis)\b"
    r"|\b(?:proof|disproof|resolution|theorem|rh|riemann hypothesis)\b"
    r".{0,80}\b(?:complete|full|global|unconditional)\b"
)

_CANDIDATE_ISSUER_TOKEN = object()
_CANDIDATE_ISSUER_SECRET = os.urandom(32)


@dataclass(frozen=True, slots=True)
class CandidateRevision:
    """One issuer-sealed, deeply immutable, candidate-only revision."""

    document: Mapping[str, Any]
    digest_sha256: str
    _source_bindings: tuple[str, ...] = field(default=(), repr=False, compare=False)
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(self, "_source_bindings", tuple(self._source_bindings))
        if self._issuer_token is not _CANDIDATE_ISSUER_TOKEN:
            raise ValueError(
                "CandidateRevision values are issued only from verified Session output"
            )
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Candidate revision digest does not match its document")
        if not hmac.compare_digest(self._issuer_seal, _candidate_seal(self)):
            raise ValueError("Candidate revision issuer seal is stale or invalid")

    def verify_issued(self) -> bool:
        """Recheck the process-local issuer seal and immutable source bindings."""

        try:
            return (
                self._issuer_token is _CANDIDATE_ISSUER_TOKEN
                and self.digest_sha256
                == _sha256(canonical_json_bytes(self.document))
                and hmac.compare_digest(self._issuer_seal, _candidate_seal(self))
            )
        except (TypeError, ValueError):
            return False

    def to_reference(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "candidate_id": self.document["candidate_id"],
                "revision": self.document["revision"],
                "digest_sha256": self.digest_sha256,
            }
        )


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _default_repo_root() -> Path:
    """Resolve the exact source checkout that owns the contract schema."""

    return Path(__file__).resolve().parents[5]


def _schema(
    repo_root: Path | str | None,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    root = (
        _default_repo_root()
        if repo_root is None
        else Path(repo_root).resolve()
    )
    path = (root / CANDIDATE_REVISION_SCHEMA_REPO_PATH).resolve()
    try:
        path.relative_to(root)
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, None, _failure(
            "candidate_contract_schema_invalid", str(path), str(exc)
        )
    return schema, _sha256(raw), None


def candidate_schema_digest(repo_root: Path | str | None = None) -> str:
    """Return the digest of the exact Candidate schema bytes."""

    _, digest, failed = _schema(repo_root)
    if failed is not None or digest is None:
        assert failed is not None and failed.failure is not None
        raise ValueError(failed.failure.message)
    return digest


def _timestamp(value: object, location: str) -> OperationResult[Any] | None:
    if not isinstance(value, str) or not value:
        return _failure(
            "candidate_contract_invalid",
            location,
            "must be a timezone-aware ISO-8601 timestamp",
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return _failure(
            "candidate_contract_invalid",
            location,
            "must be a timezone-aware ISO-8601 timestamp",
        )
    return None


def _reference_key(reference: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        reference["kind"],
        reference["id"],
        reference["revision"],
        reference["digest_sha256"],
    )


def _reference_identity(reference: Mapping[str, Any]) -> tuple[Any, ...]:
    return reference["kind"], reference["id"], reference["revision"]


def candidate_requires_a1(document: Mapping[str, Any]) -> bool:
    """Conservatively classify a purported complete RH Candidate.

    ``full_rh_case`` begins as provider-proposed data.  It is therefore only
    one positive signal and can never turn the gate off.  The issuer and the
    persistence boundary independently reclassify the exact statement and
    claimed scope so a false provider label cannot bypass preservation-first
    A1 handling.
    """

    if document.get("full_rh_case") is True:
        return True
    statement = document.get("exact_statement")
    claimed_scope = document.get("claimed_scope")
    if not isinstance(statement, str) or not isinstance(claimed_scope, str):
        return False
    statement_text = " ".join(statement.casefold().split())
    scope_text = " ".join(claimed_scope.casefold().split())
    combined = f"{statement_text} {scope_text}"
    names_rh = "riemann hypothesis" in combined or re.search(
        r"\brh\b", combined
    ) is not None
    bare_statement = re.sub(r"[^a-z0-9 ]", "", statement_text).strip()
    if bare_statement in {"riemann hypothesis", "the riemann hypothesis", "rh"}:
        return True
    if names_rh and (
        _RH_DIRECT_ASSERTION_RE.search(combined) is not None
        or _RH_COMPLETE_SCOPE_RE.search(scope_text) is not None
    ):
        return True
    quantifies_all_nontrivial_zeros = re.search(
        r"\b(?:all|every)\b.{0,80}\bnontrivial zero(?:s)?\b",
        combined,
    ) is not None
    asserts_critical_line = "critical line" in combined or re.search(
        r"\breal part (?:is |equals |equal to )?(?:one half|1\s*/\s*2)\b",
        combined,
    ) is not None
    return quantifies_all_nontrivial_zeros and asserts_critical_line


def validate_candidate_revision(
    document: Mapping[str, Any], *, repo_root: Path | str | None = None
) -> OperationResult[Mapping[str, Any]]:
    """Validate Candidate bytes without granting issuer or Admission authority."""

    if not isinstance(document, Mapping):
        return _failure(
            "candidate_contract_invalid", "candidate_revision", "must be an object"
        )
    schema, schema_digest, failed = _schema(repo_root)
    if failed is not None or schema is None or schema_digest is None:
        return failed or _failure(
            "candidate_contract_schema_invalid",
            "candidate_revision",
            "schema could not be loaded",
        )
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "candidate_contract_invalid",
            f"candidate_revision.{location}",
            message,
        )
    if document["contract_schema_sha256"] != schema_digest:
        return _failure(
            "candidate_contract_schema_stale",
            "candidate_revision.contract_schema_sha256",
            "does not bind the current Candidate schema bytes",
        )
    revision = int(document["revision"])
    previous_revision = document["previous_revision"]
    if (revision == 1 and previous_revision is not None) or (
        revision > 1 and previous_revision != revision - 1
    ):
        return _failure(
            "candidate_revision_lineage_invalid",
            "candidate_revision.previous_revision",
            "must bind the immediately preceding revision, or null at revision 1",
        )
    author = document["author"]
    if (
        author["session_id"] != document["producing_session_id"]
        or author["attempt_id"] != document["producing_attempt_id"]
        or author["evidence_closure_digest"]
        != document["evidence_closure"]["closure_digest"]
    ):
        return _failure(
            "candidate_author_binding_invalid",
            "candidate_revision.author",
            "author Session, Attempt, and Evidence closure must equal producer bindings",
        )
    timestamp_failure = _timestamp(
        document["created_at"], "candidate_revision.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure

    dependencies = list(document["dependencies"])
    evidence_refs = list(document["component_evidence_refs"])
    for location, references in (
        ("dependencies", dependencies),
        ("component_evidence_refs", evidence_refs),
    ):
        identities = [_reference_identity(item) for item in references]
        if len(identities) != len(set(identities)):
            return _failure(
                "candidate_reference_collision",
                f"candidate_revision.{location}",
                "one versioned identity is bound to more than one digest",
            )
    evidence_keys = {_reference_key(item) for item in evidence_refs}
    if any(item["kind"] != "evidence" for item in evidence_refs):
        return _failure(
            "candidate_evidence_binding_invalid",
            "candidate_revision.component_evidence_refs",
            "component Evidence references must use kind evidence",
        )

    preceding_steps: set[str] = set()
    for index, step in enumerate(document["argument_steps"]):
        step_id = str(step["step_id"])
        if step_id in preceding_steps:
            return _failure(
                "candidate_argument_invalid",
                f"candidate_revision.argument_steps[{index}].step_id",
                "duplicates an earlier argument step",
            )
        missing = sorted(set(step["premise_refs"]) - preceding_steps)
        if missing:
            return _failure(
                "candidate_argument_invalid",
                f"candidate_revision.argument_steps[{index}].premise_refs",
                "contains a forward or unresolved step reference: "
                + ",".join(missing),
            )
        for reference in step["evidence_refs"]:
            if reference["kind"] != "evidence" or _reference_key(reference) not in evidence_keys:
                return _failure(
                    "candidate_argument_evidence_invalid",
                    f"candidate_revision.argument_steps[{index}].evidence_refs",
                    "must reference exact component Evidence",
                )
        preceding_steps.add(step_id)

    if document["lifecycle"] == "ready_for_independent_review" and any(
        document[key] for key in ("objections", "gaps", "circularity_risks")
    ):
        return _failure(
            "candidate_readiness_invalid",
            "candidate_revision.lifecycle",
            "cannot claim review readiness while known objections, gaps, or circularity risks remain",
        )
    if document["full_rh_case"] is False and candidate_requires_a1(document):
        return _failure(
            "candidate_a1_classification_invalid",
            "candidate_revision.full_rh_case",
            "provider false cannot override issuer-derived RH-completion classification",
        )
    return OperationResult(value=deep_freeze(deep_thaw(document)))


def _candidate_seal(candidate: CandidateRevision) -> str:
    material = {
        "document": deep_thaw(candidate.document),
        "digest_sha256": candidate.digest_sha256,
        "source_bindings": list(candidate._source_bindings),
    }
    return hmac.new(
        _CANDIDATE_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def issue_candidate_revision_from_verified_output(
    verified_output: VerifiedSessionSemanticOutput,
    *,
    repo_root: Path | str,
) -> OperationResult[CandidateRevision]:
    """Issue one Candidate from exact settled synthesis and ordinary Evidence."""

    if type(verified_output) is not VerifiedSessionSemanticOutput:
        return _failure(
            "candidate_verified_output_invalid",
            "verified_output",
            "requires the exact VerifiedSessionSemanticOutput type",
        )
    try:
        verified_output.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "candidate_verified_output_invalid",
            "verified_output",
            str(exc),
        )
    if type(verified_output.value) is not ResearchSynthesisOutcome:
        return _failure(
            "candidate_verified_output_invalid",
            "verified_output.value",
            "Candidate issuance requires a verified research synthesis outcome",
        )
    output_document = verified_output.value.document
    proposal = output_document["candidate"]
    if output_document["disposition"] != "candidate_update" or not isinstance(
        proposal, Mapping
    ):
        return _failure(
            "candidate_verified_output_invalid",
            "verified_output.value.disposition",
            "requires one exact candidate_update proposal",
        )
    if output_document["session_id"] != verified_output.session_id:
        return _failure(
            "candidate_verified_output_invalid",
            "verified_output.value",
            "Session identity does not match the issuer-sealed output",
        )
    timestamp_failure = _timestamp(
        verified_output.finished_at, "candidate_revision.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure
    _, schema_digest, failed = _schema(repo_root)
    if failed is not None or schema_digest is None:
        return failed or _failure(
            "candidate_contract_schema_invalid",
            "candidate_revision",
            "schema could not be loaded",
        )

    output_evidence_ref = {
        "kind": "evidence",
        "id": verified_output.evidence_id,
        "revision": verified_output.evidence_revision,
        "digest_sha256": verified_output.evidence_payload_digest,
    }
    component_evidence_refs = [
        deep_thaw(item) for item in proposal["component_evidence_refs"]
    ]
    if _reference_key(output_evidence_ref) not in {
        _reference_key(item) for item in component_evidence_refs
    }:
        component_evidence_refs.append(output_evidence_ref)

    document = {
        "schema_version": CANDIDATE_CONTRACT_VERSION,
        "kind": "candidate_revision",
        "contract_schema_sha256": schema_digest,
        "candidate_id": proposal["candidate_id"],
        "revision": proposal["revision"],
        "previous_revision": proposal["previous_revision"],
        "branch_id": proposal["branch_id"],
        "producing_session_id": verified_output.session_id,
        "producing_attempt_id": verified_output.attempt_id,
        "author": {
            "principal_id": f"principal.attempt.{verified_output.attempt_id}",
            "role": "candidate_author",
            "mission_id": output_document["mission_id"],
            "mission_bundle_digest": verified_output.mission_bundle_digest,
            "session_id": verified_output.session_id,
            "session_plan_digest": verified_output.session_plan_digest,
            "attempt_id": verified_output.attempt_id,
            "result_digest": verified_output.result_digest,
            "context_digest": verified_output.context_digest,
            "context_manifest_sha256": verified_output.context_manifest_sha256,
            "evidence_closure_digest": verified_output.closure_digest,
        },
        "lifecycle": proposal["proposed_lifecycle"],
        "exact_statement": proposal["exact_statement"],
        "claimed_scope": proposal["claimed_scope"],
        "domain": proposal["domain"],
        "objects": deep_thaw(proposal["objects"]),
        "hypotheses": deep_thaw(proposal["hypotheses"]),
        "normalizations": deep_thaw(proposal["normalizations"]),
        "argument_steps": deep_thaw(proposal["argument_steps"]),
        "dependencies": deep_thaw(proposal["dependencies"]),
        "component_evidence_refs": component_evidence_refs,
        "objections": deep_thaw(proposal["objections"]),
        "gaps": deep_thaw(proposal["gaps"]),
        "circularity_risks": deep_thaw(proposal["circularity_risks"]),
        "smallest_falsifier": proposal["smallest_falsifier"],
        "genealogy": deep_thaw(proposal["genealogy"]),
        "non_inferences": deep_thaw(proposal["non_inferences"]),
        "full_rh_case": candidate_requires_a1(proposal),
        "evidence_closure": {
            "closure_id": verified_output.closure_id,
            "closure_digest": verified_output.closure_digest,
        },
        "created_at": verified_output.finished_at,
        "authority_class": "candidate_only",
        "canonical_effect": "none",
        "admission_state": "not_admitted",
    }
    validated = validate_candidate_revision(document, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        return OperationResult(value=None, failure=validated.failure)
    frozen = deep_thaw(validated.value)
    digest = _sha256(canonical_json_bytes(frozen))
    source_bindings = (
        verified_output.value.digest_sha256,
        verified_output.mission_bundle_digest,
        verified_output.session_plan_digest,
        verified_output.result_digest,
        verified_output.finished_at,
        verified_output.context_digest,
        verified_output.context_manifest_sha256,
        verified_output.evidence_payload_digest,
        verified_output.closure_digest,
    )
    draft = object.__new__(CandidateRevision)
    object.__setattr__(draft, "document", deep_freeze(frozen))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_source_bindings", source_bindings)
    object.__setattr__(draft, "_issuer_token", _CANDIDATE_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    candidate = CandidateRevision(
        document=frozen,
        digest_sha256=digest,
        _source_bindings=source_bindings,
        _issuer_token=_CANDIDATE_ISSUER_TOKEN,
        _issuer_seal=_candidate_seal(draft),
    )
    return OperationResult(value=candidate)


def _reissue_candidate_revision_from_store(
    binding: object,
    *,
    repo_root: Path | str | None = None,
) -> CandidateRevision:
    """Reissue one exact durable Candidate through the Store-owned binding.

    The caller cannot supply Candidate bytes or provenance separately.  This
    package-private seam accepts only the exact, process-issued Store binding,
    reconstructs every Candidate-owned producer field, and then applies a new
    process-local issuer seal.  It does not change Candidate, Evidence, A1, or
    canonical mathematical state.
    """

    # Delayed import avoids making Candidate issuance depend on Store module
    # initialization while still requiring the one exact Store-owned type.
    from .workspace_store import CandidateRevisionStoreBinding

    if type(binding) is not CandidateRevisionStoreBinding:
        raise ValueError(
            "Candidate reissue requires the exact CandidateRevisionStoreBinding type"
        )
    try:
        binding.verify_issued()
    except (TypeError, ValueError) as exc:
        raise ValueError("Candidate Store binding issuer seal is invalid") from exc

    document = deep_thaw(binding.candidate_document)
    validated = validate_candidate_revision(document, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        message = (
            validated.failure.message
            if validated.failure is not None
            else "Candidate document failed current-schema validation"
        )
        raise ValueError(message)
    document = deep_thaw(validated.value)
    digest = _sha256(canonical_json_bytes(document))
    author = document["author"]
    evidence_closure = document["evidence_closure"]
    evidence_reference = {
        "kind": "evidence",
        "id": binding.evidence_id,
        "revision": binding.evidence_revision,
        "digest_sha256": binding.evidence_payload_digest,
    }
    if (
        binding.candidate_id != document["candidate_id"]
        or binding.candidate_revision != document["revision"]
        or binding.candidate_digest != digest
        or document["producing_session_id"] != binding.producer_session_id
        or document["producing_attempt_id"] != binding.attempt_id
        or document["created_at"] != binding.finished_at
        or author["session_id"] != binding.producer_session_id
        or author["session_plan_digest"] != binding.session_plan_digest
        or author["attempt_id"] != binding.attempt_id
        or author["result_digest"] != binding.result_digest
        or author["context_digest"] != binding.context_digest
        or author["context_manifest_sha256"]
        != binding.context_manifest_sha256
        or author["evidence_closure_digest"] != binding.closure_digest
        or evidence_closure["closure_id"] != binding.closure_id
        or evidence_closure["closure_digest"] != binding.closure_digest
        or evidence_reference not in document["component_evidence_refs"]
        or binding.canonical_effect != "none"
        or binding.mathematical_effect != "none"
    ):
        raise ValueError(
            "Candidate Store binding does not reconstruct the exact Candidate producer chain"
        )

    source_bindings = (
        "workspace_store_reissue.v1",
        binding.digest_sha256,
        digest,
        binding.producer_session_id,
        binding.session_plan_digest,
        binding.attempt_id,
        binding.result_digest,
        binding.finished_at,
        binding.context_digest,
        binding.context_manifest_sha256,
        binding.evidence_id,
        str(binding.evidence_revision),
        binding.evidence_payload_digest,
        binding.closure_id,
        binding.closure_digest,
    )
    draft = object.__new__(CandidateRevision)
    object.__setattr__(draft, "document", deep_freeze(document))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_source_bindings", source_bindings)
    object.__setattr__(draft, "_issuer_token", _CANDIDATE_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    return CandidateRevision(
        document=document,
        digest_sha256=digest,
        _source_bindings=source_bindings,
        _issuer_token=_CANDIDATE_ISSUER_TOKEN,
        _issuer_seal=_candidate_seal(draft),
    )


def verify_candidate_revision(
    candidate: CandidateRevision, *, repo_root: Path | str | None = None
) -> bool:
    """Revalidate issuer authority and current-schema Candidate bytes."""

    if type(candidate) is not CandidateRevision or not candidate.verify_issued():
        return False
    validated = validate_candidate_revision(
        deep_thaw(candidate.document), repo_root=repo_root
    )
    return bool(
        validated.ok
        and validated.value is not None
        and _sha256(canonical_json_bytes(validated.value))
        == candidate.digest_sha256
    )


__all__ = [
    "CANDIDATE_CONTRACT_VERSION",
    "CANDIDATE_REVISION_SCHEMA_REPO_PATH",
    "CandidateRevision",
    "candidate_requires_a1",
    "candidate_schema_digest",
    "issue_candidate_revision_from_verified_output",
    "validate_candidate_revision",
    "verify_candidate_revision",
]
