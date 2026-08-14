"""Deterministic, read-only projections over canonical research snapshots.

The views in this module are reproducible navigation surfaces.  They never
become mathematical authority, infer counterexample applicability, or mutate
their source snapshots.
"""

from __future__ import annotations

import hashlib
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .canonical_snapshot import (
    load_legacy_campaign_snapshot,
    same_canonical_base,
    verify_legacy_campaign_snapshot_current,
    verify_snapshot_current,
)
from .json_support import canonical_json_bytes

from .research_model import (
    CanonicalStateSnapshot,
    DerivedView,
    LegacyCampaignSnapshot,
    OperationFailure,
    OperationResult,
    ProjectionBundle,
    deep_freeze,
)
from .research_workbench import ResearchWorkbenchSnapshot, workbench_snapshot_failure


AUTHORITY_CLASS = "derived_read_only"
PROJECTION_CONTRACT_VERSION = "reference-model-projection-v1"
AUTONOMOUS_PROJECTION_CONTRACT_VERSION = "autonomous-canonical-projection-v1"


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


class _SnapshotAuthorityError(ValueError):
    def __init__(self, failure: OperationFailure) -> None:
        super().__init__(failure.message)
        self.failure = failure


def _require_snapshot(value: Any) -> CanonicalStateSnapshot:
    if not isinstance(value, CanonicalStateSnapshot):
        raise TypeError("canonical projections require CanonicalStateSnapshot authority input")
    failure = verify_snapshot_current(value)
    if failure is not None:
        raise _SnapshotAuthorityError(failure)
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
    view = DerivedView(
        name=name,
        authority_class=AUTHORITY_CLASS,
        source_vector=snapshot.authority_vector,
        payload=deep_freeze(payload),
        digest_sha256=_sha256(envelope),
    )
    failure = verify_snapshot_current(snapshot)
    if failure is not None:
        raise _SnapshotAuthorityError(failure)
    return view


PRESERVATION_SEMANTIC_KEYS = {
    "statement", "hypotheses", "definition", "domain", "conjecture",
    "epistemic_rule", "status", "lifecycle_status", "proof_status",
    "audit_verdict", "claim_type", "dag_role", "rh_chain_status",
    "record_kind", "route_effect", "route_decision", "decision",
    "truth_effect", "exact_scope", "scope", "basis", "does_not_exclude",
    "non_inferences", "proof_restrictions", "revival_trigger", "disposition",
    "relation", "blocks_rh_chain", "verdict", "conclusion", "idle_reason",
    "activation_rule", "depends_on", "implies",
}


