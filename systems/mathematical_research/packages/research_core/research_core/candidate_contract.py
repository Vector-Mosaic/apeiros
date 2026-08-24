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
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_semantic_output import (
    ResearchSynthesisOutcome,
    VerifiedSessionSemanticOutput,
)
from .mission_executive import (
    DirectExecutiveEpochAuthority,
    reissue_direct_executive_epoch_authority,
)
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations


CANDIDATE_CONTRACT_VERSION = 1
CANDIDATE_REVISION_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "candidate_revision.v1.schema.json"
)
CANDIDATE_REVISION_V2_SCHEMA_VERSION = 2
CANDIDATE_REVISION_V2_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "candidate_revision.v2.schema.json"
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
_CANDIDATE_V2_ISSUER_TOKEN = object()

_CANDIDATE_V2_IDENTITY_FIELDS = (
    "proposal_kind",
    "exact_statement",
    "mechanism",
    "scope_and_reach",
    "hypotheses",
    "domain",
    "normalization",
)
_CANDIDATE_V2_UNORDERED_TEXT_FIELDS = (
    "objects",
    "hypotheses",
    "quantifiers",
    "normalization",
    "obligations",
    "gaps",
    "objections",
    "circularity_risks",
    "falsifiers",
    "discriminators",
    "limitations",
    "non_inferences",
)
_CANDIDATE_V2_A1_REQUIREMENT = {
    "kind": "candidate_a1_requirement",
    "classification": "purported_complete_rh_proof_or_disproof",
    "required_atomic_effect": "open_preservation_first_a1_hold",
}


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


