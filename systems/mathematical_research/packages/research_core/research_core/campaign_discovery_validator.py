"""Campaign Contract v4 active-variant research-context validation helpers.

These checks are part of the existing campaign validator. They establish
structural coherence only and never judge mathematical applicability or mutate
canonical research state.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from .campaign_contract import (
    CONSTRUCTION_PROGRAM_KEYS,
    EXPECTED_CLOSEOUT_GATE,
    EXPECTED_PREDICTION_ROLES,
    EXPECTED_ROUTE_DISPOSITION_CONTRACT,
    EXPECTED_TRANSFER_ROLES,
    LEMMA_LADDER_KEYS,
    PREDICTION_KEYS,
    PREDICTION_ROLE_KEYS,
    RESEARCH_CONTEXT_KEYS,
    TRANSFER_ENTRY_KEYS,
    error as _error,
)
from .validator import Finding


def string_list(value: Any, location: str, findings: list[Finding]) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        _error(findings, location, "must be an array of non-empty strings")
        return []
    if len(value) != len(set(value)):
        _error(findings, location, "must not contain duplicate values")
    return list(value)


def require_string(
    record: Mapping[str, Any], key: str, location: str, findings: list[Finding]
) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        _error(findings, f"{location}.{key}", "must be a non-empty string")
        return ""
    return value


def _exact_keys(
    record: Mapping[str, Any],
    expected: set[str],
    location: str,
    findings: list[Finding],
) -> None:
    for key in sorted(set(record) - expected):
        _error(findings, f"{location}.{key}", "unknown key")
    for key in sorted(expected - set(record)):
        _error(findings, location, f"missing required key: {key}")


def validate_research_context(
    value: Any,
    *,
    all_refs: set[str],
    claim_records: Mapping[str, Mapping[str, Any]],
    active_counterexample_refs: set[str],
    supporting_refs: list[str],
    counterexample_refs: list[str],
    campaign_id: str,
    findings: list[Finding],
) -> tuple[dict[str, str], set[str]]:
    """Validate campaign-owned evidence routing without granting proof authority."""

    location = "campaign.control.research_context"
    if not isinstance(value, Mapping):
        _error(findings, location, "must be an object")
        return {}, set()
    _exact_keys(value, RESEARCH_CONTEXT_KEYS, location, findings)
    branch_id = require_string(value, "branch_id", location, findings)
    if branch_id and not re.fullmatch(
        r"branch\.[a-z0-9_]+(?:\.[a-z0-9_]+)*", branch_id
    ):
        _error(
            findings,
            f"{location}.branch_id",
            "must be a stable semantic id using branch.<lowercase_segments>",
        )
    require_string(value, "branch_scope", location, findings)
    for ref in supporting_refs:
        if ref not in claim_records:
            _error(
                findings,
                "campaign.control.supporting_claim_refs",
                f"every value must be a canonical claim id: {ref}",
            )

    transfer = value.get("transfer_audit")
    if not isinstance(transfer, list):
        _error(findings, f"{location}.transfer_audit", "must be an array")
        transfer = []
    transfer_roles: dict[str, str] = {}
    for index, entry in enumerate(transfer):
        entry_location = f"{location}.transfer_audit[{index}]"
        if not isinstance(entry, Mapping):
            _error(findings, entry_location, "must be an object")
            continue
        _exact_keys(entry, TRANSFER_ENTRY_KEYS, entry_location, findings)
        ref = require_string(entry, "ref", entry_location, findings)
        role = require_string(entry, "role", entry_location, findings)
        require_string(entry, "basis", entry_location, findings)
        if role and role not in EXPECTED_TRANSFER_ROLES:
            _error(findings, f"{entry_location}.role", "unsupported transfer role")
        claim = claim_records.get(ref)
        if claim is not None and role in {"mandatory_input", "mandatory_gate"}:
            eligible = (
                claim.get("status") == "active"
                and claim.get("audit_verdict")
                in {"verified", "verified_with_conditions"}
                and claim.get("rh_chain_status") == "usable"
            )
            if not eligible:
                _error(
                    findings,
                    f"{entry_location}.role",
                    "mandatory claim transfer requires an active, audited, usable canonical claim",
                )
        if ref in active_counterexample_refs and role in {
            "mandatory_input",
            "no_inference",
        }:
            _error(
                findings,
                f"{entry_location}.role",
                "an active counterexample cannot be a positive input or no-inference item",
            )
        if ref:
            if ref in transfer_roles:
                _error(
                    findings,
                    f"{entry_location}.ref",
                    "canonical reference must be classified exactly once",
                )
            else:
                transfer_roles[ref] = role
    expected_transfer_refs = set(supporting_refs) | set(counterexample_refs)
    for ref in sorted(expected_transfer_refs - set(transfer_roles)):
        _error(
            findings,
            f"{location}.transfer_audit",
            f"missing selected campaign reference: {ref}",
        )
    for ref in sorted(set(transfer_roles) - expected_transfer_refs):
        message = (
            "unresolved canonical reference"
            if ref not in all_refs
            else "reference is not selected by this campaign"
        )
        _error(findings, f"{location}.transfer_audit", f"{message}: {ref}")

    predictions = value.get("prospective_predictions")
    if not isinstance(predictions, list):
        _error(findings, f"{location}.prospective_predictions", "must be an array")
        predictions = []
    prediction_ids: set[str] = set()
    for index, prediction in enumerate(predictions):
        prediction_location = f"{location}.prospective_predictions[{index}]"
        if not isinstance(prediction, Mapping):
            _error(findings, prediction_location, "must be an object")
            continue
        _exact_keys(prediction, PREDICTION_KEYS, prediction_location, findings)
        prediction_id = require_string(
            prediction, "prediction_id", prediction_location, findings
        )
        if prediction_id in prediction_ids:
            _error(
                findings,
                f"{prediction_location}.prediction_id",
                "prediction ids must be unique",
            )
        elif prediction_id:
            prediction_ids.add(prediction_id)
            prediction_pattern = (
                rf"prediction\.{re.escape(campaign_id)}\."
                r"[a-z0-9_]+(?:\.[a-z0-9_]+)*"
            )
            if not re.fullmatch(prediction_pattern, prediction_id):
                _error(
                    findings,
                    f"{prediction_location}.prediction_id",
                    "must be a campaign-local semantic id beneath prediction.<campaign_id>.",
                )
        derived_refs = string_list(
            prediction.get("derived_from_refs"),
            f"{prediction_location}.derived_from_refs",
            findings,
        )
        if not derived_refs:
            _error(
                findings,
                f"{prediction_location}.derived_from_refs",
                "must contain at least one canonical reference",
            )
        for ref in derived_refs:
            if ref not in all_refs:
                _error(
                    findings,
                    f"{prediction_location}.derived_from_refs",
                    f"unresolved canonical reference: {ref}",
                )
            elif transfer_roles.get(ref) in {
                None,
                "not_applicable_to_branch",
                "no_inference",
            }:
                _error(
                    findings,
                    f"{prediction_location}.derived_from_refs",
                    f"reference is not an applicable transferred input: {ref}",
                )
        for key in ("statement", "discriminator"):
            require_string(prediction, key, prediction_location, findings)
        confirming_outcome = require_string(
            prediction, "confirming_outcome", prediction_location, findings
        ).strip()
        disconfirming_outcome = require_string(
            prediction, "disconfirming_outcome", prediction_location, findings
        ).strip()
        if prediction.get("inconclusive_outcome") != "no_mathematical_inference":
            _error(
                findings,
                f"{prediction_location}.inconclusive_outcome",
                "must equal no_mathematical_inference",
            )
        if confirming_outcome == disconfirming_outcome:
            _error(
                findings,
                prediction_location,
                "confirming and disconfirming outcomes must differ",
            )
        if "no_mathematical_inference" in {
            confirming_outcome,
            disconfirming_outcome,
        }:
            _error(
                findings,
                prediction_location,
                "confirming and disconfirming outcomes must be mathematically decisive",
            )

    no_prediction_reason = value.get("no_prediction_reason")
    if predictions:
        if no_prediction_reason is not None:
            _error(
                findings,
                f"{location}.no_prediction_reason",
                "must be null when prospective predictions are present",
            )
    elif not isinstance(no_prediction_reason, str) or not no_prediction_reason.strip():
        _error(
            findings,
            f"{location}.no_prediction_reason",
            "must explain why this campaign has no prospective prediction",
        )

    closeout_gate = value.get("closeout_gate")
    if (
        not isinstance(closeout_gate, Mapping)
        or dict(closeout_gate) != EXPECTED_CLOSEOUT_GATE
    ):
        _error(
            findings,
            f"{location}.closeout_gate",
            "must match the complete campaign outcome-to-route decision table",
        )
    route_contract = value.get("route_disposition_contract")
    if (
        not isinstance(route_contract, Mapping)
        or dict(route_contract) != EXPECTED_ROUTE_DISPOSITION_CONTRACT
    ):
        _error(
            findings,
            f"{location}.route_disposition_contract",
            "must match the complete non-refuting route-disposition contract",
        )
    return transfer_roles, prediction_ids


def validate_lane_research_context(
    lane: Mapping[str, Any],
    *,
    location: str,
    transfer_roles: Mapping[str, str],
    prediction_ids: set[str],
    findings: list[Finding],
) -> tuple[set[str], set[str], set[str]]:
    """Validate one lane's role-compatible inputs and prediction assignment."""

    consumed_mandatory_refs: set[str] = set()
    assigned_prediction_refs: set[str] = set()
    primary_prediction_refs: set[str] = set()
    required_input_refs = string_list(
        lane.get("required_input_refs"),
        f"{location}.required_input_refs",
        findings,
    )
    suggestive_input_refs = string_list(
        lane.get("suggestive_input_refs"),
        f"{location}.suggestive_input_refs",
        findings,
    )
    for ref in required_input_refs:
        if transfer_roles.get(ref) not in {"mandatory_input", "mandatory_gate"}:
            _error(
                findings,
                f"{location}.required_input_refs",
                f"reference is not a mandatory transfer item: {ref}",
            )
        else:
            consumed_mandatory_refs.add(ref)
    for ref in suggestive_input_refs:
        if transfer_roles.get(ref) != "suggestive_only":
            _error(
                findings,
                f"{location}.suggestive_input_refs",
                f"reference is not a suggestive-only transfer item: {ref}",
            )
    for ref in sorted(set(required_input_refs) & set(suggestive_input_refs)):
        _error(
            findings,
            location,
            f"reference cannot be both required and suggestive: {ref}",
        )

    prediction_role = lane.get("prediction_role")
    prediction_location = f"{location}.prediction_role"
    if not prediction_ids:
        if prediction_role is not None:
            _error(
                findings,
                prediction_location,
                "must be null when the campaign has no prediction",
            )
    elif not isinstance(prediction_role, Mapping):
        _error(
            findings,
            prediction_location,
            "must be an object when the campaign has a prediction",
        )
    else:
        _exact_keys(
            prediction_role,
            PREDICTION_ROLE_KEYS,
            prediction_location,
            findings,
        )
        prediction_ref = require_string(
            prediction_role, "prediction_ref", prediction_location, findings
        )
        test_role = require_string(
            prediction_role, "test_role", prediction_location, findings
        )
        require_string(prediction_role, "basis", prediction_location, findings)
        if prediction_ref not in prediction_ids:
            _error(
                findings,
                f"{prediction_location}.prediction_ref",
                "must reference a campaign prospective prediction",
            )
        else:
            assigned_prediction_refs.add(prediction_ref)
            if test_role == "primary_discriminator":
                primary_prediction_refs.add(prediction_ref)
        if test_role not in EXPECTED_PREDICTION_ROLES:
            _error(
                findings,
                f"{prediction_location}.test_role",
                "unsupported prediction test role",
            )
    return (
        consumed_mandatory_refs,
        assigned_prediction_refs,
        primary_prediction_refs,
    )


