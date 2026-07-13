"""Campaign Contract v2 discovery-context validation helpers.

These checks are part of the existing campaign validator. They establish
structural coherence only and never judge mathematical applicability or mutate
canonical research state.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from .campaign_contract import (
    DISCOVERY_CONTEXT_KEYS,
    EXPECTED_CLOSEOUT_GATE,
    EXPECTED_PREDICTION_ROLES,
    EXPECTED_TRANSFER_ROLES,
    PREDICTION_KEYS,
    PREDICTION_ROLE_KEYS,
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


def validate_discovery_context(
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

    location = "campaign.control.discovery_context"
    if not isinstance(value, Mapping):
        _error(findings, location, "must be an object")
        return {}, set()
    _exact_keys(value, DISCOVERY_CONTEXT_KEYS, location, findings)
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
    return transfer_roles, prediction_ids


def validate_lane_discovery_context(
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
