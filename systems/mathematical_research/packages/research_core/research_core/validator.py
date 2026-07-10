"""Semantic validation for canonical mathematical research state.

The validator checks epistemic and dependency invariants that JSON Schema alone
cannot express. It is intentionally standard-library only and read-only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
REQUIRED_TOP_LEVEL = (
    "schema_version",
    "kind",
    "project",
    "status_model",
    "canonical_objects",
    "obligations",
    "dag",
    "claims",
    "counterexamples",
    "sources",
    "audit_receipts",
)
REQUIRED_PROHIBITED_INPUTS = {
    "riemann_hypothesis",
    "zeta_zero_expansion",
    "equivalent_target_conclusion",
}
BLOCKING_VERDICTS = {"false", "duplicate_downstream_only", "unproved_gap"}
NON_ALL_ORDER_TYPES = {"finite_certificate", "numerical_observation"}


@dataclass(frozen=True)
class Finding:
    severity: str
    location: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "location": self.location,
            "message": self.message,
        }


@dataclass(frozen=True)
class ValidationResult:
    findings: tuple[Finding, ...]
    counts: Mapping[str, int]

    @property
    def errors(self) -> tuple[Finding, ...]:
        return tuple(item for item in self.findings if item.severity == "ERROR")

    @property
    def ok(self) -> bool:
        return not self.errors


def _error(findings: list[Finding], location: str, message: str) -> None:
    findings.append(Finding("ERROR", location, message))


def _records(
    state: Mapping[str, Any], key: str, findings: list[Finding]
) -> list[Mapping[str, Any]]:
    value = state.get(key)
    if not isinstance(value, list):
        _error(findings, key, "must be an array")
        return []
    records: list[Mapping[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            _error(findings, f"{key}[{index}]", "must be an object")
            continue
        records.append(item)
    return records


def _id_index(
    records: Sequence[Mapping[str, Any]], family: str, findings: list[Finding]
) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for index, record in enumerate(records):
        record_id = record.get("id")
        location = f"{family}[{index}]"
        if not isinstance(record_id, str) or not record_id.strip():
            _error(findings, location, "id must be a non-empty string")
            continue
        if record_id in result:
            _error(findings, location, f"duplicate id within {family}: {record_id}")
            continue
        result[record_id] = record
    return result


def _string_list(
    value: Any, location: str, findings: list[Finding], *, required: bool = True
) -> list[str]:
    if value is None and not required:
        return []
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        _error(findings, location, "must be an array of non-empty strings")
        return []
    if len(value) != len(set(value)):
        _error(findings, location, "must not contain duplicate values")
    return list(value)


def _check_refs(
    refs: Iterable[str], allowed: set[str], location: str, findings: list[Finding]
) -> None:
    for ref in refs:
        if ref not in allowed:
            _error(findings, location, f"unresolved reference: {ref}")


def validate_state(state: Mapping[str, Any]) -> ValidationResult:
    """Validate one parsed research-state document."""

    findings: list[Finding] = []
    for key in REQUIRED_TOP_LEVEL:
        if key not in state:
            _error(findings, "$", f"missing required top-level field: {key}")

    if state.get("schema_version") != 1:
        _error(findings, "schema_version", "must equal 1")
    if state.get("kind") != "mathematical_research_state":
        _error(findings, "kind", "must equal mathematical_research_state")

    project = state.get("project")
    if not isinstance(project, Mapping):
        _error(findings, "project", "must be an object")
        project = {}
    for key in ("id", "title", "lifecycle_status", "proof_status", "as_of"):
        if not isinstance(project.get(key), str) or not project.get(key):
            _error(findings, f"project.{key}", "must be a non-empty string")

    status_model = state.get("status_model")
    if not isinstance(status_model, Mapping):
        _error(findings, "status_model", "must be an object")
        status_model = {}
    enum_fields = {
        "audit_verdict": _string_list(
            status_model.get("audit_verdicts"),
            "status_model.audit_verdicts",
            findings,
        ),
        "claim_type": _string_list(
            status_model.get("claim_types"), "status_model.claim_types", findings
        ),
        "dag_role": _string_list(
            status_model.get("dag_roles"), "status_model.dag_roles", findings
        ),
        "status": _string_list(
            status_model.get("lifecycle_statuses"),
            "status_model.lifecycle_statuses",
            findings,
        ),
        "rh_chain_status": _string_list(
            status_model.get("rh_chain_statuses"),
            "status_model.rh_chain_statuses",
            findings,
        ),
    }
    prohibited_inputs = set(
        _string_list(
            status_model.get("prohibited_inputs"),
            "status_model.prohibited_inputs",
            findings,
        )
    )
    missing_inputs = REQUIRED_PROHIBITED_INPUTS - prohibited_inputs
    if missing_inputs:
        _error(
            findings,
            "status_model.prohibited_inputs",
            "missing required source-side prohibitions: " + ", ".join(sorted(missing_inputs)),
        )

    objects = _records(state, "canonical_objects", findings)
    obligations = _records(state, "obligations", findings)
    claims = _records(state, "claims", findings)
    counterexamples = _records(state, "counterexamples", findings)
    sources = _records(state, "sources", findings)
    receipts = _records(state, "audit_receipts", findings)

    dag = state.get("dag")
    if not isinstance(dag, Mapping):
        _error(findings, "dag", "must be an object")
        dag = {}
    nodes_value = dag.get("nodes")
    edges_value = dag.get("edges")
    nodes = list(nodes_value) if isinstance(nodes_value, list) else []
    edges = list(edges_value) if isinstance(edges_value, list) else []
    if not isinstance(nodes_value, list):
        _error(findings, "dag.nodes", "must be an array")
    if not isinstance(edges_value, list):
        _error(findings, "dag.edges", "must be an array")
    nodes = [item for item in nodes if isinstance(item, Mapping)]
    edges = [item for item in edges if isinstance(item, Mapping)]

    families = {
        "canonical_objects": _id_index(objects, "canonical_objects", findings),
        "obligations": _id_index(obligations, "obligations", findings),
        "dag.nodes": _id_index(nodes, "dag.nodes", findings),
        "dag.edges": _id_index(edges, "dag.edges", findings),
        "claims": _id_index(claims, "claims", findings),
        "counterexamples": _id_index(counterexamples, "counterexamples", findings),
        "sources": _id_index(sources, "sources", findings),
        "audit_receipts": _id_index(receipts, "audit_receipts", findings),
    }
    global_seen: dict[str, str] = {}
    for family, index in families.items():
        for record_id in index:
            previous = global_seen.get(record_id)
            if previous:
                _error(
                    findings,
                    family,
                    f"id {record_id} also appears in {previous}; ids must be globally unique",
                )
            else:
                global_seen[record_id] = family

    object_ids = set(families["canonical_objects"])
    obligation_ids = set(families["obligations"])
    node_ids = set(families["dag.nodes"])
    edge_ids = set(families["dag.edges"])
    claim_ids = set(families["claims"])
    counterexample_ids = set(families["counterexamples"])
    source_ids = set(families["sources"])
    receipt_ids = set(families["audit_receipts"])
    evidence_ids = object_ids | obligation_ids | node_ids | edge_ids | claim_ids | counterexample_ids | source_ids | receipt_ids

    active_target_ref = project.get("active_target")
    if active_target_ref is not None and active_target_ref not in claim_ids:
        _error(findings, "project.active_target", f"references unknown claim: {active_target_ref}")
    source_artifact_ref = project.get("source_artifact_ref")
    if source_artifact_ref is not None and source_artifact_ref not in source_ids:
        _error(
            findings,
            "project.source_artifact_ref",
            f"references unknown source: {source_artifact_ref}",
        )

    for index, obligation in enumerate(obligations):
        location = f"obligations[{index}]"
        if not isinstance(obligation.get("proof_status"), str):
            _error(findings, location, "proof_status must be a string")
        if not isinstance(obligation.get("lifecycle_status"), str):
            _error(findings, location, "lifecycle_status must be a string")
        _check_refs(
            _string_list(
                obligation.get("requires"),
                f"{location}.requires",
                findings,
                required=False,
            ),
            obligation_ids,
            f"{location}.requires",
            findings,
        )

    for required_id in ("obligation.B0", "obligation.B1"):
        record = families["obligations"].get(required_id)
        if record is None:
            _error(findings, "obligations", f"missing required obligation: {required_id}")
        elif record.get("proof_status") not in {"unproved", "unproved_gap"} or record.get("lifecycle_status") != "active":
            _error(
                findings,
                required_id,
                "must remain active and unproved until a general proof is audited",
            )

    gap_edges: list[Mapping[str, Any]] = []
    for index, edge in enumerate(edges):
        location = f"dag.edges[{index}]"
        edge_from = edge.get("from")
        edge_to = edge.get("to")
        if not isinstance(edge_from, str) or edge_from not in node_ids:
            _error(findings, location, f"from references unknown DAG node: {edge_from}")
        if not isinstance(edge_to, str) or edge_to not in node_ids:
            _error(findings, location, f"to references unknown DAG node: {edge_to}")
        claim_ref = edge.get("claim_ref")
        if claim_ref is not None and claim_ref not in claim_ids:
            _error(findings, location, f"claim_ref references unknown claim: {claim_ref}")
        if edge.get("status") == "unproved_gap":
            gap_edges.append(edge)
    if len(gap_edges) != 1:
        _error(findings, "dag.edges", "exactly one edge must have status unproved_gap")
    first_gap = dag.get("first_dependency_gap")
    if first_gap not in edge_ids:
        _error(findings, "dag.first_dependency_gap", "must reference a DAG edge")
    elif len(gap_edges) == 1 and gap_edges[0].get("id") != first_gap:
        _error(findings, "dag.first_dependency_gap", "must identify the sole unproved-gap edge")

    immediate_claims: list[Mapping[str, Any]] = []
    for index, claim in enumerate(claims):
        location = f"claims[{index}]"
        for field, allowed_values in enum_fields.items():
            value = claim.get(field)
            if not isinstance(value, str):
                _error(findings, f"{location}.{field}", "must be a string")
            elif allowed_values and value not in allowed_values:
                _error(findings, f"{location}.{field}", f"value is not declared in status_model: {value}")

        depends_on = _string_list(claim.get("depends_on"), f"{location}.depends_on", findings)
        implies = _string_list(claim.get("implies"), f"{location}.implies", findings)
        citations = _string_list(claim.get("citation_refs"), f"{location}.citation_refs", findings)
        evidence = _string_list(claim.get("evidence_refs"), f"{location}.evidence_refs", findings)
        restrictions = _string_list(
            claim.get("proof_restrictions"), f"{location}.proof_restrictions", findings
        )
        _check_refs(depends_on, claim_ids, f"{location}.depends_on", findings)
        _check_refs(implies, claim_ids | obligation_ids | node_ids, f"{location}.implies", findings)
        _check_refs(citations, source_ids, f"{location}.citation_refs", findings)
        _check_refs(evidence, evidence_ids, f"{location}.evidence_refs", findings)
        _check_refs(
            _string_list(claim.get("dag_node_refs"), f"{location}.dag_node_refs", findings, required=False),
            node_ids,
            f"{location}.dag_node_refs",
            findings,
        )
        _check_refs(
            _string_list(claim.get("dag_edge_refs"), f"{location}.dag_edge_refs", findings, required=False),
            edge_ids,
            f"{location}.dag_edge_refs",
            findings,
        )
        if claim.get("claim_type") in NON_ALL_ORDER_TYPES and "all_order_exclusion" not in restrictions:
            _error(findings, location, "finite or numerical claims require all_order_exclusion")
        if claim.get("claim_type") == "candidate_bridge":
            implication_set = set(implies)
            if "obligation.stieltjes" not in implication_set and not {
                "obligation.B0",
                "obligation.B1",
            }.issubset(implication_set):
                _error(
                    findings,
                    location,
                    "candidate_bridge must imply Stieltjes or both B0 and B1 obligations",
                )
        if claim.get("audit_verdict") in BLOCKING_VERDICTS and claim.get("rh_chain_status") == "usable":
            _error(findings, location, "a blocking verdict cannot be RH-chain usable")
        if claim.get("dag_role") == "immediate_target" and claim.get("status") == "active":
            immediate_claims.append(claim)

    if len(immediate_claims) != 1:
        _error(findings, "claims", "exactly one active claim must have dag_role immediate_target")
    immediate_target = dag.get("immediate_target")
    if immediate_target not in claim_ids:
        _error(findings, "dag.immediate_target", "must reference a claim")
    elif len(immediate_claims) == 1:
        target = immediate_claims[0]
        if target.get("id") != immediate_target:
            _error(findings, "dag.immediate_target", "must reference the sole active immediate target")
        if target.get("audit_verdict") != "unproved_gap":
            _error(findings, "dag.immediate_target", "immediate target must remain unproved_gap")
        target_implications = set(target.get("implies") or [])
        if not {"obligation.B0", "obligation.B1"}.issubset(target_implications):
            _error(findings, "dag.immediate_target", "immediate target must explicitly imply both B0 and B1")

    for index, source in enumerate(sources):
        sha = source.get("sha256")
        if sha is not None and (not isinstance(sha, str) or not SHA256_RE.fullmatch(sha)):
            _error(findings, f"sources[{index}].sha256", "must be a 64-character hexadecimal SHA-256")

    for index, counterexample in enumerate(counterexamples):
        location = f"counterexamples[{index}]"
        status = counterexample.get("status")
        verdict = counterexample.get("audit_verdict")
        if status not in enum_fields["status"]:
            _error(findings, f"{location}.status", f"value is not declared in status_model: {status}")
        if verdict not in enum_fields["audit_verdict"]:
            _error(
                findings,
                f"{location}.audit_verdict",
                f"value is not declared in status_model: {verdict}",
            )
        _check_refs(
            _string_list(
                counterexample.get("evidence_refs"),
                f"{location}.evidence_refs",
                findings,
            ),
            evidence_ids,
            f"{location}.evidence_refs",
            findings,
        )

    for index, receipt in enumerate(receipts):
        location = f"audit_receipts[{index}]"
        source_refs = _string_list(receipt.get("source_refs"), f"{location}.source_refs", findings)
        claim_refs = _string_list(receipt.get("claim_refs"), f"{location}.claim_refs", findings)
        evidence_refs = _string_list(receipt.get("evidence_refs"), f"{location}.evidence_refs", findings)
        _check_refs(source_refs, source_ids, f"{location}.source_refs", findings)
        _check_refs(claim_refs, claim_ids, f"{location}.claim_refs", findings)
        _check_refs(evidence_refs, evidence_ids, f"{location}.evidence_refs", findings)

    return ValidationResult(
        findings=tuple(findings),
        counts={
            "claims": len(claims),
            "counterexamples": len(counterexamples),
            "dag_nodes": len(nodes),
            "dag_edges": len(edges),
            "sources": len(sources),
            "receipts": len(receipts),
        },
    )


def validate_file(path: Path) -> ValidationResult:
    """Load and validate a JSON research-state file."""

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ValidationResult(
            findings=(Finding("ERROR", str(path), "research state file does not exist"),),
            counts={},
        )
    except (OSError, json.JSONDecodeError) as exc:
        return ValidationResult(
            findings=(Finding("ERROR", str(path), f"unable to load JSON: {exc}"),),
            counts={},
        )
    if not isinstance(value, Mapping):
        return ValidationResult(
            findings=(Finding("ERROR", str(path), "top-level JSON must be an object"),),
            counts={},
        )
    return validate_state(value)