def validate_construction_program(
    value: Any,
    *,
    all_refs: set[str],
    claim_records: Mapping[str, Mapping[str, Any]],
    counterexample_records: Mapping[str, Mapping[str, Any]],
    receipt_refs: set[str],
    selected_supporting_refs: set[str],
    transfer_roles: Mapping[str, str],
    expected_target_ref: str,
    findings: list[Finding],
) -> None:
    """Validate a finite audited construction ladder without judging its math."""

    location = "campaign.control.construction_program"
    if not isinstance(value, Mapping):
        _error(findings, location, "must be an object in construction posture")
        return
    _exact_keys(value, CONSTRUCTION_PROGRAM_KEYS, location, findings)
    for key in (
        "conditional_architecture",
        "target_ref",
        "composition_derivation",
        "noncircularity_basis",
        "current_milestone_id",
    ):
        require_string(value, key, location, findings)

    target_ref = value.get("target_ref")
    if isinstance(target_ref, str) and target_ref not in all_refs:
        _error(
            findings,
            f"{location}.target_ref",
            f"unresolved canonical reference: {target_ref}",
        )
    if isinstance(target_ref, str) and target_ref != expected_target_ref:
        _error(
            findings,
            f"{location}.target_ref",
            "must equal the campaign immediate_target_ref",
        )

    anchor_refs = string_list(
        value.get("verified_anchor_refs"),
        f"{location}.verified_anchor_refs",
        findings,
    )
    if not anchor_refs:
        _error(
            findings,
            f"{location}.verified_anchor_refs",
            "must contain at least one audited canonical claim",
        )
    for ref in anchor_refs:
        claim = claim_records.get(ref)
        if claim is None:
            _error(
                findings,
                f"{location}.verified_anchor_refs",
                f"every anchor must be a canonical claim id: {ref}",
            )
            continue
        eligible = (
            claim.get("status") == "active"
            and claim.get("audit_verdict")
            in {"verified", "verified_with_conditions"}
            and claim.get("rh_chain_status") == "usable"
        )
        if not eligible:
            _error(
                findings,
                f"{location}.verified_anchor_refs",
                "anchors must be active, audited, usable canonical claims",
            )
        if ref not in selected_supporting_refs:
            _error(
                findings,
                f"{location}.verified_anchor_refs",
                f"anchor is not selected in supporting_claim_refs: {ref}",
            )
        if transfer_roles.get(ref) != "mandatory_input":
            _error(
                findings,
                f"{location}.verified_anchor_refs",
                f"anchor must be classified mandatory_input: {ref}",
            )

    entry_refs = string_list(
        value.get("entry_audit_refs"),
        f"{location}.entry_audit_refs",
        findings,
    )
    if not entry_refs:
        _error(
            findings,
            f"{location}.entry_audit_refs",
            "must contain at least one canonical audit receipt",
        )
    for ref in entry_refs:
        if ref not in receipt_refs:
            _error(
                findings,
                f"{location}.entry_audit_refs",
                f"every entry audit must be a canonical audit receipt id: {ref}",
            )

    ladder = value.get("lemma_ladder")
    if not isinstance(ladder, list) or not ladder:
        _error(
            findings,
            f"{location}.lemma_ladder",
            "must be a non-empty finite lemma ladder",
        )
        return

    seen_ids: set[str] = set()
    current_ids: list[str] = []
    verified_count = 0
    eligible_completion_refs = {
        ref
        for ref, claim in claim_records.items()
        if claim.get("status") == "active"
        and claim.get("audit_verdict")
        in {"verified", "verified_with_conditions"}
        and claim.get("rh_chain_status") in {"usable", "conditional_only"}
    } | {
        ref
        for ref, counterexample in counterexample_records.items()
        if counterexample.get("status") == "active"
        and counterexample.get("audit_verdict")
        in {"verified", "verified_with_conditions"}
        and counterexample.get("record_kind")
        in {"exact_counterexample", "mechanism_exclusion"}
        and counterexample.get("route_effect") == "exclude_within_scope"
    }
    for index, item in enumerate(ladder):
        item_location = f"{location}.lemma_ladder[{index}]"
        if not isinstance(item, Mapping):
            _error(findings, item_location, "must be an object")
            continue
        _exact_keys(item, LEMMA_LADDER_KEYS, item_location, findings)
        lemma_id = require_string(item, "lemma_id", item_location, findings)
        for key in (
            "statement",
            "not_target_equivalent_basis",
            "discriminator",
        ):
            require_string(item, key, item_location, findings)
        if lemma_id in seen_ids:
            _error(
                findings,
                f"{item_location}.lemma_id",
                "lemma ids must be unique",
            )
        depends_on = string_list(
            item.get("depends_on"), f"{item_location}.depends_on", findings
        )
        for dependency in depends_on:
            if dependency not in seen_ids:
                _error(
                    findings,
                    f"{item_location}.depends_on",
                    "dependencies must reference earlier ladder items only: "
                    f"{dependency}",
                )
        status = item.get("status")
        if status not in {"verified", "current", "planned"}:
            _error(
                findings,
                f"{item_location}.status",
                "must be verified, current, or planned",
            )
        elif status == "verified":
            verified_count += 1
        elif status == "current" and lemma_id:
            current_ids.append(lemma_id)
        evidence = string_list(
            item.get("completion_evidence"),
            f"{item_location}.completion_evidence",
            findings,
        )
        if status == "verified" and not evidence:
            _error(
                findings,
                f"{item_location}.completion_evidence",
                "verified ladder items require canonical completion evidence",
            )
        if status == "verified" and not set(evidence) & eligible_completion_refs:
            _error(
                findings,
                f"{item_location}.completion_evidence",
                "verified ladder items require an active audited mathematical result",
            )
        for ref in evidence:
            if ref not in all_refs:
                _error(
                    findings,
                    f"{item_location}.completion_evidence",
                    f"unresolved canonical reference: {ref}",
                )
        if lemma_id:
            seen_ids.add(lemma_id)

    if verified_count == 0:
        _error(
            findings,
            f"{location}.lemma_ladder",
            "construction posture requires at least one audited verified ladder item",
        )
    if len(current_ids) != 1:
        _error(
            findings,
            f"{location}.lemma_ladder",
            "must contain exactly one current ladder item",
        )
    current_milestone = value.get("current_milestone_id")
    if len(current_ids) == 1 and current_milestone != current_ids[0]:
        _error(
            findings,
            f"{location}.current_milestone_id",
            "must match the sole current ladder item",
        )
