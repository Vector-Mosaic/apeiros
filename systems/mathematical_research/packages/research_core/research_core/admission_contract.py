"""Autonomous, role-separated Admission contracts without canonical effect.

The records in this module bind one exact Candidate revision, its applicable
Evidence, independent autonomous reviews, and a final disposition.  Only a
module-issued ``authorize_exact_delta`` Decision may be consumed by the sole
canonical transaction owner; constructing or validating any record here does
not itself change mathematical truth.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from .candidate_contract import (
    CandidateRevision,
    verify_candidate_revision,
)
from .canonical_snapshot import CANONICAL_STATE_REPO_PATH, load_canonical_snapshot
from .historical_replay import compare_json_pointer_delta
from .json_support import (
    canonical_json_bytes,
    loads_strict_json_object,
)
from .mission_semantic_output import (
    ResearchAdmissionCaseOutcome,
    ResearchAdmissionDecisionOutcome,
    ResearchAdmissionReviewOutcome,
    VerifiedSessionSemanticOutput,
)
from .research_model import (
    AuthorityVector,
    CanonicalStateSnapshot,
    OperationFailure,
    OperationResult,
    deep_freeze,
    deep_thaw,
)
from .validator import _schema_violations, validate_state

if TYPE_CHECKING:
    from .workspace_store import CandidateA1StoreBinding


ADMISSION_CONTRACT_VERSION = 1
ADMISSION_CASE_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/admission_case.v1.schema.json"
)
ADMISSION_REVIEW_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/admission_review.v1.schema.json"
)
ADMISSION_DECISION_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "admission_decision.v1.schema.json"
)
CANONICAL_COMMIT_RECEIPT_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "canonical_commit_receipt.v1.schema.json"
)

_CASE_ISSUER_TOKEN = object()
_CASE_ISSUER_SECRET = os.urandom(32)
_REVIEW_ISSUER_TOKEN = object()
_REVIEW_ISSUER_SECRET = os.urandom(32)
_DECISION_ISSUER_TOKEN = object()
_DECISION_ISSUER_SECRET = os.urandom(32)


# A full-RH authorization is not satisfied by one generic "review" label.  The
# closed profile mirrors the constitution's independently checkable jobs while
# leaving non-full mathematical Admission free to declare narrower roles.
FULL_RH_REVIEW_ROLES = (
    "exact_proof_reconstruction",
    "hypotheses_definitions_domain_normalization_audit",
    "circularity_composition_target_strength_audit",
    "counterexample_boundary_attack",
    "source_provenance_formal_certificate_audit",
)

_RIEMANN_HYPOTHESIS_PROJECT_ID = "project.riemann_hypothesis"


@dataclass(frozen=True, slots=True)
class AdmissionCase:
    document: Mapping[str, Any]
    digest_sha256: str
    _source_digests: tuple[str, ...] = field(default=(), repr=False, compare=False)
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(self, "_source_digests", tuple(self._source_digests))
        if self._issuer_token is not _CASE_ISSUER_TOKEN:
            raise ValueError(
                "AdmissionCase values are issued only from verified Session output"
            )
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Admission Case digest does not match its document")
        if not hmac.compare_digest(self._issuer_seal, _case_seal(self)):
            raise ValueError("Admission Case issuer seal is stale or invalid")

    def verify_issued(self) -> bool:
        try:
            return (
                self._issuer_token is _CASE_ISSUER_TOKEN
                and self.digest_sha256
                == _sha256(canonical_json_bytes(self.document))
                and hmac.compare_digest(self._issuer_seal, _case_seal(self))
            )
        except (TypeError, ValueError):
            return False

    def to_reference(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "case_id": self.document["case_id"],
                "digest_sha256": self.digest_sha256,
            }
        )


@dataclass(frozen=True, slots=True)
class AdmissionReview:
    document: Mapping[str, Any]
    digest_sha256: str
    _source_bindings: tuple[str, ...] = field(default=(), repr=False, compare=False)
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(self, "_source_bindings", tuple(self._source_bindings))
        if self._issuer_token is not _REVIEW_ISSUER_TOKEN:
            raise ValueError(
                "AdmissionReview values are issued only from verified Session output"
            )
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Admission Review digest does not match its document")
        if not hmac.compare_digest(self._issuer_seal, _review_seal(self)):
            raise ValueError("Admission Review issuer seal is stale or invalid")

    def verify_issued(self) -> bool:
        try:
            return (
                self._issuer_token is _REVIEW_ISSUER_TOKEN
                and self.digest_sha256
                == _sha256(canonical_json_bytes(self.document))
                and hmac.compare_digest(self._issuer_seal, _review_seal(self))
            )
        except (TypeError, ValueError):
            return False

    def to_reference(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "review_id": self.document["review_id"],
                "digest_sha256": self.digest_sha256,
                "review_role": self.document["review_role"],
                "disposition": self.document["disposition"],
            }
        )


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    """One independently issued final disposition over exact reviewed inputs."""

    document: Mapping[str, Any]
    digest_sha256: str
    _source_digests: tuple[str, ...] = field(default=(), repr=False, compare=False)
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(self, "_source_digests", tuple(self._source_digests))
        if self._issuer_token is not _DECISION_ISSUER_TOKEN:
            raise ValueError(
                "AdmissionDecision values are issued only from verified Session output"
            )
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Admission Decision digest does not match its document")
        if not hmac.compare_digest(self._issuer_seal, _decision_seal(self)):
            raise ValueError("Admission Decision issuer seal is stale or invalid")

    def verify_issued(self) -> bool:
        try:
            return (
                self._issuer_token is _DECISION_ISSUER_TOKEN
                and self.digest_sha256
                == _sha256(canonical_json_bytes(self.document))
                and hmac.compare_digest(self._issuer_seal, _decision_seal(self))
            )
        except (TypeError, ValueError):
            return False

    def to_reference(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "decision_id": self.document["decision_id"],
                "digest_sha256": self.digest_sha256,
            }
        )


@dataclass(frozen=True, slots=True)
class CanonicalCommitReceipt:
    """Deterministic readback record for one exact canonical poststate."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("canonical commit receipt digest does not match its document")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _timestamp(value: object, location: str) -> OperationResult[Any] | None:
    if not isinstance(value, str) or not value:
        return _failure(
            "admission_contract_invalid",
            location,
            "must be a timezone-aware ISO-8601 timestamp",
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return _failure(
            "admission_contract_invalid",
            location,
            "must be a timezone-aware ISO-8601 timestamp",
        )
    return None


def _schema(
    repo_root: Path | str,
    relative_path: str,
    *,
    contract_name: str,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    root = Path(repo_root).resolve()
    path = (root / relative_path).resolve()
    try:
        path.relative_to(root)
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, None, _failure(
            "admission_contract_schema_invalid", str(path), str(exc)
        )
    if not isinstance(contract_name, str) or not contract_name:
        raise ValueError("contract_name must be non-empty")
    return schema, _sha256(raw), None


def _schema_validate(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
    relative_path: str,
    contract_name: str,
) -> OperationResult[Any] | None:
    schema, schema_digest, failed = _schema(
        repo_root, relative_path, contract_name=contract_name
    )
    if failed is not None or schema is None or schema_digest is None:
        return failed or _failure(
            "admission_contract_schema_invalid",
            contract_name,
            "schema could not be loaded",
        )
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "admission_contract_invalid",
            f"{contract_name}.{location}",
            message,
        )
    if document["contract_schema_sha256"] != schema_digest:
        return _failure(
            "admission_contract_schema_stale",
            f"{contract_name}.contract_schema_sha256",
            f"does not bind the current {contract_name} schema bytes",
        )
    return None


def _reference_key(reference: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        reference["kind"],
        reference["id"],
        reference["revision"],
        reference["digest_sha256"],
    )


def _candidate_reference(candidate: CandidateRevision) -> Mapping[str, Any]:
    return deep_thaw(candidate.to_reference())


def _case_reference(case: AdmissionCase) -> Mapping[str, Any]:
    return deep_thaw(case.to_reference())


def _open_candidate_a1_binding(
    binding: CandidateA1StoreBinding | None,
    *,
    candidate: CandidateRevision,
    required: bool,
    expected_canonical_authority_digest: str | None = None,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    """Validate the incumbent Store's exact open Candidate/A1 view.

    The autonomous mathematical Decision is issued before the incumbent hold
    owner resolves A1.  The Decision therefore seals the exact open chain; the
    canonical writer later requires its exact Decision-authorized resolved
    successor under the Store's writer reservation.
    """

    from .workspace_store import (
        CandidateA1StoreBinding,
        WorkspaceIntegrityError,
    )

    if not required:
        if binding is not None:
            return None, None, _failure(
                "admission_a1_binding_unexpected",
                "admission_decision.full_rh_a1_binding",
                "ordinary non-full Admission cannot carry a full-RH A1 binding",
            )
        return None, None, None
    if type(binding) is not CandidateA1StoreBinding:
        return None, None, _failure(
            "admission_a1_binding_missing",
            "admission_decision.full_rh_a1_binding",
            "full-RH authorization requires an exact store-issued open A1 binding",
        )
    try:
        binding.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        return None, None, _failure(
            "admission_a1_binding_invalid",
            "admission_decision.full_rh_a1_binding",
            str(exc),
        )
    candidate_ref = candidate.to_reference()
    if (
        binding.candidate_id != candidate_ref["candidate_id"]
        or binding.candidate_revision != candidate_ref["revision"]
        or binding.candidate_digest != candidate_ref["digest_sha256"]
        or binding.artifact_digest != candidate_ref["digest_sha256"]
        or binding.hold_lifecycle != "open"
        or binding.resolution_id is not None
        or binding.resolution_authorization is not None
        or binding.resolution is not None
        or binding.resolution_digest is not None
        or (
            expected_canonical_authority_digest is not None
            and binding.canonical_authority_digest
            != expected_canonical_authority_digest
        )
    ):
        return None, None, _failure(
            "admission_a1_binding_mismatch",
            "admission_decision.full_rh_a1_binding",
            "open A1 state does not bind the exact Candidate identity and bytes",
        )
    mapping = deep_freeze(binding.to_mapping())
    return mapping, binding.digest_sha256, None


def _principal_separation_failure(
    author: Mapping[str, Any],
    other: Mapping[str, Any],
    *,
    location: str,
) -> OperationResult[Any] | None:
    collisions = tuple(
        field
        for field in ("principal_id", "session_id", "attempt_id")
        if author[field] == other[field]
    )
    if collisions:
        return _failure(
            "admission_role_separation_violation",
            location,
            "Candidate author and independent role collide on "
            + ", ".join(collisions),
        )
    return None


def canonical_authority_context_digest(vector: AuthorityVector) -> str:
    """Digest canonical authority excluding only the expected state byte change."""

    if not isinstance(vector, AuthorityVector):
        raise TypeError("canonical authority context requires AuthorityVector")
    material = vector.to_mapping()
    material.pop("canonical_state_sha256", None)
    return _sha256(canonical_json_bytes(material))


def canonical_state_binding(snapshot: CanonicalStateSnapshot) -> Mapping[str, Any]:
    """Project one exact snapshot into the Admission pre/post binding shape."""

    if not isinstance(snapshot, CanonicalStateSnapshot):
        raise TypeError("canonical state binding requires CanonicalStateSnapshot")
    return deep_freeze(
        {
            "repo_path": CANONICAL_STATE_REPO_PATH,
            "raw_sha256": snapshot.raw_sha256,
            "normalized_sha256": snapshot.normalized_digest,
            "schema_version": snapshot.schema_version,
            "validation_contract_sha256": snapshot.validation_contract_sha256,
            "authority_context_sha256": canonical_authority_context_digest(
                snapshot.authority_vector
            ),
        }
    )


def successor_state_binding(
    successor_bytes: bytes,
    *,
    canonical_prestate: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Build a validated poststate binding without changing any file."""

    if not isinstance(successor_bytes, bytes) or not successor_bytes:
        raise ValueError("successor state bytes must be non-empty bytes")
    state = loads_strict_json_object(successor_bytes)
    validation = validate_state(state)
    if not validation.ok:
        first = validation.errors[0]
        raise ValueError(
            f"successor state is invalid at {first.location}: {first.message}"
        )
    schema_version = state.get("schema_version")
    if schema_version != canonical_prestate.get("schema_version"):
        raise ValueError("Admission cannot perform a canonical schema migration")
    return deep_freeze(
        {
            "repo_path": CANONICAL_STATE_REPO_PATH,
            "raw_sha256": _sha256(successor_bytes),
            "normalized_sha256": _sha256(canonical_json_bytes(state)),
            "schema_version": schema_version,
            "validation_contract_sha256": canonical_prestate[
                "validation_contract_sha256"
            ],
            "authority_context_sha256": canonical_prestate[
                "authority_context_sha256"
            ],
        }
    )


def _pointer_at_or_below(pointer: str, root: str) -> bool:
    return pointer == root or pointer.startswith(root + "/")


def _json_pointer_segment(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _json_pointer_unsegment(value: str) -> str:
    return value.replace("~1", "/").replace("~0", "~")


def _contains_exact_reference(value: Any, references: frozenset[str]) -> bool:
    if isinstance(value, str):
        return value in references
    if isinstance(value, Mapping):
        return any(_contains_exact_reference(item, references) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        return any(_contains_exact_reference(item, references) for item in value)
    return False


def full_rh_a1_required_for_delta(
    canonical_prestate: Mapping[str, Any],
    proposed_delta: Sequence[Mapping[str, Any]],
) -> bool:
    """Derive the A1 gate from exact RH state structure, never a model label.

    This intentionally covers the project proof verdict, movement of the
    incumbent active target, the canonical RH DAG node verdict, and the active
    target claim's truth-bearing fields.  Callers must pass an already
    validated canonical prestate and a whole-document comparison ledger.
    """

    project = canonical_prestate.get("project")
    if not isinstance(project, Mapping) or project.get("id") != (
        _RIEMANN_HYPOTHESIS_PROJECT_ID
    ):
        raise ValueError("full-RH scope requires the incumbent RH project state")
    active_target = project.get("active_target")
    if not isinstance(active_target, str) or not active_target:
        raise ValueError("incumbent RH project has no exact active target")
    active_claim = f"/claims/@id={_json_pointer_segment(active_target)}"
    structural_roots = (
        "/project/proof_status",
        "/project/active_target",
        "/dag/nodes/@id=node.rh/status",
        f"{active_claim}/audit_verdict",
        f"{active_claim}/rh_chain_status",
        f"{active_claim}/status",
        f"{active_claim}/refutation",
    )
    dag = canonical_prestate.get("dag")
    if not isinstance(dag, Mapping) or not isinstance(dag.get("edges"), Sequence):
        raise ValueError("incumbent RH project has no exact DAG edge set")
    edges = {
        item["id"]: item
        for item in dag["edges"]
        if isinstance(item, Mapping) and isinstance(item.get("id"), str)
    }
    references = frozenset({"node.rh", active_target})
    edge_prefix = "/dag/edges/@id="
    claim_prefix = "/claims/@id="
    for index, item in enumerate(proposed_delta):
        if not isinstance(item, Mapping):
            raise ValueError(f"proposed delta {index} is not an object")
        pointer = item.get("pointer")
        if not isinstance(pointer, str) or not pointer.startswith("/"):
            raise ValueError(f"proposed delta {index} has no JSON pointer")
        if pointer == active_claim or any(
            _pointer_at_or_below(pointer, root) for root in structural_roots
        ):
            return True
        if pointer.startswith(edge_prefix):
            identity_segment = pointer[len(edge_prefix) :].split("/", 1)[0]
            edge = edges.get(_json_pointer_unsegment(identity_segment))
            if (
                isinstance(edge, Mapping)
                and (edge.get("from") == "node.rh" or edge.get("to") == "node.rh")
            ) or _contains_exact_reference(item.get("after"), frozenset({"node.rh"})):
                return True
        if pointer.startswith(claim_prefix) and (
            _contains_exact_reference(item.get("after"), references)
        ):
            return True
    return False


def validate_admission_case(
    document: Mapping[str, Any],
    *,
    candidate: CandidateRevision,
    repo_root: Path | str,
) -> OperationResult[Mapping[str, Any]]:
    """Validate one exact, non-deciding case over a frozen Candidate revision."""

    if not isinstance(document, Mapping):
        return _failure(
            "admission_contract_invalid", "admission_case", "must be an object"
        )
    if not verify_candidate_revision(candidate, repo_root=repo_root):
        return _failure(
            "admission_candidate_invalid",
            "admission_case.candidate_ref",
            "requires the exact current-schema Candidate revision",
        )
    failed = _schema_validate(
        document,
        repo_root=repo_root,
        relative_path=ADMISSION_CASE_SCHEMA_REPO_PATH,
        contract_name="admission_case",
    )
    if failed is not None:
        return failed
    if document["candidate_ref"] != _candidate_reference(candidate):
        return _failure(
            "admission_candidate_mismatch",
            "admission_case.candidate_ref",
            "does not bind the exact Candidate identity, revision, and digest",
        )
    if candidate.document["lifecycle"] != "ready_for_independent_review":
        return _failure(
            "admission_candidate_not_ready",
            "candidate_revision.lifecycle",
            "Candidate must be frozen for independent review",
        )
    loaded_prestate = load_canonical_snapshot(repo_root)
    if not loaded_prestate.ok or loaded_prestate.value is None:
        failure = loaded_prestate.failure
        return _failure(
            "admission_canonical_binding_invalid",
            "admission_case.canonical_prestate",
            failure.message if failure is not None else "canonical prestate unavailable",
        )
    if deep_thaw(document["canonical_prestate"]) != deep_thaw(
        canonical_state_binding(loaded_prestate.value)
    ):
        return _failure(
            "admission_canonical_binding_invalid",
            "admission_case.canonical_prestate",
            "does not bind the exact incumbent canonical state bytes and authority",
        )
    try:
        structural_full_rh_case = full_rh_a1_required_for_delta(
            loaded_prestate.value.state,
            document["proposed_delta"],
        )
    except ValueError as exc:
        return _failure(
            "admission_full_rh_scope_invalid",
            "admission_case.proposed_delta",
            str(exc),
        )
    derived_full_rh_case = bool(candidate.document["full_rh_case"]) or (
        structural_full_rh_case
    )
    if bool(document["full_rh_case"]) != derived_full_rh_case:
        return _failure(
            "admission_full_rh_scope_mismatch",
            "admission_case.full_rh_case",
            "must preserve Candidate full-RH scope and include every structurally high-risk RH delta",
        )
    if derived_full_rh_case and tuple(document["declared_review_roles"]) != (
        FULL_RH_REVIEW_ROLES
    ):
        return _failure(
            "admission_full_rh_review_profile_incomplete",
            "admission_case.declared_review_roles",
            "full-RH Admission requires the exact closed autonomous review profile",
        )
    if document["evidence_closure"] != candidate.document["evidence_closure"]:
        return _failure(
            "admission_evidence_mismatch",
            "admission_case.evidence_closure",
            "must bind the exact Candidate Evidence closure",
        )
    if document["preparer"]["evidence_closure_digest"] != document[
        "case_output_closure"
    ]["closure_digest"]:
        return _failure(
            "admission_evidence_mismatch",
            "admission_case.preparer.evidence_closure_digest",
            "Case preparer must bind its own exact output Evidence closure",
        )
    if document["case_output_evidence"]["kind"] != "evidence":
        return _failure(
            "admission_evidence_mismatch",
            "admission_case.case_output_evidence",
            "Case output must bind one ordinary Evidence revision",
        )
    separation = _principal_separation_failure(
        candidate.document["author"],
        document["preparer"],
        location="admission_case.preparer",
    )
    if separation is not None:
        return separation
    case_evidence = {_reference_key(item) for item in document["evidence_refs"]}
    candidate_evidence = {
        _reference_key(item) for item in candidate.document["component_evidence_refs"]
    }
    output_evidence = _reference_key(document["case_output_evidence"])
    if not candidate_evidence.issubset(case_evidence) or output_evidence not in (
        case_evidence
    ):
        return _failure(
            "admission_evidence_mismatch",
            "admission_case.evidence_refs",
            "must include every Candidate component and exact Case-output Evidence reference",
        )
    if any(item["kind"] != "evidence" for item in document["evidence_refs"]):
        return _failure(
            "admission_evidence_mismatch",
            "admission_case.evidence_refs",
            "Admission Evidence references must use kind evidence",
        )
    objection_ids = [item["objection_id"] for item in document["preexisting_objections"]]
    if len(objection_ids) != len(set(objection_ids)):
        return _failure(
            "admission_objection_collision",
            "admission_case.preexisting_objections",
            "objection identities must be unique",
        )
    for objection in document["preexisting_objections"]:
        refs = objection["resolution_evidence_refs"]
        if (objection["status"] == "resolved") != bool(refs):
            return _failure(
                "admission_objection_invalid",
                f"admission_case.preexisting_objections.{objection['objection_id']}",
                "resolved objections require Evidence and other states carry none",
            )
        if any(_reference_key(item) not in case_evidence for item in refs):
            return _failure(
                "admission_evidence_mismatch",
                f"admission_case.preexisting_objections.{objection['objection_id']}",
                "resolution references Evidence outside the case",
            )
    prestate = document["canonical_prestate"]
    poststate = document["canonical_poststate"]
    if (
        prestate["repo_path"] != CANONICAL_STATE_REPO_PATH
        or poststate["repo_path"] != CANONICAL_STATE_REPO_PATH
        or prestate["schema_version"] != poststate["schema_version"]
        or prestate["validation_contract_sha256"]
        != poststate["validation_contract_sha256"]
        or prestate["authority_context_sha256"]
        != poststate["authority_context_sha256"]
    ):
        return _failure(
            "admission_canonical_binding_invalid",
            "admission_case.canonical_poststate",
            "Admission may change state bytes only, not path, schema, or authority context",
        )
    if (
        prestate["raw_sha256"] == poststate["raw_sha256"]
        or prestate["normalized_sha256"] == poststate["normalized_sha256"]
    ):
        return _failure(
            "admission_delta_empty",
            "admission_case.canonical_poststate",
            "authorized successor must change canonical JSON meaning and bytes",
        )
    pointers = [item["pointer"] for item in document["proposed_delta"]]
    if pointers != list(document["allowlisted_delta_pointers"]):
        return _failure(
            "admission_delta_invalid",
            "admission_case.proposed_delta",
            "must exactly enumerate the allowlisted pointers in order",
        )
    for index, delta in enumerate(document["proposed_delta"]):
        expected_presence = {
            "added": (False, True),
            "removed": (True, False),
            "modified": (True, True),
        }[delta["change"]]
        if (delta["before_present"], delta["after_present"]) != expected_presence:
            return _failure(
                "admission_delta_invalid",
                f"admission_case.proposed_delta[{index}]",
                "change and presence flags disagree",
            )
    timestamp_failure = _timestamp(document["created_at"], "admission_case.created_at")
    if timestamp_failure is not None:
        return timestamp_failure
    return OperationResult(value=deep_freeze(deep_thaw(document)))


def validate_admission_review(
    document: Mapping[str, Any],
    *,
    candidate: CandidateRevision,
    case: AdmissionCase,
    repo_root: Path | str,
) -> OperationResult[Mapping[str, Any]]:
    """Validate review bytes without granting autonomous reviewer authority."""

    if not isinstance(document, Mapping):
        return _failure(
            "admission_contract_invalid", "admission_review", "must be an object"
        )
    validated_case = validate_admission_case(
        deep_thaw(case.document), candidate=candidate, repo_root=repo_root
    )
    if (
        type(case) is not AdmissionCase
        or not case.verify_issued()
        or not validated_case.ok
        or validated_case.value is None
        or _sha256(canonical_json_bytes(validated_case.value))
        != case.digest_sha256
    ):
        return _failure(
            "admission_case_invalid",
            "admission_review.case_ref",
            "requires the exact current-schema Admission Case",
        )
    failed = _schema_validate(
        document,
        repo_root=repo_root,
        relative_path=ADMISSION_REVIEW_SCHEMA_REPO_PATH,
        contract_name="admission_review",
    )
    if failed is not None:
        return failed
    if document["case_ref"] != _case_reference(case):
        return _failure(
            "admission_case_mismatch",
            "admission_review.case_ref",
            "does not bind the exact Admission Case",
        )
    if document["candidate_ref"] != _candidate_reference(candidate):
        return _failure(
            "admission_candidate_mismatch",
            "admission_review.candidate_ref",
            "does not bind the exact Candidate revision",
        )
    if document["review_role"] not in case.document["declared_review_roles"]:
        return _failure(
            "admission_review_role_invalid",
            "admission_review.review_role",
            "review role was not declared by the Case",
        )
    separation = _principal_separation_failure(
        candidate.document["author"],
        document["reviewer"],
        location="admission_review.reviewer",
    )
    if separation is not None:
        return separation
    if document["reviewer"]["evidence_closure_digest"] != document[
        "review_output_closure"
    ]["closure_digest"]:
        return _failure(
            "admission_evidence_mismatch",
            "admission_review.reviewer.evidence_closure_digest",
            "reviewer must bind its own exact output Evidence closure",
        )
    if document["review_output_evidence"]["kind"] != "evidence":
        return _failure(
            "admission_evidence_mismatch",
            "admission_review.review_output_evidence",
            "review output must bind one ordinary Evidence revision",
        )
    case_evidence = {
        _reference_key(item) for item in case.document["evidence_refs"]
    }
    if any(_reference_key(item) not in case_evidence for item in document["evidence_refs"]):
        return _failure(
            "admission_evidence_mismatch",
            "admission_review.evidence_refs",
            "review references Evidence outside the Case",
        )
    objection_ids = [item["objection_id"] for item in document["blocking_objections"]]
    if len(objection_ids) != len(set(objection_ids)):
        return _failure(
            "admission_objection_collision",
            "admission_review.blocking_objections",
            "blocking objection identities must be unique",
        )
    for objection in document["blocking_objections"]:
        if any(
            _reference_key(item) not in case_evidence
            for item in objection["evidence_refs"]
        ):
            return _failure(
                "admission_evidence_mismatch",
                f"admission_review.blocking_objections.{objection['objection_id']}",
                "objection references Evidence outside the Case",
            )
    if (document["disposition"] == "supports") == bool(
        document["blocking_objections"]
    ):
        return _failure(
            "admission_review_disposition_invalid",
            "admission_review.disposition",
            "supporting reviews carry no blocking objection; rejecting reviews require one",
        )
    timestamp_failure = _timestamp(
        document["created_at"], "admission_review.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure
    return OperationResult(value=deep_freeze(deep_thaw(document)))


def _case_seal(case: AdmissionCase) -> str:
    material = {
        "document": deep_thaw(case.document),
        "digest_sha256": case.digest_sha256,
        "source_digests": list(case._source_digests),
    }
    return hmac.new(
        _CASE_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def _review_seal(review: AdmissionReview) -> str:
    material = {
        "document": deep_thaw(review.document),
        "digest_sha256": review.digest_sha256,
        "source_bindings": list(review._source_bindings),
    }
    return hmac.new(
        _REVIEW_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def _verified_principal(
    verified_output: VerifiedSessionSemanticOutput,
    *,
    role: str,
) -> Mapping[str, Any]:
    output_document = verified_output.value.document
    return {
        "principal_id": f"principal.attempt.{verified_output.attempt_id}",
        "role": role,
        "mission_id": output_document["mission_id"],
        "mission_bundle_digest": verified_output.mission_bundle_digest,
        "session_id": verified_output.session_id,
        "session_plan_digest": verified_output.session_plan_digest,
        "context_id": verified_output.context_id,
        "attempt_id": verified_output.attempt_id,
        "result_digest": verified_output.result_digest,
        "context_digest": verified_output.context_digest,
        "context_manifest_sha256": verified_output.context_manifest_sha256,
        "evidence_closure_digest": verified_output.closure_digest,
    }


def _verified_output_evidence(
    verified_output: VerifiedSessionSemanticOutput,
) -> Mapping[str, Any]:
    return {
        "kind": "evidence",
        "id": verified_output.evidence_id,
        "revision": verified_output.evidence_revision,
        "digest_sha256": verified_output.evidence_payload_digest,
    }


def _verified_output_closure(
    verified_output: VerifiedSessionSemanticOutput,
) -> Mapping[str, Any]:
    return {
        "closure_id": verified_output.closure_id,
        "closure_digest": verified_output.closure_digest,
    }


def issue_admission_case_from_verified_output(
    verified_output: VerifiedSessionSemanticOutput,
    *,
    candidate: CandidateRevision,
    repo_root: Path | str,
) -> OperationResult[AdmissionCase]:
    """Derive and seal the singular Case from autonomous output and current owners."""

    if type(verified_output) is not VerifiedSessionSemanticOutput:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output",
            "requires the exact VerifiedSessionSemanticOutput type",
        )
    try:
        verified_output.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "admission_verified_output_invalid", "verified_output", str(exc)
        )
    if type(verified_output.value) is not ResearchAdmissionCaseOutcome:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output.value",
            "requires a verified autonomous Admission Case outcome",
        )
    if not verify_candidate_revision(candidate, repo_root=repo_root):
        return _failure(
            "admission_candidate_invalid",
            "candidate",
            "requires the exact issuer-sealed Candidate revision",
        )
    output = verified_output.value.document
    if (
        output["session_id"] != verified_output.session_id
        or output["candidate_ref"] != _candidate_reference(candidate)
    ):
        return _failure(
            "admission_verified_output_mismatch",
            "verified_output.value",
            "Case output does not bind the exact Session and Candidate",
        )
    loaded = load_canonical_snapshot(repo_root)
    if not loaded.ok or loaded.value is None:
        failure = loaded.failure
        return _failure(
            "admission_canonical_binding_invalid",
            "admission_case.canonical_prestate",
            failure.message if failure is not None else "canonical prestate unavailable",
        )
    canonical_before = loaded.value
    canonical_before_document = deep_thaw(canonical_before.state)
    successor = deep_thaw(output["proposed_successor_state"])
    successor_bytes = canonical_json_bytes(successor)
    try:
        poststate = successor_state_binding(
            successor_bytes,
            canonical_prestate=canonical_state_binding(canonical_before),
        )
        delta_values = compare_json_pointer_delta(
            canonical_before_document,
            successor,
        )
        proposed_delta = [item.to_mapping() for item in delta_values]
        if not proposed_delta:
            raise ValueError("Admission Case successor does not change canonical meaning")
        structural_full_rh = full_rh_a1_required_for_delta(
            canonical_before_document,
            proposed_delta,
        )
    except (TypeError, ValueError) as exc:
        return _failure(
            "admission_delta_invalid",
            "verified_output.value.proposed_successor_state",
            str(exc),
        )
    full_rh_case = bool(candidate.document["full_rh_case"]) or structural_full_rh
    declared_roles = (
        list(FULL_RH_REVIEW_ROLES)
        if full_rh_case
        else list(output["declared_review_roles"])
    )
    output_evidence = deep_thaw(_verified_output_evidence(verified_output))
    evidence_refs: list[Mapping[str, Any]] = []
    seen_evidence: set[tuple[Any, ...]] = set()
    for reference in (
        *candidate.document["component_evidence_refs"],
        *output["evidence_refs"],
        output_evidence,
    ):
        key = _reference_key(reference)
        if key not in seen_evidence:
            evidence_refs.append(deep_thaw(reference))
            seen_evidence.add(key)
    non_inferences = list(
        dict.fromkeys(
            [
                *candidate.document["non_inferences"],
                *output["non_inferences"],
            ]
        )
    )
    _, schema_digest, failed = _schema(
        repo_root,
        ADMISSION_CASE_SCHEMA_REPO_PATH,
        contract_name="admission_case",
    )
    if failed is not None or schema_digest is None:
        return failed or _failure(
            "admission_contract_schema_invalid",
            "admission_case",
            "schema could not be loaded",
        )
    document = {
        "schema_version": ADMISSION_CONTRACT_VERSION,
        "kind": "admission_case",
        "contract_schema_sha256": schema_digest,
        "case_id": output["case_id"],
        "candidate_ref": deep_thaw(output["candidate_ref"]),
        "preparer": deep_thaw(
            _verified_principal(verified_output, role="case_preparer")
        ),
        "claimed_scope": candidate.document["claimed_scope"],
        "assumptions": deep_thaw(candidate.document["hypotheses"]),
        "dependencies": deep_thaw(candidate.document["dependencies"]),
        "provenance_refs": deep_thaw(output["provenance_refs"]),
        "evidence_refs": evidence_refs,
        "evidence_closure": deep_thaw(candidate.document["evidence_closure"]),
        "case_output_evidence": output_evidence,
        "case_output_closure": deep_thaw(
            _verified_output_closure(verified_output)
        ),
        "preexisting_objections": deep_thaw(output["preexisting_objections"]),
        "declared_review_roles": declared_roles,
        "canonical_prestate": deep_thaw(canonical_state_binding(canonical_before)),
        "canonical_poststate": deep_thaw(poststate),
        "allowlisted_delta_pointers": [
            item["pointer"] for item in proposed_delta
        ],
        "proposed_delta": proposed_delta,
        "full_rh_case": full_rh_case,
        "non_inferences": non_inferences,
        "created_at": verified_output.finished_at,
        "canonical_effect": "none",
    }
    validated = validate_admission_case(
        document,
        candidate=candidate,
        repo_root=repo_root,
    )
    if not validated.ok or validated.value is None:
        return OperationResult(value=None, failure=validated.failure)
    frozen = deep_thaw(validated.value)
    digest = _sha256(canonical_json_bytes(frozen))
    provisional_source_digests = (
        verified_output.value.digest_sha256,
        verified_output.mission_bundle_digest,
        verified_output.session_plan_digest,
        verified_output.result_digest,
        verified_output.finished_at,
        verified_output.context_digest,
        verified_output.evidence_payload_digest,
        verified_output.closure_digest,
        candidate.digest_sha256,
        canonical_before.normalized_digest,
        poststate["normalized_sha256"],
    )
    draft = object.__new__(AdmissionCase)
    object.__setattr__(draft, "document", deep_freeze(frozen))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_source_digests", provisional_source_digests)
    object.__setattr__(draft, "_issuer_token", _CASE_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    provisional = AdmissionCase(
        document=frozen,
        digest_sha256=digest,
        _source_digests=provisional_source_digests,
        _issuer_token=_CASE_ISSUER_TOKEN,
        _issuer_seal=_case_seal(draft),
    )
    from .admission_preparation import simulate_admission_case

    simulated = simulate_admission_case(provisional, canonical_before.state)
    if not simulated.ok or simulated.value is None:
        failure = simulated.failure
        return _failure(
            failure.code if failure is not None else "admission_simulation_failed",
            failure.location if failure is not None else "admission_case",
            failure.message if failure is not None else "simulation failed",
        )
    simulation = simulated.value
    simulation_digest = _sha256(
        canonical_json_bytes(
            {
                "adapter_id": simulation.simulation_adapter_id,
                "adapter_version": simulation.simulation_adapter_version,
                "adapter_sha256": simulation.simulation_adapter_sha256,
                "before_sha256": simulation.before_sha256,
                "after_sha256": simulation.after_sha256,
                "changed_pointers": list(simulation.changed_pointers),
                "canonical_write_performed": False,
                "mathematical_effect": "none",
            }
        )
    )
    source_digests = (*provisional_source_digests, simulation_digest)
    object.__setattr__(draft, "_source_digests", source_digests)
    case = AdmissionCase(
        document=frozen,
        digest_sha256=digest,
        _source_digests=source_digests,
        _issuer_token=_CASE_ISSUER_TOKEN,
        _issuer_seal=_case_seal(draft),
    )
    return OperationResult(value=case)


def issue_admission_review_from_verified_output(
    verified_output: VerifiedSessionSemanticOutput,
    *,
    candidate: CandidateRevision,
    case: AdmissionCase,
    repo_root: Path | str,
) -> OperationResult[AdmissionReview]:
    """Issue one autonomous review from exact store/Evidence-bound output."""

    if type(verified_output) is not VerifiedSessionSemanticOutput:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output",
            "requires the exact VerifiedSessionSemanticOutput type",
        )
    try:
        verified_output.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "admission_verified_output_invalid", "verified_output", str(exc)
        )
    if type(verified_output.value) is not ResearchAdmissionReviewOutcome:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output.value",
            "requires a verified autonomous Admission review outcome",
        )
    output = verified_output.value.document
    if (
        output["session_id"] != verified_output.session_id
        or output["case_ref"] != _case_reference(case)
        or output["candidate_ref"] != _candidate_reference(candidate)
    ):
        return _failure(
            "admission_verified_output_mismatch",
            "verified_output.value",
            "review output does not bind the exact Session, Case, and Candidate",
        )
    _, schema_digest, failed = _schema(
        repo_root,
        ADMISSION_REVIEW_SCHEMA_REPO_PATH,
        contract_name="admission_review",
    )
    if failed is not None or schema_digest is None:
        return failed or _failure(
            "admission_contract_schema_invalid",
            "admission_review",
            "schema could not be loaded",
        )
    document = {
        "schema_version": ADMISSION_CONTRACT_VERSION,
        "kind": "admission_review",
        "contract_schema_sha256": schema_digest,
        "review_id": output["output_id"],
        "case_ref": deep_thaw(output["case_ref"]),
        "candidate_ref": deep_thaw(output["candidate_ref"]),
        "reviewer": deep_thaw(
            _verified_principal(verified_output, role="independent_reviewer")
        ),
        "review_role": output["review_role"],
        "disposition": output["disposition"],
        "evidence_refs": deep_thaw(output["evidence_refs"]),
        "review_output_evidence": deep_thaw(
            _verified_output_evidence(verified_output)
        ),
        "review_output_closure": deep_thaw(
            _verified_output_closure(verified_output)
        ),
        "blocking_objections": deep_thaw(output["blocking_objections"]),
        "findings": deep_thaw(output["findings"]),
        "non_inferences": deep_thaw(output["non_inferences"]),
        "created_at": verified_output.finished_at,
        "canonical_effect": "none",
    }
    validated = validate_admission_review(
        document,
        candidate=candidate,
        case=case,
        repo_root=repo_root,
    )
    if not validated.ok or validated.value is None:
        return OperationResult(value=None, failure=validated.failure)
    frozen = deep_thaw(validated.value)
    digest = _sha256(canonical_json_bytes(frozen))
    source_bindings = (
        verified_output.value.digest_sha256,
        verified_output.mission_bundle_digest,
        verified_output.session_plan_digest,
        verified_output.result_digest,
        verified_output.context_digest,
        verified_output.evidence_payload_digest,
        verified_output.closure_digest,
        candidate.digest_sha256,
        case.digest_sha256,
    )
    draft = object.__new__(AdmissionReview)
    object.__setattr__(draft, "document", deep_freeze(frozen))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_source_bindings", source_bindings)
    object.__setattr__(draft, "_issuer_token", _REVIEW_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    review = AdmissionReview(
        document=frozen,
        digest_sha256=digest,
        _source_bindings=source_bindings,
        _issuer_token=_REVIEW_ISSUER_TOKEN,
        _issuer_seal=_review_seal(draft),
    )
    return OperationResult(value=review)


def verify_admission_review(
    review: AdmissionReview,
    *,
    candidate: CandidateRevision,
    case: AdmissionCase,
    repo_root: Path | str,
) -> bool:
    """Revalidate exact issuer authority and current review contract bytes."""

    if type(review) is not AdmissionReview or not review.verify_issued():
        return False
    validated = validate_admission_review(
        deep_thaw(review.document),
        candidate=candidate,
        case=case,
        repo_root=repo_root,
    )
    return bool(
        validated.ok
        and validated.value is not None
        and _sha256(canonical_json_bytes(validated.value)) == review.digest_sha256
    )


def verify_admission_case(
    case: AdmissionCase,
    *,
    candidate: CandidateRevision,
    repo_root: Path | str,
) -> bool:
    """Revalidate one current issuer-sealed Case before Admission continues."""

    if type(case) is not AdmissionCase or not case.verify_issued():
        return False
    validated = validate_admission_case(
        deep_thaw(case.document),
        candidate=candidate,
        repo_root=repo_root,
    )
    return bool(
        validated.ok
        and validated.value is not None
        and _sha256(canonical_json_bytes(validated.value)) == case.digest_sha256
    )


def _writer_contract() -> Mapping[str, Any]:
    # Import lazily so the transaction owner may consume AdmissionDecision
    # without creating a module-import cycle.
    from .canonical_state_transaction import (
        CANONICAL_STATE_TRANSACTION_CONTRACT_SHA256,
        CANONICAL_STATE_TRANSACTION_ID,
        CANONICAL_STATE_TRANSACTION_VERSION,
    )

    return {
        "writer_id": CANONICAL_STATE_TRANSACTION_ID,
        "writer_version": CANONICAL_STATE_TRANSACTION_VERSION,
        "writer_contract_sha256": CANONICAL_STATE_TRANSACTION_CONTRACT_SHA256,
    }


def _decision_seal(decision: AdmissionDecision) -> str:
    material = {
        "document": deep_thaw(decision.document),
        "digest_sha256": decision.digest_sha256,
        "source_digests": list(decision._source_digests),
    }
    return hmac.new(
        _DECISION_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def _issue_admission_decision_document(
    document: Mapping[str, Any],
    *,
    verified_output: VerifiedSessionSemanticOutput,
    candidate: CandidateRevision,
    case: AdmissionCase,
    reviews: Sequence[AdmissionReview],
    candidate_a1_binding: CandidateA1StoreBinding | None,
    repo_root: Path | str,
) -> OperationResult[AdmissionDecision]:
    """Validate and seal one owner-built final disposition document."""

    if type(verified_output) is not VerifiedSessionSemanticOutput:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output",
            "requires the exact VerifiedSessionSemanticOutput type",
        )
    try:
        verified_output.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "admission_verified_output_invalid", "verified_output", str(exc)
        )
    if type(verified_output.value) is not ResearchAdmissionDecisionOutcome:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output.value",
            "requires a verified autonomous Admission decision outcome",
        )
    if not isinstance(document, Mapping):
        return _failure(
            "admission_contract_invalid", "admission_decision", "must be an object"
        )
    validated_case = validate_admission_case(
        deep_thaw(case.document), candidate=candidate, repo_root=repo_root
    )
    if (
        type(case) is not AdmissionCase
        or not case.verify_issued()
        or not validated_case.ok
        or validated_case.value is None
        or _sha256(canonical_json_bytes(validated_case.value))
        != case.digest_sha256
    ):
        return _failure(
            "admission_case_invalid",
            "admission_decision.case_ref",
            "requires the exact current-schema Admission Case",
        )
    validated_reviews: list[AdmissionReview] = []
    for index, review in enumerate(reviews):
        if type(review) is not AdmissionReview:
            return _failure(
                "admission_review_invalid",
                f"admission_decision.reviews[{index}]",
                "requires AdmissionReview values",
            )
        if not verify_admission_review(
            review,
            candidate=candidate,
            case=case,
            repo_root=repo_root,
        ):
            return _failure(
                "admission_review_invalid",
                f"admission_decision.reviews[{index}]",
                "review is stale or contract-invalid",
            )
        validated_reviews.append(review)
    failed = _schema_validate(
        document,
        repo_root=repo_root,
        relative_path=ADMISSION_DECISION_SCHEMA_REPO_PATH,
        contract_name="admission_decision",
    )
    if failed is not None:
        return failed
    if document["case_ref"] != _case_reference(case):
        return _failure(
            "admission_case_mismatch",
            "admission_decision.case_ref",
            "does not bind the exact Admission Case",
        )
    if document["candidate_ref"] != _candidate_reference(candidate):
        return _failure(
            "admission_candidate_mismatch",
            "admission_decision.candidate_ref",
            "does not bind the exact Candidate revision",
        )
    loaded_case_prestate = load_canonical_snapshot(repo_root)
    if not loaded_case_prestate.ok or loaded_case_prestate.value is None:
        failure = loaded_case_prestate.failure
        return _failure(
            "admission_canonical_binding_invalid",
            "admission_decision.canonical_prestate",
            failure.message if failure is not None else "canonical prestate unavailable",
        )
    a1_document, a1_digest, a1_failure = _open_candidate_a1_binding(
        candidate_a1_binding,
        candidate=candidate,
        required=bool(case.document["full_rh_case"]),
        expected_canonical_authority_digest=(
            _sha256(
                canonical_json_bytes(
                    loaded_case_prestate.value.authority_vector.to_mapping()
                )
            )
        ),
    )
    if a1_failure is not None:
        return a1_failure
    if deep_thaw(document["full_rh_a1_binding"]) != deep_thaw(a1_document):
        return _failure(
            "admission_a1_binding_mismatch",
            "admission_decision.full_rh_a1_binding",
            "Decision does not seal the exact Store-issued Candidate/A1 view",
        )
    if document["writer_contract"] != _writer_contract():
        return _failure(
            "admission_writer_contract_mismatch",
            "admission_decision.writer_contract",
            "does not bind the sole incumbent canonical transaction",
        )
    separation = _principal_separation_failure(
        candidate.document["author"],
        document["admitter"],
        location="admission_decision.admitter",
    )
    if separation is not None:
        return separation
    if document["admitter"]["evidence_closure_digest"] != document[
        "decision_output_closure"
    ]["closure_digest"]:
        return _failure(
            "admission_evidence_mismatch",
            "admission_decision.admitter.evidence_closure_digest",
            "admitter must bind its own exact output Evidence closure",
        )
    if document["decision_output_evidence"]["kind"] != "evidence":
        return _failure(
            "admission_evidence_mismatch",
            "admission_decision.decision_output_evidence",
            "decision output must bind one ordinary Evidence revision",
        )
    review_ids = [review.document["review_id"] for review in validated_reviews]
    review_roles = [review.document["review_role"] for review in validated_reviews]
    if len(review_ids) != len(set(review_ids)) or len(review_roles) != len(
        set(review_roles)
    ):
        return _failure(
            "admission_review_collision",
            "admission_decision.review_refs",
            "review identities and roles must be unique",
        )
    ordered_reviews = sorted(
        validated_reviews, key=lambda item: str(item.document["review_role"])
    )
    expected_refs = [deep_thaw(review.to_reference()) for review in ordered_reviews]
    if document["review_refs"] != expected_refs:
        return _failure(
            "admission_review_mismatch",
            "admission_decision.review_refs",
            "must exactly enumerate the supplied reviews in role order",
        )
    case_fields = (
        "canonical_prestate",
        "canonical_poststate",
        "allowlisted_delta_pointers",
        "proposed_delta",
    )
    if any(
        deep_thaw(document[field]) != deep_thaw(case.document[field])
        for field in case_fields
    ):
        return _failure(
            "admission_delta_mismatch",
            "admission_decision",
            "Decision must bind the Case canonical states and delta exactly",
        )
    declared_roles = set(case.document["declared_review_roles"])
    supplied_roles = set(review_roles)
    if case.document["full_rh_case"]:
        reviewer_principals = [review.document["reviewer"] for review in validated_reviews]
        for field_name in (
            "principal_id",
            "session_id",
            "attempt_id",
            "context_id",
            "context_digest",
            "context_manifest_sha256",
        ):
            identities = [principal[field_name] for principal in reviewer_principals]
            if len(identities) != len(set(identities)):
                return _failure(
                    "admission_full_rh_review_separation_violation",
                    "admission_decision.review_refs",
                    "full-RH review roles require distinct autonomous fresh-context "
                    f"{field_name} bindings",
                )
    rejected = any(
        review.document["disposition"] == "rejects" for review in validated_reviews
    )
    preexisting_block = any(
        item["status"] == "blocking"
        for item in case.document["preexisting_objections"]
    )
    disposition = document["disposition"]
    if disposition == "authorize_exact_delta" and (
        supplied_roles != declared_roles or rejected or preexisting_block
    ):
        return _failure(
            "admission_authorization_ineligible",
            "admission_decision.disposition",
            "authorization requires every declared role to support and no blocking objection",
        )
    if disposition == "reject" and not (rejected or preexisting_block):
        return _failure(
            "admission_rejection_unsupported",
            "admission_decision.disposition",
            "rejection requires a rejecting review or preexisting blocking objection",
        )
    timestamp_failure = _timestamp(
        document["created_at"], "admission_decision.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure
    frozen = deep_thaw(document)
    digest = _sha256(canonical_json_bytes(frozen))
    source_digests = (
        verified_output.value.digest_sha256,
        verified_output.mission_bundle_digest,
        verified_output.session_plan_digest,
        verified_output.result_digest,
        verified_output.context_digest,
        verified_output.evidence_payload_digest,
        verified_output.closure_digest,
        candidate.digest_sha256,
        case.digest_sha256,
        *(review.digest_sha256 for review in ordered_reviews),
        *((a1_digest,) if a1_digest is not None else ()),
    )
    draft = object.__new__(AdmissionDecision)
    object.__setattr__(draft, "document", deep_freeze(frozen))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_source_digests", source_digests)
    object.__setattr__(draft, "_issuer_token", _DECISION_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    decision = AdmissionDecision(
        document=frozen,
        digest_sha256=digest,
        _source_digests=source_digests,
        _issuer_token=_DECISION_ISSUER_TOKEN,
        _issuer_seal=_decision_seal(draft),
    )
    return OperationResult(value=decision)


def issue_admission_decision_from_verified_output(
    verified_output: VerifiedSessionSemanticOutput,
    *,
    candidate: CandidateRevision,
    case: AdmissionCase,
    reviews: Sequence[AdmissionReview],
    candidate_a1_binding: CandidateA1StoreBinding | None = None,
    repo_root: Path | str,
) -> OperationResult[AdmissionDecision]:
    """Issue one autonomous disposition from exact store/Evidence-bound output."""

    if type(verified_output) is not VerifiedSessionSemanticOutput:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output",
            "requires the exact VerifiedSessionSemanticOutput type",
        )
    try:
        verified_output.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "admission_verified_output_invalid", "verified_output", str(exc)
        )
    if type(verified_output.value) is not ResearchAdmissionDecisionOutcome:
        return _failure(
            "admission_verified_output_invalid",
            "verified_output.value",
            "requires a verified autonomous Admission decision outcome",
        )
    output = verified_output.value.document
    ordered_reviews = sorted(
        reviews, key=lambda item: str(item.document["review_role"])
    )
    expected_reviews = [deep_thaw(item.to_reference()) for item in ordered_reviews]
    if (
        output["session_id"] != verified_output.session_id
        or output["case_ref"] != _case_reference(case)
        or output["candidate_ref"] != _candidate_reference(candidate)
        or deep_thaw(output["review_refs"]) != expected_reviews
    ):
        return _failure(
            "admission_verified_output_mismatch",
            "verified_output.value",
            "decision output does not bind the exact Session, Case, Candidate, and Reviews",
        )
    _, schema_digest, failed = _schema(
        repo_root,
        ADMISSION_DECISION_SCHEMA_REPO_PATH,
        contract_name="admission_decision",
    )
    if failed is not None or schema_digest is None:
        return failed or _failure(
            "admission_contract_schema_invalid",
            "admission_decision",
            "schema could not be loaded",
        )
    a1_document, _a1_digest, a1_failure = _open_candidate_a1_binding(
        candidate_a1_binding,
        candidate=candidate,
        required=bool(case.document["full_rh_case"]),
    )
    if a1_failure is not None:
        return a1_failure
    document = {
        "schema_version": ADMISSION_CONTRACT_VERSION,
        "kind": "admission_decision",
        "contract_schema_sha256": schema_digest,
        "decision_id": output["decision_id"],
        "case_ref": deep_thaw(output["case_ref"]),
        "candidate_ref": deep_thaw(output["candidate_ref"]),
        "admitter": deep_thaw(_verified_principal(verified_output, role="admitter")),
        "review_refs": deep_thaw(output["review_refs"]),
        "disposition": output["disposition"],
        "basis": output["basis"],
        "decision_output_evidence": deep_thaw(
            _verified_output_evidence(verified_output)
        ),
        "decision_output_closure": deep_thaw(
            _verified_output_closure(verified_output)
        ),
        "full_rh_a1_binding": deep_thaw(a1_document),
        "canonical_prestate": deep_thaw(case.document["canonical_prestate"]),
        "canonical_poststate": deep_thaw(case.document["canonical_poststate"]),
        "allowlisted_delta_pointers": deep_thaw(
            case.document["allowlisted_delta_pointers"]
        ),
        "proposed_delta": deep_thaw(case.document["proposed_delta"]),
        "writer_contract": deep_thaw(_writer_contract()),
        "non_inferences": deep_thaw(output["non_inferences"]),
        "created_at": verified_output.finished_at,
        "canonical_effect": "none",
        "authorization_scope": "exact_delta_only",
    }
    return _issue_admission_decision_document(
        document,
        verified_output=verified_output,
        candidate=candidate,
        case=case,
        reviews=ordered_reviews,
        candidate_a1_binding=candidate_a1_binding,
        repo_root=repo_root,
    )


def validate_canonical_commit_receipt(
    document: Mapping[str, Any], *, repo_root: Path | str
) -> OperationResult[CanonicalCommitReceipt]:
    """Validate a deterministic receipt without treating it as a second verdict."""

    if not isinstance(document, Mapping):
        return _failure(
            "admission_contract_invalid",
            "canonical_commit_receipt",
            "must be an object",
        )
    failed = _schema_validate(
        document,
        repo_root=repo_root,
        relative_path=CANONICAL_COMMIT_RECEIPT_SCHEMA_REPO_PATH,
        contract_name="canonical_commit_receipt",
    )
    if failed is not None:
        return failed
    if document["writer_contract"] != _writer_contract():
        return _failure(
            "admission_writer_contract_mismatch",
            "canonical_commit_receipt.writer_contract",
            "does not bind the sole incumbent canonical transaction",
        )
    if (document["full_rh_a1_binding_digest"] is None) != (
        document["full_rh_a1_resolution_digest"] is None
    ):
        return _failure(
            "canonical_commit_receipt_invalid",
            "canonical_commit_receipt.full_rh_a1_resolution_digest",
            "full-RH open-binding and resolved-A1 receipt digests must be present together",
        )
    receipt_material = {
        key: deep_thaw(value)
        for key, value in document.items()
        if key not in {"receipt_id", "contract_schema_sha256"}
    }
    expected_id = f"canonical-commit:{_sha256(canonical_json_bytes(receipt_material))}"
    if document["receipt_id"] != expected_id:
        return _failure(
            "canonical_commit_receipt_invalid",
            "canonical_commit_receipt.receipt_id",
            "does not match the deterministic receipt material",
        )
    frozen = deep_thaw(document)
    value = CanonicalCommitReceipt(
        document=frozen,
        digest_sha256=_sha256(canonical_json_bytes(frozen)),
    )
    return OperationResult(value=value)


def strict_state_from_bytes(raw: bytes) -> Mapping[str, Any]:
    """Decode one exact finite JSON state for canonical transaction consumers."""

    return loads_strict_json_object(raw)


def _reissue_admission_document_from_store(
    record: object,
    *,
    repo_root: Path | str,
) -> AdmissionCase | AdmissionReview | AdmissionDecision:
    """Reapply process-local issuer seals only to an exact Store-issued record."""

    from .workspace_store import AdmissionStoreRecord

    if type(record) is not AdmissionStoreRecord:
        raise ValueError("Admission reissue requires the exact AdmissionStoreRecord")
    record.verify_issued()
    document = deep_thaw(record.document)
    digest = _sha256(canonical_json_bytes(document))
    if digest != record.document_digest:
        raise ValueError("Admission Store document digest is stale")
    schema_path = {
        "case": ADMISSION_CASE_SCHEMA_REPO_PATH,
        "review": ADMISSION_REVIEW_SCHEMA_REPO_PATH,
        "decision": ADMISSION_DECISION_SCHEMA_REPO_PATH,
    }[record.record_kind]
    failed = _schema_validate(
        document,
        repo_root=repo_root,
        relative_path=schema_path,
        contract_name=f"admission_{record.record_kind}",
    )
    if failed is not None:
        assert failed.failure is not None
        raise ValueError(failed.failure.message)
    source_digests = tuple(record.source["issuer_source_digests"])
    if record.record_kind == "case":
        draft = object.__new__(AdmissionCase)
        object.__setattr__(draft, "document", deep_freeze(document))
        object.__setattr__(draft, "digest_sha256", digest)
        object.__setattr__(draft, "_source_digests", source_digests)
        object.__setattr__(draft, "_issuer_token", _CASE_ISSUER_TOKEN)
        object.__setattr__(draft, "_issuer_seal", "")
        return AdmissionCase(
            document=document,
            digest_sha256=digest,
            _source_digests=source_digests,
            _issuer_token=_CASE_ISSUER_TOKEN,
            _issuer_seal=_case_seal(draft),
        )
    if record.record_kind == "review":
        draft = object.__new__(AdmissionReview)
        object.__setattr__(draft, "document", deep_freeze(document))
        object.__setattr__(draft, "digest_sha256", digest)
        object.__setattr__(draft, "_source_bindings", source_digests)
        object.__setattr__(draft, "_issuer_token", _REVIEW_ISSUER_TOKEN)
        object.__setattr__(draft, "_issuer_seal", "")
        return AdmissionReview(
            document=document,
            digest_sha256=digest,
            _source_bindings=source_digests,
            _issuer_token=_REVIEW_ISSUER_TOKEN,
            _issuer_seal=_review_seal(draft),
        )
    draft = object.__new__(AdmissionDecision)
    object.__setattr__(draft, "document", deep_freeze(document))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_source_digests", source_digests)
    object.__setattr__(draft, "_issuer_token", _DECISION_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    return AdmissionDecision(
        document=document,
        digest_sha256=digest,
        _source_digests=source_digests,
        _issuer_token=_DECISION_ISSUER_TOKEN,
        _issuer_seal=_decision_seal(draft),
    )


__all__ = [
    "ADMISSION_CASE_SCHEMA_REPO_PATH",
    "ADMISSION_CONTRACT_VERSION",
    "ADMISSION_DECISION_SCHEMA_REPO_PATH",
    "ADMISSION_REVIEW_SCHEMA_REPO_PATH",
    "CANONICAL_COMMIT_RECEIPT_SCHEMA_REPO_PATH",
    "FULL_RH_REVIEW_ROLES",
    "AdmissionCase",
    "AdmissionDecision",
    "AdmissionReview",
    "CanonicalCommitReceipt",
    "canonical_authority_context_digest",
    "canonical_state_binding",
    "full_rh_a1_required_for_delta",
    "issue_admission_case_from_verified_output",
    "issue_admission_decision_from_verified_output",
    "issue_admission_review_from_verified_output",
    "strict_state_from_bytes",
    "successor_state_binding",
    "validate_admission_case",
    "validate_admission_review",
    "validate_canonical_commit_receipt",
    "verify_admission_review",
    "verify_admission_case",
]
