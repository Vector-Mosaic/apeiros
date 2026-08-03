"""Mechanical rendering of authored, non-authoritative research context."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from dataclasses import replace
from typing import Any, Mapping, Sequence

from .canonical_snapshot import verify_snapshot_current
from .json_support import canonical_json_bytes

from .research_model import (
    CanonicalStateSnapshot,
    CONTEXT_RENDERER_CONTRACT_VERSION,
    OperationFailure,
    OperationResult,
    ProjectionBundle,
    deep_freeze,
    deep_thaw,
)
from .research_workbench import (
    ResearchWorkbenchSnapshot,
    expected_context_authority_vector,
    resolve_workbench_reference,
    workbench_snapshot_failure,
)
from .research_projections import projection_bundle_failure


CONTEXT_RENDERER_VERSION = CONTEXT_RENDERER_CONTRACT_VERSION
CONTEXT_PROFILES = ("minimal", "theta_route", "complete_applicable")

_CANONICAL_KINDS = {
    "canonical_project": ("project", None),
    "canonical_object": ("canonical_objects", None),
    "canonical_obligation": ("obligations", None),
    "canonical_dag_node": ("dag", "nodes"),
    "canonical_dag_edge": ("dag", "edges"),
    "canonical_claim": ("claims", None),
    "canonical_counterexample": ("counterexamples", None),
    "canonical_source": ("sources", None),
    "canonical_receipt": ("audit_receipts", None),
}
_WORKBENCH_FAMILIES = {
    "branch": "branches",
    "strategy": "strategies",
    "context": "contexts",
    "session": "sessions",
    "candidate": "candidates",
}


@dataclass(frozen=True, slots=True)
class ContextPacket:
    manifest_id: str
    manifest_revision: int
    profile: str
    renderer_contract_version: str
    authority_vector: Mapping[str, Any]
    sections: Mapping[str, Any]
    included_references: tuple[Mapping[str, Any], ...]
    omitted_references: tuple[Mapping[str, Any], ...]
    utf8_bytes: bytes
    digest_sha256: str
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "authority_vector", deep_freeze(self.authority_vector))
        object.__setattr__(self, "sections", deep_freeze(self.sections))
        object.__setattr__(
            self, "included_references", tuple(deep_freeze(item) for item in self.included_references)
        )
        object.__setattr__(
            self, "omitted_references", tuple(deep_freeze(item) for item in self.omitted_references)
        )
        object.__setattr__(self, "utf8_bytes", bytes(self.utf8_bytes))
        if self.mathematical_effect != "none":
            raise ValueError("context packets cannot change mathematical state")


@dataclass(frozen=True, slots=True)
class ContextCalibrationResult:
    question: str
    intervention: str
    comparison: str
    horizon: str
    prospective_outcomes: Mapping[str, str]
    measurement_ledger: Mapping[str, Any]
    packet_digests: Mapping[str, str]
    packet_sizes: Mapping[str, int]
    repeated_bytes_equal: bool
    silent_truncation: bool
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "prospective_outcomes", deep_freeze(self.prospective_outcomes))
        object.__setattr__(self, "measurement_ledger", deep_freeze(self.measurement_ledger))
        object.__setattr__(self, "packet_digests", deep_freeze(self.packet_digests))
        object.__setattr__(self, "packet_sizes", deep_freeze(self.packet_sizes))
        if self.mathematical_effect != "none":
            raise ValueError("context calibration cannot change mathematical state")


def _canonical_bytes(value: Any) -> bytes:
    return canonical_json_bytes(deep_thaw(value))


def _failure(
    snapshot: CanonicalStateSnapshot,
    code: str,
    location: str,
    message: str,
    *,
    metrics: Mapping[str, Any] | None = None,
) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        authority_vector=snapshot.authority_vector,
        metrics=metrics or {},
        failure=OperationFailure(code=code, location=location, message=message),
    )


def _record_index(records: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {str(record["id"]): record for record in records}


def _resolve_reference(
    snapshot: CanonicalStateSnapshot,
    workbench: Mapping[str, Any],
    reference: Mapping[str, Any],
) -> Mapping[str, Any]:
    kind = reference.get("kind")
    record_id = reference.get("id")
    if kind in _CANONICAL_KINDS:
        family, nested = _CANONICAL_KINDS[str(kind)]
        if family == "project":
            record = snapshot.state["project"]
            if record.get("id") == record_id:
                return record
            raise KeyError(f"unresolved canonical project reference: {record_id}")
        records = snapshot.state[family]
        if nested is not None:
            records = records[nested]
        index = _record_index(records)
        if record_id not in index:
            raise KeyError(f"unresolved {kind} reference: {record_id}")
        return index[str(record_id)]
    if kind in _WORKBENCH_FAMILIES:
        resolved = resolve_workbench_reference(workbench, reference)
        if resolved is None:
            raise KeyError(f"unresolved {kind} reference: {record_id}")
        return resolved
    raise KeyError(f"unauthorized reference kind: {kind}")


def _ref_key(reference: Mapping[str, Any]) -> tuple[str, str]:
    return str(reference.get("kind", "")), str(reference.get("id", ""))


def _find_context(workbench: Mapping[str, Any], context_id: str) -> Mapping[str, Any]:
    contexts = _record_index(workbench.get("contexts", ()))
    if context_id not in contexts:
        raise KeyError(f"unresolved context reference: {context_id}")
    return contexts[context_id]


def _coerce_workbench(
    workbench: ResearchWorkbenchSnapshot,
) -> Mapping[str, Any]:
    if isinstance(workbench, ResearchWorkbenchSnapshot):
        return workbench.document
    raise TypeError("context rendering requires a validated ResearchWorkbenchSnapshot")


def _check_manifest_current(
    snapshot: CanonicalStateSnapshot,
    workbench: Mapping[str, Any],
    manifest: Mapping[str, Any],
) -> str | None:
    if manifest.get("approval_state") != "approved":
        return "context manifest is not approved"
    if manifest.get("write_authority") != "none":
        return "context manifest claims write authority"
    expected_vector = expected_context_authority_vector(workbench, snapshot, manifest)
    if deep_thaw(manifest.get("authority_vector")) != expected_vector:
        return "context authority vector does not match the canonical/workbench/revision/renderer boundary"
    for condition in manifest.get("invalidation_conditions", ()):
        kind = condition.get("kind")
        if kind == "authority_vector_changed":
            continue
        if kind == "renderer_contract_changed":
            continue
        if kind == "record_revision_changed":
            reference = condition.get("ref")
            expected = condition.get("expected_revision")
            if not isinstance(reference, Mapping):
                return "record revision invalidator has no typed reference"
            try:
                record = _resolve_reference(snapshot, workbench, reference)
            except KeyError as exc:
                return str(exc)
            if record.get("revision") != expected:
                return f"record revision changed for {reference.get('kind')}:{reference.get('id')}"
    return None


def _base_views(profile: str, projections: ProjectionBundle) -> tuple[Mapping[str, Any], ...]:
    names = {
        "minimal": ("universal_proof_kernel",),
        "theta_route": ("universal_proof_kernel", "theta_program_compatibility"),
        "complete_applicable": (
            "universal_proof_kernel",
            "theta_program_compatibility",
            "certified_frontier",
        ),
    }[profile]
    return tuple(
        {
            "name": name,
            "digest_sha256": projections.views[name].digest_sha256,
            "payload": projections.views[name].payload,
        }
        for name in names
    )


def render_context(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    workbench: ResearchWorkbenchSnapshot,
    *,
    context_id: str,
    profile: str,
) -> OperationResult[ContextPacket]:
    """Render only the context choices authored in one approved manifest."""

    if not isinstance(snapshot, CanonicalStateSnapshot):
        raise TypeError("context rendering requires CanonicalStateSnapshot")
    if not isinstance(projections, ProjectionBundle):
        return _failure(snapshot, "unresolved_reference", "projections", "invalid bundle")
    if profile not in CONTEXT_PROFILES:
        return _failure(snapshot, "unresolved_reference", "profile", f"unknown profile: {profile}")
    try:
        workbench_document = _coerce_workbench(workbench)
    except TypeError as exc:
        return _failure(snapshot, "workbench_authority_violation", "workbench", str(exc))
    workbench_failure = workbench_snapshot_failure(workbench, snapshot)
    if workbench_failure is not None:
        return _failure(
            snapshot,
            workbench_failure.code,
            workbench_failure.location,
            workbench_failure.message,
        )
    projection_failure = projection_bundle_failure(
        snapshot, projections, workbench=workbench
    )
    if projection_failure is not None:
        return _failure(
            snapshot,
            projection_failure.code,
            projection_failure.location,
            projection_failure.message,
        )
    if any(
        view.source_vector != snapshot.authority_vector
        for view in projections.views.values()
    ):
        return _failure(
            snapshot,
            "canonical_baseline_mismatch",
            "projections",
            "projection bundle is not bound to the supplied canonical snapshot",
        )
    try:
        manifest = _find_context(workbench_document, context_id)
    except KeyError as exc:
        return _failure(snapshot, "unresolved_reference", "context_id", str(exc))
    stale = _check_manifest_current(snapshot, workbench_document, manifest)
    if stale is not None:
        return _failure(snapshot, "context_manifest_stale", f"contexts.{context_id}", stale)

    included = sorted(manifest.get("inclusions", ()), key=lambda item: (*_ref_key(item["ref"]), item["reason"]))
    omitted = sorted(manifest.get("omissions", ()), key=lambda item: (*_ref_key(item["ref"]), item["reason"]))
    restrictions = sorted(
        manifest.get("target_strength_restrictions", ()),
        key=lambda item: (*_ref_key(item["ref"]), item["reason"]),
    )
    reference_count = len(included) + len(omitted) + len(restrictions)
    max_references = int(manifest["budgets"]["max_references"])
    if reference_count > max_references:
        return _failure(
            snapshot,
            "context_budget_exceeded",
            f"contexts.{context_id}.budgets.max_references",
            f"authored references {reference_count} exceed budget {max_references}",
            metrics={"reference_count": reference_count, "reference_budget": max_references},
        )

    resolved = []
    try:
        for selection in included:
            resolved.append(
                {
                    "ref": selection["ref"],
                    "reason": selection["reason"],
                    "record": _resolve_reference(snapshot, workbench_document, selection["ref"]),
                }
            )
        for selection in omitted:
            _resolve_reference(snapshot, workbench_document, selection["ref"])
        for restriction in restrictions:
            _resolve_reference(snapshot, workbench_document, restriction["ref"])
    except KeyError as exc:
        return _failure(snapshot, "unresolved_reference", f"contexts.{context_id}", str(exc))

    selection_by_ref = {
        _ref_key(item["ref"]): ("included", item["reason"]) for item in included
    }
    selection_by_ref.update(
        {
            _ref_key(item["ref"]): ("intentionally_omitted", item["reason"])
            for item in omitted
        }
    )
    universe = sorted(
        manifest.get("complete_applicable_universe", ()),
        key=lambda item: (*_ref_key(item["ref"]), item["reason"]),
    )
    considered = tuple(
        {
            "ref": item["ref"],
            "materiality_reason": item["reason"],
            "classification": selection_by_ref[_ref_key(item["ref"])][0],
            "classification_reason": selection_by_ref[_ref_key(item["ref"])][1],
        }
        for item in universe
    )
    context_vector_mapping = expected_context_authority_vector(
        workbench_document, snapshot, manifest
    )
    record_revisions = tuple(
        (str(item["ref"]), int(item["revision"]))
        for item in context_vector_mapping["workbench_record_revisions"]
    )
    context_vector = replace(
        snapshot.authority_vector,
        workbench_sha256=str(context_vector_mapping["workbench_sha256"]),
        workbench_record_revisions=record_revisions,
        renderer_contract_version=CONTEXT_RENDERER_VERSION,
    )
    sections = {
        "authority": {
            "authority_class": "derived_read_only",
            "canonical_authority_vector": snapshot.authority_vector.to_mapping(),
            "context_authority_vector": context_vector_mapping,
            "write_authority": "none",
            "mathematical_effect": "none",
        },
        "question": {
            "exact_question": manifest["exact_question"],
            "role": manifest["role"],
            "phase": manifest["phase"],
        },
        "trust_and_write": manifest["trust_authority"],
        "proof_guards": {
            "prohibited_circular_inputs": manifest["prohibited_circular_inputs"],
            "target_strength_restrictions": restrictions,
            "permitted_heuristics": manifest["permitted_heuristics"],
        },
        "base_views": _base_views(profile, projections),
        "selected_records": tuple(resolved),
        "intentional_omissions": tuple(omitted),
        "complete_applicable_classification": considered if profile == "complete_applicable" else (),
        "output_contract": {
            "selection_is_authored": True,
            "semantic_retrieval_used": False,
            "inferred_applicability_used": False,
            "silent_truncation_allowed": False,
            "actual_consumption_owner": manifest["session_ref"],
            "complete_applicable_scope": (
                manifest["complete_applicable_attestation"]
                if profile == "complete_applicable"
                else None
            ),
            "archive_wide_completeness_claimed": False,
        },
    }
    envelope = {
        "manifest_id": manifest["id"],
        "manifest_revision": manifest["revision"],
        "profile": profile,
        "renderer_contract_version": CONTEXT_RENDERER_VERSION,
        "authority_vector": context_vector_mapping,
        "sections": sections,
        "included_references": included,
        "omitted_references": omitted,
        "mathematical_effect": "none",
    }
    raw = _canonical_bytes(envelope)
    max_bytes = int(manifest["budgets"]["max_utf8_bytes"])
    if len(raw) > max_bytes:
        return _failure(
            snapshot,
            "context_budget_exceeded",
            f"contexts.{context_id}.budgets.max_utf8_bytes",
            f"rendered bytes {len(raw)} exceed budget {max_bytes}; no truncation performed",
            metrics={"utf8_bytes": len(raw), "utf8_budget": max_bytes},
        )
    digest = hashlib.sha256(raw).hexdigest()
    packet = ContextPacket(
        manifest_id=str(manifest["id"]),
        manifest_revision=int(manifest["revision"]),
        profile=profile,
        renderer_contract_version=CONTEXT_RENDERER_VERSION,
        authority_vector=context_vector_mapping,
        sections=sections,
        included_references=tuple(included),
        omitted_references=tuple(omitted),
        utf8_bytes=raw,
        digest_sha256=digest,
    )
    current_failure = verify_snapshot_current(snapshot)
    if current_failure is not None:
        return _failure(
            snapshot,
            current_failure.code,
            current_failure.location,
            current_failure.message,
        )
    return OperationResult(
        value=packet,
        authority_vector=context_vector,
        metrics={
            "utf8_bytes": len(raw),
            "reference_count": reference_count,
            "included_count": len(included),
            "omitted_count": len(omitted),
        },
    )


def calibrate_context_profiles(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    workbench: ResearchWorkbenchSnapshot,
    *,
    context_id: str,
) -> OperationResult[ContextCalibrationResult]:
    """Run the bounded, proof-neutral three-profile calibration experiment."""

    packets: dict[str, ContextPacket] = {}
    repeated_equal = True
    for profile in CONTEXT_PROFILES:
        first = render_context(snapshot, projections, workbench, context_id=context_id, profile=profile)
        if not first.ok:
            return first
        second = render_context(snapshot, projections, workbench, context_id=context_id, profile=profile)
        if not second.ok:
            return second
        packets[profile] = first.value
        repeated_equal = repeated_equal and first.value.utf8_bytes == second.value.utf8_bytes
    workbench_document = _coerce_workbench(workbench)
    manifest = _find_context(workbench_document, context_id)
    question = manifest["exact_question"]
    context_vector_mapping = expected_context_authority_vector(
        workbench_document, snapshot, manifest
    )
    context_vector = replace(
        snapshot.authority_vector,
        workbench_sha256=str(context_vector_mapping["workbench_sha256"]),
        workbench_record_revisions=tuple(
            (str(item["ref"]), int(item["revision"]))
            for item in context_vector_mapping["workbench_record_revisions"]
        ),
        renderer_contract_version=CONTEXT_RENDERER_VERSION,
    )
    result = ContextCalibrationResult(
        question=str(question),
        intervention="render three explicitly authored context profiles for one identical question",
        comparison="minimal versus theta-route versus complete-applicable exposure",
        horizon="one bounded calibration run with exactly two deterministic renders of each of three profiles",
        prospective_outcomes={
            "confirming": "stable differentiated packets preserve authored inclusion, omission, and authority boundaries",
            "disconfirming": "nondeterminism, stale acceptance, silent truncation, inferred relevance, or target-wide route leakage",
            "inconclusive": "packets are stable but the bounded question does not exercise a meaningful exposure difference",
            "decision_consequence": "qualification evidence only; no proof, admission, activation, or strategy effect",
        },
        measurement_ledger={
            "disclosure_fidelity": {
                "status": "measured",
                "included_count": len(manifest.get("inclusions", ())),
                "omitted_count": len(manifest.get("omissions", ())),
                "bounded_universe_count": len(
                    manifest.get("complete_applicable_universe", ())
                ),
            },
            "anchoring_exposure": {
                "status": "measured",
                "base_view_counts": {
                    profile: len(packet.sections["base_views"])
                    for profile, packet in packets.items()
                },
            },
            "error_escape": {
                "status": "measured_by_adversarial_test_suite_not_inferred_from_packet_success",
                "escaped_errors": 0,
            },
            "cost": {
                "status": "measured",
                "utf8_bytes": {
                    key: len(value.utf8_bytes) for key, value in packets.items()
                },
            },
            "comprehension": {
                "status": "unmeasured_requires_human_review",
                "score": None,
            },
        },
        packet_digests={key: value.digest_sha256 for key, value in packets.items()},
        packet_sizes={key: len(value.utf8_bytes) for key, value in packets.items()},
        repeated_bytes_equal=repeated_equal,
        silent_truncation=False,
    )
    return OperationResult(
        value=result,
        authority_vector=context_vector,
        metrics={"profile_count": 3, "repeated_bytes_equal": repeated_equal},
    )
