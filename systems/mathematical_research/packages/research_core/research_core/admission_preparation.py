"""Procedural, non-deciding Admission simulation and disposable rebind.

Admission remains outside Mission authority.  The singular validated
``AdmissionCase`` comes from ``admission_contract``; these helpers only run the
incumbent delta adapter against a disposable copy and report whether a later
workspace rebind would be current or stale.  They never write canonical state.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Mapping, MutableMapping, MutableSequence, Sequence

from .admission_contract import AdmissionCase
from .historical_replay import compare_json_pointer_delta
from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw

if TYPE_CHECKING:
    from .evidence_store import ClosureManifest


ADMISSION_PREPARATION_VERSION = 2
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

class _AdmissionError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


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


def admission_case_evidence_refs_are_exact_closure_members(
    case: AdmissionCase,
    closure: "ClosureManifest",
) -> bool:
    """Check exact Admission Case Evidence membership without granting authority.

    The closure may contain additional members needed for its own completeness;
    every Evidence reference selected by the Admission Case must name one
    available closure member with the exact same identity and revision.
    Closure integrity/availability remains the Evidence owner's separate gate.
    """

    from .evidence_store import ClosureManifest

    if type(case) is not AdmissionCase or type(closure) is not ClosureManifest:
        return False
    required = {
        (
            reference["id"],
            reference["revision"],
            reference["digest_sha256"],
        )
        for reference in case.document["evidence_refs"]
    }
    available_members = {
        (member.member_id, member.revision, member.payload_sha256)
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
    case: AdmissionCase,
    canonical_before: Mapping[str, Any],
) -> OperationResult[AdmissionSimulation]:
    """Run the sole incumbent simulation adapter against a disposable copy."""

    if type(case) is not AdmissionCase:
        return _failure(
            _error(
                "admission_case_invalid",
                "admission_case",
                "simulation requires the singular validated AdmissionCase type",
            )
        )
    document = case.document
    before_bytes = canonical_json_bytes(canonical_before)
    isolated_before = loads_strict_json_object(before_bytes)
    before_sha = _sha256(before_bytes)
    if before_sha != document["canonical_prestate"]["normalized_sha256"]:
        return _failure(
            _error(
                "admission_baseline_stale",
                "admission_case.canonical_prestate.normalized_sha256",
                "does not match the supplied canonical document",
            )
        )
    disposable = deep_thaw(isolated_before)
    try:
        after = _run_incumbent_simulation_adapter(
            disposable, deep_thaw(document["proposed_delta"])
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
    unallowlisted = tuple(
        item.pointer
        for item in deltas
        if not _pointer_allowed(
            item.pointer, document["allowlisted_delta_pointers"]
        )
    )
    if unallowlisted:
        return _failure(_error("admission_delta_not_allowlisted", "admission_case.allowlisted_delta_pointers", f"unallowlisted changes: {unallowlisted}"))
    actual_delta = tuple(item.to_mapping() for item in deltas)
    if canonical_json_bytes(actual_delta) != canonical_json_bytes(
        document["proposed_delta"]
    ):
        return _failure(_error("admission_delta_mismatch", "admission_case.proposed_delta", "adapter result does not exactly match the proposed delta ledger"))
    after_sha = _sha256(canonical_json_bytes(isolated_after))
    expected = document["canonical_poststate"]["normalized_sha256"]
    if after_sha != expected:
        return _failure(_error("admission_post_state_mismatch", "admission_case.canonical_poststate.normalized_sha256", "disposable post-state digest differs"))
    issuance_nonce = secrets.token_bytes(32)
    issued_values = {
        "case_id": document["case_id"],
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
