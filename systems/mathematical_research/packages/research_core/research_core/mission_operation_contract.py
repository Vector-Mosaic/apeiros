"""Canonical compact contract for the RH Mission semantic console.

The nine operations below are the only executive-facing Mission capabilities.
Model and CLI surfaces project this owner; they may omit
operations but cannot redefine a branch.  Requests carry mathematical meaning
only.  MissionInterface injects all identity, authority, state, clock, byte,
storage, lease, and resource facts before composing domain owners.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from .json_support import loads_strict_json_object
from .research_model import deep_freeze, deep_thaw
from .validator import _schema_violations


MISSION_OPERATION_CONTRACT_SCHEMA_VERSION = (
    "mathematical_research.mission_operation_contract.v1"
)
MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_semantic_request.v1"
)
MISSION_SEMANTIC_RESULT_SCHEMA_VERSION = (
    "mathematical_research.mission_semantic_result.v1"
)
MISSION_MODEL_PROJECTION_SCHEMA_VERSION = (
    "mathematical_research.mission_model_projection.v2"
)
MISSION_MODEL_USAGE_SCHEMA_VERSION = "mathematical_research.mission_model_usage.v1"
MISSION_CLI_PROJECTION_SCHEMA_VERSION = (
    "mathematical_research.mission_cli_projection.v1"
)

MISSION_INTERFACE_EXECUTE_METHOD = "execute_semantic_operation"
MISSION_INTERFACE_PREVIEW_METHOD = "preview_semantic_operation"

ORIENT = "orient"
RETRIEVE = "retrieve"
RECORD_CONTEXT = "record_context"
INTERPRET_MATERIAL = "interpret_material"
RECORD_CANDIDATE = "record_candidate"
RECORD_BRANCH = "record_branch"
SYNTHESIZE = "synthesize"
RECORD_STRATEGY = "record_strategy"
CHECKPOINT = "checkpoint"
MISSION_OPERATION_ORDER = (
    ORIENT,
    RETRIEVE,
    RECORD_CONTEXT,
    INTERPRET_MATERIAL,
    RECORD_CANDIDATE,
    RECORD_BRANCH,
    SYNTHESIZE,
    RECORD_STRATEGY,
    CHECKPOINT,
)
MISSION_MODEL_USAGE_OPERATION = "usage"


class MissionOperationContractError(ValueError):
    """Closed contract failure with one stable property-local code."""

    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


def _text() -> dict[str, Any]:
    return {"type": "string", "minLength": 1}


def _array(
    item: Mapping[str, Any],
    *,
    nonempty: bool = False,
    minimum: int | None = None,
) -> dict[str, Any]:
    return {
        "type": "array",
        "items": deep_thaw(item),
        "minItems": minimum if minimum is not None else (1 if nonempty else 0),
        "uniqueItems": True,
    }


def _closed(
    properties: Mapping[str, Mapping[str, Any]],
    required: Sequence[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {key: deep_thaw(value) for key, value in properties.items()},
        "required": list(properties if required is None else required),
    }


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _nullable(schema: Mapping[str, Any]) -> dict[str, Any]:
    return {"oneOf": [deep_thaw(schema), {"type": "null"}]}


_TEXT = _text()
_TEXTS = _array(_TEXT)
_REF = _closed({"id": _TEXT, "why": _TEXT})
_DEPENDENCY = _closed(
    {"id": _TEXT, "change_that_matters": _TEXT, "dependent_judgment": _TEXT}
)
_INDEPENDENCE = _closed(
    {"purpose": _TEXT, "temporarily_withheld": _TEXTS, "collision_condition": _TEXT}
)
_EXISTING_CAPTURE_SCOPE = _closed(
    {
        "captured_material_id": _TEXT,
        "artifact_ordinal": {"type": "integer", "minimum": 0},
        "exact_scope": _TEXT,
        "coverage": _enum("partial_artifact", "complete_artifact"),
    }
)
_ADOPTED_ROOT_CAPTURE_SCOPE = _closed(
    {
        "adopted_root_material": _closed(
            {
                "channel": _TEXT,
                "content": _TEXT,
            }
        ),
        "exact_scope": _TEXT,
        "coverage": _enum("partial_artifact", "complete_artifact"),
    }
)
_CAPTURE_SCOPE = {
    "oneOf": [
        _EXISTING_CAPTURE_SCOPE,
        _ADOPTED_ROOT_CAPTURE_SCOPE,
    ]
}
_CAPTURE_ANNOTATION_INPUT = _closed(
    {
        "judgment": {"const": "reviewed_no_current_semantic_delta"},
        "annotation_id": _TEXT,
        "captured_material_id": _TEXT,
        "artifact_ordinal": {"type": "integer", "minimum": 0},
        "exact_scope": _TEXT,
        "coverage": {"const": "complete_artifact"},
        "lifecycle": _enum("active", "removed"),
    }
)
_SELECTOR = _closed(
    {
        "id": _TEXT,
        "role": _TEXT,
        "revision": {"type": "integer", "minimum": 1},
    },
    required=("id", "role"),
)
_CANDIDATE_STANDING = _closed(
    {
        "status": _enum("open", "withdrawn", "failed", "refuted_at_scope"),
        "basis": _TEXT,
        "scope": _TEXT,
    },
    required=("status", "basis"),
)
_ARGUMENT_AUTHORITY = _closed(
    {
        "class": _enum(
            "candidate_only",
            "evidence_interpretation",
            "canonical_mathematics",
            "formal_verification",
        ),
        "refs": _array(_SELECTOR),
    },
    required=("class",),
)
_ARGUMENT_EDGE = _closed(
    {
        "edge_id": _TEXT,
        "edge_kind": _enum("argument", "composition"),
        "premises": _array(_TEXT, nonempty=True),
        "conclusion": _TEXT,
        "authority": _ARGUMENT_AUTHORITY,
    }
)
_CANDIDATE_GENEALOGY = _closed(
    {
        "relation": _enum(
            "successor_of",
            "alternative_to",
            "recombines",
            "split_from",
            "repair_of",
            "derived_from",
        ),
        "candidate": _SELECTOR,
    }
)
_CANDIDATE_INPUT = _closed(
    {
        "candidate_id": _TEXT,
        "predecessor": _SELECTOR,
        "proposal_kind": _enum(
            "mathematical_statement",
            "lemma",
            "mechanism",
            "construction",
            "proof_architecture",
        ),
        "exact_statement": _TEXT,
        "standing": _CANDIDATE_STANDING,
        "mechanism": _TEXT,
        "scope_and_reach": _TEXT,
        "objects": _TEXTS,
        "hypotheses": _TEXTS,
        "domain": _TEXT,
        "quantifiers": _TEXTS,
        "normalization": _TEXTS,
        "argument_edges": _array(_ARGUMENT_EDGE),
        "supporting_refs": _array(_SELECTOR),
        "obligations": _TEXTS,
        "gaps": _TEXTS,
        "objections": _TEXTS,
        "circularity_risks": _TEXTS,
        "falsifiers": _TEXTS,
        "discriminators": _TEXTS,
        "limitations": _TEXTS,
        "non_inferences": _TEXTS,
        "genealogy": _array(_CANDIDATE_GENEALOGY),
    },
    required=("candidate_id", "proposal_kind", "exact_statement", "standing"),
)
_BRANCH_RELATION = _closed(
    {
        "relationship": _enum(
            "split_from", "successor_of", "supersedes", "merge_of"
        ),
        "branch": _SELECTOR,
    }
)
_BRANCH_FAILURE = _closed(
    {"scope": _TEXT, "finding": _TEXT, "owner_refs": _array(_SELECTOR)},
    required=("scope", "finding"),
)
_BRANCH_NON_EXCLUSION = _closed(
    {"scope": _TEXT, "statement": _TEXT, "owner_refs": _array(_SELECTOR)},
    required=("scope", "statement"),
)
_BRANCH_RESIDUE = _closed(
    {"residue": _TEXT, "owner_refs": _array(_SELECTOR)},
    required=("residue",),
)
_BRANCH_INTERFACE = _closed(
    {"interface": _TEXT, "owner_refs": _array(_SELECTOR)},
    required=("interface",),
)
_BRANCH_REVIVAL = _closed(
    {"condition": _TEXT, "owner_refs": _array(_SELECTOR)},
    required=("condition",),
)
_BRANCH_INPUT = _closed(
    {
        "branch_id": _TEXT,
        "question": _TEXT,
        "leverage_fingerprint": _TEXT,
        "target_hook": _TEXT,
        "genealogy": _array(_BRANCH_RELATION),
        "scoped_failures": _array(_BRANCH_FAILURE),
        "non_exclusions": _array(_BRANCH_NON_EXCLUSION),
        "retained_residue": _array(_BRANCH_RESIDUE),
        "composition_interfaces": _array(_BRANCH_INTERFACE),
        "recombination_interfaces": _array(_BRANCH_INTERFACE),
        "revival_conditions": _array(_BRANCH_REVIVAL),
        "nonclaims": _TEXTS,
        "owner_refs": _array(_SELECTOR),
    },
    required=("branch_id", "question", "leverage_fingerprint", "target_hook"),
)
_CAUSAL_INPUT = _closed(
    {
        "source": _SELECTOR,
        "decision_consequence": _TEXT,
    },
    required=("source", "decision_consequence"),
)
_SERIOUS_ALTERNATIVE = _closed(
    {
        "relationship": _enum("alternative", "complement"),
        "opportunity": _SELECTOR,
        "qualitative_opportunity_cost": _TEXT,
    },
    required=(
        "relationship",
        "opportunity",
        "qualitative_opportunity_cost",
    ),
)
_FORMAL_REQUEST = _closed(
    {
        "purpose": _enum("targeted_falsification", "targeted_verification"),
        "context": _SELECTOR,
    }
)
_SELECTED_BET = _closed(
    {
        "bet": _TEXT,
        "discriminator": _TEXT,
        "owner_refs": _array(_SELECTOR),
        "formal_request": _FORMAL_REQUEST,
    },
    required=("bet", "discriminator"),
)
_BRANCH_ATTENTION = _closed(
    {
        "branch": _SELECTOR,
        "attention": _enum("active", "available", "dormant", "superseded"),
        "consequence": _TEXT,
    }
)
_CONTEXT_TREATMENT = _closed({"context": _SELECTOR, "treatment": _TEXT})
_CREATIVITY_TREATMENT = _closed(
    {
        "treatment": _TEXT,
        "decision_consequence": _TEXT,
        "owner_refs": _array(_SELECTOR),
    },
    required=("treatment", "decision_consequence"),
)
_STRATEGY_CONDITION = _closed(
    {"condition": _TEXT, "owner_refs": _array(_SELECTOR)},
    required=("condition",),
)
_STRATEGY_INPUT = _closed(
    {
        "mission_continuation": {
            "type": "string",
            "enum": ["continue", "pause", "closeout"],
        },
        "integrated_comparison": _TEXT,
        "causal_inputs": _array(_CAUSAL_INPUT),
        "serious_opportunities": _array(_SERIOUS_ALTERNATIVE),
        "selected_bets": _array(_SELECTED_BET),
        "attention_actions": _array(_BRANCH_ATTENTION),
        "context_treatment": _array(_CONTEXT_TREATMENT),
        "creativity_treatment": _array(_CREATIVITY_TREATMENT),
        "reconsideration_conditions": _array(
            _STRATEGY_CONDITION, nonempty=True
        ),
        "reversal_conditions": _array(_STRATEGY_CONDITION),
        "revival_conditions": _array(_STRATEGY_CONDITION),
        "owner_refs": _array(_SELECTOR),
    },
    required=(
        "mission_continuation",
        "integrated_comparison",
        "reconsideration_conditions",
    ),
)
_SYNTHESIS_INPUT = _closed(
    {
        "id": _TEXT,
        "role": _TEXT,
        "revision": {"type": "integer", "minimum": 1},
    },
    required=("id", "role"),
)
_EVIDENCE_CONSEQUENCE = _closed(
    {
        "kind": {"const": "evidence"},
        "evidence_id": _TEXT,
        "statement": _TEXT,
        "scope": _TEXT,
        "strength": _TEXT,
        "semantic_role": _TEXT,
        "limitations": _TEXTS,
        "non_inferences": _array(_TEXT, nonempty=True),
        "decision_consequence": _TEXT,
    },
    required=(
        "kind",
        "evidence_id",
        "statement",
        "scope",
        "strength",
        "semantic_role",
        "non_inferences",
    ),
)
_CANDIDATE_CONSEQUENCE = _closed(
    {"kind": {"const": "candidate"}, "candidate": _CANDIDATE_INPUT}
)
_SYNTHESIS_CONSEQUENCE = {
    "oneOf": [deep_thaw(_EVIDENCE_CONSEQUENCE), deep_thaw(_CANDIDATE_CONSEQUENCE)]
}
_INPUT_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    ORIENT: _closed({}),
    RETRIEVE: {
        "oneOf": [
            _closed(
                {"mode": {"const": "search"}, "purpose": _TEXT, "query": _TEXT}
            ),
            _closed(
                {
                    "mode": {"const": "read"},
                    "purpose": _TEXT,
                    "ids": _array(_TEXT, nonempty=True),
                }
            ),
        ]
    },
    RECORD_CONTEXT: _closed(
        {
            "context_id": _TEXT,
            "subject": _TEXT,
            "question": _TEXT,
            "material": _array(_REF, nonempty=True),
            "known_omissions": _TEXTS,
            "restricted_uses": _TEXTS,
            "restrictions": _TEXTS,
            "dependencies": _array(_DEPENDENCY),
            "independence": _nullable(_INDEPENDENCE),
        },
        required=("context_id", "subject", "question", "material"),
    ),
    INTERPRET_MATERIAL: {
        "oneOf": [
            _closed(
                {
                    "evidence_id": _TEXT,
                    "capture_scopes": _array(_CAPTURE_SCOPE, nonempty=True),
                    "interpretation": _TEXT,
                    "scope": _TEXT,
                    "strength": _enum(
                        "heuristic",
                        "numerical_diagnostic",
                        "exact_finite_identity",
                        "rigorous_bounded_result",
                        "conditional_theorem",
                        "general_theorem",
                        "formal_certificate",
                        "exact_counterexample",
                        "source",
                        "objection",
                    ),
                    "limitations": _TEXTS,
                    "significance": _TEXT,
                }
            ),
            _CAPTURE_ANNOTATION_INPUT,
        ]
    },
    RECORD_CANDIDATE: _CANDIDATE_INPUT,
    RECORD_BRANCH: _BRANCH_INPUT,
    SYNTHESIZE: _closed(
        {
            "relation_question": _TEXT,
            "inputs": _array(_SYNTHESIS_INPUT, minimum=2),
            "compatibility_analysis": _TEXT,
            "derivation_or_incompatibility": _TEXT,
            "scope": _TEXT,
            "strength": _TEXT,
            "dependencies": _array(_SELECTOR),
            "limitations": _TEXTS,
            "non_inferences": _TEXTS,
            "edge_survival": _TEXT,
            "consequences": _array(_SYNTHESIS_CONSEQUENCE),
        },
        required=(
            "relation_question",
            "inputs",
            "compatibility_analysis",
            "derivation_or_incompatibility",
            "scope",
            "strength",
            "edge_survival",
        ),
    ),
    RECORD_STRATEGY: _STRATEGY_INPUT,
    CHECKPOINT: _closed({}),
}

_MODEL_INPUT_EXAMPLES: Mapping[str, Sequence[Mapping[str, Any]]] = {
    ORIENT: (
        {"label": "Read the organized Mission panorama", "input": {}},
    ),
    RETRIEVE: (
        {
            "label": "Resolve one returned worker result by exact child thread id",
            "input": {
                "mode": "search",
                "purpose": "Resolve the automatically captured returned result.",
                "query": "feedface-e926-74fb-810c-7383ab69412c",
            },
        },
        {
            "label": "Read one exact preserved capture artifact",
            "input": {
                "mode": "read",
                "purpose": "Read the exact captured result selected for interpretation.",
                "ids": ["capture-artifact:raw-capture:example#0"],
            },
        },
    ),
    RECORD_CONTEXT: (
        {
            "label": "Record one shared question-shaped Context",
            "input": {
                "context_id": "context:shared-research-question",
                "subject": "A shared mathematical question for two research branches.",
                "question": "Which exact obstruction survives the current normalization?",
                "material": [
                    {
                        "id": "evidence:current-obstruction",
                        "why": "It supplies the indispensable current obstruction.",
                    }
                ],
            },
        },
    ),
    INTERPRET_MATERIAL: (
        {
            "label": "Interpret one existing captured worker result",
            "input": {
                "evidence_id": "evidence:captured-worker-result",
                "capture_scopes": [
                    {
                        "captured_material_id": "raw-capture:example",
                        "artifact_ordinal": 0,
                        "exact_scope": "The complete returned worker result.",
                        "coverage": "complete_artifact",
                    }
                ],
                "interpretation": "The result proves only the stated bounded lemma.",
                "scope": "The exact hypotheses stated in the captured result.",
                "strength": "rigorous_bounded_result",
                "limitations": ["No asymptotic extension is established."],
                "significance": "It closes one current Strategy obligation.",
            },
        },
        {
            "label": "Adopt consequential root material into Evidence",
            "input": {
                "evidence_id": "evidence:adopted-root-material",
                "capture_scopes": [
                    {
                        "adopted_root_material": {
                            "channel": "web_search",
                            "content": "Exact selected source text or root computation output.",
                        },
                        "exact_scope": "The exact selected root material above.",
                        "coverage": "complete_artifact",
                    }
                ],
                "interpretation": "The source supports the stated definition only.",
                "scope": "The selected source passage.",
                "strength": "source",
                "limitations": ["No downstream theorem follows automatically."],
                "significance": "It fixes the definition used by the active branch.",
            },
        },
        {
            "label": "Retain a reviewed capture with no current semantic delta",
            "input": {
                "judgment": "reviewed_no_current_semantic_delta",
                "annotation_id": "annotation:no-current-delta",
                "captured_material_id": "raw-capture:example",
                "artifact_ordinal": 0,
                "exact_scope": "The complete captured artifact.",
                "coverage": "complete_artifact",
                "lifecycle": "active",
            },
        },
    ),
    RECORD_CANDIDATE: (
        {
            "label": "Record one ordinary unproved Candidate",
            "input": {
                "candidate_id": "candidate:normalized-obstruction",
                "proposal_kind": "lemma",
                "exact_statement": "The normalized obstruction is positive at n=3.",
                "standing": {
                    "status": "open",
                    "basis": "The exact finite calculation has not been generalized.",
                },
            },
        },
        {
            "label": "Preserve a purported complete RH proof as an unverified Candidate",
            "input": {
                "candidate_id": "candidate:purported-complete-rh-proof",
                "proposal_kind": "proof_architecture",
                "exact_statement": "This purported argument proves the Riemann Hypothesis.",
                "standing": {
                    "status": "open",
                    "basis": "The purported complete proof requires independent adversarial verification.",
                    "scope": "Unverified purported complete RH proof.",
                },
                "mechanism": "A purported unconditional argument for every nontrivial zero.",
                "scope_and_reach": "Complete proof of the Riemann Hypothesis.",
                "non_inferences": [
                    "Do not infer that RH is proved or that the Candidate has survived review."
                ],
            },
        },
    ),
    RECORD_BRANCH: (
        {
            "label": "Record one mathematical Discovery Branch",
            "input": {
                "branch_id": "branch:normalized-obstruction",
                "question": "Does the normalized obstruction persist?",
                "leverage_fingerprint": "A surviving sign defect rules out this route.",
                "target_hook": "candidate:normalized-obstruction",
            },
        },
    ),
    SYNTHESIZE: (
        {
            "label": "Relate two exact interpreted owner meanings",
            "input": {
                "relation_question": "Do the two exact obstructions compose?",
                "inputs": [
                    {"id": "evidence:first-obstruction", "role": "premise"},
                    {"id": "evidence:second-obstruction", "role": "comparison"},
                ],
                "compatibility_analysis": "They use the same normalization.",
                "derivation_or_incompatibility": "No stronger consequence is justified yet.",
                "scope": "The two selected Evidence revisions only.",
                "strength": "rigorous scoped comparison",
                "edge_survival": "The shared-normalization composition edge survives.",
            },
        },
    ),
    RECORD_STRATEGY: (
        {
            "label": "Record one causal Mission-wide Strategy judgment",
            "input": {
                "mission_continuation": "continue",
                "integrated_comparison": "The obstruction branch has the sharpest current discriminator.",
                "reconsideration_conditions": [
                    {
                        "condition": "Reconsider when the obstruction fails the normalized test."
                    }
                ],
            },
        },
    ),
    CHECKPOINT: (
        {"label": "End the current Executive Epoch", "input": {}},
    ),
}

_READABLE_ITEM = _closed(
    {
        "id": _TEXT,
        "kind": _TEXT,
        "title": _TEXT,
        "readable_content": _TEXT,
        "completeness": _enum("complete", "bounded_fragment", "structured_view"),
    }
)
_READ_RESULTS: Mapping[str, Mapping[str, Any]] = {
    ORIENT: _closed(
        {
            "panorama": _array(_READABLE_ITEM, nonempty=True),
            "retrieval_routes": _array(_TEXT),
            "material_uncertainties": _TEXTS,
        }
    ),
    RETRIEVE: _closed(
        {"purpose": _TEXT, "items": _array(_READABLE_ITEM)}
    ),
}
_WRITE_RESULT = _closed(
    {
        "record_id": _TEXT,
        "revision": {"type": "integer", "minimum": 1},
        "semantic_summary": _TEXT,
    }
)
_INTERPRET_RESULT = _closed(
    {
        "records": _array(_WRITE_RESULT, nonempty=True),
        "semantic_summary": _TEXT,
    }
)
_SYNTHESIS_REJECTION = _closed(
    {
        "consequence_index": {"type": "integer", "minimum": 0},
        "message": _TEXT,
    }
)
_SYNTHESIS_RESULT = _closed(
    {
        "records": _array(_WRITE_RESULT),
        "rejections": _array(_SYNTHESIS_REJECTION),
        "semantic_summary": _TEXT,
    }
)
_CHECKPOINT_RESULT = _closed(
    {
        "checkpoint_id": _TEXT,
        "executive_epoch_id": _TEXT,
        "state": _enum("checkpointed"),
    }
)
_RESULT_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    **_READ_RESULTS,
    INTERPRET_MATERIAL: _INTERPRET_RESULT,
    SYNTHESIZE: _SYNTHESIS_RESULT,
    CHECKPOINT: _CHECKPOINT_RESULT,
}

_COMMON_ERRORS = (
    {
        "code": "mission_operation_request_invalid",
        "property": "request_shape",
        "failure_scope": "call",
        "correction": "revise_request",
    },
    {
        "code": "mission_operation_owner_fact_forbidden",
        "property": "authority_separation",
        "failure_scope": "call",
        "correction": "remove_owner_fact",
    },
    {
        "code": "mission_operation_not_allowed",
        "property": "operation_authorization",
        "failure_scope": "call",
        "correction": "choose_authorized_operation",
    },
    {
        "code": "mission_operation_state_conflict",
        "property": "current_owner_state",
        "failure_scope": "call",
        "correction": "refresh_then_rejudge_if_semantics_changed",
    },
    {
        "code": "mission_operation_unavailable",
        "property": "interface_availability",
        "failure_scope": "operation",
        "correction": "repair_owner_interface",
    },
    {
        "code": "executive_epoch_unavailable",
        "property": "executive_authority",
        "failure_scope": "goal",
        "correction": "authorize_fresh_goal",
    },
    {
        "code": "mission_authorization_expired",
        "property": "mission_authority",
        "failure_scope": "operation",
        "correction": "renew_mission_authorization",
    },
    {
        "code": "mission_fenced",
        "property": "shared_operational_safety",
        "failure_scope": "mission",
        "correction": "owner_reconciliation_required",
    },
)

_FACTS = {
    "read": (
        "mission_epoch_and_authority_bindings",
        "current_owner_state",
        "resolved_identity_version_and_access",
        "integrity_and_provenance",
    ),
    "write": (
        "command_and_idempotency_identity",
        "mission_epoch_goal_thread_and_actor_bindings",
        "current_owner_state_and_revisions",
        "resolved_reference_and_custody_facts",
        "host_time",
        "writer_lease",
    ),
}


def _operation(
    operation: str,
    verb: str,
    purpose: str,
    effect_class: str,
    read_only: bool,
    preconditions: Sequence[str],
    extra_errors: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    return {
        "operation": operation,
        "cli_verb": verb,
        "purpose": purpose,
        "effect": {
            "class": effect_class,
            "read_only": read_only,
            "canonical": "none",
            "public": "none",
            "provider": "none",
            "credential": "none",
            "destructive": "none",
        },
        "preconditions": list(preconditions),
        "semantic_input_schema": deep_thaw(_INPUT_SCHEMAS[operation]),
        "owner_fact_injection": list(_FACTS["read" if read_only else "write"]),
        "result_content_schema": deep_thaw(
            _RESULT_SCHEMAS.get(operation, _WRITE_RESULT)
        ),
        "errors": [deep_thaw(item) for item in (*_COMMON_ERRORS, *extra_errors)],
        "interface_dispatch": {
            "execute": MISSION_INTERFACE_EXECUTE_METHOD,
            "preview": None if read_only else MISSION_INTERFACE_PREVIEW_METHOD,
        },
    }


_OPERATIONS = (
    _operation(
        ORIENT,
        "orient",
        "Receive or refresh the readable organized Mission panorama.",
        "read_only",
        True,
        ("bound_mission", "readable_mission_state"),
        (),
    ),
    _operation(
        RETRIEVE,
        "retrieve",
        (
            "Search or read authorized exact research material losslessly. Search by "
            "an exact returned child-thread id to resolve its automatically captured "
            "native result to capture:<id> and its artifact handle."
        ),
        "read_only",
        True,
        ("bound_mission", "authorized_material_scope"),
        (
            {
                "code": "mission_material_not_found",
                "property": "selected_material",
                "failure_scope": "call",
                "correction": "revise_selector_or_search",
            },
        ),
    ),
    _operation(
        RECORD_CONTEXT,
        "record-context",
        (
            "Record consequential Context relevance, limits, and dependencies. One "
            "question-shaped Context may ground several workers; exploratory work "
            "needs Context only if it becomes relied on."
        ),
        "noncanonical_context_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_context_rejected",
                "property": "context_domain_invariants",
                "failure_scope": "call",
                "correction": "revise_context_judgment",
            },
        ),
    ),
    _operation(
        INTERPRET_MATERIAL,
        "interpret-material",
        (
            "Attach scoped executive meaning to already preserved material. One "
            "Evidence meaning may cite several capture scopes; unrelied captures may "
            "remain pending without an annotation."
        ),
        "noncanonical_evidence_interpretation",
        False,
        (
            "live_mission_authority",
            "open_executive_epoch",
            "root_semantic_actor",
            "material_already_preserved",
        ),
        (
            {
                "code": "mission_material_not_preserved",
                "property": "material_custody",
                "failure_scope": "call",
                "correction": "wait_for_or_repair_capture_owner",
            },
        ),
    ),
    _operation(
        RECORD_CANDIDATE,
        "record-candidate",
        "Record one definite executive-authored mathematical proposal.",
        "noncanonical_candidate_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_candidate_rejected",
                "property": "candidate_domain_invariants",
                "failure_scope": "call",
                "correction": "revise_candidate_judgment",
            },
        ),
    ),
    _operation(
        RECORD_BRANCH,
        "record-branch",
        "Form or revise one independent mathematical Discovery Branch.",
        "noncanonical_branch_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_branch_rejected",
                "property": "branch_domain_invariants",
                "failure_scope": "call",
                "correction": "revise_branch_judgment",
            },
        ),
    ),
    _operation(
        SYNTHESIZE,
        "synthesize",
        "Relate exact interpreted meanings and write only explicit ordinary consequences.",
        "noncanonical_research_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_synthesis_rejected",
                "property": "synthesis_domain_invariants",
                "failure_scope": "call",
                "correction": "revise_synthesis_judgment",
            },
        ),
    ),
    _operation(
        RECORD_STRATEGY,
        "record-strategy",
        (
            "Revise the single Mission-wide causal research Strategy. When owner "
            "material changes the decision, cite the exact relied-on owners through "
            "causal_inputs, context_treatment, or owner_refs; empty collections remain "
            "valid when nothing was relied on."
        ),
        "noncanonical_mission_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_strategy_rejected",
                "property": "strategy_domain_invariants",
                "failure_scope": "call",
                "correction": "revise_strategy_judgment",
            },
        ),
    ),
    _operation(
        CHECKPOINT,
        "checkpoint",
        (
            "End the bound Executive Epoch with one proof-neutral owner-resolved "
            "handoff, only after durable work or a truthful Strategy decision."
        ),
        "noncanonical_mission_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_checkpoint_rejected",
                "property": "checkpoint_domain_invariants",
                "failure_scope": "call",
                "correction": "continue_epoch_before_checkpoint",
            },
        ),
    ),
)
_BY_ID = {item["operation"]: item for item in _OPERATIONS}
_BY_VERB = {item["cli_verb"]: item for item in _OPERATIONS}
if tuple(_BY_ID) != MISSION_OPERATION_ORDER or len(_BY_VERB) != len(_OPERATIONS):
    raise RuntimeError("Mission operation identities are not exact and unique")

_CONTRACT = {
    "schema_version": MISSION_OPERATION_CONTRACT_SCHEMA_VERSION,
    "stability": "noncanonical_runtime",
    "activation_state": "active_source_contract",
    "authority_owner": "mathematical_research.research_core",
    "request_schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    "result_schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    "operations": list(_OPERATIONS),
}
_FROZEN_CONTRACT = deep_freeze(_CONTRACT)


def mission_operation_contract() -> Mapping[str, Any]:
    return _FROZEN_CONTRACT


def mission_operation_ids() -> tuple[str, ...]:
    return MISSION_OPERATION_ORDER


def mission_operation(operation: str) -> Mapping[str, Any]:
    try:
        return deep_freeze(_BY_ID[operation])
    except KeyError:
        raise MissionOperationContractError(
            "mission_operation_not_allowed",
            "operation",
            f"Unsupported Mission semantic operation: {operation!r}",
        ) from None


def operation_from_cli_verb(verb: str) -> str:
    try:
        return str(_BY_VERB[verb]["operation"])
    except KeyError:
        raise MissionOperationContractError(
            "mission_operation_not_allowed",
            "verb",
            f"Unsupported Mission semantic CLI verb: {verb!r}",
        ) from None


def _subset(allowed_operations: Iterable[str] | None) -> tuple[str, ...]:
    if allowed_operations is None:
        return MISSION_OPERATION_ORDER
    supplied = tuple(allowed_operations)
    if not supplied or len(set(supplied)) != len(supplied):
        raise MissionOperationContractError(
            "mission_operation_request_invalid",
            "allowed_operations",
            "Operation subset must be nonempty and duplicate-free.",
        )
    unknown = [item for item in supplied if item not in _BY_ID]
    if unknown:
        raise MissionOperationContractError(
            "mission_operation_not_allowed",
            "allowed_operations",
            "Unsupported operation subset member: " + ", ".join(map(repr, unknown)),
        )
    selected = set(supplied)
    return tuple(item for item in MISSION_OPERATION_ORDER if item in selected)


def semantic_request_schema(operation: str) -> Mapping[str, Any]:
    item = mission_operation(operation)
    schema = _closed(
        {
            "schema_version": {"const": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION},
            "operation": {"const": operation},
            "input": item["semantic_input_schema"],
        }
    )
    schema["description"] = str(item["purpose"])
    return deep_freeze(schema)


def semantic_result_schema(operation: str) -> Mapping[str, Any]:
    item = mission_operation(operation)
    errors = item["errors"]
    error = _closed(
        {
            "code": _enum(*(entry["code"] for entry in errors)),
            "message": _TEXT,
            "property": _enum(*(entry["property"] for entry in errors)),
            "failure_scope": _enum(*(entry["failure_scope"] for entry in errors)),
            "correction": _enum(*(entry["correction"] for entry in errors)),
        }
    )
    common = {
        "schema_version": {"const": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION},
        "operation": {"const": operation},
    }
    return deep_freeze(
        {
            "oneOf": [
                _closed(
                    {
                        **common,
                        "status": {"const": "completed"},
                        "result": item["result_content_schema"],
                        "error": {"type": "null"},
                    }
                ),
                _closed(
                    {
                        **common,
                        "status": _enum("rejected", "unavailable"),
                        "result": {"type": "null"},
                        "error": error,
                    }
                ),
            ]
        }
    )


def _model_operation_guide(operation: str) -> dict[str, Any]:
    item = mission_operation(operation)
    examples = []
    for example in _MODEL_INPUT_EXAMPLES[operation]:
        examples.append(
            {
                "label": str(example["label"]),
                "call": {
                    "operation": operation,
                    "input": deep_thaw(example["input"]),
                },
            }
        )
    return {
        "schema_version": MISSION_MODEL_USAGE_SCHEMA_VERSION,
        "tool": "rh_mission",
        "status": "ok",
        "command_grammar": '{"operation":"<usage-or-semantic-operation>","input":{...}}',
        "operation": operation,
        "purpose": str(item["purpose"]),
        "effect": {
            "class": str(item["effect"]["class"]),
            "read_only": bool(item["effect"]["read_only"]),
            "canonical": "none",
            "public": "none",
        },
        "input_schema": deep_thaw(item["semantic_input_schema"]),
        "examples": examples,
        "correction": {
            "usage_call": {
                "operation": MISSION_MODEL_USAGE_OPERATION,
                "input": {"for_operation": operation},
            },
            "instruction": (
                "Retry only if this exact operation is still intended, preserving "
                "the mathematical meaning while matching one published example "
                "and the exact input schema."
            ),
        },
    }


def project_model_usage(
    allowed_operations: Iterable[str] | None = None,
    *,
    for_operation: str | None = None,
) -> Mapping[str, Any]:
    """Project the zero-effect worker-facing handshake from the semantic owner."""

    allowed = _subset(allowed_operations)
    if for_operation is not None:
        if for_operation not in allowed:
            raise MissionOperationContractError(
                "mission_operation_not_allowed",
                "$.input.for_operation",
                f"Operation {for_operation!r} is outside the authorized subset.",
            )
        return deep_freeze(_model_operation_guide(for_operation))
    return deep_freeze(
        {
            "schema_version": MISSION_MODEL_USAGE_SCHEMA_VERSION,
            "tool": "rh_mission",
            "status": "ok",
            "purpose": (
                "Use one zero-effect handshake to learn the exact worker-facing RH "
                "Mission command grammar before issuing a semantic owner operation."
            ),
            "command_grammar": '{"operation":"<usage-or-semantic-operation>","input":{...}}',
            "safe_first_calls": [
                {
                    "label": "List the nine semantic operations",
                    "call": {"operation": MISSION_MODEL_USAGE_OPERATION, "input": {}},
                },
                {
                    "label": "Show one exact operation guide",
                    "call": {
                        "operation": MISSION_MODEL_USAGE_OPERATION,
                        "input": {"for_operation": RETRIEVE},
                    },
                },
            ],
            "side_effects": {
                "writes_mission": False,
                "canonical": "none",
                "public": "none",
                "provider": "none",
                "credential": "none",
            },
            "semantic_operation_count": len(allowed),
            "operations": [
                {
                    "operation": operation,
                    "purpose": str(mission_operation(operation)["purpose"]),
                    "effect_class": str(
                        mission_operation(operation)["effect"]["class"]
                    ),
                    "read_only": bool(
                        mission_operation(operation)["effect"]["read_only"]
                    ),
                    "usage_call": {
                        "operation": MISSION_MODEL_USAGE_OPERATION,
                        "input": {"for_operation": operation},
                    },
                }
                for operation in allowed
            ],
            "errors": [
                {
                    "code": "mission_operation_request_invalid",
                    "meaning": (
                        "The selected semantic input differs from its exact owner "
                        "schema; use the returned targeted guide before retrying."
                    ),
                },
                {
                    "code": "mission_operation_not_allowed",
                    "meaning": "The selected operation is not one of the nine authorized operations.",
                },
            ],
        }
    )


def project_model_operations(
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    allowed = _subset(allowed_operations)
    input_schema = {
        "type": "object",
        "description": (
            "RH Mission console. The zero-effect usage command teaches the exact "
            "input for one of nine semantic operations. Every non-usage operation "
            "executes immediately through the Mission owner."
        ),
        "additionalProperties": False,
        "properties": {
            "operation": {
                "type": "string",
                "enum": [MISSION_MODEL_USAGE_OPERATION, *allowed],
                "description": (
                    "Use usage for safe interface discovery; the remaining nine "
                    "values are immediate Mission semantic operations."
                ),
            },
            "input": {
                "type": "object",
                "description": (
                    "For usage pass {} or {\"for_operation\":\"<operation>\"}. "
                    "For a semantic operation use its exact targeted usage guide."
                ),
            },
        },
        "required": ["operation", "input"],
    }
    projection = {
        "schema_version": MISSION_MODEL_PROJECTION_SCHEMA_VERSION,
        "allowed_operations": list(allowed),
        "semantic_request_schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "input_schema": input_schema,
        "usage": {
            "index": deep_thaw(project_model_usage(allowed)),
            "operation_guides": {
                operation: deep_thaw(
                    project_model_usage(allowed, for_operation=operation)
                )
                for operation in allowed
            },
        },
    }
    return deep_freeze(projection)


def project_cli_operations(
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    allowed = _subset(allowed_operations)
    projection = {
        "schema_version": MISSION_CLI_PROJECTION_SCHEMA_VERSION,
        "allowed_operations": list(allowed),
        "verbs": [
            {
                "verb": mission_operation(operation)["cli_verb"],
                "operation": operation,
                "effect_class": mission_operation(operation)["effect"]["class"],
                "read_only": mission_operation(operation)["effect"]["read_only"],
                "supports_dry_run": not mission_operation(operation)["effect"]["read_only"],
                "execute_method": MISSION_INTERFACE_EXECUTE_METHOD,
                "preview_method": (
                    None
                    if mission_operation(operation)["effect"]["read_only"]
                    else MISSION_INTERFACE_PREVIEW_METHOD
                ),
            }
            for operation in allowed
        ],
    }
    return deep_freeze(projection)


def project_operation_capabilities(
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    projection = project_cli_operations(allowed_operations)
    return deep_freeze(
        {
            "activation_state": "noncanonical_runtime",
            "canonical_effect": "none",
            "public_effect": "none",
            "provider_effect": "none",
            "operations": {
                item["operation"]: {
                    key: item[key]
                    for key in (
                        "verb",
                        "effect_class",
                        "read_only",
                        "execute_method",
                        "preview_method",
                    )
                }
                for item in projection["verbs"]
            },
        }
    )


_FORBIDDEN_OWNER_KEYS = frozenset(
    {
        "actor",
        "actor_id",
        "principal",
        "principal_id",
        "command_id",
        "idempotency_key",
        "expected_state",
        "project_commit",
        "root_digest",
        "canonical_authority_digest",
        "mission_id",
        "mission_revision",
        "authority",
        "authority_object",
        "executive_epoch_id",
        "goal_thread_id",
        "thread_id",
        "turn_id",
        "call_id",
        "lease",
        "writer_lease",
        "writer_epoch",
        "issuer",
        "seal",
        "hmac",
        "cas_path",
        "provider",
        "provider_id",
        "model",
        "reasoning_effort",
        "resource_limits",
        "measured_resources",
        "opened_at",
        "issued_at",
        "authored_at",
        "recorded_at",
        "observed_at",
        "effective_at",
    }
)


def _owner_fact_violation(value: Any, location: str = "$") -> tuple[str, str] | None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).lower().lstrip("_")
            if normalized in _FORBIDDEN_OWNER_KEYS or normalized.endswith(
                ("_sha256", "_base64", "_byte_length", "_bytes")
            ):
                return f"{location}.{key}", f"{key} is owner-derived"
            nested = _owner_fact_violation(item, f"{location}.{key}")
            if nested is not None:
                return nested
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            nested = _owner_fact_violation(item, f"{location}[{index}]")
            if nested is not None:
                return nested
    return None


def validate_semantic_request(
    value: Mapping[str, Any],
    *,
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MissionOperationContractError(
            "mission_operation_request_invalid", "$", "Request must be one object."
        )
    forbidden = _owner_fact_violation(value)
    if forbidden:
        raise MissionOperationContractError(
            "mission_operation_owner_fact_forbidden", forbidden[0], forbidden[1]
        )
    allowed = _subset(allowed_operations)
    operation = value.get("operation")
    if operation not in allowed:
        raise MissionOperationContractError(
            "mission_operation_not_allowed",
            "$.operation",
            f"Operation {operation!r} is outside the authorized subset.",
        )
    # The shared validator evaluates ordinary JSON containers. Contract
    # projections are deeply immutable, so thaw the schema before evaluation;
    # otherwise tuple-backed ``required``/``oneOf`` vocabulary is skipped.
    schema = deep_thaw(semantic_request_schema(str(operation)))
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(
            "mission_operation_request_invalid", location, message
        )
    return deep_freeze(deep_thaw(value))


def parse_semantic_request_bytes(
    raw: bytes,
    *,
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    try:
        value = loads_strict_json_object(raw)
    except (TypeError, UnicodeError, ValueError) as exc:
        raise MissionOperationContractError(
            "mission_operation_request_invalid", "$", str(exc)
        ) from exc
    return validate_semantic_request(value, allowed_operations=allowed_operations)


def validate_semantic_result(operation: str, value: Mapping[str, Any]) -> Mapping[str, Any]:
    mission_operation(operation)
    schema = deep_thaw(semantic_result_schema(operation))
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(
            "mission_operation_result_invalid", location, message
        )
    forbidden = _owner_fact_violation(value)
    if forbidden and forbidden[0].endswith(("_base64", "_sha256", "_byte_length")):
        raise MissionOperationContractError(
            "mission_operation_result_invalid",
            forbidden[0],
            "Readable semantic results cannot expose encodings or custody accounting.",
        )
    error = value.get("error")
    if isinstance(error, Mapping):
        metadata = {
            item["code"]: item for item in mission_operation(operation)["errors"]
        }.get(error.get("code"))
        if metadata is None or any(
            error.get(key) != metadata[key]
            for key in ("property", "failure_scope", "correction")
        ):
            raise MissionOperationContractError(
                "mission_operation_result_invalid",
                "$.error",
                "Error metadata differs from the canonical property meaning.",
            )
    return deep_freeze(deep_thaw(value))


__all__ = [
    "CHECKPOINT",
    "INTERPRET_MATERIAL",
    "MISSION_INTERFACE_EXECUTE_METHOD",
    "MISSION_INTERFACE_PREVIEW_METHOD",
    "MISSION_OPERATION_CONTRACT_SCHEMA_VERSION",
    "MISSION_MODEL_PROJECTION_SCHEMA_VERSION",
    "MISSION_MODEL_USAGE_OPERATION",
    "MISSION_MODEL_USAGE_SCHEMA_VERSION",
    "MISSION_OPERATION_ORDER",
    "MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION",
    "MISSION_SEMANTIC_RESULT_SCHEMA_VERSION",
    "MissionOperationContractError",
    "ORIENT",
    "RECORD_BRANCH",
    "RECORD_CANDIDATE",
    "RECORD_CONTEXT",
    "RECORD_STRATEGY",
    "RETRIEVE",
    "SYNTHESIZE",
    "mission_operation",
    "mission_operation_contract",
    "mission_operation_ids",
    "operation_from_cli_verb",
    "parse_semantic_request_bytes",
    "project_cli_operations",
    "project_model_operations",
    "project_model_usage",
    "project_operation_capabilities",
    "semantic_request_schema",
    "semantic_result_schema",
    "validate_semantic_request",
    "validate_semantic_result",
]
