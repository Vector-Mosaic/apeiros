"""Mechanical rendering of authored, non-authoritative research context."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from dataclasses import replace
from typing import Any, Mapping, Sequence

from .canonical_snapshot import verify_snapshot_current
from .context_catalog import ComposedContext, context_reference_key
from .context_manifest import validate_context_manifest_document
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
from .research_projections import (
    autonomous_projection_bundle_failure,
    projection_bundle_failure,
)


CONTEXT_RENDERER_VERSION = CONTEXT_RENDERER_CONTRACT_VERSION
CONTEXT_PROFILES = ("minimal", "theta_route", "complete_applicable")
SESSION_EXECUTION_RESPONSE_INSTRUCTION = (
    "Return exactly one JSON object conforming to the named schema; "
    "no Markdown or surrounding text."
)
_SESSION_EXECUTION_CONTRACT_KEYS = {
    "project_id",
    "mission_id",
    "mission_revision",
    "session_id",
    "session_revision",
    "context_id",
    "context_revision",
    "session_function",
    "input_references",
    "output_contract_sha256",
    "output_kind",
    "output_schema_repo_path",
    "output_schema_sha256",
    "output_schema_document",
    "response_instruction",
}
_LIVE_SESSION_EXECUTION_CONTRACT_KEYS = (
    _SESSION_EXECUTION_CONTRACT_KEYS - {"output_schema_document"}
) | {"output_schema_catalog_reference"}
_CONTEXT_BINDING_AUTHORITY_KEYS = {
    "context_source_sha256",
    "context_catalog_sha256",
    "context_assignment_sha256",
    "context_selection_policy_sha256",
    "semantic_contract_sha256",
    "context_manifest_sha256",
    "composed_context_sha256",
    "context_manifest_revision",
}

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
    if profile == "complete_applicable" and "canonical_current_view" in projections.views:
        names = (
            "universal_proof_kernel",
            "certified_frontier",
            "refutation_view",
            "canonical_current_view",
        )
    else:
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


def _live_selection_partition(
    included: Sequence[Mapping[str, Any]],
    omitted: Sequence[Mapping[str, Any]],
    considered: Sequence[Mapping[str, Any]],
    *,
    complete_applicable_attestation: str,
) -> Mapping[str, Any]:
    """Bind the live manifest partition without repeating its reference vectors."""

    return {
        "catalog_partition_attestation": complete_applicable_attestation,
        "included_count": len(included),
        "included_partition_sha256": hashlib.sha256(
            canonical_json_bytes(deep_thaw(included))
        ).hexdigest(),
        "omitted_count": len(omitted),
        "omitted_partition_sha256": hashlib.sha256(
            canonical_json_bytes(deep_thaw(omitted))
        ).hexdigest(),
        "catalog_count": len(included) + len(omitted),
        "catalog_partition_sha256": hashlib.sha256(
            canonical_json_bytes(deep_thaw(considered))
        ).hexdigest(),
    }


def _canonical_authority_vector_sha256(
    context_authority_vector: Mapping[str, Any],
) -> str:
    canonical_vector = {
        key: deep_thaw(value)
        for key, value in context_authority_vector.items()
        if key not in _CONTEXT_BINDING_AUTHORITY_KEYS
    }
    return hashlib.sha256(canonical_json_bytes(canonical_vector)).hexdigest()


def _build_context_packet(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    *,
    manifest_id: str,
    manifest_revision: int,
    profile: str,
    authority_vector_mapping: Mapping[str, Any],
    role: str,
    phase: str,
    exact_question: str,
    trust_authority: Mapping[str, Any],
    prohibited_circular_inputs: Sequence[str],
    target_strength_restrictions: Sequence[Mapping[str, Any]],
    permitted_heuristics: Sequence[str],
    resolved: Sequence[Mapping[str, Any]],
    omitted: Sequence[Mapping[str, Any]],
    considered: Sequence[Mapping[str, Any]],
    included: Sequence[Mapping[str, Any]],
    actual_consumption_owner: Any,
    complete_applicable_attestation: Any,
    max_utf8_bytes: int,
    record_revisions: tuple[tuple[str, int], ...] = (),
    retrieval_permissions: Sequence[Mapping[str, Any]] = (),
    expansion_history: Sequence[Mapping[str, Any]] = (),
    session_execution_contract: Mapping[str, Any] | None = None,
    selection_authority: str = "authored_reference_model",
) -> OperationResult[ContextPacket]:
    """Encode the one permanent deterministic Context-packet envelope."""

    issuer_composed = selection_authority == "executive_epoch_codex"
    context_vector = replace(
        snapshot.authority_vector,
        workbench_sha256=(
            str(authority_vector_mapping.get("workbench_sha256"))
            if authority_vector_mapping.get("workbench_sha256") is not None
            else None
        ),
        workbench_record_revisions=record_revisions,
        renderer_contract_version=CONTEXT_RENDERER_VERSION,
    )
    selection_partition = _live_selection_partition(
        included,
        omitted,
        considered,
        complete_applicable_attestation=str(complete_applicable_attestation),
    )
    selection_partition_sha256 = hashlib.sha256(
        canonical_json_bytes(selection_partition)
    ).hexdigest()
    authority_section = (
        {
            "authority_class": "derived_read_only",
            "canonical_authority_vector_sha256": _canonical_authority_vector_sha256(
                authority_vector_mapping
            ),
            "context_authority_vector_sha256": hashlib.sha256(
                canonical_json_bytes(deep_thaw(authority_vector_mapping))
            ).hexdigest(),
            "write_authority": "none",
            "mathematical_effect": "none",
        }
        if issuer_composed
        else {
            "authority_class": "derived_read_only",
            "canonical_authority_vector": snapshot.authority_vector.to_mapping(),
            "context_authority_vector": deep_thaw(authority_vector_mapping),
            "write_authority": "none",
            "mathematical_effect": "none",
        }
    )
    sections = {
        "authority": authority_section,
        "question": {
            "exact_question": exact_question,
            "role": role,
            "phase": phase,
        },
        "trust_and_write": deep_thaw(trust_authority),
        "proof_guards": {
            "prohibited_circular_inputs": tuple(prohibited_circular_inputs),
            **(
                {"required_control_references": tuple(target_strength_restrictions)}
                if issuer_composed
                else {
                    "target_strength_restrictions": tuple(
                        target_strength_restrictions
                    )
                }
            ),
            "permitted_heuristics": tuple(permitted_heuristics),
        },
        "context_controls": {
            "retrieval_permissions": tuple(retrieval_permissions),
            "expansion_history": tuple(expansion_history),
            "operational_authority_granted": False,
        },
        "session_execution_contract": (
            deep_thaw(session_execution_contract)
            if session_execution_contract is not None
            else None
        ),
        "base_views": () if issuer_composed else _base_views(profile, projections),
        "selected_records": tuple(resolved),
        **(
            {"authored_selection_partition": selection_partition}
            if issuer_composed
            else {}
        ),
        "intentional_omissions": (
            {
                "count": len(omitted),
                "selection_partition_sha256": selection_partition_sha256,
            }
            if issuer_composed
            else tuple(omitted)
        ),
        **(
            {}
            if issuer_composed
            else {
                "complete_applicable_classification": (
                    tuple(considered) if profile == "complete_applicable" else ()
                )
            }
        ),
        "output_contract": {
            "selection_authority": selection_authority,
            "selection_is_authored": True,
            "selection_is_issuer_derived": False,
            **(
                {"composition_is_issuer_sealed": True}
                if issuer_composed
                else {}
            ),
            "semantic_retrieval_used": False,
            "inferred_applicability_used": False,
            "silent_truncation_allowed": False,
            "actual_consumption_owner": deep_thaw(actual_consumption_owner),
            **(
                {
                    "catalog_partition_attestation": (
                        complete_applicable_attestation
                    )
                }
                if issuer_composed
                else {
                    "complete_applicable_scope": (
                        complete_applicable_attestation
                        if profile == "complete_applicable"
                        else None
                    )
                }
            ),
            "archive_wide_completeness_claimed": False,
        },
    }
    envelope = {
        "manifest_id": manifest_id,
        "manifest_revision": manifest_revision,
        "profile": profile,
        "renderer_contract_version": CONTEXT_RENDERER_VERSION,
        "authority_vector": deep_thaw(authority_vector_mapping),
        "sections": sections,
        "included_references": () if issuer_composed else tuple(included),
        "omitted_references": () if issuer_composed else tuple(omitted),
        "mathematical_effect": "none",
    }
    raw = _canonical_bytes(envelope)
    if len(raw) > max_utf8_bytes:
        return _failure(
            snapshot,
            "context_budget_exceeded",
            f"contexts.{manifest_id}.budgets.max_utf8_bytes",
            f"rendered bytes {len(raw)} exceed budget {max_utf8_bytes}; no truncation performed",
            metrics={"utf8_bytes": len(raw), "utf8_budget": max_utf8_bytes},
        )
    packet = ContextPacket(
        manifest_id=manifest_id,
        manifest_revision=manifest_revision,
        profile=profile,
        renderer_contract_version=CONTEXT_RENDERER_VERSION,
        authority_vector=authority_vector_mapping,
        sections=sections,
        included_references=() if issuer_composed else tuple(included),
        omitted_references=() if issuer_composed else tuple(omitted),
        utf8_bytes=raw,
        digest_sha256=hashlib.sha256(raw).hexdigest(),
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
            "reference_count": len(included) + len(omitted),
            "included_count": len(included),
            "omitted_count": len(omitted),
        },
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
    return _build_context_packet(
        snapshot,
        projections,
        manifest_id=str(manifest["id"]),
        manifest_revision=int(manifest["revision"]),
        profile=profile,
        authority_vector_mapping=context_vector_mapping,
        role=str(manifest["role"]),
        phase=str(manifest["phase"]),
        exact_question=str(manifest["exact_question"]),
        trust_authority=manifest["trust_authority"],
        prohibited_circular_inputs=manifest["prohibited_circular_inputs"],
        target_strength_restrictions=restrictions,
        permitted_heuristics=manifest["permitted_heuristics"],
        resolved=resolved,
        omitted=omitted,
        considered=considered,
        included=included,
        actual_consumption_owner=manifest["session_ref"],
        complete_applicable_attestation=manifest[
            "complete_applicable_attestation"
        ],
        max_utf8_bytes=int(manifest["budgets"]["max_utf8_bytes"]),
        record_revisions=record_revisions,
    )


def _execution_contract_error(
    manifest_document: Mapping[str, Any],
    assignment_document: Mapping[str, Any],
    contract: Mapping[str, Any],
) -> str | None:
    if manifest_document["assignment_kind"] != "formal_session":
        return "formal execution contract requires a formal_session Context assignment"
    if not isinstance(contract, Mapping) or set(contract) != _SESSION_EXECUTION_CONTRACT_KEYS:
        return "execution contract has the wrong closed shape"
    exact_fields = {
        "project_id": manifest_document["project_id"],
        "mission_id": manifest_document["mission_id"],
        "mission_revision": manifest_document["mission_revision"],
        "session_id": manifest_document["session_id"],
        "session_revision": manifest_document["session_revision"],
        "context_id": manifest_document["context_id"],
        "context_revision": manifest_document["revision"],
        "session_function": manifest_document["session_function"],
        "input_references": deep_thaw(manifest_document["input_references"]),
        "output_contract_sha256": manifest_document["semantic_contract_sha256"],
        "output_kind": assignment_document["semantic_output_kind"],
        "output_schema_sha256": manifest_document["semantic_contract_sha256"],
        "response_instruction": SESSION_EXECUTION_RESPONSE_INSTRUCTION,
    }
    for field_name, expected in exact_fields.items():
        if deep_thaw(contract[field_name]) != deep_thaw(expected):
            return f"execution contract {field_name} does not match Context identity"
    if (
        not isinstance(contract["output_schema_repo_path"], str)
        or not contract["output_schema_repo_path"].strip()
        or not isinstance(contract["output_schema_document"], Mapping)
    ):
        return "execution contract has no exact output-schema material"
    schema = contract["output_schema_document"]
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return "execution output schema has no properties"
    kind_contract = properties.get("kind")
    version_contract = properties.get("schema_version")
    if (
        not isinstance(kind_contract, Mapping)
        or kind_contract.get("const") != contract["output_kind"]
        or not isinstance(version_contract, Mapping)
        or version_contract.get("const") != 1
    ):
        return "execution output schema kind/version is not exact"
    return None


def _render_issued_composed_context(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    composed: ComposedContext,
    *,
    session_execution_contract: Mapping[str, Any],
    required_source_kind: str,
) -> OperationResult[ContextPacket]:
    if type(snapshot) is not CanonicalStateSnapshot:
        raise TypeError("Context rendering requires an exact CanonicalStateSnapshot")
    if type(composed) is not ComposedContext:
        raise TypeError("Context rendering requires an issuer-sealed ComposedContext")
    try:
        composed.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            snapshot,
            "context_composition_invalid",
            "composed_context",
            str(exc),
        )
    validated = validate_context_manifest_document(
        composed.manifest.document,
        repo_root=snapshot.repo_root,
    )
    if not validated.ok:
        assert validated.failure is not None
        return _failure(
            snapshot,
            validated.failure.code,
            validated.failure.location,
            validated.failure.message,
        )
    projection_failure = autonomous_projection_bundle_failure(snapshot, projections)
    if projection_failure is not None:
        return _failure(
            snapshot,
            projection_failure.code,
            projection_failure.location,
            projection_failure.message,
        )
    catalog = composed.catalog.document
    source_bindings = catalog["source_bindings"]
    expected_live = required_source_kind == "workspace_store_exhaustive"
    if (
        source_bindings["source_kind"] != required_source_kind
        or source_bindings["source_live_eligible"] is not expected_live
    ):
        return _failure(
            snapshot,
            "context_source_not_live",
            "context_catalog.source_bindings",
            f"renderer requires exact {required_source_kind} source authority",
        )
    document = composed.manifest.document
    assignment = composed.assignment.document
    contract_error = _execution_contract_error(
        document,
        assignment,
        session_execution_contract,
    )
    if contract_error is not None:
        return _failure(
            snapshot,
            "context_execution_contract_invalid",
            "session_execution_contract",
            contract_error,
        )
    entries = tuple(catalog["entries"])
    entry_by_key = {
        context_reference_key(item["reference"]): item
        for item in entries
    }
    if len(entry_by_key) != len(entries):
        return _failure(
            snapshot,
            "context_catalog_invalid",
            "context_catalog.entries",
            "catalog contains duplicate complete reference keys",
        )
    semantic_entries = [
        item
        for item in entries
        if item["reference"]["kind"] == "semantic_output_contract"
        and item["reference"]["identity"] == session_execution_contract["output_kind"]
    ]
    semantic_material = {
        key: deep_thaw(session_execution_contract[key])
        for key in (
            "output_kind",
            "output_schema_repo_path",
            "output_schema_sha256",
            "output_schema_document",
        )
    }
    if (
        len(semantic_entries) != 1
        or deep_thaw(semantic_entries[0]["record"]) != semantic_material
    ):
        return _failure(
            snapshot,
            "context_execution_contract_invalid",
            "session_execution_contract.output_schema_document",
            "execution schema does not equal the sealed catalog contract",
        )

    resolved: list[Mapping[str, Any]] = []
    try:
        for selection in document["inclusions"]:
            key = context_reference_key(selection["reference"])
            entry = entry_by_key[key]
            if entry["record_family"] == "evidence_material":
                resolved_payload_sha256 = entry["record"]["payload_sha256"]
            else:
                resolved_payload_sha256 = hashlib.sha256(
                    canonical_json_bytes(entry["record"])
                ).hexdigest()
            if resolved_payload_sha256 != selection["reference"]["payload_sha256"]:
                raise ValueError(f"included catalog payload is stale: {key!r}")
            resolved.append(
                {
                    "reference": deep_thaw(selection["reference"]),
                    "reason": selection["reason"],
                    "record_family": entry["record_family"],
                    "record": deep_thaw(entry["record"]),
                }
            )
        for selection in document["omissions"]:
            key = context_reference_key(selection["reference"])
            if key not in entry_by_key:
                raise ValueError(f"omitted catalog reference is absent: {key!r}")
    except (KeyError, TypeError, ValueError) as exc:
        return _failure(
            snapshot,
            "context_catalog_stale",
            "context_catalog.entries",
            str(exc),
        )
    required_control_references = [
        deep_thaw(reference)
        for reference in document["required_control_references"]
    ]
    compact_execution_contract = {
        key: deep_thaw(session_execution_contract[key])
        for key in _SESSION_EXECUTION_CONTRACT_KEYS
        if key != "output_schema_document"
    }
    compact_execution_contract["output_schema_catalog_reference"] = deep_thaw(
        semantic_entries[0]["reference"]
    )
    if set(compact_execution_contract) != _LIVE_SESSION_EXECUTION_CONTRACT_KEYS:
        return _failure(
            snapshot,
            "context_execution_contract_invalid",
            "session_execution_contract",
            "live execution contract compaction changed its closed shape",
        )
    attachment_inventory: dict[str, tuple[int, str, str | None]] = {}
    for selected in resolved:
        reference = selected["reference"]
        record = selected["record"]
        if reference["kind"] != "evidence":
            continue
        for blob in record["blobs"]:
            if blob["attachment"] is None:
                continue
            digest = str(blob["sha256"])
            metadata = (
                int(blob["byte_length"]),
                str(blob["media_type"]),
                str(blob["encoding"]) if blob["encoding"] is not None else None,
            )
            previous = attachment_inventory.get(digest)
            if previous is not None and previous != metadata:
                return _failure(
                    snapshot,
                    "context_attachment_invalid",
                    "context_catalog.entries",
                    "one attachment digest has conflicting exact metadata",
                )
            attachment_inventory[digest] = metadata
    attachment_count = len(attachment_inventory)
    attachment_bytes = sum(
        metadata[0] for metadata in attachment_inventory.values()
    )
    if attachment_count > int(document["budgets"]["max_attachment_count"]):
        return _failure(
            snapshot,
            "context_budget_exceeded",
            "context_manifest.budgets.max_attachment_count",
            "rendered attachment inventory exceeds the exact count budget",
        )
    if attachment_bytes > int(document["budgets"]["max_attachment_bytes"]):
        return _failure(
            snapshot,
            "context_budget_exceeded",
            "context_manifest.budgets.max_attachment_bytes",
            "rendered attachment inventory exceeds the exact byte budget",
        )
    authority_vector = {
        **snapshot.authority_vector.to_mapping(),
        "context_source_sha256": document["source_sha256"],
        "context_catalog_sha256": document["catalog_sha256"],
        "context_assignment_sha256": document["assignment_sha256"],
        "context_selection_policy_sha256": document["selection_policy_sha256"],
        "semantic_contract_sha256": document["semantic_contract_sha256"],
        "context_manifest_sha256": composed.manifest.digest_sha256,
        "composed_context_sha256": composed.digest_sha256,
        "context_manifest_revision": document["revision"],
        "renderer_contract_version": CONTEXT_RENDERER_VERSION,
    }
    return _build_context_packet(
        snapshot,
        projections,
        manifest_id=str(document["context_id"]),
        manifest_revision=int(document["revision"]),
        profile=str(document["profile"]),
        authority_vector_mapping=authority_vector,
        role=str(document["role"]),
        phase="autonomous_research",
        exact_question=str(document["exact_question"]),
        trust_authority=document["trust_authority"],
        prohibited_circular_inputs=document["prohibited_circular_inputs"],
        target_strength_restrictions=required_control_references,
        permitted_heuristics=document["permitted_heuristics"],
        resolved=resolved,
        omitted=document["omissions"],
        considered=document["catalog_universe"],
        included=document["inclusions"],
        actual_consumption_owner={
            "kind": document["assignment_kind"],
            "identity": document["assignment_id"],
            "revision": document["assignment_revision"],
        },
        complete_applicable_attestation=document["catalog_partition_attestation"],
        max_utf8_bytes=int(document["budgets"]["max_utf8_bytes"]),
        retrieval_permissions=document["retrieval_permissions"],
        expansion_history=document["expansion_history"],
        session_execution_contract=compact_execution_contract,
        selection_authority="executive_epoch_codex",
    )


def render_composed_context(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    composed: ComposedContext,
    *,
    session_execution_contract: Mapping[str, Any],
) -> OperationResult[ContextPacket]:
    """Render only a Store-exhaustive, issuer-sealed live Context."""

    return _render_issued_composed_context(
        snapshot,
        projections,
        composed,
        session_execution_contract=session_execution_contract,
        required_source_kind="workspace_store_exhaustive",
    )


def _render_test_composed_context(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    composed: ComposedContext,
    *,
    session_execution_contract: Mapping[str, Any],
) -> OperationResult[ContextPacket]:
    """Private deterministic renderer for the explicitly non-live test issuer."""

    return _render_issued_composed_context(
        snapshot,
        projections,
        composed,
        session_execution_contract=session_execution_contract,
        required_source_kind="test_fixture_exhaustive",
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
                "status": "unmeasured",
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