def _escape_pointer(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def extract_preservation_references(value: Any, pointer: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_pointer = f"{pointer}/{_escape_pointer(str(key))}"
            if str(key).endswith("_ref") or str(key).endswith("_refs") or key in {
                "from", "to", "active_target", "first_dependency_gap",
                "immediate_target", "depends_on", "implies",
            }:
                result[child_pointer] = child
            else:
                result.update(extract_preservation_references(child, child_pointer))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            result.update(extract_preservation_references(child, f"{pointer}/{index}"))
    return result


def preservation_semantic_relation_digests(
    value: Any, pointer: str = ""
) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_pointer = f"{pointer}/{_escape_pointer(str(key))}"
            if key in PRESERVATION_SEMANTIC_KEYS:
                if isinstance(child, Mapping):
                    value_type = "dict"
                elif isinstance(child, (list, tuple)):
                    value_type = "list"
                else:
                    value_type = type(child).__name__
                result[child_pointer] = {
                    "canonical_value_sha256": _sha256(child),
                    "value_type": value_type,
                }
            else:
                result.update(
                    preservation_semantic_relation_digests(child, child_pointer)
                )
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            result.update(
                preservation_semantic_relation_digests(child, f"{pointer}/{index}")
            )
    return result


def _source_binding(
    binding: Mapping[str, Any], *, campaign: bool = False
) -> dict[str, Any]:
    source_class = binding.get("source_class")
    if hasattr(source_class, "value"):
        source_class = source_class.value
    result = {
        "source_class": source_class,
        "source_path": binding.get("source_path")
        or binding.get("campaign_path" if campaign else "canonical_state_path"),
        "source_commit": binding.get("source_commit"),
        "source_schema_version": None
        if campaign
        else binding.get("source_schema_version", binding.get("canonical_schema_version")),
    }
    return result


def build_preservation_parity_rows(
    state: Mapping[str, Any],
    *,
    state_binding: Mapping[str, Any],
    campaign_control: Mapping[str, Any] | None = None,
    campaign_binding: Mapping[str, Any] | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Build the one exact 557-row Section 8 preservation contract."""

    state_source = _source_binding(state_binding)
    rows: list[dict[str, Any]] = []

    def add(
        identity: str,
        path: str,
        target: str,
        plane: str,
        meaning: str,
        ambiguity: Sequence[str],
        owner: str,
        value: Any,
        *,
        source: Mapping[str, Any] = state_source,
        references: Mapping[str, Any] | None = None,
        semantic_values: Mapping[str, Any] | None = None,
        campaign_schema_version: int | None = None,
    ) -> None:
        structural = {
            **source,
            "source_pointer": path,
            "canonical_slice_sha256": _sha256(value),
            "status": "verified_against_source_bytes",
        }
        if campaign_schema_version is not None:
            structural["campaign_schema_version"] = campaign_schema_version
        rows.append(
            {
                "current_identity": identity,
                "current_path": path,
                "target_logical_identity": target,
                "owning_plane": plane,
                "preserved_meaning": meaning,
                "exact_references": dict(
                    extract_preservation_references(value)
                    if references is None
                    else references
                ),
                "semantic_relation_values": dict(
                    preservation_semantic_relation_digests(value)
                    if semantic_values is None
                    else semantic_values
                ),
                "ambiguity_or_missing_future_metadata": list(ambiguity),
                "structural_verification": structural,
                "semantic_review_disposition": "preserve_exact_incumbent_meaning_no_inference",
                "projection_owner": owner,
                "explained": True,
            }
        )

    add(
        "canonical_state_document", "/", "canonical_contract:research_state.v2",
        "canonical_mathematics",
        "Whole-document atomic canonical state, schema version, and kind remain exact.",
        (), "preservation_parity_projection", state, references={}, semantic_values={},
    )
    add(
        str(state["project"]["id"]), "/project",
        f"canonical_item:{state['project']['id']}", "canonical_mathematics",
        "Exact project identity, conjecture, status, active target, source, and epistemic rule remain unchanged.",
        ("admission_case_reviewer_and_authorization_metadata_unavailable",),
        "canonical_item_projection", state["project"],
    )
    add(
        "status_model", "/status_model", "canonical_contract:status_model.v2",
        "canonical_mathematics",
        "Exact controlled vocabularies and prohibited-input constitution remain unchanged.",
        (), "canonical_item_projection", state["status_model"],
    )
    family_specs = (
        ("canonical_objects", "canonical_mathematics", "canonical_item", "Exact canonical mathematical symbol, definition, and domain remain unchanged.", (), "canonical_item_projection"),
        ("obligations", "canonical_mathematics", "canonical_item", "Exact proof obligation statement, proof status, and lifecycle remain unchanged.", (), "canonical_item_projection"),
    )
    for family, plane, target_prefix, meaning, ambiguity, owner in family_specs:
        for record in state[family]:
            add(str(record["id"]), f"/{family}/@id={record['id']}", f"{target_prefix}:{record['id']}", plane, meaning, ambiguity, owner, record)
    for family, meaning in (
        ("nodes", "Exact incumbent theorem-DAG node and status are preserved as theta-program compatibility, not newly admitted proof-program identity."),
        ("edges", "Exact incumbent theorem-DAG dependency relation, status, references, and blocking flag remain unchanged."),
    ):
        for record in state["dag"][family]:
            add(str(record["id"]), f"/dag/{family}/@id={record['id']}", f"theta_program_compatibility:{record['id']}", "theta_program_compatibility", meaning, ("structural_proof_program_identity_not_admitted",), "theta_program_compatibility_projection", record)
    for key, meaning in (
        ("first_dependency_gap", "Exact first dependency gap reference remains unchanged."),
        ("immediate_target", "Exact immediate target reference remains unchanged."),
    ):
        value = state["dag"][key]
        add(f"dag.{key}", f"/dag/{key}", f"theta_program_compatibility:{key}", "theta_program_compatibility", meaning, ("structural_proof_program_identity_not_admitted",), "theta_program_compatibility_projection", value, references={"/value_ref": value})
    for record in state["claims"]:
        add(str(record["id"]), f"/claims/@id={record['id']}", f"canonical_item:{record['id']}", "canonical_mathematics", "Exact claim statement, hypotheses, lifecycle, evidence class, verdict, DAG role, RH-chain status, dependencies, implications, references, and proof restrictions remain unchanged.", ("admission_case_reviewer_and_authorization_metadata_unavailable",), "canonical_item_projection", record)
    for record in state["counterexamples"]:
        add(str(record["id"]), f"/counterexamples/@id={record['id']}", f"canonical_item:{record['id']}", "canonical_mathematics", "Exact refutation or non-gate statement, scope, basis, route effect, non-exclusions, lifecycle, revival trigger, restrictions, and evidence remain unchanged.", ("admission_case_reviewer_and_authorization_metadata_unavailable", "applicability_to_future_branches_unavailable_and_must_not_be_inferred"), "refutation_projection", record)
    for record in state["sources"]:
        add(str(record["id"]), f"/sources/@id={record['id']}", f"evidence:{record['id']}", "evidence", "Exact source provenance metadata remain evidence and never promote themselves.", ("future_evidence_admission_metadata_unavailable",), "evidence_projection", record)
    for record in state["audit_receipts"]:
        add(str(record["id"]), f"/audit_receipts/@id={record['id']}", f"evidence:{record['id']}", "evidence", "Exact receipt verdict, references, route dispositions, conclusion, and tracked provenance remain evidence and never promote themselves.", ("legacy_admission_reviewer_authorization_and_objection_fields_may_be_unavailable",), "evidence_projection", record)
    if campaign_control is not None:
        if campaign_binding is None:
            raise ValueError("campaign parity requires an exact campaign binding")
        add(
            "campaign.v4.slot", "markdown:campaign-control",
            "incumbent_coordination:campaign.v4.slot", "incumbent_coordination",
            "Campaign Contract v4 remains the sole incumbent coordination slot; idle means no active campaign, closeout is an atomic coordination transition, and the slot has no mathematical authority.",
            ("campaign_branches_cards_and_waves_are_not_future_branch_registry_records", "future_admission_metadata_unavailable"),
            "legacy_campaign_compatibility_projection", campaign_control,
            source=_source_binding(campaign_binding, campaign=True),
            campaign_schema_version=int(campaign_control["campaign_schema_version"]),
        )
    return tuple(rows)


def preservation_parity_contract_digest(rows: Sequence[Mapping[str, Any]]) -> str:
    normalized = []
    for row in rows:
        item = {str(key): value for key, value in row.items()}
        item["structural_verification"] = dict(item["structural_verification"])
        item["structural_verification"].pop("source_commit", None)
        normalized.append(item)
    return _sha256(sorted(normalized, key=lambda item: item["current_identity"]))


def build_preservation_parity(
    snapshot: CanonicalStateSnapshot,
    campaign_snapshot: LegacyCampaignSnapshot | None = None,
) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state_binding = snapshot.authority_vector.to_mapping()
    campaign_control = None
    campaign_binding = None
    if campaign_snapshot is not None:
        campaign_failure = verify_legacy_campaign_snapshot_current(campaign_snapshot)
        if campaign_failure is not None:
            raise _SnapshotAuthorityError(campaign_failure)
        if not same_canonical_base(snapshot, campaign_snapshot.canonical_snapshot):
            raise ValueError("campaign parity snapshot does not share canonical authority")
        campaign_control = campaign_snapshot.control
        campaign_binding = campaign_snapshot.authority_vector.to_mapping()
    rows = build_preservation_parity_rows(
        snapshot.state,
        state_binding=state_binding,
        campaign_control=campaign_control,
        campaign_binding=campaign_binding,
    )
    payload = {
        "rows": rows,
        "row_count": len(rows),
        "unexplained_rows": () if campaign_snapshot is not None else ("campaign.v4.slot",),
        "zero_unexplained_loss": campaign_snapshot is not None,
        "parity_contract_digest": preservation_parity_contract_digest(rows),
        "source_family_counts": {
            "canonical_objects": len(snapshot.state["canonical_objects"]),
            "obligations": len(snapshot.state["obligations"]),
            "dag_nodes": len(snapshot.state["dag"]["nodes"]),
            "dag_edges": len(snapshot.state["dag"]["edges"]),
            "claims": len(snapshot.state["claims"]),
            "counterexamples": len(snapshot.state["counterexamples"]),
            "sources": len(snapshot.state["sources"]),
            "audit_receipts": len(snapshot.state["audit_receipts"]),
        },
    }
    return _make_view(snapshot, "preservation_parity", payload)


def build_universal_proof_kernel(
    snapshot: CanonicalStateSnapshot,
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
        "explicit_context_guards": (),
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
    workbench: ResearchWorkbenchSnapshot | None,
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
        failure = workbench_snapshot_failure(workbench, snapshot)
        if failure is not None:
            raise _SnapshotAuthorityError(failure)
        document = workbench.document
        payload = {
            "status": "proof_neutral_workbench",
            "branches": document.get("branches", ()),
            "strategies": document.get("strategies", ()),
            "contexts": document.get("contexts", ()),
            "sessions": document.get("sessions", ()),
            "candidates": document.get("candidates", ()),
            "certified_frontier_effect": "none",
        }
    return _make_view(snapshot, "strategy_workbench_view", payload)


def build_compact_current_view(
    snapshot: CanonicalStateSnapshot,
    *,
    workbench: ResearchWorkbenchSnapshot | None = None,
) -> DerivedView:
    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    workbench_document: Mapping[str, Any] | None = None
    if workbench is not None:
        failure = workbench_snapshot_failure(workbench, snapshot)
        if failure is not None:
            raise _SnapshotAuthorityError(failure)
        workbench_document = workbench.document
    branches = tuple(
        {
            "id": item["id"],
            "revision": item["revision"],
            "maturation_state": item["maturation_state"],
            "target_hook": item["target_hook"],
            "known_blockers": item["maturation_envelope"]["known_blockers"],
        }
        for item in (workbench_document or {}).get("branches", ())
    )
    strategies = tuple(
        {
            "id": item["id"],
            "revision": item["revision"],
            "branch_ref": item["branch_ref"],
            "allocation": item["allocation"],
            "cursor_status": item["cursor_status"],
            "attention_lifecycle": item["attention_lifecycle"],
            "decision": item["decision"],
            "budget": item["budget"],
            "revival_conditions": item["revival_conditions"],
        }
        for item in (workbench_document or {}).get("strategies", ())
    )
    contexts = tuple(
        {
            "id": item["id"],
            "revision": item["revision"],
            "approval_state": item["approval_state"],
            "phase": item["phase"],
            "staleness": "current"
            if item["approval_state"] == "approved"
            else "stale_or_revoked",
        }
        for item in (workbench_document or {}).get("contexts", ())
    )
    sessions = tuple(
        {
            "id": item["id"],
            "revision": item["revision"],
            "lifecycle": item["lifecycle"],
            "role": item["role"],
            "outcome": item["outcome"],
            "disposition": item["disposition"],
        }
        for item in (workbench_document or {}).get("sessions", ())
    )
    candidates = tuple(
        {
            "id": item["id"],
            "revision": item["revision"],
            "lifecycle": item["lifecycle"],
            "admission_state": item["admission_state"],
            "canonical_effect": item["canonical_effect"],
            "target_ref": item["conclusion"]["target_ref"],
            "gaps": item["gaps"],
            "construction_eligibility": item["construction_eligibility"],
        }
        for item in (workbench_document or {}).get("candidates", ())
    )
    next_actions: list[str] = []
    if any(item["approval_state"] != "approved" for item in contexts):
        next_actions.append("author and approve a replacement context before reuse")
    if any(
        item["construction_eligibility"]["status"] == "not_reviewed"
        for item in candidates
    ):
        next_actions.append("perform an independent construction-eligibility review")
    if not next_actions:
        next_actions.append("continue proof-neutral research")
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
            "workbench_status": "proof_neutral_workbench" if workbench_document else "not_activated",
            "canonical_effect": "none",
            "branches": branches,
            "strategies": strategies,
            "contexts": contexts,
            "sessions": sessions,
            "candidates": candidates,
        },
        "admission": {
            "successor_writer_exists": False,
            "not_admitted_candidate_count": sum(
                item["admission_state"] == "not_admitted" for item in candidates
            ),
        },
        "staleness": {"authority_vector": snapshot.authority_vector.to_mapping()},
        "next_actions": tuple(next_actions),
    }
    return _make_view(snapshot, "compact_current_view", payload)


def build_canonical_current_view(snapshot: CanonicalStateSnapshot) -> DerivedView:
    """Build canonical-only navigation for autonomous Mission Context.

    Mission/Branch/Strategy state is cataloged by its own owner.  This view
    intentionally contains no Campaign, incumbent Program, or Workbench input.
    """

    snapshot = _require_snapshot(snapshot)
    state = snapshot.state
    payload = {
        "project": state["project"],
        "status_model": state["status_model"],
        "dag": state["dag"],
        "family_counts": {
            family: len(state[family])
            for family in (
                "canonical_objects",
                "obligations",
                "claims",
                "counterexamples",
                "sources",
                "audit_receipts",
            )
        },
        "canonical_only": True,
        "mission_state_included": False,
        "program_identity_forced": False,
    }
    return _make_view(snapshot, "canonical_current_view", payload)


def build_autonomous_projection_bundle(
    snapshot: CanonicalStateSnapshot,
) -> ProjectionBundle:
    """Build the canonical-derived bundle used by autonomous Context."""

    snapshot = _require_snapshot(snapshot)
    views = (
        build_universal_proof_kernel(snapshot),
        build_certified_frontier(snapshot),
        build_refutation_view(snapshot),
        build_canonical_current_view(snapshot),
    )
    view_map = {view.name: view for view in views}
    digest = _sha256(
        {
            "contract_version": AUTONOMOUS_PROJECTION_CONTRACT_VERSION,
            "view_digests": {
                name: view.digest_sha256 for name, view in sorted(view_map.items())
            },
        }
    )
    return ProjectionBundle(views=MappingProxyType(view_map), digest_sha256=digest)


def autonomous_projection_bundle_failure(
    snapshot: CanonicalStateSnapshot,
    bundle: ProjectionBundle,
) -> OperationFailure | None:
    """Rebuild autonomous projections from canonical authority only."""

    if type(bundle) is not ProjectionBundle:
        return OperationFailure(
            "projection_nondeterministic", "projection", "invalid projection bundle"
        )
    try:
        expected = build_autonomous_projection_bundle(snapshot)
    except (_SnapshotAuthorityError, KeyError, TypeError, ValueError) as exc:
        failure = getattr(exc, "failure", None)
        return failure or OperationFailure(
            "projection_nondeterministic", "projection", str(exc)
        )
    if bundle.digest_sha256 != expected.digest_sha256 or set(bundle.views) != set(
        expected.views
    ):
        return OperationFailure(
            "projection_nondeterministic",
            "projection",
            "autonomous projection does not equal its canonical-only rebuild",
        )
    for name, expected_view in expected.views.items():
        if bundle.views[name] != expected_view:
            return OperationFailure(
                "projection_nondeterministic",
                f"projection.views.{name}",
                "autonomous view does not equal its canonical-only rebuild",
            )
    return None


def project_autonomous_context(
    snapshot: CanonicalStateSnapshot,
) -> OperationResult[ProjectionBundle]:
    """Build and self-check autonomous Context projections without legacy input."""

    try:
        snapshot = _require_snapshot(snapshot)
        state_before = _sha256(snapshot.state)
        first = build_autonomous_projection_bundle(snapshot)
        second = build_autonomous_projection_bundle(snapshot)
        state_after = _sha256(snapshot.state)
    except _SnapshotAuthorityError as exc:
        return OperationResult(
            value=None,
            authority_vector=getattr(snapshot, "authority_vector", None),
            failure=exc.failure,
        )
    except (KeyError, TypeError, ValueError) as exc:
        return OperationResult(
            value=None,
            authority_vector=getattr(snapshot, "authority_vector", None),
            failure=OperationFailure(
                code="unresolved_reference",
                location="autonomous_projection",
                message=str(exc),
            ),
        )
    if first != second or first.digest_sha256 != second.digest_sha256:
        return OperationResult(
            value=None,
            authority_vector=snapshot.authority_vector,
            metrics={"view_count": len(first.views)},
            failure=OperationFailure(
                code="projection_nondeterministic",
                location="autonomous_projection",
                message="repeated autonomous projection rebuilds differ",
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
                message="autonomous projection changed canonical authority",
            ),
        )
    return OperationResult(
        value=first,
        findings=tuple(getattr(snapshot.validation, "findings", ())),
        authority_vector=snapshot.authority_vector,
        metrics={
            "view_count": len(first.views),
            "inferred_applicability_count": first.views["refutation_view"].payload[
                "inferred_applicability_count"
            ],
        },
    )


def build_projection_bundle(
    snapshot: CanonicalStateSnapshot,
    *,
    campaign_snapshot: LegacyCampaignSnapshot | None = None,
    workbench: ResearchWorkbenchSnapshot | None = None,
) -> ProjectionBundle:
    snapshot = _require_snapshot(snapshot)
    if not isinstance(campaign_snapshot, LegacyCampaignSnapshot):
        raise TypeError("complete projection requires LegacyCampaignSnapshot")
    campaign_failure = verify_legacy_campaign_snapshot_current(campaign_snapshot)
    if campaign_failure is not None:
        raise _SnapshotAuthorityError(campaign_failure)
    campaign_base = _require_snapshot(campaign_snapshot.canonical_snapshot)
    if not same_canonical_base(snapshot, campaign_base):
        raise ValueError("campaign and canonical snapshots do not share one authority base")
    snapshot = campaign_base
    if workbench is not None:
        failure = workbench_snapshot_failure(workbench, snapshot)
        if failure is not None:
            raise _SnapshotAuthorityError(failure)
    views = (
        build_universal_proof_kernel(snapshot),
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


def projection_bundle_failure(
    snapshot: CanonicalStateSnapshot,
    bundle: ProjectionBundle,
    *,
    workbench: ResearchWorkbenchSnapshot | None = None,
) -> OperationFailure | None:
    """Rebuild the complete bundle from current authority before consumption."""

    if not isinstance(bundle, ProjectionBundle):
        return OperationFailure(
            "projection_nondeterministic", "projection", "invalid projection bundle"
        )
    if snapshot.repo_root is None:
        return OperationFailure(
            "projection_nondeterministic",
            "canonical_snapshot.repo_root",
            "projection verification requires a repository-bound snapshot",
        )
    campaign = load_legacy_campaign_snapshot(snapshot.repo_root)
    if not campaign.ok or campaign.value is None:
        failure = campaign.failure
        return OperationFailure(
            failure.code if failure else "campaign_compatibility_invalid",
            failure.location if failure else "campaign",
            failure.message if failure else "campaign authority could not be loaded",
        )
    try:
        expected = build_projection_bundle(
            snapshot,
            campaign_snapshot=campaign.value,
            workbench=workbench,
        )
    except (_SnapshotAuthorityError, KeyError, TypeError, ValueError) as exc:
        failure = getattr(exc, "failure", None)
        return failure or OperationFailure(
            "projection_nondeterministic", "projection", str(exc)
        )
    if bundle.digest_sha256 != expected.digest_sha256 or set(bundle.views) != set(
        expected.views
    ):
        return OperationFailure(
            "projection_nondeterministic",
            "projection",
            "projection bundle does not equal the current authoritative rebuild",
        )
    for name, view in expected.views.items():
        supplied = bundle.views[name]
        if supplied.digest_sha256 != view.digest_sha256 or supplied != view:
            return OperationFailure(
                "projection_nondeterministic",
                f"projection.views.{name}",
                "projection view does not equal the current authoritative rebuild",
            )
    return None


def project_reference_model(
    snapshot: CanonicalStateSnapshot,
    *,
    campaign_snapshot: LegacyCampaignSnapshot | None = None,
    workbench: ResearchWorkbenchSnapshot | None = None,
) -> OperationResult[ProjectionBundle]:
    """Build and self-check the complete proof-neutral projection bundle."""

    if workbench is not None and not isinstance(workbench, ResearchWorkbenchSnapshot):
        return OperationResult(
            value=None,
            findings=(),
            authority_vector=getattr(snapshot, "authority_vector", None),
            metrics={},
            failure=OperationFailure(
                code="workbench_authority_violation",
                location="workbench",
                message="projection requires a validated ResearchWorkbenchSnapshot",
            ),
        )
    try:
        snapshot = _require_snapshot(snapshot)
        state_before = _sha256(snapshot.state)
        first = build_projection_bundle(
            snapshot,
            campaign_snapshot=campaign_snapshot,
            workbench=workbench,
        )
        second = build_projection_bundle(
            snapshot,
            campaign_snapshot=campaign_snapshot,
            workbench=workbench,
        )
        state_after = _sha256(snapshot.state)
    except _SnapshotAuthorityError as exc:
        return OperationResult(
            value=None,
            findings=(),
            authority_vector=getattr(snapshot, "authority_vector", None),
            metrics={},
            failure=exc.failure,
        )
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