def _candidate_v2_schema(
    repo_root: Path | str | None,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    root = _default_repo_root() if repo_root is None else Path(repo_root).resolve()
    path = (root / CANDIDATE_REVISION_V2_SCHEMA_REPO_PATH).resolve()
    try:
        path.relative_to(root)
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, None, _failure(
            "candidate_v2_contract_schema_invalid", str(path), str(exc)
        )
    return schema, _sha256(raw), None


def candidate_v2_schema_digest(repo_root: Path | str | None = None) -> str:
    """Return the digest of the exact sparse Candidate-v2 schema bytes."""

    _, digest, failed = _candidate_v2_schema(repo_root)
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


def _require_v2_text(value: object, location: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{location} must be a nonempty string")
    return value


def _require_v2_positive_int(value: object, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{location} must be a positive integer")
    return value


def _require_v2_sha256(value: object, location: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{location} must be lowercase SHA-256")
    return value


def _normalize_v2_texts(
    values: Sequence[str] | None,
    location: str,
) -> list[str]:
    if values is None:
        return []
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    normalized = [_require_v2_text(value, location) for value in values]
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{location} must not contain duplicates")
    return sorted(normalized)


def _normalize_v2_mappings(
    values: Sequence[Mapping[str, Any]] | None,
    location: str,
) -> list[Mapping[str, Any]]:
    if values is None:
        return []
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    normalized: list[Mapping[str, Any]] = []
    for value in values:
        if not isinstance(value, Mapping):
            raise ValueError(f"{location} entries must be objects")
        normalized.append(deep_thaw(value))
    keys = [canonical_json_bytes(value) for value in normalized]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{location} must not contain duplicates")
    return sorted(normalized, key=canonical_json_bytes)


def _normalize_v2_argument_edges(
    values: Sequence[Mapping[str, Any]] | None,
) -> list[Mapping[str, Any]]:
    result: list[Mapping[str, Any]] = []
    for index, value in enumerate(
        _normalize_v2_mappings(values, "argument_edges")
    ):
        edge = deep_thaw(value)
        if "premises" in edge:
            edge["premises"] = _normalize_v2_texts(
                edge["premises"],
                f"argument_edges[{index}].premises",
            )
        authority = edge.get("authority")
        if isinstance(authority, Mapping) and "refs" in authority:
            normalized_authority = deep_thaw(authority)
            normalized_authority["refs"] = _normalize_v2_mappings(
                normalized_authority["refs"],
                f"argument_edges[{index}].authority.refs",
            )
            edge["authority"] = normalized_authority
        result.append(edge)
    keys = [canonical_json_bytes(value) for value in result]
    if len(keys) != len(set(keys)):
        raise ValueError("argument_edges must not contain duplicates")
    return sorted(result, key=canonical_json_bytes)


def _candidate_v2_reference_rows(
    document: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    rows: list[Mapping[str, Any]] = [
        deep_thaw(value) for value in document.get("supporting_refs", ())
    ]
    for edge in document.get("argument_edges", ()):
        authority = edge["authority"]
        rows.extend(deep_thaw(value) for value in authority.get("refs", ()))
    for edge in document.get("genealogy", ()):
        reference = edge["candidate_ref"]
        rows.append(
            {
                "kind": "candidate",
                "id": reference["candidate_id"],
                "revision": reference["revision"],
                "digest_sha256": reference["digest_sha256"],
            }
        )
    unique = {canonical_json_bytes(value): value for value in rows}
    return tuple(deep_freeze(unique[key]) for key in sorted(unique))


def _candidate_v2_dependency_heads(
    document: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    return _candidate_v2_reference_rows(document)


def validate_candidate_revision_v2(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate sparse executive-authored Candidate meaning without issuing it."""

    if not isinstance(document, Mapping):
        return _failure(
            "candidate_v2_contract_invalid",
            "candidate_revision_v2",
            "must be an object",
        )
    schema, schema_digest, failed = _candidate_v2_schema(repo_root)
    if failed is not None or schema is None or schema_digest is None:
        return failed or _failure(
            "candidate_v2_contract_schema_invalid",
            "candidate_revision_v2",
            "schema could not be loaded",
        )
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "candidate_v2_contract_invalid",
            f"candidate_revision_v2.{location}",
            message,
        )
    if document["contract_schema_sha256"] != schema_digest:
        return _failure(
            "candidate_v2_contract_schema_stale",
            "candidate_revision_v2.contract_schema_sha256",
            "does not bind the current Candidate-v2 schema bytes",
        )

    for field_name in _CANDIDATE_V2_UNORDERED_TEXT_FIELDS:
        if field_name not in document:
            continue
        values = list(document[field_name])
        if values != sorted(values):
            return _failure(
                "candidate_v2_noncanonical_order",
                f"candidate_revision_v2.{field_name}",
                "unordered semantic values must use canonical order",
            )
    for field_name in ("supporting_refs", "genealogy", "argument_edges"):
        if field_name not in document:
            continue
        values = [deep_thaw(value) for value in document[field_name]]
        if values != sorted(values, key=canonical_json_bytes):
            return _failure(
                "candidate_v2_noncanonical_order",
                f"candidate_revision_v2.{field_name}",
                "unordered semantic references must use canonical order",
            )

    edge_ids: set[str] = set()
    for index, edge in enumerate(document.get("argument_edges", ())):
        if list(edge["premises"]) != sorted(edge["premises"]):
            return _failure(
                "candidate_v2_noncanonical_order",
                f"candidate_revision_v2.argument_edges[{index}].premises",
                "premises must use canonical order",
            )
        edge_id = str(edge["edge_id"])
        if edge_id in edge_ids:
            return _failure(
                "candidate_v2_edge_collision",
                f"candidate_revision_v2.argument_edges[{index}].edge_id",
                "duplicates an existing Candidate edge identity",
            )
        edge_ids.add(edge_id)
        authority_refs = list(edge["authority"].get("refs", ()))
        if authority_refs != sorted(authority_refs, key=canonical_json_bytes):
            return _failure(
                "candidate_v2_noncanonical_order",
                f"candidate_revision_v2.argument_edges[{index}].authority.refs",
                "edge authority references must use canonical order",
            )

    references_by_owner: dict[tuple[str, str], tuple[int, str]] = {}
    for index, reference in enumerate(_candidate_v2_reference_rows(document)):
        if (
            reference["kind"] == "candidate"
            and reference["id"] == document["candidate_id"]
        ):
            return _failure(
                "candidate_v2_self_reference",
                f"candidate_revision_v2.references[{index}]",
                "a Candidate revision must not depend on its own prior payload",
            )
        owner = (str(reference["kind"]), str(reference["id"]))
        version = (int(reference["revision"]), str(reference["digest_sha256"]))
        existing = references_by_owner.get(owner)
        if existing is not None and existing != version:
            return _failure(
                "candidate_v2_reference_collision",
                f"candidate_revision_v2.references[{index}]",
                "one owner identity is bound to multiple revisions or digests",
            )
        references_by_owner[owner] = version

    if document["proposal_kind"] in {
        "mechanism",
        "construction",
        "proof_architecture",
    } and "mechanism" not in document:
        return _failure(
            "candidate_v2_mechanism_missing",
            "candidate_revision_v2.mechanism",
            "this Candidate kind requires its exact mechanism or architecture",
        )
    return OperationResult(value=deep_freeze(deep_thaw(document)))


def _candidate_v2_seal_material(record: "CandidateRevisionV2") -> Mapping[str, Any]:
    return {
        "document": record.document,
        "digest_sha256": record.digest_sha256,
        "dependency_heads": record.dependency_heads,
    }


def _candidate_v2_seal(record: "CandidateRevisionV2") -> str:
    return hmac.new(
        _CANDIDATE_ISSUER_SECRET,
        canonical_json_bytes(_candidate_v2_seal_material(record)),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class CandidateRevisionV2:
    """One sparse, issuer-sealed executive-authored Candidate meaning."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(value) for value in self.dependency_heads),
        )
        if self._issuer_token is not _CANDIDATE_V2_ISSUER_TOKEN:
            raise ValueError("Candidate-v2 revisions require executive issuance")
        validated = validate_candidate_revision_v2(self.document)
        if not validated.ok:
            assert validated.failure is not None
            raise ValueError(validated.failure.message)
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Candidate-v2 revision digest is stale")
        if self.dependency_heads != _candidate_v2_dependency_heads(self.document):
            raise ValueError("Candidate-v2 dependency heads are stale")
        if not hmac.compare_digest(self._issuer_seal, _candidate_v2_seal(self)):
            raise ValueError("Candidate-v2 issuer seal is stale")

    def verify_issued(self) -> None:
        if type(self) is not CandidateRevisionV2:
            raise ValueError("Candidate-v2 subclasses have no authority")
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class PersistedCandidateRevisionV2:
    """One Store-owned Candidate-v2 revision and target-local head metadata."""

    record: CandidateRevisionV2
    revision: int
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.record) is not CandidateRevisionV2:
            raise TypeError("persisted Candidate-v2 requires its exact issued value")
        self.record.verify_issued()
        _require_v2_positive_int(self.revision, "Candidate-v2 revision")
        if self.predecessor_revision is None:
            if self.revision != 1:
                raise ValueError("only the first Candidate-v2 revision lacks a predecessor")
        else:
            _require_v2_positive_int(
                self.predecessor_revision,
                "Candidate-v2 predecessor revision",
            )
            if self.predecessor_revision != self.revision - 1:
                raise ValueError("Candidate-v2 predecessor revision is not contiguous")
        if _require_v2_sha256(
            self.payload_digest, "Candidate-v2 payload digest"
        ) != self.record.digest_sha256:
            raise ValueError("persisted Candidate-v2 payload digest is stale")
        _require_v2_text(self.created_actor, "Candidate-v2 created actor")
        _require_v2_text(self.created_at, "Candidate-v2 created at")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("Candidate-v2 current-head state must be boolean")


def _issue_candidate_revision_v2(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> CandidateRevisionV2:
    validated = validate_candidate_revision_v2(document, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        assert validated.failure is not None
        raise ValueError(validated.failure.message)
    frozen = deep_thaw(validated.value)
    draft = object.__new__(CandidateRevisionV2)
    object.__setattr__(draft, "document", deep_freeze(frozen))
    object.__setattr__(
        draft,
        "digest_sha256",
        _sha256(canonical_json_bytes(frozen)),
    )
    object.__setattr__(
        draft,
        "dependency_heads",
        _candidate_v2_dependency_heads(frozen),
    )
    object.__setattr__(draft, "_issuer_token", _CANDIDATE_V2_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    return CandidateRevisionV2(
        document=frozen,
        digest_sha256=draft.digest_sha256,
        dependency_heads=draft.dependency_heads,
        _issuer_token=_CANDIDATE_V2_ISSUER_TOKEN,
        _issuer_seal=_candidate_v2_seal(draft),
    )


def _candidate_v2_identity_material(
    document: Mapping[str, Any],
) -> Mapping[str, Any]:
    return deep_freeze(
        {
            key: deep_thaw(document[key]) if key in document else None
            for key in _CANDIDATE_V2_IDENTITY_FIELDS
        }
    )


def _persisted_candidate_v2_reference(
    value: PersistedCandidateRevisionV2,
) -> Mapping[str, Any]:
    return deep_freeze(
        {
            "candidate_id": value.record.document["candidate_id"],
            "revision": value.revision,
            "digest_sha256": value.payload_digest,
        }
    )


def prepare_candidate_revision(
    *,
    authority: DirectExecutiveEpochAuthority,
    candidate_id: str,
    proposal_kind: str,
    exact_statement: str,
    standing: Mapping[str, Any],
    predecessor: PersistedCandidateRevisionV2 | None = None,
    mechanism: str | None = None,
    scope_and_reach: str | None = None,
    objects: Sequence[str] | None = None,
    hypotheses: Sequence[str] | None = None,
    domain: str | None = None,
    quantifiers: Sequence[str] | None = None,
    normalization: Sequence[str] | None = None,
    argument_edges: Sequence[Mapping[str, Any]] | None = None,
    supporting_refs: Sequence[Mapping[str, Any]] | None = None,
    obligations: Sequence[str] | None = None,
    gaps: Sequence[str] | None = None,
    objections: Sequence[str] | None = None,
    circularity_risks: Sequence[str] | None = None,
    falsifiers: Sequence[str] | None = None,
    discriminators: Sequence[str] | None = None,
    limitations: Sequence[str] | None = None,
    non_inferences: Sequence[str] | None = None,
    genealogy: Sequence[Mapping[str, Any]] | None = None,
    provenance: Mapping[str, Any] | None = None,
    repo_root: Path | str | None = None,
) -> CandidateRevisionV2:
    """Prepare one sparse Candidate without fabricating formal ancestry."""

    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError("Candidate-v2 requires direct Executive Epoch authority")
    authority.verify_integrity()
    candidate_id = _require_v2_text(candidate_id, "candidate_id")
    proposal_kind = _require_v2_text(proposal_kind, "proposal_kind")
    exact_statement = _require_v2_text(exact_statement, "exact_statement")
    if not isinstance(standing, Mapping):
        raise ValueError("standing must be an object")
    if predecessor is not None:
        if type(predecessor) is not PersistedCandidateRevisionV2:
            raise TypeError("predecessor must be a persisted Candidate-v2 revision")
        predecessor.__post_init__()
        if not predecessor.is_current_head:
            raise ValueError("Candidate-v2 predecessor must be the current head")
        if predecessor.record.document["mission_id"] != authority.mission_id:
            raise ValueError("Candidate-v2 predecessor belongs to another Mission")

    if provenance is None:
        if (
            predecessor is not None
            and predecessor.record.document["candidate_id"] == candidate_id
        ):
            selected_provenance = deep_thaw(
                predecessor.record.document["provenance"]
            )
        else:
            selected_provenance = {
                "kind": "native_executive_epoch",
                "executive_epoch_id": authority.executive_epoch_id,
                "executive_epoch_authority_sha256": authority.authority_sha256,
            }
    else:
        if not isinstance(provenance, Mapping):
            raise ValueError("provenance must be an object")
        selected_provenance = deep_thaw(provenance)

    document: dict[str, Any] = {
        "schema_version": CANDIDATE_REVISION_V2_SCHEMA_VERSION,
        "kind": "candidate_revision",
        "contract_schema_sha256": candidate_v2_schema_digest(repo_root),
        "candidate_id": candidate_id,
        "mission_id": _require_v2_text(authority.mission_id, "mission_id"),
        "proposal_kind": proposal_kind,
        "exact_statement": exact_statement,
        "standing": deep_thaw(standing),
        "provenance": selected_provenance,
        "authority_class": "candidate_only",
        "canonical_effect": "none",
    }
    for field_name, value in (
        ("mechanism", mechanism),
        ("scope_and_reach", scope_and_reach),
        ("domain", domain),
    ):
        if value is not None:
            document[field_name] = _require_v2_text(value, field_name)
    for field_name, values in (
        ("objects", objects),
        ("hypotheses", hypotheses),
        ("quantifiers", quantifiers),
        ("normalization", normalization),
        ("obligations", obligations),
        ("gaps", gaps),
        ("objections", objections),
        ("circularity_risks", circularity_risks),
        ("falsifiers", falsifiers),
        ("discriminators", discriminators),
        ("limitations", limitations),
        ("non_inferences", non_inferences),
    ):
        normalized = _normalize_v2_texts(values, field_name)
        if normalized:
            document[field_name] = normalized
    normalized_edges = _normalize_v2_argument_edges(argument_edges)
    if normalized_edges:
        document["argument_edges"] = normalized_edges
    normalized_refs = _normalize_v2_mappings(supporting_refs, "supporting_refs")
    if normalized_refs:
        document["supporting_refs"] = normalized_refs
    normalized_genealogy = _normalize_v2_mappings(genealogy, "genealogy")
    if normalized_genealogy:
        document["genealogy"] = normalized_genealogy

    candidate = _issue_candidate_revision_v2(document, repo_root=repo_root)
    if predecessor is None:
        return candidate
    predecessor_id = str(predecessor.record.document["candidate_id"])
    if predecessor_id == candidate_id:
        if _candidate_v2_identity_material(candidate.document) != (
            _candidate_v2_identity_material(predecessor.record.document)
        ):
            raise ValueError(
                "identity-defining Candidate change requires a linked new identity"
            )
        return candidate

    expected_link = _persisted_candidate_v2_reference(predecessor)
    linked = any(
        deep_thaw(edge["candidate_ref"]) == deep_thaw(expected_link)
        for edge in candidate.document.get("genealogy", ())
    )
    if not linked:
        raise ValueError(
            "new Candidate identity requires an exact genealogy link to its predecessor"
        )
    return candidate


def candidate_requires_a1_v2(document: Mapping[str, Any]) -> bool:
    """Apply the incumbent conservative RH-completion classifier to v2 meaning."""

    statement_parts = [document.get("exact_statement"), document.get("mechanism")]
    statement = " ".join(
        value for value in statement_parts if isinstance(value, str) and value
    )
    scope = document.get("scope_and_reach")
    return candidate_requires_a1(
        {
            "exact_statement": statement,
            "claimed_scope": scope if isinstance(scope, str) else "",
        }
    )


def candidate_a1_requirement(
    document: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Return the exact inseparable Store requirement for a complete RH claim."""

    if not candidate_requires_a1_v2(document):
        return None
    return deep_freeze(_CANDIDATE_V2_A1_REQUIREMENT)


def _candidate_v2_store_dependency_heads(
    record: CandidateRevisionV2,
) -> Mapping[str, tuple[int, str]]:
    prefixes = {
        "evidence": "evidence",
        "context": "context",
        "branch": "branch",
        "candidate": "candidate",
    }
    dependencies: dict[str, tuple[int, str]] = {}
    for reference in record.dependency_heads:
        prefix = prefixes[str(reference["kind"])]
        dependencies[f"{prefix}:{reference['id']}"] = (
            int(reference["revision"]),
            str(reference["digest_sha256"]),
        )
    return deep_freeze(dict(sorted(dependencies.items())))


def commit_candidate_revision(
    store: Any,
    *,
    authority: DirectExecutiveEpochAuthority,
    record: CandidateRevisionV2,
    lease: Any,
    actor: str,
    expected_head_revision: int | None = None,
    expected_head_payload_digest: str | None = None,
    expected_dependency_heads: Mapping[str, tuple[int, str]] | None = None,
    command_id: str | None = None,
) -> Any:
    """Commit one Candidate and any required A1 hold in one Store operation."""

    if type(record) is not CandidateRevisionV2:
        raise TypeError("commit_candidate_revision requires CandidateRevisionV2")
    record.verify_issued()
    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError("Candidate-v2 commit requires direct Executive Epoch authority")
    authority.verify_integrity()
    if record.document["mission_id"] != authority.mission_id:
        raise ValueError("Candidate-v2 revision belongs to another Mission")
    event_readbacks = store.read_active_executive_epoch(authority.mission_id)
    if event_readbacks is None:
        raise ValueError("Candidate-v2 commit requires one active Executive Epoch")
    metadata = store.read_metadata()
    active_authority = reissue_direct_executive_epoch_authority(
        event_readbacks=event_readbacks,
        project_id=_require_v2_text(metadata["project_id"], "project_id"),
        root_identity=_require_v2_text(metadata["root_identity"], "root_identity"),
        canonical_authority_digest=_require_v2_sha256(
            metadata["canonical_authority_digest"],
            "canonical_authority_digest",
        ),
    )
    if authority.authority_sha256 != active_authority.authority_sha256:
        raise ValueError(
            "Candidate-v2 authority differs from the active Store epoch binding"
        )
    provenance = record.document["provenance"]
    if provenance["kind"] == "native_executive_epoch" and (
        provenance["executive_epoch_id"] != active_authority.executive_epoch_id
        or provenance["executive_epoch_authority_sha256"]
        != active_authority.authority_sha256
    ):
        raise ValueError(
            "Candidate-v2 native provenance differs from the active Store epoch binding"
        )
    if (expected_head_revision is None) != (
        expected_head_payload_digest is None
    ):
        raise ValueError("expected Candidate head revision and digest travel together")
    if expected_head_revision is not None:
        _require_v2_positive_int(
            expected_head_revision,
            "expected Candidate head revision",
        )
        _require_v2_sha256(
            expected_head_payload_digest,
            "expected Candidate head payload digest",
        )
    selected_dependencies = (
        _candidate_v2_store_dependency_heads(record)
        if expected_dependency_heads is None
        else expected_dependency_heads
    )
    dependency_heads = {
        str(key): (int(value[0]), str(value[1]))
        for key, value in selected_dependencies.items()
    }
    return store.commit_candidate_revision(
        executive_epoch_id=active_authority.executive_epoch_id,
        mission_id=str(record.document["mission_id"]),
        candidate_id=str(record.document["candidate_id"]),
        payload=record.document,
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        dependency_heads=dependency_heads,
        lease=lease,
        command_id=(
            command_id
            or f"candidate:{record.document['candidate_id']}:{record.digest_sha256}"
        ),
        actor=_require_v2_text(actor, "Candidate actor"),
        expected_canonical_authority_digest=(
            active_authority.canonical_authority_digest
        ),
        a1_requirement=candidate_a1_requirement(record.document),
    )


def read_candidate_revision(
    store: Any,
    *,
    mission_id: str,
    candidate_id: str,
    revision: int | None = None,
) -> PersistedCandidateRevisionV2:
    """Read one current or historical sparse Candidate owner revision."""

    mission_id = _require_v2_text(mission_id, "mission_id")
    candidate_id = _require_v2_text(candidate_id, "candidate_id")
    if revision is not None:
        _require_v2_positive_int(revision, "Candidate revision")
    stored = store.read_candidate_revision(
        candidate_id=candidate_id,
        mission_id=mission_id,
        revision=revision,
    )
    record = _issue_candidate_revision_v2(stored["payload"])
    if (
        record.document["candidate_id"] != candidate_id
        or record.document["mission_id"] != mission_id
    ):
        raise ValueError("stored Candidate payload identity differs from its owner key")
    current = (
        stored
        if revision is None
        else store.read_candidate_revision(
            candidate_id=candidate_id,
            mission_id=mission_id,
        )
    )
    return PersistedCandidateRevisionV2(
        record=record,
        revision=int(stored["revision"]),
        payload_digest=str(stored["payload_digest"]),
        predecessor_revision=(
            None
            if stored["predecessor_revision"] is None
            else int(stored["predecessor_revision"])
        ),
        created_actor=str(stored["created_actor"]),
        created_at=str(stored["created_at"]),
        is_current_head=(
            int(current["revision"]) == int(stored["revision"])
            and str(current["payload_digest"]) == str(stored["payload_digest"])
        ),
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
    "CANDIDATE_REVISION_V2_SCHEMA_REPO_PATH",
    "CANDIDATE_REVISION_V2_SCHEMA_VERSION",
    "CandidateRevision",
    "CandidateRevisionV2",
    "PersistedCandidateRevisionV2",
    "candidate_a1_requirement",
    "candidate_requires_a1",
    "candidate_requires_a1_v2",
    "candidate_schema_digest",
    "candidate_v2_schema_digest",
    "commit_candidate_revision",
    "issue_candidate_revision_from_verified_output",
    "prepare_candidate_revision",
    "read_candidate_revision",
    "validate_candidate_revision",
    "validate_candidate_revision_v2",
    "verify_candidate_revision",
]
