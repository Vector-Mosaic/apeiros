"""Fixed control vocabulary and parser for the canonical campaign slot."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

from .validator import Finding


CONTROL_FENCE = "```campaign-control"
CAMPAIGN_SCHEMA_VERSION = 4
CAMPAIGN_KIND = "mathematical_research_campaign_slot"
ACTIVE_STATUSES = {"draft", "frozen", "running", "synthesis"}
ALLOWED_STATUSES = ACTIVE_STATUSES | {"idle"}
HASH_BOUND_STATUSES = ACTIVE_STATUSES
EXPECTED_OUTCOME_CLASSES = {
    "candidate_survives_initial_gates",
    "exact_partial_result",
    "structural_obstruction",
    "counterexample",
    "invalid_or_circular",
    "duplicate_or_target_restatement",
    "no_result_within_budget",
}
EXPECTED_EVIDENCE_GRADES = {
    "rigorous_general",
    "rigorous_conditional",
    "exact_finite_only",
    "numerical_diagnostic_only",
    "heuristic_or_conjectural",
}
EXPECTED_CHEAP_GATES = {
    "authority_and_baseline",
    "non_circular_source",
    "both_channels_separate",
    "all_order_scope",
    "counterexample_ledger",
    "strict_target_advancement",
    "analytic_legality",
}
EXPECTED_REVIEW_ROLES = {
    "blind_rederivation",
    "analytic_legality",
    "both_channel_dependency",
    "dedicated_falsification",
}
EXPECTED_TRANSFER_ROLES = {
    "mandatory_input",
    "mandatory_gate",
    "suggestive_only",
    "not_applicable_to_branch",
    "no_inference",
}
EXPECTED_CLOSEOUT_GATE = {
    "candidate_survives_initial_gates": "freeze_and_review",
    "exact_partial_result": "continue_only_with_audited_composition_hook",
    "structural_obstruction": (
        "exclude_only_after_quantified_no_go_for_predefined_mechanism_class"
    ),
    "counterexample": "exclude_only_exact_refuted_scope_after_serial_audit",
    "invalid_or_circular": "leave_statement_unproved_without_route_inference",
    "duplicate_or_target_restatement": "supersede_or_merge_without_route_inference",
    "no_result_within_budget": (
        "no_mathematical_inference_pause_only_with_revival_trigger"
    ),
}
EXPECTED_ROUTE_DISPOSITION_CONTRACT = {
    "allowed_decisions": ["continue", "pause", "exclude", "supersede"],
    "required_fields": [
        "decision",
        "scope",
        "basis",
        "evidence_refs",
        "truth_effect",
        "non_inferences",
        "revival_trigger",
    ],
    "pause_requires_revival_trigger": True,
    "exclusion_requires": (
        "exact_counterexample_valid_proof_of_negation_or_quantified_no_go_for_"
        "predefined_mechanism_class"
    ),
    "invalid_or_circular_truth_effect": "none",
    "duplicate_or_restatement_truth_effect": "none",
    "no_result_truth_effect": "none",
}
RESEARCH_CONTEXT_KEYS = {
    "branch_id",
    "branch_scope",
    "transfer_audit",
    "prospective_predictions",
    "no_prediction_reason",
    "closeout_gate",
    "route_disposition_contract",
}
TRANSFER_ENTRY_KEYS = {"ref", "role", "basis"}
PREDICTION_KEYS = {
    "prediction_id",
    "derived_from_refs",
    "statement",
    "discriminator",
    "confirming_outcome",
    "disconfirming_outcome",
    "inconclusive_outcome",
}
PREDICTION_ROLE_KEYS = {"prediction_ref", "test_role", "basis"}
EXPECTED_PREDICTION_ROLES = {
    "primary_discriminator",
    "confirming_sidecar",
    "disconfirming_sidecar",
    "context_only",
}
EXPECTED_CARD_FIELDS = {
    "result_id",
    "campaign_id",
    "campaign_revision",
    "campaign_packet_sha256",
    "dispatch_commit",
    "lane_id",
    "outcome_class",
    "evidence_grade",
    "exact_statement",
    "domain_and_hypotheses",
    "derivation_or_pinpointed_gap",
    "source_independence_and_circularity_map",
    "counterexample_applicability_matrix",
    "b0_effect",
    "b1_effect",
    "proof_boundary",
    "composition_hooks",
    "smallest_next_falsifier",
    "artifacts_and_reproduction",
    "recommended_disposition",
    "transfer_audit_compliance",
    "prediction_result",
    "knowledge_delta",
    "recommended_exact_scope",
    "recommended_non_inferences",
    "recommended_revival_trigger",
}
ACTIVE_REQUIRED_HEADINGS = (
    "# RH Active Research Campaign",
    "## Authority and relationships",
    "## Campaign control",
    "## Campaign objective",
    "## Frozen mathematical baseline",
    "## Permanent guardrails",
    "## Research posture",
    "## Research portfolio",
    "## Worker contract",
    "## Required research card",
    "## Cheap initial gates",
    "## Aggressive review trigger",
    "## Serial synthesis and promotion",
    "## Completion and revision rules",
)
IDLE_REQUIRED_HEADINGS = (
    "# RH Active Research Campaign",
    "## Authority and relationships",
    "## Campaign slot control",
    "## Idle boundary",
)
COMMON_TOP_LEVEL_KEYS = {
    "campaign_schema_version",
    "kind",
    "campaign_status",
    "project_ref",
    "canonical_state_path",
    "first_dependency_gap_ref",
    "immediate_target_ref",
    "protocol_path",
    "status_path",
}
IDLE_TOP_LEVEL_KEYS = COMMON_TOP_LEVEL_KEYS | {
    "idle_reason",
    "activation_rule",
}
ACTIVE_TOP_LEVEL_KEYS = COMMON_TOP_LEVEL_KEYS | {
    "campaign_id",
    "campaign_revision",
    "campaign_wave",
    "baseline_state_sha256",
    "baseline_protocol_sha256",
    "baseline_state_commit",
    "required_obligation_refs",
    "supporting_claim_refs",
    "required_counterexample_refs",
    "prohibited_inputs",
    "allowed_inputs",
    "artifact_root",
    "worker_write_scope",
    "promotion_authority",
    "coordinator_lane_id",
    "outcome_classes",
    "evidence_grades",
    "outcome_semantics",
    "cheap_gate_ids",
    "aggressive_review_trigger",
    "required_review_roles",
    "research_card_fields",
    "research_posture",
    "construction_program",
    "research_context",
    "lanes",
}
CONSTRUCTION_PROGRAM_KEYS = {
    "conditional_architecture",
    "target_ref",
    "composition_derivation",
    "noncircularity_basis",
    "verified_anchor_refs",
    "entry_audit_refs",
    "lemma_ladder",
    "current_milestone_id",
}
LEMMA_LADDER_KEYS = {
    "lemma_id",
    "statement",
    "status",
    "depends_on",
    "not_target_equivalent_basis",
    "discriminator",
    "completion_evidence",
}
LANE_KEYS = {
    "lane_id",
    "lane_kind",
    "title",
    "method_class",
    "worker_role",
    "research_question",
    "non_overlap_boundary",
    "novelty_requirement",
    "smallest_discriminator",
    "non_goals",
    "valuable_failure_outputs",
    "stop_conditions",
    "work_budget",
    "output_path",
    "required_input_refs",
    "suggestive_input_refs",
    "prediction_role",
}
FORBIDDEN_PROOF_KEYS = {
    "claims",
    "dag",
    "proof_status",
    "audit_verdict",
    "rh_chain_status",
    "verdict",
    "claim_status",
    "canonical_verdict",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
CANONICAL_STATUS_PATH = "docs/systems/mathematical_research/Status.md"


class DuplicateKeyError(ValueError):
    """Raised when JSON would otherwise silently overwrite a key."""


def error(findings: list[Finding], location: str, message: str) -> None:
    findings.append(Finding("ERROR", location, message))


def unique_json_object(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise DuplicateKeyError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def forbidden_key_locations(value: Any, path: str = "campaign.control") -> list[str]:
    locations: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            child_path = f"{path}.{key}"
            if key in FORBIDDEN_PROOF_KEYS:
                locations.append(child_path)
            locations.extend(forbidden_key_locations(item, child_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            locations.extend(forbidden_key_locations(item, f"{path}[{index}]"))
    return locations


def outside_fence_headings(text: str) -> list[str]:
    headings: list[str] = []
    in_fence = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and line.startswith("#"):
            headings.append(line)
    return headings


def extract_campaign_control(
    text: str,
) -> tuple[Mapping[str, Any] | None, tuple[Finding, ...]]:
    """Extract exactly one duplicate-key-safe campaign control object."""

    findings: list[Finding] = []
    lines = text.splitlines()
    starts = [
        index for index, line in enumerate(lines) if line.strip() == CONTROL_FENCE
    ]
    if len(starts) != 1:
        error(
            findings,
            "campaign.control",
            "must contain exactly one campaign-control fence",
        )
        return None, tuple(findings)
    start = starts[0]
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if lines[index].strip() == "```"
        ),
        None,
    )
    if end is None:
        error(findings, "campaign.control", "campaign-control fence is not closed")
        return None, tuple(findings)
    raw_json = "\n".join(lines[start + 1 : end])
    try:
        value = json.loads(raw_json, object_pairs_hook=unique_json_object)
    except (json.JSONDecodeError, DuplicateKeyError) as exc:
        error(
            findings,
            "campaign.control",
            f"unable to parse campaign control JSON: {exc}",
        )
        return None, tuple(findings)
    if not isinstance(value, Mapping):
        error(
            findings,
            "campaign.control",
            "top-level campaign control must be an object",
        )
        return None, tuple(findings)
    return value, tuple(findings)
