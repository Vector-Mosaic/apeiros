"""Deterministic, read-only projections over canonical research snapshots.

The views in this module are reproducible navigation surfaces.  They never
become mathematical authority, infer counterexample applicability, or mutate
their source snapshots.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, is_dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .research_model import (
    CanonicalStateSnapshot,
    DerivedView,
    LegacyCampaignSnapshot,
    OperationFailure,
    OperationResult,
    ProjectionBundle,
)


AUTHORITY_CLASS = "derived_read_only"
PROJECTION_CONTRACT_VERSION = "reference-model-projection-v1"


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, frozenset, set)):
        return [_plain(item) for item in value]
    if is_dataclass(value):
        return _plain(asdict(value))
    return value


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return tuple(sorted((_freeze(item) for item in value), key=repr))
    return value


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize a projection deterministically; the digest is not authority."""

    return json.dumps(
        _plain(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _require_snapshot(value: Any) -> CanonicalStateSnapshot:
    if not isinstance(value, CanonicalStateSnapshot):
        raise TypeError("canonical projections require CanonicalStateSnapshot authority input")
    return value


def _records(state: Mapping[str, Any], family: str) -> tuple[Mapping[str, Any], ...]:
    records = state.get(family, ())
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes, bytearray)):
        raise TypeError(f"validated state family {family!r} is not a sequence")
    return tuple(sorted(records, key=lambda item: str(item.get("id", ""))))


def _make_view(
    snapshot: CanonicalStateSnapshot,
    name: str,
    payload: Mapping[str, Any],
) -> DerivedView:
    envelope = {
        "contract_version": PROJECTION_CONTRACT_VERSION,
        "name": name,
        "authority_class": AUTHORITY_CLASS,
        "source_vector": snapshot.authority_vector.to_mapping(),
        "payload": payload,
    }
    return DerivedView(
        name=name,
        authority_class=AUTHORITY_CLASS,
        source_vector=snapshot.authority_vector,
        payload=_freeze(payload),
        digest_sha256=_sha256(envelope),
    )


def _parity_row(
    *,
    current_identity: str,
    current_path: str,
    target_identity: str,
    owning_plane: str,
    preserved_meaning: str,
    exact_references: Iterable[str] = (),
    ambiguity: str = "none",
    semantic_review: str = "reviewed_exact_copy",
    projection_owner: str,
) -> dict[str, Any]:
    return {
        "current_identity": current_identity,
        "current_path": current_path,
        "target_logical_identity": target_identity,
        "owning_plane": owning_plane,
        "preserved_meaning": preserved_meaning,
        "exact_references": sorted(set(exact_references)),
        "ambiguity_or_missing_future_metadata": ambiguity,
        "structural_verification": "source_identity_and_references_accounted",
        "semantic_review_disposition": semantic_review,
        "projection_owner": projection_owner,
    }


