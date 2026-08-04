"""Procedural, non-deciding Admission preparation and disposable simulation.

Admission remains outside Mission authority.  These helpers prepare a closed
case, verify review/objection bindings, run the one source-bound incumbent
simulation adapter only against a disposable copy, and report whether a later
workspace rebind would be current or stale.  They never write canonical state.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Mapping, MutableMapping, MutableSequence, Sequence

from .historical_replay import compare_json_pointer_delta
from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw

if TYPE_CHECKING:
    from .evidence_store import ClosureManifest


ADMISSION_PREPARATION_VERSION = 1
INCUMBENT_ADMISSION_ADAPTER_ID = "research_state.incumbent_delta_transaction"
INCUMBENT_ADMISSION_ADAPTER_VERSION = 1
_INCUMBENT_ADMISSION_ADAPTER_SPEC = {
    "adapter_id": INCUMBENT_ADMISSION_ADAPTER_ID,
    "adapter_version": INCUMBENT_ADMISSION_ADAPTER_VERSION,
    "input": "strict whole-document JSON plus exact proposed delta ledger",
    "operation": "deterministic RFC6901-plus-id-selector delta application",
    "output": "complete disposable whole-document JSON",
    "canonical_write": False,
}
INCUMBENT_ADMISSION_ADAPTER_SHA256 = hashlib.sha256(
    canonical_json_bytes(_INCUMBENT_ADMISSION_ADAPTER_SPEC)
).hexdigest()

# Admission simulations are transient qualification artifacts.  A fresh process
# intentionally cannot validate an artifact from an earlier process: durable
# acceptance must be reconstructed from the exact preparation and source bytes.
_SIMULATION_ISSUANCE_TOKEN = object()
_SIMULATION_HMAC_KEY = secrets.token_bytes(32)
_PENDING_SIMULATION_NONCES: set[bytes] = set()

_CASE_KEYS = {
    "case_id",
    "candidate_ref",
    "author_ref",
    "exact_statement",
    "hypotheses",
    "domain",
    "normalization",
    "composition_path",
    "circularity_analysis",
    "prohibited_inputs",
    "counterexample_refs",
    "source_refs",
    "non_inferences",
    "canonical_baseline_sha256",
    "full_rh_case",
    "human_boundary_ref",
    "decision_authority_kind",
    "decision_authority_ref",
    "mission_observer_refs",
    "evidence_refs",
    "review_bindings",
    "objections",
    "allowlisted_delta_pointers",
    "proposed_delta",
    "expected_post_state_sha256",
    "simulation_adapter_id",
    "simulation_adapter_version",
    "simulation_adapter_sha256",
}
_REFERENCE_KEYS = {"kind", "id", "revision"}
_REVIEW_KEYS = {"reviewer_ref", "role", "evidence_refs", "status"}
_OBJECTION_KEYS = {
    "objection_id",
    "raised_by_ref",
    "statement",
    "status",
    "resolution_ref",
}
_PROPOSED_DELTA_KEYS = {
    "pointer",
    "change",
    "identity",
    "before_present",
    "after_present",
    "before",
    "after",
}


class _AdmissionError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


@dataclass(frozen=True, slots=True)
class AdmissionCasePreparation:
    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Admission case digest does not match its document")


@dataclass(frozen=True, slots=True)
class AdmissionSimulation:
    case_id: str
    before_sha256: str
    after_sha256: str
    changed_pointers: tuple[str, ...]
    disposable_after: Mapping[str, Any]
    expected_post_state_sha256: str
    simulation_adapter_id: str
    simulation_adapter_version: int
    simulation_adapter_sha256: str
    seal_sha256: str
    canonical_write_performed: bool = False
    reconciliation_required: bool = False
    mathematical_effect: str = "none"
    _issuance_token: object | None = field(default=None, repr=False, compare=False)
    _issuance_nonce: bytes = field(default=b"", repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            self._issuance_token is not _SIMULATION_ISSUANCE_TOKEN
            or self._issuance_nonce not in _PENDING_SIMULATION_NONCES
        ):
            raise ValueError(
                "AdmissionSimulation may only be issued by simulate_admission_case"
            )
        # One-shot consumption makes dataclasses.replace unable to manufacture a
        # second issued object by carrying private fields forward.
        _PENDING_SIMULATION_NONCES.remove(self._issuance_nonce)
        object.__setattr__(self, "disposable_after", deep_freeze(self.disposable_after))
        if self.canonical_write_performed:
            raise ValueError("Admission simulation cannot perform a canonical write")
        if self.mathematical_effect != "none":
            raise ValueError("Admission simulation is mathematically inert")
        if (
            self.simulation_adapter_id != INCUMBENT_ADMISSION_ADAPTER_ID
            or self.simulation_adapter_version
            != INCUMBENT_ADMISSION_ADAPTER_VERSION
            or self.simulation_adapter_sha256
            != INCUMBENT_ADMISSION_ADAPTER_SHA256
        ):
            raise ValueError("Admission simulation does not bind the incumbent adapter")
        if not isinstance(self.seal_sha256, str) or not hmac.compare_digest(
            self.seal_sha256, _simulation_seal(self)
        ):
            raise ValueError("Admission simulation seal is stale or invalid")

    def verify_issued(self) -> bool:
        """Verify module issuance and every sealed field without granting authority."""

        try:
            return (
                self._issuance_token is _SIMULATION_ISSUANCE_TOKEN
                and isinstance(self._issuance_nonce, bytes)
                and bool(self._issuance_nonce)
                and isinstance(self.seal_sha256, str)
                and hmac.compare_digest(self.seal_sha256, _simulation_seal(self))
            )
        except (TypeError, ValueError):
            return False


@dataclass(frozen=True, slots=True)
class AdmissionRebindResult:
    case_id: str
    status: str
    admitted_post_state_sha256: str
    observed_canonical_sha256: str
    workspace_activation_allowed: bool
    reconciliation_required: bool
    canonical_result_preserved: bool = True


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _simulation_seal_material(
    *,
    case_id: str,
    before_sha256: str,
    after_sha256: str,
    changed_pointers: Sequence[str],
    disposable_after: Mapping[str, Any],
    expected_post_state_sha256: str,
    simulation_adapter_id: str,
    simulation_adapter_version: int,
    simulation_adapter_sha256: str,
    canonical_write_performed: bool,
    reconciliation_required: bool,
    mathematical_effect: str,
    issuance_nonce: bytes,
) -> Mapping[str, Any]:
    return {
        "case_id": case_id,
        "before_sha256": before_sha256,
        "after_sha256": after_sha256,
        "changed_pointers": list(changed_pointers),
        "disposable_after": deep_thaw(disposable_after),
        "expected_post_state_sha256": expected_post_state_sha256,
        "simulation_adapter_id": simulation_adapter_id,
        "simulation_adapter_version": simulation_adapter_version,
        "simulation_adapter_sha256": simulation_adapter_sha256,
        "canonical_write_performed": canonical_write_performed,
        "reconciliation_required": reconciliation_required,
        "mathematical_effect": mathematical_effect,
        "issuance_nonce_hex": issuance_nonce.hex(),
    }


def _simulation_seal_from_values(**values: Any) -> str:
    return hmac.new(
        _SIMULATION_HMAC_KEY,
        canonical_json_bytes(_simulation_seal_material(**values)),
        hashlib.sha256,
    ).hexdigest()


def _simulation_seal(simulation: AdmissionSimulation) -> str:
    return _simulation_seal_from_values(
        case_id=simulation.case_id,
        before_sha256=simulation.before_sha256,
        after_sha256=simulation.after_sha256,
        changed_pointers=simulation.changed_pointers,
        disposable_after=simulation.disposable_after,
        expected_post_state_sha256=simulation.expected_post_state_sha256,
        simulation_adapter_id=simulation.simulation_adapter_id,
        simulation_adapter_version=simulation.simulation_adapter_version,
        simulation_adapter_sha256=simulation.simulation_adapter_sha256,
        canonical_write_performed=simulation.canonical_write_performed,
        reconciliation_required=simulation.reconciliation_required,
        mathematical_effect=simulation.mathematical_effect,
        issuance_nonce=simulation._issuance_nonce,
    )


def _failure(
    exc: _AdmissionError, *, reconciliation_required: bool = False
) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(exc.code, exc.location, exc.message),
        metrics={"reconciliation_required": reconciliation_required},
    )


def _error(code: str, location: str, message: str) -> _AdmissionError:
    return _AdmissionError(code, location, message)


def _mapping(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error("admission_case_invalid", location, "must be an object")
    return value


def _sequence(value: Any, location: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error("admission_case_invalid", location, "must be an array")
    return value


def _exact(value: Mapping[str, Any], keys: set[str], location: str) -> None:
    missing = sorted(keys - set(value))
    extra = sorted(set(value) - keys)
    if missing or extra:
        raise _error("admission_case_invalid", location, f"closed object mismatch; missing={missing}, extra={extra}")


def _string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _error("admission_case_invalid", location, "must be a non-empty string")
    return value


def _sha(value: Any, location: str) -> str:
    text = _string(value, location)
    if len(text) != 64 or any(character not in "0123456789abcdef" for character in text):
        raise _error("admission_case_invalid", location, "must be a lowercase SHA-256")
    return text


def _reference(value: Any, location: str) -> Mapping[str, Any]:
    ref = _mapping(value, location)
    _exact(ref, _REFERENCE_KEYS, location)
    _string(ref["kind"], f"{location}.kind")
    _string(ref["id"], f"{location}.id")
    if isinstance(ref["revision"], bool) or not isinstance(ref["revision"], int) or ref["revision"] < 1:
        raise _error("admission_case_invalid", f"{location}.revision", "must be a positive integer")
    return ref


def _reference_identity(reference: Mapping[str, Any]) -> tuple[str, int]:
    return (reference["id"], reference["revision"])


def _string_array(
    value: Any, location: str, *, require_nonempty: bool = True
) -> tuple[str, ...]:
    items = tuple(
        _string(item, f"{location}[{index}]")
        for index, item in enumerate(_sequence(value, location))
    )
    if require_nonempty and not items:
        raise _error("admission_case_invalid", location, "must not be empty")
    if len(items) != len(set(items)):
        raise _error("admission_case_invalid", location, "contains duplicates")
    return items


def _references(value: Any, location: str) -> tuple[Mapping[str, Any], ...]:
    refs = tuple(_reference(item, f"{location}[{index}]") for index, item in enumerate(_sequence(value, location)))
    identities = tuple((ref["kind"], ref["id"], ref["revision"]) for ref in refs)
    if len(identities) != len(set(identities)):
        raise _error("admission_case_invalid", location, "contains duplicate references")
    return refs


def prepare_admission_case(document: Mapping[str, Any]) -> OperationResult[AdmissionCasePreparation]:
    """Validate and freeze one complete procedural Admission case."""

    try:
        case = _mapping(document, "admission_case")
        _exact(case, _CASE_KEYS, "admission_case")
        _string(case["case_id"], "admission_case.case_id")
        candidate_ref = _reference(case["candidate_ref"], "admission_case.candidate_ref")
        author_ref = _reference(case["author_ref"], "admission_case.author_ref")
        if candidate_ref["kind"] != "candidate" or author_ref["kind"] != "author":
            raise _error("admission_case_invalid", "admission_case", "candidate_ref and author_ref require exact typed identities")
        _string(case["exact_statement"], "admission_case.exact_statement")
        _string_array(case["hypotheses"], "admission_case.hypotheses")
        _string(case["domain"], "admission_case.domain")
        _string(case["normalization"], "admission_case.normalization")
        _string_array(case["composition_path"], "admission_case.composition_path")
        _string(case["circularity_analysis"], "admission_case.circularity_analysis")
        _string_array(case["prohibited_inputs"], "admission_case.prohibited_inputs")
        counterexamples = _references(case["counterexample_refs"], "admission_case.counterexample_refs")
        sources = _references(case["source_refs"], "admission_case.source_refs")
        if not counterexamples or not sources:
            raise _error("admission_case_invalid", "admission_case", "requires explicit counterexample and source bindings")
        if any(item["kind"] != "counterexample" for item in counterexamples) or any(item["kind"] != "source" for item in sources):
            raise _error("admission_case_invalid", "admission_case", "counterexample/source references use the wrong kind")
        _string_array(case["non_inferences"], "admission_case.non_inferences")
        _sha(case["canonical_baseline_sha256"], "admission_case.canonical_baseline_sha256")
        if not isinstance(case["full_rh_case"], bool):
            raise _error("admission_case_invalid", "admission_case.full_rh_case", "must be boolean")
        if case["decision_authority_kind"] == "mission":
            raise _error("admission_authority_violation", "admission_case.decision_authority_kind", "Mission may observe but never decide Admission")
        if case["decision_authority_kind"] not in {"human", "admission_panel"}:
            raise _error("admission_authority_violation", "admission_case.decision_authority_kind", "must be human or admission_panel")
        decision_authority_ref = _reference(
            case["decision_authority_ref"],
            "admission_case.decision_authority_ref",
        )
        expected_decision_kind = (
            "human"
            if case["decision_authority_kind"] == "human"
            else "admission_panel"
        )
        if decision_authority_ref["kind"] != expected_decision_kind:
            raise _error("admission_authority_violation", "admission_case.decision_authority_ref", "does not match decision_authority_kind")
        if _reference_identity(decision_authority_ref) == _reference_identity(author_ref):
            raise _error("admission_authority_violation", "admission_case.decision_authority_ref", "decision authority must be identity-distinct from the author")
        if case["full_rh_case"]:
            _string(case["human_boundary_ref"], "admission_case.human_boundary_ref")
            if case["decision_authority_kind"] != "human" or decision_authority_ref["kind"] != "human":
                raise _error("admission_human_boundary_required", "admission_case.decision_authority_kind", "a full-RH case requires a human decision boundary")
        elif case["human_boundary_ref"] is not None:
            _string(case["human_boundary_ref"], "admission_case.human_boundary_ref")
        mission_observers = _references(case["mission_observer_refs"], "admission_case.mission_observer_refs")
        if any(item["kind"] != "mission" for item in mission_observers):
            raise _error("admission_authority_violation", "admission_case.mission_observer_refs", "contains a non-Mission observer identity")
        evidence = _references(case["evidence_refs"], "admission_case.evidence_refs")
        if not evidence or any(item["kind"] != "evidence" for item in evidence):
            raise _error("admission_case_invalid", "admission_case.evidence_refs", "requires typed Evidence references")
        evidence_ids = {(item["kind"], item["id"], item["revision"]) for item in evidence}

        reviews = _sequence(case["review_bindings"], "admission_case.review_bindings")
        if not reviews:
            raise _error("admission_review_incomplete", "admission_case.review_bindings", "requires at least one independent review")
        review_roles: set[str] = set()
        reviewer_identities: set[tuple[str, int]] = set()
        for index, item in enumerate(reviews):
            review = _mapping(item, f"admission_case.review_bindings[{index}]")
            _exact(review, _REVIEW_KEYS, f"admission_case.review_bindings[{index}]")
            reviewer_ref = _reference(review["reviewer_ref"], f"admission_case.review_bindings[{index}].reviewer_ref")
            reviewer_identity = _reference_identity(reviewer_ref)
            if reviewer_ref["kind"] != "reviewer" or reviewer_identity in reviewer_identities:
                raise _error("admission_review_incomplete", f"admission_case.review_bindings[{index}].reviewer_ref", "reviewers must be distinct reviewer identities")
            if reviewer_identity in {
                _reference_identity(author_ref),
                _reference_identity(decision_authority_ref),
            }:
                raise _error("admission_review_incomplete", f"admission_case.review_bindings[{index}].reviewer_ref", "reviewer must be identity-distinct from author and decision authority")
            reviewer_identities.add(reviewer_identity)
            role = _string(review["role"], f"admission_case.review_bindings[{index}].role")
            if role in review_roles:
                raise _error("admission_review_incomplete", "admission_case.review_bindings", "review roles must be independently bound")
            review_roles.add(role)
            bound_evidence = _references(review["evidence_refs"], f"admission_case.review_bindings[{index}].evidence_refs")
            if any((ref["kind"], ref["id"], ref["revision"]) not in evidence_ids for ref in bound_evidence):
                raise _error("admission_review_incomplete", f"admission_case.review_bindings[{index}].evidence_refs", "references evidence outside the case")
            if review["status"] not in {"accepted", "rejected", "pending"}:
                raise _error("admission_case_invalid", f"admission_case.review_bindings[{index}].status", "unsupported review status")

        objections = _sequence(case["objections"], "admission_case.objections")
        objection_ids: set[str] = set()
        for index, item in enumerate(objections):
            objection = _mapping(item, f"admission_case.objections[{index}]")
            _exact(objection, _OBJECTION_KEYS, f"admission_case.objections[{index}]")
            identity = _string(objection["objection_id"], f"admission_case.objections[{index}].objection_id")
            if identity in objection_ids:
                raise _error("admission_case_invalid", "admission_case.objections", "contains duplicate objection IDs")
            objection_ids.add(identity)
            _reference(objection["raised_by_ref"], f"admission_case.objections[{index}].raised_by_ref")
            _string(objection["statement"], f"admission_case.objections[{index}].statement")
            if objection["status"] not in {"blocking", "resolved", "withdrawn"}:
                raise _error("admission_case_invalid", f"admission_case.objections[{index}].status", "unsupported objection status")
            if objection["status"] == "resolved":
                _string(objection["resolution_ref"], f"admission_case.objections[{index}].resolution_ref")
            elif objection["resolution_ref"] is not None:
                raise _error("admission_case_invalid", f"admission_case.objections[{index}].resolution_ref", "only resolved objections carry a resolution")

        allowlist = tuple(_string(item, f"admission_case.allowlisted_delta_pointers[{index}]") for index, item in enumerate(_sequence(case["allowlisted_delta_pointers"], "admission_case.allowlisted_delta_pointers")))
        if not allowlist or len(allowlist) != len(set(allowlist)) or any(not item.startswith("/") for item in allowlist):
            raise _error("admission_case_invalid", "admission_case.allowlisted_delta_pointers", "requires unique JSON Pointers")
        proposed = _sequence(case["proposed_delta"], "admission_case.proposed_delta")
        proposed_pointers: list[str] = []
        for index, item in enumerate(proposed):
            delta = _mapping(item, f"admission_case.proposed_delta[{index}]")
            _exact(delta, _PROPOSED_DELTA_KEYS, f"admission_case.proposed_delta[{index}]")
            pointer = _string(delta["pointer"], f"admission_case.proposed_delta[{index}].pointer")
            if not pointer.startswith("/"):
                raise _error("admission_case_invalid", f"admission_case.proposed_delta[{index}].pointer", "must be a JSON Pointer")
            proposed_pointers.append(pointer)
            if delta["change"] not in {"added", "removed", "modified"}:
                raise _error("admission_case_invalid", f"admission_case.proposed_delta[{index}].change", "unsupported change")
            if delta["identity"] is not None:
                _string(delta["identity"], f"admission_case.proposed_delta[{index}].identity")
            if not isinstance(delta["before_present"], bool) or not isinstance(delta["after_present"], bool):
                raise _error("admission_case_invalid", f"admission_case.proposed_delta[{index}]", "presence flags must be boolean")
            expected_presence = {
                "added": (False, True),
                "removed": (True, False),
                "modified": (True, True),
            }[delta["change"]]
            if (delta["before_present"], delta["after_present"]) != expected_presence:
                raise _error("admission_case_invalid", f"admission_case.proposed_delta[{index}]", "presence flags disagree with change")
        if tuple(proposed_pointers) != allowlist:
            raise _error("admission_case_invalid", "admission_case.proposed_delta", "must exactly enumerate the allowlisted delta in order")
        _sha(case["expected_post_state_sha256"], "admission_case.expected_post_state_sha256")
        if case["simulation_adapter_id"] != INCUMBENT_ADMISSION_ADAPTER_ID:
            raise _error(
                "admission_adapter_invalid",
                "admission_case.simulation_adapter_id",
                "must bind the sole incumbent simulation adapter",
            )
        if (
            isinstance(case["simulation_adapter_version"], bool)
            or case["simulation_adapter_version"]
            != INCUMBENT_ADMISSION_ADAPTER_VERSION
        ):
            raise _error(
                "admission_adapter_invalid",
                "admission_case.simulation_adapter_version",
                "does not bind the incumbent adapter version",
            )
        if case["simulation_adapter_sha256"] != INCUMBENT_ADMISSION_ADAPTER_SHA256:
            raise _error(
                "admission_adapter_invalid",
                "admission_case.simulation_adapter_sha256",
                "does not bind the incumbent adapter specification",
            )
        digest = _sha256(canonical_json_bytes(case))
        value = AdmissionCasePreparation(case, digest)
    except _AdmissionError as exc:
        return _failure(exc)
    except (TypeError, ValueError) as exc:
        return _failure(_error("admission_case_invalid", "admission_case", str(exc)))
    return OperationResult(
        value=value,
        metrics={"review_count": len(reviews), "objection_count": len(objections)},
    )


def preparation_evidence_refs_are_exact_closure_members(
    preparation: AdmissionCasePreparation,
    closure: "ClosureManifest",
) -> bool:
    """Check exact Evidence identity/revision membership without granting authority.

    The closure may contain additional members needed for its own completeness;
    every Evidence reference selected by the Admission preparation must name one
    available closure member with the exact same identity and revision.
    Closure integrity/availability remains the Evidence owner's separate gate.
    """

    from .evidence_store import ClosureManifest

    if type(preparation) is not AdmissionCasePreparation or type(closure) is not ClosureManifest:
        return False
    validated = prepare_admission_case(deep_thaw(preparation.document))
    if (
        not validated.ok
        or validated.value is None
        or validated.value.digest_sha256 != preparation.digest_sha256
    ):
        return False
    required = {
        (reference["id"], reference["revision"])
        for reference in preparation.document["evidence_refs"]
    }
    available_members = {
        (member.member_id, member.revision)
        for member in closure.members
        if member.kind == "evidence" and member.available
    }
    return required.issubset(available_members)


def _pointer_allowed(pointer: str, allowlist: Sequence[str]) -> bool:
    return any(pointer == allowed or pointer.startswith(f"{allowed}/") for allowed in allowlist)


def _decode_pointer_segment(segment: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(segment):
        if segment[index] != "~":
            result.append(segment[index])
            index += 1
            continue
        if index + 1 >= len(segment) or segment[index + 1] not in {"0", "1"}:
            raise _error(
                "admission_delta_invalid",
                "admission_case.proposed_delta.pointer",
                "contains an invalid JSON Pointer escape",
            )
        result.append("~" if segment[index + 1] == "0" else "/")
        index += 2
    return "".join(result)


def _array_identity_index(
    value: MutableSequence[Any], identity: str, *, allow_missing: bool
) -> int | None:
    matches = [
        index
        for index, item in enumerate(value)
        if isinstance(item, Mapping) and item.get("id") == identity
    ]
    if not matches and allow_missing:
        return None
    if len(matches) != 1:
        raise _error(
            "admission_delta_invalid",
            "admission_case.proposed_delta.pointer",
            f"ID selector {identity!r} matched {len(matches)} records",
        )
    return matches[0]


def _traverse_parent(
    document: dict[str, Any], pointer: str
) -> tuple[MutableMapping[str, Any] | MutableSequence[Any], str]:
    if not pointer.startswith("/") or pointer == "/":
        raise _error(
            "admission_delta_invalid",
            "admission_case.proposed_delta.pointer",
            "must address a non-root value",
        )
    segments = [_decode_pointer_segment(item) for item in pointer[1:].split("/")]
    current: Any = document
    for segment in segments[:-1]:
        if isinstance(current, MutableMapping):
            if segment not in current:
                raise _error(
                    "admission_delta_invalid",
                    "admission_case.proposed_delta.pointer",
                    f"missing object key {segment!r}",
                )
            current = current[segment]
        elif isinstance(current, MutableSequence):
            if segment.startswith("@id="):
                index = _array_identity_index(current, segment[4:], allow_missing=False)
                assert index is not None
            elif segment.isdigit() and int(segment) < len(current):
                index = int(segment)
            else:
                raise _error(
                    "admission_delta_invalid",
                    "admission_case.proposed_delta.pointer",
                    "array selector is invalid or out of range",
                )
            current = current[index]
        else:
            raise _error(
                "admission_delta_invalid",
                "admission_case.proposed_delta.pointer",
                "pointer traverses a scalar",
            )
    if not isinstance(current, (MutableMapping, MutableSequence)):
        raise _error(
            "admission_delta_invalid",
            "admission_case.proposed_delta.pointer",
            "pointer parent is not mutable JSON",
        )
    return current, segments[-1]


def _same_json(left: Any, right: Any) -> bool:
    return canonical_json_bytes(left) == canonical_json_bytes(right)


def _apply_incumbent_delta(
    document: dict[str, Any], delta: Mapping[str, Any]
) -> None:
    parent, segment = _traverse_parent(document, delta["pointer"])
    present: bool
    current: Any = None
    selector: str | int = segment
    if isinstance(parent, MutableMapping):
        present = segment in parent
        if present:
            current = parent[segment]
    else:
        if segment.startswith("@id="):
            identity = segment[4:]
            found = _array_identity_index(parent, identity, allow_missing=True)
            present = found is not None
            selector = found if found is not None else len(parent)
        elif segment.isdigit():
            selector = int(segment)
            present = selector < len(parent)
        else:
            raise _error(
                "admission_delta_invalid",
                "admission_case.proposed_delta.pointer",
                "array selector is invalid",
            )
        if present:
            current = parent[selector]
    if present != delta["before_present"]:
        raise _error(
            "admission_delta_precondition_failed",
            delta["pointer"],
            "before-presence precondition does not match the disposable state",
        )
    if present and not _same_json(current, delta["before"]):
        raise _error(
            "admission_delta_precondition_failed",
            delta["pointer"],
            "before-value precondition does not match the disposable state",
        )
    change = delta["change"]
    if change == "removed":
        if isinstance(parent, MutableMapping):
            del parent[segment]
        else:
            del parent[selector]
        return
    after = deep_thaw(delta["after"])
    if isinstance(parent, MutableMapping):
        parent[segment] = after
    elif change == "added":
        if segment.startswith("@id="):
            if not isinstance(after, Mapping) or after.get("id") != segment[4:]:
                raise _error(
                    "admission_delta_invalid",
                    delta["pointer"],
                    "ID-selector addition must add the matching record identity",
                )
            parent.append(after)
        elif selector == len(parent):
            parent.append(after)
        else:
            parent.insert(selector, after)
    else:
        parent[selector] = after


def _run_incumbent_simulation_adapter(
    document: dict[str, Any], deltas: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any]:
    """Apply the frozen incumbent delta protocol to a disposable document."""

    for delta in deltas:
        _apply_incumbent_delta(document, delta)
    return document


def simulate_admission_case(
    preparation: AdmissionCasePreparation,
    canonical_before: Mapping[str, Any],
) -> OperationResult[AdmissionSimulation]:
    """Run the sole incumbent simulation adapter against a disposable copy."""

    case = preparation.document
    before_bytes = canonical_json_bytes(canonical_before)
    isolated_before = loads_strict_json_object(before_bytes)
    before_sha = _sha256(before_bytes)
    if before_sha != case["canonical_baseline_sha256"]:
        return _failure(_error("admission_baseline_stale", "admission_case.canonical_baseline_sha256", "does not match the supplied canonical document"))
    if any(review["status"] != "accepted" for review in case["review_bindings"]):
        return _failure(_error("admission_review_incomplete", "admission_case.review_bindings", "all bound reviews must be accepted before simulation"))
    if any(objection["status"] == "blocking" for objection in case["objections"]):
        return _failure(_error("admission_objection_blocking", "admission_case.objections", "a blocking objection remains"))
    disposable = deep_thaw(isolated_before)
    try:
        after = _run_incumbent_simulation_adapter(
            disposable, deep_thaw(case["proposed_delta"])
        )
    except _AdmissionError as exc:
        return _failure(exc)
    except Exception as exc:
        return _failure(
            _error("admission_simulation_failed", "incumbent_adapter", str(exc))
        )
    if not isinstance(after, Mapping):
        return _failure(_error("admission_simulation_failed", "incumbent_adapter", "must return a complete object"))
    if canonical_json_bytes(canonical_before) != before_bytes:
        return _failure(
            _error(
                "admission_source_mutated",
                "canonical_before",
                "incumbent adapter changed the caller source",
            ),
            reconciliation_required=True,
        )
    try:
        isolated_after = loads_strict_json_object(canonical_json_bytes(after))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        return _failure(_error("admission_simulation_failed", "incumbent_adapter", f"returned noncanonical JSON: {exc}"))
    deltas = compare_json_pointer_delta(isolated_before, isolated_after)
    unallowlisted = tuple(item.pointer for item in deltas if not _pointer_allowed(item.pointer, case["allowlisted_delta_pointers"]))
    if unallowlisted:
        return _failure(_error("admission_delta_not_allowlisted", "admission_case.allowlisted_delta_pointers", f"unallowlisted changes: {unallowlisted}"))
    actual_delta = tuple(item.to_mapping() for item in deltas)
    if canonical_json_bytes(actual_delta) != canonical_json_bytes(case["proposed_delta"]):
        return _failure(_error("admission_delta_mismatch", "admission_case.proposed_delta", "adapter result does not exactly match the proposed delta ledger"))
    after_sha = _sha256(canonical_json_bytes(isolated_after))
    expected = case["expected_post_state_sha256"]
    if after_sha != expected:
        return _failure(_error("admission_post_state_mismatch", "admission_case.expected_post_state_sha256", "disposable post-state digest differs"))
    issuance_nonce = secrets.token_bytes(32)
    issued_values = {
        "case_id": case["case_id"],
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "changed_pointers": tuple(item.pointer for item in deltas),
        "disposable_after": isolated_after,
        "expected_post_state_sha256": expected,
        "simulation_adapter_id": INCUMBENT_ADMISSION_ADAPTER_ID,
        "simulation_adapter_version": INCUMBENT_ADMISSION_ADAPTER_VERSION,
        "simulation_adapter_sha256": INCUMBENT_ADMISSION_ADAPTER_SHA256,
        "canonical_write_performed": False,
        "reconciliation_required": False,
        "mathematical_effect": "none",
    }
    seal = _simulation_seal_from_values(
        **issued_values,
        issuance_nonce=issuance_nonce,
    )
    _PENDING_SIMULATION_NONCES.add(issuance_nonce)
    try:
        value = AdmissionSimulation(
            **issued_values,
            seal_sha256=seal,
            _issuance_token=_SIMULATION_ISSUANCE_TOKEN,
            _issuance_nonce=issuance_nonce,
        )
    finally:
        _PENDING_SIMULATION_NONCES.discard(issuance_nonce)
    return OperationResult(
        value=value,
        metrics={
            "changed_pointer_count": len(deltas),
            "reconciliation_required": False,
        },
    )


def rebind_after_admission(
    simulation: AdmissionSimulation, observed_canonical_sha256: str
) -> AdmissionRebindResult:
    """Classify the post-Admission workspace rebind without altering either side."""

    if type(simulation) is not AdmissionSimulation or not simulation.verify_issued():
        raise ValueError("Admission rebind requires an issued, seal-valid simulation")

    current = observed_canonical_sha256 == simulation.expected_post_state_sha256
    return AdmissionRebindResult(
        case_id=simulation.case_id,
        status="current" if current else "stale_blocked",
        admitted_post_state_sha256=simulation.expected_post_state_sha256,
        observed_canonical_sha256=observed_canonical_sha256,
        workspace_activation_allowed=current,
        reconciliation_required=not current,
        canonical_result_preserved=True,
    )
