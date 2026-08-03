"""Validation for the canonical Mathematical Research campaign slot.

The slot records either one active campaign or an explicit idle boundary. It is
operational coordination state, not mathematical proof state. This module
deliberately validates only lifecycle, authority, routing, and result-contract
invariants.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from .campaign_contract import (
    ACTIVE_REQUIRED_HEADINGS,
    ACTIVE_TOP_LEVEL_KEYS,
    ALLOWED_STATUSES,
    CAMPAIGN_KIND,
    CAMPAIGN_SCHEMA_VERSION,
    CANONICAL_STATUS_PATH,
    COMMIT_RE,
    DuplicateKeyError,
    EXPECTED_CARD_FIELDS,
    EXPECTED_CHEAP_GATES,
    EXPECTED_EVIDENCE_GRADES,
    EXPECTED_OUTCOME_CLASSES,
    EXPECTED_REVIEW_ROLES,
    HASH_BOUND_STATUSES,
    IDLE_REQUIRED_HEADINGS,
    IDLE_TOP_LEVEL_KEYS,
    LANE_KEYS,
    SHA256_RE,
    error as _error,
    extract_campaign_control,
    forbidden_key_locations as _forbidden_key_locations,
    outside_fence_headings as _outside_fence_headings,
)
from .campaign_discovery_validator import (
    require_string as _require_string,
    string_list as _string_list,
    validate_construction_program as _validate_construction_program,
    validate_lane_research_context as _validate_lane_research_context,
    validate_research_context as _validate_research_context,
)
from .json_support import NonFiniteJSONError, loads_strict_json_bytes
from .validator import Finding, ValidationResult, validate_state


def _record_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _validate_relative_artifact_path(
    raw_path: str, root: str, location: str, findings: list[Finding]
) -> None:
    if "\\" in raw_path or re.match(r"^[A-Za-z]:", raw_path):
        _error(findings, location, "must be a repo-relative POSIX path")
        return
    path = PurePosixPath(raw_path)
    if path.is_absolute() or ".." in path.parts:
        _error(findings, location, "must not be absolute or escape with '..'")
        return
    prefix = root.rstrip("/") + "/"
    if not raw_path.startswith(prefix):
        _error(findings, location, f"must be beneath artifact_root {root}")


def _state_indexes(
    state: Mapping[str, Any],
) -> tuple[
    set[str],
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
    set[str],
    set[str],
    set[str],
]:
    refs: set[str] = set()
    claims: dict[str, Mapping[str, Any]] = {}
    counterexample_records: dict[str, Mapping[str, Any]] = {}
    counterexamples: set[str] = set()
    active_counterexamples: set[str] = set()
    receipt_refs: set[str] = set()
    for family in (
        "canonical_objects",
        "obligations",
        "claims",
        "sources",
        "audit_receipts",
    ):
        for item in _record_list(state.get(family)):
            if isinstance(item, Mapping) and isinstance(item.get("id"), str):
                refs.add(item["id"])
                if family == "claims":
                    claims[item["id"]] = item
                elif family == "audit_receipts":
                    receipt_refs.add(item["id"])
    dag = state.get("dag", {})
    if isinstance(dag, Mapping):
        for family in ("nodes", "edges"):
            for item in _record_list(dag.get(family)):
                if isinstance(item, Mapping) and isinstance(item.get("id"), str):
                    refs.add(item["id"])
    for item in _record_list(state.get("counterexamples")):
        if isinstance(item, Mapping) and isinstance(item.get("id"), str):
            refs.add(item["id"])
            counterexamples.add(item["id"])
            counterexample_records[item["id"]] = item
            if item.get("status") == "active":
                active_counterexamples.add(item["id"])
    return (
        refs,
        claims,
        counterexample_records,
        counterexamples,
        active_counterexamples,
        receipt_refs,
    )


def validate_campaign(
    control: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    state_sha256: str,
    protocol_sha256: str,
    markdown_text: str,
    expected_state_path: str,
    expected_protocol_path: str,
) -> ValidationResult:
    """Validate one parsed campaign-slot control object."""

    findings: list[Finding] = []
    status = control.get("campaign_status")
    is_idle = status == "idle"
    expected_keys = IDLE_TOP_LEVEL_KEYS if is_idle else ACTIVE_TOP_LEVEL_KEYS
    expected_headings = (
        IDLE_REQUIRED_HEADINGS if is_idle else ACTIVE_REQUIRED_HEADINGS
    )
    unknown = set(control) - expected_keys
    missing = expected_keys - set(control)
    for key in sorted(unknown):
        message = (
            "campaign-only key is forbidden while the campaign slot is idle"
            if is_idle and key in ACTIVE_TOP_LEVEL_KEYS
            else "unknown campaign-control key"
        )
        _error(findings, f"campaign.control.{key}", message)
    for key in sorted(missing):
        _error(
            findings,
            "campaign.control",
            f"missing required campaign-control key: {key}",
        )
    for location in _forbidden_key_locations(control):
        _error(
            findings, location, "proof-state authority is forbidden in campaign control"
        )

    headings = _outside_fence_headings(markdown_text)
    positions: list[int] = []
    for heading in expected_headings:
        count = headings.count(heading)
        if count != 1:
            _error(
                findings,
                "campaign.headings",
                f"heading must occur exactly once: {heading}",
            )
        elif heading in headings:
            positions.append(headings.index(heading))
    if len(positions) == len(expected_headings) and positions != sorted(positions):
        _error(findings, "campaign.headings", "required headings are out of order")
    if is_idle:
        for heading in sorted(
            set(ACTIVE_REQUIRED_HEADINGS) - set(IDLE_REQUIRED_HEADINGS)
        ):
            if heading in headings:
                _error(
                    findings,
                    "campaign.headings",
                    f"active-campaign heading is forbidden while idle: {heading}",
                )
        for heading in headings:
            if heading.startswith("### Lane "):
                _error(
                    findings,
                    "campaign.headings",
                    f"lane heading is forbidden while idle: {heading}",
                )
    else:
        for heading in sorted(
            set(IDLE_REQUIRED_HEADINGS) - set(ACTIVE_REQUIRED_HEADINGS)
        ):
            if heading in headings:
                _error(
                    findings,
                    "campaign.headings",
                    f"idle-only heading is forbidden while active: {heading}",
                )

    if control.get("campaign_schema_version") != CAMPAIGN_SCHEMA_VERSION:
        _error(
            findings,
            "campaign.control.campaign_schema_version",
            f"must equal {CAMPAIGN_SCHEMA_VERSION}",
        )
    if control.get("kind") != CAMPAIGN_KIND:
        _error(
            findings,
            "campaign.control.kind",
            f"must equal {CAMPAIGN_KIND}",
        )
    if status not in ALLOWED_STATUSES:
        _error(
            findings,
            "campaign.control.campaign_status",
            "has an unsupported lifecycle value",
        )

    project = state.get("project", {})
    dag = state.get("dag", {})
    if not isinstance(project, Mapping):
        project = {}
    if not isinstance(dag, Mapping):
        dag = {}
    comparisons = {
        "project_ref": project.get("id"),
        "first_dependency_gap_ref": dag.get("first_dependency_gap"),
        "immediate_target_ref": dag.get("immediate_target"),
    }
    for field, expected in comparisons.items():
        if control.get(field) != expected:
            _error(
                findings,
                f"campaign.control.{field}",
                f"must match canonical state value {expected}",
            )
    if control.get("immediate_target_ref") != project.get("active_target"):
        _error(
            findings,
            "campaign.control.immediate_target_ref",
            "must also match project.active_target",
        )
    if control.get("canonical_state_path") != expected_state_path:
        _error(
            findings,
            "campaign.control.canonical_state_path",
            "does not match the validated state path",
        )
    if control.get("protocol_path") != expected_protocol_path:
        _error(
            findings,
            "campaign.control.protocol_path",
            "does not match the validated protocol path",
        )
    if control.get("status_path") != CANONICAL_STATUS_PATH:
        _error(
            findings,
            "campaign.control.status_path",
            "must reference the canonical current-status document",
        )

    if is_idle:
        _require_string(control, "idle_reason", "campaign.control", findings)
        _require_string(control, "activation_rule", "campaign.control", findings)
        return ValidationResult(
            findings=tuple(findings),
            counts={
                "active_campaigns": 0,
                "campaign_lanes": 0,
                "campaign_revision": 0,
                "campaign_transfer_entries": 0,
                "campaign_predictions": 0,
            },
        )

    campaign_id = _require_string(control, "campaign_id", "campaign.control", findings)
    revision = control.get("campaign_revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        _error(
            findings, "campaign.control.campaign_revision", "must be a positive integer"
        )
    _require_string(control, "campaign_wave", "campaign.control", findings)

    baseline_hash = control.get("baseline_state_sha256")
    protocol_hash = control.get("baseline_protocol_sha256")
    if not isinstance(baseline_hash, str) or not SHA256_RE.fullmatch(baseline_hash):
        _error(
            findings,
            "campaign.control.baseline_state_sha256",
            "must be a lowercase SHA-256",
        )
    elif status in HASH_BOUND_STATUSES and baseline_hash != state_sha256:
        _error(
            findings,
            "campaign.control.baseline_state_sha256",
            "does not match canonical state bytes",
        )
    if not isinstance(protocol_hash, str) or not SHA256_RE.fullmatch(protocol_hash):
        _error(
            findings,
            "campaign.control.baseline_protocol_sha256",
            "must be a lowercase SHA-256",
        )
    elif status in HASH_BOUND_STATUSES and protocol_hash != protocol_sha256:
        _error(
            findings,
            "campaign.control.baseline_protocol_sha256",
            "does not match research protocol bytes",
        )
    commit = control.get("baseline_state_commit")
    if status != "draft" and (
        not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit)
    ):
        _error(
            findings,
            "campaign.control.baseline_state_commit",
            "must be a 40-character lowercase commit id",
        )
    elif (
        status == "draft"
        and commit is not None
        and (not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit))
    ):
        _error(
            findings,
            "campaign.control.baseline_state_commit",
            "must be null or a 40-character lowercase commit id",
        )

    (
        all_refs,
        claim_records,
        counterexample_records,
        counterexample_refs,
        active_counterexample_refs,
        receipt_refs,
    ) = _state_indexes(state)
    obligations = _string_list(
        control.get("required_obligation_refs"),
        "campaign.control.required_obligation_refs",
        findings,
    )
    if set(obligations) != {"obligation.B0", "obligation.B1"}:
        _error(
            findings,
            "campaign.control.required_obligation_refs",
            "must contain exactly obligation.B0 and obligation.B1",
        )
    supporting = _string_list(
        control.get("supporting_claim_refs"),
        "campaign.control.supporting_claim_refs",
        findings,
    )
    counterexamples = _string_list(
        control.get("required_counterexample_refs"),
        "campaign.control.required_counterexample_refs",
        findings,
    )
    for ref in obligations + supporting + counterexamples:
        if ref not in all_refs:
            _error(
                findings,
                "campaign.control.references",
                f"unresolved canonical reference: {ref}",
            )
    if any(ref not in counterexample_refs for ref in counterexamples):
        _error(
            findings,
            "campaign.control.required_counterexample_refs",
            "every value must be a canonical counterexample id",
        )
    if set(counterexamples) != active_counterexample_refs:
        _error(
            findings,
            "campaign.control.required_counterexample_refs",
            "must exactly freeze every active canonical counterexample gate",
        )
    transfer_roles, prediction_ids = _validate_research_context(
        control.get("research_context"),
        all_refs=all_refs,
        claim_records=claim_records,
        active_counterexample_refs=active_counterexample_refs,
        supporting_refs=supporting,
        counterexample_refs=counterexamples,
        campaign_id=campaign_id,
        findings=findings,
    )

    posture = control.get("research_posture")
    if posture not in {"discovery", "construction"}:
        _error(
            findings,
            "campaign.control.research_posture",
            "must be discovery or construction",
        )
    construction_program = control.get("construction_program")
    if posture == "discovery":
        if construction_program is not None:
            _error(
                findings,
                "campaign.control.construction_program",
                "must be null in discovery posture",
            )
    elif posture == "construction":
        _validate_construction_program(
            construction_program,
            all_refs=all_refs,
            claim_records=claim_records,
            counterexample_records=counterexample_records,
            receipt_refs=receipt_refs,
            selected_supporting_refs=set(supporting),
            transfer_roles=transfer_roles,
            expected_target_ref=str(control.get("immediate_target_ref") or ""),
            findings=findings,
        )

    prohibited = _string_list(
        control.get("prohibited_inputs"), "campaign.control.prohibited_inputs", findings
    )
    status_model = state.get("status_model", {})
    if not isinstance(status_model, Mapping):
        status_model = {}
    canonical_prohibited = set(_record_list(status_model.get("prohibited_inputs")))
    if set(prohibited) != canonical_prohibited:
        _error(
            findings,
            "campaign.control.prohibited_inputs",
            "must exactly freeze canonical prohibited inputs",
        )
    _string_list(
        control.get("allowed_inputs"), "campaign.control.allowed_inputs", findings
    )

    if control.get("worker_write_scope") != "artifact_only":
        _error(
            findings, "campaign.control.worker_write_scope", "must equal artifact_only"
        )
    if (
        control.get("promotion_authority")
        != "serial_coordinator_only_after_independent_audit"
    ):
        _error(
            findings,
            "campaign.control.promotion_authority",
            "must reserve promotion to audited serial synthesis",
        )
    artifact_root = _require_string(
        control, "artifact_root", "campaign.control", findings
    )
    expected_artifact_root = (
        f"artifacts/mathematical_research/campaigns/{campaign_id}/r{revision:03d}"
        if campaign_id and isinstance(revision, int) and not isinstance(revision, bool)
        else ""
    )
    if expected_artifact_root and artifact_root != expected_artifact_root:
        _error(
            findings,
            "campaign.control.artifact_root",
            "must be derived from campaign_id and revision",
        )
    _validate_relative_artifact_path(
        artifact_root + "/probe",
        artifact_root,
        "campaign.control.artifact_root",
        findings,
    )

    outcomes = set(
        _string_list(
            control.get("outcome_classes"), "campaign.control.outcome_classes", findings
        )
    )
    if outcomes != EXPECTED_OUTCOME_CLASSES:
        _error(
            findings,
            "campaign.control.outcome_classes",
            "must match the fixed campaign outcome vocabulary",
        )
    grades = set(
        _string_list(
            control.get("evidence_grades"), "campaign.control.evidence_grades", findings
        )
    )
    if grades != EXPECTED_EVIDENCE_GRADES:
        _error(
            findings,
            "campaign.control.evidence_grades",
            "must match the fixed evidence-grade vocabulary",
        )
    semantics = control.get("outcome_semantics")
    if not isinstance(semantics, Mapping):
        _error(findings, "campaign.control.outcome_semantics", "must be an object")
    else:
        if set(semantics) != {
            "candidate_survives_initial_gates",
            "structural_obstruction",
            "no_result_within_budget",
        }:
            _error(
                findings,
                "campaign.control.outcome_semantics",
                "must contain exactly the three protected outcome meanings",
            )
        if semantics.get("no_result_within_budget") != "no_mathematical_inference":
            _error(
                findings,
                "campaign.control.outcome_semantics.no_result_within_budget",
                "must make no mathematical inference",
            )
        if (
            semantics.get("structural_obstruction")
            != "general_proof_for_predefined_mechanism_class_required"
        ):
            _error(
                findings,
                "campaign.control.outcome_semantics.structural_obstruction",
                "must require a quantified no-go proof",
            )
        if (
            semantics.get("candidate_survives_initial_gates")
            != "review_required_not_proved"
        ):
            _error(
                findings,
                "campaign.control.outcome_semantics.candidate_survives_initial_gates",
                "must not be treated as a proof grade",
            )
    gates = set(
        _string_list(
            control.get("cheap_gate_ids"), "campaign.control.cheap_gate_ids", findings
        )
    )
    if gates != EXPECTED_CHEAP_GATES:
        _error(
            findings,
            "campaign.control.cheap_gate_ids",
            "must match the permanent cheap-gate set",
        )
    if control.get("aggressive_review_trigger") != "candidate_survives_initial_gates":
        _error(
            findings,
            "campaign.control.aggressive_review_trigger",
            "must freeze a concrete surviving candidate before review",
        )
    review_roles = set(
        _string_list(
            control.get("required_review_roles"),
            "campaign.control.required_review_roles",
            findings,
        )
    )
    if review_roles != EXPECTED_REVIEW_ROLES:
        _error(
            findings,
            "campaign.control.required_review_roles",
            "must match the four independent review roles",
        )
    card_fields = set(
        _string_list(
            control.get("research_card_fields"),
            "campaign.control.research_card_fields",
            findings,
        )
    )
    if card_fields != EXPECTED_CARD_FIELDS:
        _error(
            findings,
            "campaign.control.research_card_fields",
            "must match the research-card contract",
        )

    lanes = control.get("lanes")
    if not isinstance(lanes, list) or len(lanes) < 2:
        _error(
            findings, "campaign.control.lanes", "must contain at least two lane objects"
        )
        lanes = []
    lane_ids: list[str] = []
    methods: list[str] = []
    outputs: list[str] = []
    expected_lane_headings: list[str] = []
    coordinator_count = 0
    consumed_mandatory_refs: set[str] = set()
    assigned_prediction_refs: set[str] = set()
    primary_prediction_counts: dict[str, int] = {}
    for index, lane in enumerate(lanes):
        location = f"campaign.control.lanes[{index}]"
        if not isinstance(lane, Mapping):
            _error(findings, location, "must be an object")
            continue
        for key in sorted(set(lane) - LANE_KEYS):
            _error(findings, f"{location}.{key}", "unknown lane key")
        for key in sorted(LANE_KEYS - set(lane)):
            _error(findings, location, f"missing required lane key: {key}")
        lane_id = _require_string(lane, "lane_id", location, findings)
        method = _require_string(lane, "method_class", location, findings)
        output = _require_string(lane, "output_path", location, findings)
        lane_ids.append(lane_id)
        methods.append(method)
        outputs.append(output)
        title = lane.get("title")
        if lane_id and isinstance(title, str) and title.strip():
            expected_lane_headings.append(
                f"### Lane {lane_id.rsplit('.', 1)[-1]}: {title}"
            )
        for key in (
            "title",
            "lane_kind",
            "worker_role",
            "research_question",
            "non_overlap_boundary",
            "novelty_requirement",
            "smallest_discriminator",
            "work_budget",
        ):
            _require_string(lane, key, location, findings)
        for key in ("non_goals", "valuable_failure_outputs", "stop_conditions"):
            _string_list(lane.get(key), f"{location}.{key}", findings)
        consumed, assigned, primary = _validate_lane_research_context(
            lane,
            location=location,
            transfer_roles=transfer_roles,
            prediction_ids=prediction_ids,
            findings=findings,
        )
        consumed_mandatory_refs.update(consumed)
        assigned_prediction_refs.update(assigned)
        for prediction_ref in primary:
            primary_prediction_counts[prediction_ref] = (
                primary_prediction_counts.get(prediction_ref, 0) + 1
            )
        if lane_id == control.get("coordinator_lane_id"):
            coordinator_count += 1
        if output:
            _validate_relative_artifact_path(
                output, artifact_root, f"{location}.output_path", findings
            )
    for values, label in (
        (lane_ids, "lane_id"),
        (methods, "method_class"),
        (outputs, "output_path"),
    ):
        if len(values) != len(set(values)):
            _error(
                findings,
                "campaign.control.lanes",
                f"lane {label} values must be unique",
            )
    if coordinator_count != 1:
        _error(
            findings,
            "campaign.control.coordinator_lane_id",
            "must identify exactly one lane",
        )
    mandatory_transfer_refs = {
        ref
        for ref, role in transfer_roles.items()
        if role in {"mandatory_input", "mandatory_gate"}
    }
    for ref in sorted(mandatory_transfer_refs - consumed_mandatory_refs):
        _error(
            findings,
            "campaign.control.lanes",
            f"mandatory transfer item is not assigned to any lane: {ref}",
        )
    for prediction_ref in sorted(prediction_ids - assigned_prediction_refs):
        _error(
            findings,
            "campaign.control.lanes",
            f"prospective prediction is not assigned to any lane: {prediction_ref}",
        )
    for prediction_ref in sorted(prediction_ids):
        if primary_prediction_counts.get(prediction_ref, 0) != 1:
            _error(
                findings,
                "campaign.control.lanes",
                f"prospective prediction must have exactly one primary discriminator lane: {prediction_ref}",
            )
    for heading in expected_lane_headings:
        if headings.count(heading) != 1:
            _error(
                findings,
                "campaign.headings",
                f"control lane must have exactly one matching portfolio heading: {heading}",
            )
    for heading in (
        "#### Assignment",
        "#### Non-goals",
        "#### Valuable failure output",
        "#### Stop conditions",
    ):
        if headings.count(heading) != len(lanes):
            _error(
                findings,
                "campaign.headings",
                f"portfolio subsection count must equal lane count: {heading}",
            )

    return ValidationResult(
        findings=tuple(findings),
        counts={
            "active_campaigns": 1,
            "campaign_lanes": len(lanes),
            "campaign_revision": revision if isinstance(revision, int) else 0,
            "campaign_transfer_entries": len(transfer_roles),
            "campaign_predictions": len(prediction_ids),
        },
    )


def validate_campaign_file(
    packet_path: Path,
    state_path: Path,
    protocol_path: Path,
    *,
    state_repo_path: str,
    protocol_repo_path: str,
) -> ValidationResult:
    """Load and validate the canonical Markdown campaign slot."""

    try:
        markdown_text = packet_path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        return ValidationResult(
            (
                Finding(
                    "ERROR", str(packet_path), f"unable to load campaign packet: {exc}"
                ),
            ),
            {},
        )
    control, extraction_findings = extract_campaign_control(markdown_text)
    if control is None:
        return ValidationResult(extraction_findings, {})
    try:
        state_bytes = state_path.read_bytes()
        state = loads_strict_json_bytes(state_bytes)
    except (
        FileNotFoundError,
        OSError,
        UnicodeDecodeError,
        ValueError,
        DuplicateKeyError,
        NonFiniteJSONError,
    ) as exc:
        return ValidationResult(
            (
                Finding(
                    "ERROR", str(state_path), f"unable to load canonical state: {exc}"
                ),
            ),
            {},
        )
    if not isinstance(state, Mapping):
        return ValidationResult(
            (Finding("ERROR", str(state_path), "canonical state must be an object"),),
            {},
        )
    state_validation = validate_state(state)
    if not state_validation.ok:
        return ValidationResult(state_validation.findings, {})
    try:
        protocol_bytes = protocol_path.read_bytes()
    except (FileNotFoundError, OSError) as exc:
        return ValidationResult(
            (
                Finding(
                    "ERROR",
                    str(protocol_path),
                    f"unable to load research protocol: {exc}",
                ),
            ),
            {},
        )
    result = validate_campaign(
        control,
        state,
        state_sha256=hashlib.sha256(state_bytes).hexdigest(),
        protocol_sha256=hashlib.sha256(protocol_bytes).hexdigest(),
        markdown_text=markdown_text,
        expected_state_path=state_repo_path,
        expected_protocol_path=protocol_repo_path,
    )
    return ValidationResult(extraction_findings + result.findings, result.counts)