def _relation_rows(
    family: str,
    record: Mapping[str, Any],
    index: int,
    fields: Iterable[str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    record_id = str(record.get("id", f"{family}[{index}]"))
    for field in fields:
        value = record.get(field)
        if value in (None, "", (), []):
            continue
        values = value if isinstance(value, (tuple, list)) else (value,)
        for relation_index, target in enumerate(values):
            if isinstance(target, Mapping):
                references = tuple(
                    str(item)
                    for key, item in target.items()
                    if key.endswith("_ref") and isinstance(item, str)
                )
                meaning = f"exact {field} object preserved"
            else:
                references = (str(target),) if isinstance(target, str) else ()
                meaning = f"exact {field} relation preserved"
            rows.append(
                _parity_row(
                    current_identity=f"relation.{record_id}.{field}.{relation_index}",
                    current_path=f"{family}[{index}].{field}[{relation_index}]",
                    target_identity="canonical_relation",
                    owning_plane="canonical",
                    preserved_meaning=meaning,
                    exact_references=references,
                    projection_owner="preservation_parity",
                )
            )
    return rows


def build_preservation_parity(
    snapshot: CanonicalStateSnapshot,
    campaign_snapshot: LegacyCampaignSnapshot | None = None,
) -> DerivedView:
    """Account for every incumbent identity and relation without reclassifying it."""

    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    rows: list[dict[str, Any]] = [
        _parity_row(
            current_identity=str(state["project"]["id"]),
            current_path="project",
            target_identity="canonical_item.project",
            owning_plane="canonical",
            preserved_meaning="project identity, conjecture, proof status, and epistemic rule",
            exact_references=(str(state["project"].get("active_target", "")),),
            projection_owner="universal_proof_kernel",
        ),
        _parity_row(
            current_identity="status_model",
            current_path="status_model",
            target_identity="canonical_item.proof_constitution",
            owning_plane="canonical",
            preserved_meaning="exact proof-strength and lifecycle vocabularies",
            projection_owner="universal_proof_kernel",
        ),
        _parity_row(
            current_identity="dag.first_dependency_gap",
            current_path="dag.first_dependency_gap",
            target_identity="compatibility_program.frontier.first_gap",
            owning_plane="derived_compatibility",
            preserved_meaning="current theta-program first dependency gap",
            exact_references=(str(state["dag"]["first_dependency_gap"]),),
            ambiguity="structural proof-program identity is not yet admitted",
            semantic_review="reviewed_compatibility_mapping",
            projection_owner="theta_program_compatibility",
        ),
        _parity_row(
            current_identity="dag.immediate_target",
            current_path="dag.immediate_target",
            target_identity="compatibility_program.frontier.immediate_target",
            owning_plane="derived_compatibility",
            preserved_meaning="current theta-program immediate target",
            exact_references=(str(state["dag"]["immediate_target"]),),
            ambiguity="structural proof-program identity is not yet admitted",
            semantic_review="reviewed_compatibility_mapping",
            projection_owner="theta_program_compatibility",
        ),
    ]

    family_contracts = (
        ("canonical_objects", "canonical_item.definition", "canonical", "universal_or_program_projection"),
        ("obligations", "canonical_item.obligation", "canonical", "certified_frontier"),
        ("claims", "canonical_item.claim", "canonical", "certified_frontier"),
        ("counterexamples", "canonical_item.refutation", "canonical", "refutation_view"),
        ("sources", "evidence.source", "evidence", "legacy_admission_view"),
        ("audit_receipts", "evidence.receipt", "evidence", "legacy_admission_view"),
    )
    relation_fields = {
        "obligations": ("requires",),
        "claims": (
            "depends_on", "implies", "citation_refs", "evidence_refs",
            "dag_node_refs", "dag_edge_refs", "proof_restrictions",
            "revival_trigger", "refutation", "status", "rh_chain_status",
        ),
        "counterexamples": (
            "exact_scope", "basis", "route_effect", "does_not_exclude",
            "revival_trigger", "proof_restrictions", "evidence_refs", "status",
        ),
        "audit_receipts": (
            "source_refs", "claim_refs", "evidence_refs", "route_dispositions",
        ),
    }
    for family, target_identity, plane, owner in family_contracts:
        for index, record in enumerate(state[family]):
            record_id = str(record["id"])
            references = tuple(
                str(item)
                for key, value in record.items()
                if key.endswith("_ref")
                for item in ((value,) if isinstance(value, str) else value if isinstance(value, (tuple, list)) else ())
            )
            ambiguity = "none"
            review = "reviewed_exact_copy"
            if family == "audit_receipts":
                ambiguity = "reviewer and authorization fields unavailable unless source receipt supplies them"
                review = "reviewed_missing_metadata_disclosed"
            rows.append(
                _parity_row(
                    current_identity=record_id,
                    current_path=f"{family}[{index}]",
                    target_identity=target_identity,
                    owning_plane=plane,
                    preserved_meaning=f"exact incumbent {family[:-1]} record preserved",
                    exact_references=references,
                    ambiguity=ambiguity,
                    semantic_review=review,
                    projection_owner=owner,
                )
            )
            rows.extend(_relation_rows(family, record, index, relation_fields.get(family, ())))

    for family in ("nodes", "edges"):
        for index, record in enumerate(state["dag"][family]):
            rows.append(
                _parity_row(
                    current_identity=str(record["id"]),
                    current_path=f"dag.{family}[{index}]",
                    target_identity=f"compatibility_program.dag_{family[:-1]}",
                    owning_plane="derived_compatibility",
                    preserved_meaning=f"exact current theta DAG {family[:-1]} preserved",
                    exact_references=tuple(
                        str(record[key])
                        for key in ("from", "to", "claim_ref")
                        if key in record
                    ),
                    ambiguity="structural proof-program identity is not yet admitted",
                    semantic_review="reviewed_compatibility_mapping",
                    projection_owner="theta_program_compatibility",
                )
            )

    if campaign_snapshot is not None:
        if not isinstance(campaign_snapshot, LegacyCampaignSnapshot):
            raise TypeError("campaign parity requires LegacyCampaignSnapshot")
        control = campaign_snapshot.control
        for key in ("campaign_schema_version", "kind", "campaign_status"):
            if key in control:
                rows.append(
                    _parity_row(
                        current_identity=f"campaign.{key}",
                        current_path=f"campaign.control.{key}",
                        target_identity="incumbent_coordination_compatibility",
                        owning_plane="coordination",
                        preserved_meaning=f"Campaign v4 {key} compatibility semantics",
                        ambiguity="not a future branch registry or mathematical authority",
                        semantic_review="reviewed_coordination_only",
                        projection_owner="strategy_workbench_view",
                    )
                )

    rows.sort(key=lambda row: (row["current_identity"], row["current_path"]))
    payload = {
        "rows": rows,
        "row_count": len(rows),
        "unexplained_rows": [],
        "zero_unexplained_loss": True,
        "source_family_counts": {
            "canonical_objects": len(state["canonical_objects"]),
            "obligations": len(state["obligations"]),
            "dag_nodes": len(state["dag"]["nodes"]),
            "dag_edges": len(state["dag"]["edges"]),
            "claims": len(state["claims"]),
            "counterexamples": len(state["counterexamples"]),
            "sources": len(state["sources"]),
            "audit_receipts": len(state["audit_receipts"]),
        },
    }
    return _make_view(snapshot, "preservation_parity", payload)


def build_universal_proof_kernel(
    snapshot: CanonicalStateSnapshot,
    *,
    explicit_context_guards: Sequence[Mapping[str, Any]] = (),
) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    project = state["project"]
    payload = {
        "theorem": {
            "id": project["id"],
            "title": project["title"],
            "conjecture": project["conjecture"],
            "proof_status": project["proof_status"],
        },
        "proof_constitution": {
            "epistemic_rule": project["epistemic_rule"],
            "audit_verdicts": state["status_model"]["audit_verdicts"],
            "route_effects": state["status_model"]["route_effects"],
            "lifecycle_statuses": state["status_model"]["lifecycle_statuses"],
            "prohibited_circular_inputs": state["status_model"]["prohibited_inputs"],
            "worker_or_compute_promotion_allowed": False,
        },
        "explicit_context_guards": tuple(explicit_context_guards),
        "route_local_material_included": False,
    }
    return _make_view(snapshot, "universal_proof_kernel", payload)


def build_theta_program_compatibility(snapshot: CanonicalStateSnapshot) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    target_id = str(state["dag"]["immediate_target"])
    claims = {str(item["id"]): item for item in state["claims"]}
    target = claims[target_id]
    evidence_ids = sorted(set(target.get("citation_refs", ())) | set(target.get("evidence_refs", ())))
    sources = {str(item["id"]): item for item in state["sources"]}
    receipts = {str(item["id"]): item for item in state["audit_receipts"]}
    payload = {
        "program_identity": "compatibility.theta_stieltjes",
        "program_status": "incumbent_compatibility_projection_not_structurally_admitted",
        "canonical_objects": _records(state, "canonical_objects"),
        "obligations": _records(state, "obligations"),
        "dag": state["dag"],
        "immediate_target": target,
        "selected_evidence": tuple(
            (sources.get(item) or receipts.get(item))
            for item in evidence_ids
            if (sources.get(item) or receipts.get(item)) is not None
        ),
        "exact_route_restrictions": target.get("proof_restrictions", ()),
        "missing_structural_program_metadata": (
            "admitted proof-program identity",
            "program-scoped applicability relations",
            "program admission decision",
        ),
    }
    return _make_view(snapshot, "theta_program_compatibility", payload)


def build_certified_frontier(snapshot: CanonicalStateSnapshot) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    claim_ids = {
        str(edge["claim_ref"])
        for edge in state["dag"]["edges"]
        if edge.get("claim_ref")
    }
    claim_ids.add(str(state["dag"]["immediate_target"]))
    blocking_claims = tuple(
        record for record in _records(state, "claims") if record["id"] in claim_ids
    )
    payload = {
        "dag": state["dag"],
        "obligations": _records(state, "obligations"),
        "blocking_claims": blocking_claims,
        "strategy_or_candidate_content_included": False,
    }
    return _make_view(snapshot, "certified_frontier", payload)


def build_refutation_view(snapshot: CanonicalStateSnapshot) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    entries = []
    for item in _records(state, "counterexamples"):
        entries.append(
            {
                "id": item["id"],
                "record_kind": item["record_kind"],
                "exact_scope": item.get("exact_scope"),
                "basis": item.get("basis"),
                "route_effect": item.get("route_effect"),
                "does_not_exclude": item.get("does_not_exclude", ()),
                "revival_trigger": item.get("revival_trigger"),
                "lifecycle_status": item.get("status"),
                "evidence_refs": item.get("evidence_refs", ()),
                "proof_restrictions": item.get("proof_restrictions", ()),
                "applicability": {
                    "status": "unknown",
                    "reason": "no admitted applicability relation is represented",
                },
            }
        )
    return _make_view(
        snapshot,
        "refutation_view",
        {"entries": entries, "inferred_applicability_count": 0},
    )


def build_legacy_admission_view(snapshot: CanonicalStateSnapshot) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    entries = []
    for receipt in _records(state, "audit_receipts"):
        entries.append(
            {
                "receipt": receipt,
                "reviewer": "unavailable",
                "authorization": "unavailable",
                "objections": "unavailable",
                "transition": "unavailable_unless_receipt_conclusion_supplies_it",
                "missing_fields_are_not_inferred": True,
            }
        )
    return _make_view(snapshot, "legacy_admission_view", {"entries": entries})


def build_strategy_workbench_view(
    snapshot: CanonicalStateSnapshot,
    workbench: Mapping[str, Any] | None,
) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    if workbench is None:
        payload: Mapping[str, Any] = {
            "status": "not_activated",
            "branches": (),
            "strategies": (),
            "contexts": (),
            "sessions": (),
            "candidates": (),
            "certified_frontier_effect": "none",
        }
    else:
        payload = {
            "status": "synthetic_qualification_only",
            "branches": workbench.get("branches", ()),
            "strategies": workbench.get("strategies", ()),
            "contexts": workbench.get("contexts", ()),
            "sessions": workbench.get("sessions", ()),
            "candidates": workbench.get("candidates", ()),
            "certified_frontier_effect": "none",
        }
    return _make_view(snapshot, "strategy_workbench_view", payload)


def build_compact_current_view(
    snapshot: CanonicalStateSnapshot,
    *,
    workbench: Mapping[str, Any] | None = None,
) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    payload = {
        "project": {
            "id": state["project"]["id"],
            "proof_status": state["project"]["proof_status"],
            "public_proof_claim_allowed": False,
            "proof_progress_percentage": None,
        },
        "programs": (
            {
                "id": "compatibility.theta_stieltjes",
                "kind": "incumbent_compatibility_projection",
                "first_gap": state["dag"]["first_dependency_gap"],
                "immediate_target": state["dag"]["immediate_target"],
            },
        ),
        "certified_frontier": {
            "open_obligations": tuple(
                item["id"] for item in state["obligations"] if item["proof_status"] != "proved"
            ),
            "dag_edge_count": len(state["dag"]["edges"]),
        },
        "strategy": {
            "workbench_status": "synthetic_qualification_only" if workbench else "not_activated",
            "canonical_effect": "none",
        },
        "admission": {"successor_writer_exists": False},
        "staleness": {"authority_vector": snapshot.authority_vector.to_mapping()},
        "next_actions": (
            "complete Gate A qualification",
            "do not activate Gate B without a separate decision",
        ),
    }
    return _make_view(snapshot, "compact_current_view", payload)


def build_projection_bundle(
    snapshot: CanonicalStateSnapshot,
    *,
    campaign_snapshot: LegacyCampaignSnapshot | None = None,
    workbench: Mapping[str, Any] | None = None,
    explicit_context_guards: Sequence[Mapping[str, Any]] = (),
) -> ProjectionBundle:
    snapshot = _require_snapshot(snapshot)
    views = (
        build_universal_proof_kernel(snapshot, explicit_context_guards=explicit_context_guards),
        build_theta_program_compatibility(snapshot),
        build_certified_frontier(snapshot),
        build_strategy_workbench_view(snapshot, workbench),
        build_refutation_view(snapshot),
        build_legacy_admission_view(snapshot),
        build_preservation_parity(snapshot, campaign_snapshot),
        build_compact_current_view(snapshot, workbench=workbench),
    )
    view_map = {view.name: view for view in views}
    digest = _sha256(
        {
            "contract_version": PROJECTION_CONTRACT_VERSION,
            "view_digests": {name: view.digest_sha256 for name, view in sorted(view_map.items())},
        }
    )
    return ProjectionBundle(views=MappingProxyType(view_map), digest_sha256=digest)


def project_reference_model(
    snapshot: CanonicalStateSnapshot,
    *,
    campaign_snapshot: LegacyCampaignSnapshot | None = None,
    workbench: Mapping[str, Any] | None = None,
    explicit_context_guards: Sequence[Mapping[str, Any]] = (),
) -> OperationResult[ProjectionBundle]:
    """Build and self-check the complete proof-neutral projection bundle."""

    try:
        snapshot = _require_snapshot(snapshot)
        state_before = _sha256(snapshot.state)
        first = build_projection_bundle(
            snapshot,
            campaign_snapshot=campaign_snapshot,
            workbench=workbench,
            explicit_context_guards=explicit_context_guards,
        )
        second = build_projection_bundle(
            snapshot,
            campaign_snapshot=campaign_snapshot,
            workbench=workbench,
            explicit_context_guards=explicit_context_guards,
        )
        state_after = _sha256(snapshot.state)
    except (KeyError, TypeError, ValueError) as exc:
        return OperationResult(
            value=None,
            findings=(),
            authority_vector=getattr(snapshot, "authority_vector", None),
            metrics={},
            failure=OperationFailure(
                code="unresolved_reference",
                location="projection",
                message=str(exc),
            ),
        )
    if first.digest_sha256 != second.digest_sha256:
        return OperationResult(
            value=None,
            authority_vector=snapshot.authority_vector,
            metrics={"view_count": len(first.views)},
            failure=OperationFailure(
                code="projection_nondeterministic",
                location="projection",
                message="repeated projection bundles produced different digests",
            ),
        )
    if state_before != state_after:
        return OperationResult(
            value=None,
            authority_vector=snapshot.authority_vector,
            metrics={"view_count": len(first.views)},
            failure=OperationFailure(
                code="canonical_snapshot_mutated",
                location="canonical_snapshot.state",
                message="projection changed the normalized canonical snapshot",
            ),
        )
    return OperationResult(
        value=first,
        findings=tuple(getattr(snapshot.validation, "findings", ())),
        authority_vector=snapshot.authority_vector,
        metrics={
            "view_count": len(first.views),
            "parity_row_count": first.views["preservation_parity"].payload["row_count"],
            "inferred_applicability_count": first.views["refutation_view"].payload[
                "inferred_applicability_count"
            ],
        },
    )


def serialize_view(view: DerivedView) -> bytes:
    if not isinstance(view, DerivedView):
        raise TypeError("serialize_view requires DerivedView")
    return canonical_json_bytes(
        {
            "contract_version": PROJECTION_CONTRACT_VERSION,
            "name": view.name,
            "authority_class": view.authority_class,
            "source_vector": view.source_vector.to_mapping(),
            "payload": view.payload,
            "digest_sha256": view.digest_sha256,
        }
    )
