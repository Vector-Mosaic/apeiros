"""Canonical compact contract for the RH Mission semantic console.

The six operations below are the only executive-facing Mission capabilities.
Model, CLI, qualifier, and runner surfaces project this owner; they may omit
operations but cannot redefine a branch.  Requests carry mathematical meaning
only.  MissionInterface injects all identity, authority, state, clock, byte,
custody, model, lease, and resource facts before composing domain owners.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_model import STRATEGY_READY_SESSION_FUNCTIONS
from .research_model import deep_freeze, deep_thaw
from .research_semantics import AttentionTransition, StrategyDecisionClass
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
    "mathematical_research.mission_model_projection.v1"
)
MISSION_CLI_PROJECTION_SCHEMA_VERSION = (
    "mathematical_research.mission_cli_projection.v1"
)

MISSION_INTERFACE_EXECUTE_METHOD = "execute_semantic_operation"
MISSION_INTERFACE_PREVIEW_METHOD = "preview_semantic_operation"

ORIENT = "orient"
RETRIEVE = "retrieve"
RECORD_STRATEGY = "record_strategy"
RECORD_CONTEXT = "record_context"
INTERPRET_MATERIAL = "interpret_material"
CHECKPOINT = "checkpoint"
MISSION_OPERATION_ORDER = (
    ORIENT,
    RETRIEVE,
    RECORD_STRATEGY,
    RECORD_CONTEXT,
    INTERPRET_MATERIAL,
    CHECKPOINT,
)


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
    item: Mapping[str, Any], *, nonempty: bool = False, maximum: int | None = None
) -> dict[str, Any]:
    schema = {
        "type": "array",
        "items": deep_thaw(item),
        "minItems": 1 if nonempty else 0,
        "uniqueItems": True,
    }
    if maximum is not None:
        schema["maxItems"] = maximum
    return schema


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
_REF = _closed({"handle": _TEXT, "why": _TEXT})
_REFS = _array(_REF)
_KNOWN_OMISSION = _closed({"description": _TEXT, "possible_consequence": _TEXT})
_DEPENDENCY = _closed(
    {"handle": _TEXT, "change_that_matters": _TEXT, "dependent_judgment": _TEXT}
)
_INDEPENDENCE = _closed(
    {"purpose": _TEXT, "temporarily_withheld": _TEXTS, "collision_condition": _TEXT}
)
_STRATEGY_READY_UNIT_KIND = _enum(
    *(item.value for item in sorted(STRATEGY_READY_SESSION_FUNCTIONS, key=lambda item: item.value))
)
_STRATEGY_READY_UNIT = _closed(
    {
        "unit_kind": _STRATEGY_READY_UNIT_KIND,
        "exact_reference": _TEXT,
        "question": _TEXT,
        "decisive_discriminator": _TEXT,
        "expected_decision_consequence": _TEXT,
        "stop_or_reconsideration_condition": _TEXT,
    }
)
_STRATEGY_ELIGIBILITY_ITEM = _closed(
    {
        "unit_kind": _STRATEGY_READY_UNIT_KIND,
        "exact_reference": _TEXT,
        "status": _enum("eligible", "rejected", "blocked"),
        "basis": _TEXT,
    }
)
_STRATEGY_SUCCESSOR = _closed(
    {"successor_target": _TEXT, "changed_leverage": _TEXT}
)

_INPUT_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    ORIENT: _closed({"focus_question": _nullable(_TEXT)}),
    RETRIEVE: {
        "oneOf": [
            _closed(
                {"mode": {"const": "search"}, "purpose": _TEXT, "query": _TEXT}
            ),
            _closed(
                {
                    "mode": {"const": "read"},
                    "purpose": _TEXT,
                    "handles": _array(_TEXT, nonempty=True),
                }
            ),
        ]
    },
    RECORD_STRATEGY: _closed(
        {
            "strategy_handle": _TEXT,
            "decision_class": _enum(*(item.value for item in StrategyDecisionClass)),
            "attention_transition": _enum(
                *(item.value for item in AttentionTransition)
            ),
            "attention_state": _enum(
                "active", "ready_unallocated", "dormant", "superseded"
            ),
            "selected_action": _TEXT,
            "selected_ready_unit": _nullable(_STRATEGY_READY_UNIT),
            "exact_no_unit_reason": _nullable(_TEXT),
            "concise_rationale": _TEXT,
            "evidence_basis": _TEXTS,
            "eligibility_frontier": _array(_STRATEGY_ELIGIBILITY_ITEM),
            "successor_mapping": _nullable(_STRATEGY_SUCCESSOR),
        }
    ),
    RECORD_CONTEXT: _closed(
        {
            "subject": _TEXT,
            "material": _REFS,
            "known_material_omissions": _array(_KNOWN_OMISSION),
            "dependencies": _array(_DEPENDENCY),
            "independence": _nullable(_INDEPENDENCE),
        }
    ),
    INTERPRET_MATERIAL: _closed(
        {
            "captured_material_handles": _array(
                _TEXT, nonempty=True, maximum=1
            ),
            "subject": _TEXT,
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
                "no_result",
                "uninterpreted",
            ),
            "limitations": _TEXTS,
            "non_inferences": _TEXTS,
            "dependencies": _REFS,
            "mission_significance": _TEXT,
            "resulting_decision": _nullable(_TEXT),
        }
    ),
    CHECKPOINT: _closed(
        {
            "disposition": _enum(
                "continue", "redirect", "pause", "close", "adopt", "revise", "stop"
            ),
            "frontier": _TEXT,
            "strategy_and_rationale": _TEXT,
            "rejected_alternatives": _TEXTS,
            "live_and_dormant_branches": _TEXTS,
            "strongest_evidence": _REFS,
            "objections": _TEXTS,
            "failed_mechanisms": _TEXTS,
            "open_questions": _TEXTS,
            "material_context": _REFS,
            "resource_posture": _TEXT,
            "next_reassessment": _TEXT,
        }
    ),
}

_READABLE_ITEM = _closed(
    {
        "handle": _TEXT,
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
        "record_handle": _TEXT,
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
        "measured_resources",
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
            _READ_RESULTS.get(
                operation,
                _INTERPRET_RESULT if operation == INTERPRET_MATERIAL else _WRITE_RESULT,
            )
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
        "Search or read authorized exact research material losslessly.",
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
        RECORD_STRATEGY,
        "record-strategy",
        "Record or revise executive-authored mathematical direction.",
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
        RECORD_CONTEXT,
        "record-context",
        "Record consequential Context relevance, limits, and dependencies.",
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
        "Attach scoped executive meaning to already preserved material.",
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
        CHECKPOINT,
        "checkpoint",
        "Write the concise semantic frontier and continuation disposition.",
        "noncanonical_mission_state",
        False,
        ("live_mission_authority", "open_executive_epoch", "root_semantic_actor"),
        (
            {
                "code": "mission_checkpoint_rejected",
                "property": "checkpoint_domain_invariants",
                "failure_scope": "call",
                "correction": "revise_checkpoint_judgment",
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
    "stability": "experimental_preactivation",
    "activation_state": "preactivation_only",
    "authority_owner": "mathematical_research.research_core",
    "request_schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    "result_schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    "operations": list(_OPERATIONS),
}
MISSION_OPERATION_CONTRACT_SHA256 = hashlib.sha256(
    canonical_json_bytes(_CONTRACT)
).hexdigest()
_FROZEN_CONTRACT = deep_freeze(_CONTRACT)


def mission_operation_contract() -> Mapping[str, Any]:
    return _FROZEN_CONTRACT


def mission_operation_contract_sha256() -> str:
    return MISSION_OPERATION_CONTRACT_SHA256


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
    return deep_freeze(
        _closed(
            {
                "schema_version": {"const": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION},
                "operation": {"const": operation},
                "input": item["semantic_input_schema"],
            }
        )
    )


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


def project_model_operations(
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    allowed = _subset(allowed_operations)
    input_schema = {
        "type": "object",
        "description": (
            "RH Mission semantic console. Choose one executive judgment; trusted "
            "owners derive identity, authority, state, time, custody, and resources."
        ),
        "oneOf": [deep_thaw(semantic_request_schema(item)) for item in allowed],
    }
    projection = {
        "schema_version": MISSION_MODEL_PROJECTION_SCHEMA_VERSION,
        "contract_schema_version": MISSION_OPERATION_CONTRACT_SCHEMA_VERSION,
        "contract_sha256": MISSION_OPERATION_CONTRACT_SHA256,
        "allowed_operations": list(allowed),
        "input_schema": input_schema,
        "result_schemas": {
            item: deep_thaw(semantic_result_schema(item)) for item in allowed
        },
    }
    projection["input_schema_sha256"] = hashlib.sha256(
        canonical_json_bytes(input_schema)
    ).hexdigest()
    return deep_freeze(projection)


def project_cli_operations(
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    allowed = _subset(allowed_operations)
    projection = {
        "schema_version": MISSION_CLI_PROJECTION_SCHEMA_VERSION,
        "contract_schema_version": MISSION_OPERATION_CONTRACT_SCHEMA_VERSION,
        "contract_sha256": MISSION_OPERATION_CONTRACT_SHA256,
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
    projection["projection_sha256"] = hashlib.sha256(
        canonical_json_bytes(projection)
    ).hexdigest()
    return deep_freeze(projection)


def project_operation_capabilities(
    allowed_operations: Iterable[str] | None = None,
) -> Mapping[str, Any]:
    projection = project_cli_operations(allowed_operations)
    return deep_freeze(
        {
            "contract_schema_version": MISSION_OPERATION_CONTRACT_SCHEMA_VERSION,
            "contract_sha256": MISSION_OPERATION_CONTRACT_SHA256,
            "activation_state": "preactivation_only",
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
        "authority_source_ref",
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
    "MISSION_OPERATION_CONTRACT_SHA256",
    "MISSION_OPERATION_ORDER",
    "MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION",
    "MISSION_SEMANTIC_RESULT_SCHEMA_VERSION",
    "MissionOperationContractError",
    "ORIENT",
    "RECORD_CONTEXT",
    "RECORD_STRATEGY",
    "RETRIEVE",
    "mission_operation",
    "mission_operation_contract",
    "mission_operation_contract_sha256",
    "mission_operation_ids",
    "operation_from_cli_verb",
    "parse_semantic_request_bytes",
    "project_cli_operations",
    "project_model_operations",
    "project_operation_capabilities",
    "semantic_request_schema",
    "semantic_result_schema",
    "validate_semantic_request",
    "validate_semantic_result",
]
