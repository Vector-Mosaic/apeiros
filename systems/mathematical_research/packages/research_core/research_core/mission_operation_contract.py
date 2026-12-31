"""Canonical compact contract for the RH Mission semantic console.

The nine operations below are the only executive-facing Mission capabilities.
Model and CLI surfaces project this owner; they may omit
operations but cannot redefine a branch.  Requests carry mathematical meaning
only.  MissionInterface injects all identity, authority, state, clock, byte,
storage, lease, and resource facts before composing domain owners.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from .candidate_revision import CANDIDATE_IDENTITY_FIELDS
from .comparison_evidence import (
    COMPARISON_ACCOUNTS,
    COMPARISON_ASPECTS,
    SOURCE_COMPARISON_LOCATOR,
    TRANSFER_ACCOUNT,
)
from .context_revision import (
    _validate_scientific_treatment,
    context_reference_key,
    validate_context_source_selection,
)
from .json_support import loads_strict_json_object
from .research_model import deep_freeze, deep_thaw
from .scientific_target import RH, TARGETS, ScientificTarget, for_project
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
MISSION_HOST_MODEL_PROJECTION_SCHEMA_VERSION = (
    "mathematical_research.mission_host_model_projection.v1"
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
HISTORICAL_SOURCE_FAMILIES = (
    "branches",
    "candidates",
    "strategies",
    "contexts",
    "evidence",
    "capture_annotations",
    "captures",
    "capture_artifacts",
)
HISTORICAL_ASSIGNMENT_MODES = (
    "historical_opportunity_scout",
    "lifecycle_historian",
)
HISTORICAL_RETRIEVE_MODES = (
    "history_inventory",
    "history_search",
    "history_read",
    "history_traverse",
)
HISTORICAL_SEARCH_FIELDS = ("id", "title", "content", "relationships")
HISTORICAL_RELATIONSHIP_KINDS = (
    "revision_predecessor",
    "owner_reference",
    "branch_genealogy",
    "candidate_genealogy",
    "strategy_hook",
    "capture_annotation",
    "capture_artifact",
    "capture_lineage",
)
RESEARCH_SOURCE_FAMILIES = (*HISTORICAL_SOURCE_FAMILIES, "missions", "sessions")
RESEARCH_READ_USAGE_TOPICS = ("reads", "sources", "continuations", "authority")
CANDIDATE_A1_REVIEW_MODES = ("usage", "retrieve", "submit")
CANDIDATE_A1_REVIEW_DISPOSITIONS = ("invalidated", "admission_ready")
ADMISSION_REVIEW_MODES = ("usage", "retrieve", "submit")
ADMISSION_DECISION_MODES = ("usage", "retrieve", "submit")
ADMISSION_REVIEW_DISPOSITIONS = ("no_material_objection", "material_objection")
ADMISSION_DECISION_DISPOSITIONS = ("authorize_exact_delta", "reject")
ADMISSION_HOST_GRANT_ROLES = ("reviewer", "admitter")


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
    return {"type": "string", "enum": list(dict.fromkeys(values))}


def _nullable(schema: Mapping[str, Any]) -> dict[str, Any]:
    return {"oneOf": [deep_thaw(schema), {"type": "null"}]}


_TEXT = _text()
_TEXTS = _array(_TEXT)
_LOWER_SHA256 = {
    "type": "string",
    "pattern": r"^[0-9a-f]{64}(?![\s\S])",
}


def _prefixed_record_id(
    *kinds: str,
    description: str,
    examples: Sequence[str],
    identity_pattern: str = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,191}",
) -> dict[str, Any]:
    alternatives = "|".join(kinds)
    return {
        "type": "string",
        "pattern": rf"^(?:{alternatives}):{identity_pattern}(?![\s\S])",
        "description": description,
        "examples": list(examples),
    }


_CURRENT_OWNER_RECORD_ID = _prefixed_record_id(
    "mission",
    "strategy",
    "branch",
    "candidate",
    "context",
    "evidence",
    description=(
        "One exact unsuffixed current direct-owner id in <kind>:<identity> form. "
        "Select its identity from the current Executive orientation, a successful "
        "owner-write result, or bounded retrieve discovery; the selected owner "
        "must still be current. Do not put an id@revision handle in this id field."
    ),
    examples=("evidence:current-obstruction", "strategy:mission-wide"),
)
_OWNER_SELECTOR_RECORD_ID = _prefixed_record_id(
    "mission",
    "strategy",
    "branch",
    "candidate",
    "context",
    "evidence",
    description=(
        "One direct-owner id in <kind>:<identity> form. Select its identity from "
        "the current Executive orientation, a successful owner-write result, or "
        "bounded retrieve discovery. Keep id unsuffixed; an adjacent positive revision selects that exact "
        "meaning and is dependency-bound when still current, otherwise historical. "
        "Do not copy id@revision from retrieve into id."
    ),
    examples=("evidence:current-obstruction", "candidate:normalized-obstruction"),
)
_INTERPRETED_OWNER_SELECTOR_RECORD_ID = _prefixed_record_id(
    "evidence",
    "context",
    "branch",
    "candidate",
    description=(
        "One interpreted-owner id selected from the current Executive orientation, "
        "a successful owner-write result, or bounded retrieve discovery. Keep id unsuffixed and use "
        "the adjacent revision field for exact meaning; it is dependency-bound "
        "when still current and historical otherwise."
    ),
    examples=("evidence:current-obstruction", "candidate:normalized-obstruction"),
)
_SYNTHESIS_INPUT_RECORD_ID = _prefixed_record_id(
    "evidence",
    "candidate",
    description=(
        "One Evidence or Candidate id selected from the current Executive orientation, "
        "a successful owner-write result, or bounded retrieve discovery. Keep id unsuffixed and "
        "use the adjacent revision field for exact meaning; it is dependency-bound "
        "when still current and historical otherwise."
    ),
    examples=("evidence:first-obstruction", "candidate:normalized-obstruction"),
)
_CONTEXT_RECORD_ID = _prefixed_record_id(
    "context",
    description=(
        "The Context owner target id in context:<identity> form. Use the same "
        "id to revise an existing Context; do not append a retrieval revision."
    ),
    examples=("context:shared-research-question",),
)
_CANDIDATE_RECORD_ID = _prefixed_record_id(
    "candidate",
    identity_pattern=r"[A-Za-z0-9][A-Za-z0-9._:-]{2,159}",
    description=(
        "Use candidate:<identity>, for example candidate:389-genus-traces. Start the identity with an ASCII "
        "letter or digit and use 3–160 characters from A–Z, a–z, 0–9, period, underscore, colon and hyphen. "
        "For a same-ID revision the defining fields must match the current "
        f"head. These fields are {', '.join(CANDIDATE_IDENTITY_FIELDS)}. Core compares text exactly. "
        "Even an editorial rewording changes that comparison. Hypotheses and normalization are unordered "
        "lists of distinct exact strings. To add support, copy the defining fields from the current "
        "revision. To change one, choose a fresh unused ID and link the claims."
    ),
    examples=("candidate:normalized-obstruction",),
)
_BRANCH_RECORD_ID = _prefixed_record_id(
    "branch",
    description=(
        "The Discovery Branch owner target id in branch:<identity> form. Use "
        "the same id to revise an existing Branch."
    ),
    examples=("branch:normalized-obstruction",),
)
_EVIDENCE_RECORD_ID = _prefixed_record_id(
    "evidence",
    description=(
        "The Evidence owner id in evidence:<identity> form using the Store's "
        "safe 1-192 character identity grammar."
    ),
    examples=("evidence:captured-worker-result",),
)
_DIRECT_EVIDENCE_STRENGTHS = (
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
)
_CAPTURE_RECORD_ID = {
    "type": "string",
    "pattern": r"^capture:raw-capture:[0-9a-f]{48}(?![\s\S])",
    "description": (
        "One immutable Raw Capture id copied exactly from authorized retrieve "
        "search or captures descriptors in capture:<capture_id> form."
    ),
    "examples": ["capture:raw-capture:" + ("a" * 48)],
}
_CAPTURE_ANNOTATION_RECORD_ID = _prefixed_record_id(
    "capture-annotation",
    description=(
        "The capture-scope annotation id in capture-annotation:<identity> form."
    ),
    examples=("capture-annotation:no-current-delta",),
)
_RETRIEVAL_OWNER_KINDS = "candidate|branch|strategy|context|evidence|capture-annotation"
_CANONICAL_CLAIM_ID = r"claim\.[A-Za-z0-9_.:-]{1,154}"
_CANONICAL_CLAIM_HANDLE = rf"canonical:claims/{_CANONICAL_CLAIM_ID}(?:@(?:0|[1-9][0-9]*))?"


def _retrieval_id_pattern(owner_kinds: str, *, canonical_items: bool = False) -> str:
    handles = [
        rf"(?:{owner_kinds}):[A-Za-z0-9][A-Za-z0-9._:-]{{0,191}}(?:@[1-9][0-9]*)?",
        r"capture:raw-capture:[0-9a-f]{48}",
        r"capture-artifact:raw-capture:[0-9a-f]{48}#(?:0|[1-9][0-9]*)",
    ]
    if canonical_items:
        handles.extend((_CANONICAL_CLAIM_HANDLE,
                        r"canonical:obligations/obligation\.[A-Za-z0-9_.:-]{1,154}(?:@(?:0|[1-9][0-9]*))?"))
    return "^(?:" + "|".join(handles) + r")(?![\s\S])"


_RETRIEVAL_RECORD_ID = {
    "type": "string",
    "pattern": _retrieval_id_pattern(_RETRIEVAL_OWNER_KINDS),
    "description": (
        "Use one exact readable handle selected from the current Executive "
        "orientation, a successful owner-write result, or authorized bounded "
        "retrieve discovery. "
        "Versioned semantic-owner handles may end in @revision; immutable Raw "
        "Capture artifacts use capture-artifact:<capture_id>#<ordinal>."
    ),
    "examples": [
        "evidence:current-obstruction@1",
        "capture-artifact:raw-capture:" + ("a" * 48) + "#0",
    ],
}
_RETRIEVAL_SEARCH_QUERY = {
    "type": "string",
    "minLength": 1,
    "description": (
        "Free nonempty substring search text. To resolve a returned delegated "
        "result, copy its exact child-thread id without adding a prefix. Read "
        "handles belong in retrieve.read.ids instead."
    ),
    "examples": ["01a00000-0000-7000-8000-000000000001", "saddle normalization"],
}
_HISTORICAL_SOURCE_FAMILY = _enum(*HISTORICAL_SOURCE_FAMILIES)
_HISTORICAL_SOURCE_FAMILIES = _array(_HISTORICAL_SOURCE_FAMILY, nonempty=True)
_HISTORICAL_PAGE_SIZE = {"type": "integer", "minimum": 1, "maximum": 100}
_HISTORICAL_CURSOR = _TEXT
_HISTORICAL_SEARCH_FIELD = _enum(*HISTORICAL_SEARCH_FIELDS)
_HISTORICAL_RELATIONSHIP_KIND = _enum(*HISTORICAL_RELATIONSHIP_KINDS)


def _existing_owner_id(
    kind: str, *, label: str, example: str
) -> dict[str, Any]:
    return _prefixed_record_id(
        kind,
        description=(
            f"Use one existing {label} id in {kind}:<identity> form, selected from "
            "the current Executive orientation, a successful owner-write result, "
            "or bounded retrieve discovery. Keep id unsuffixed; an adjacent revision selects exact meaning "
            "and is dependency-bound when still current, otherwise historical."
        ),
        examples=(example,),
    )


_EXISTING_CONTEXT_RECORD_ID = _existing_owner_id(
    "context", label="Context", example="context:shared-research-question"
)
_EXISTING_CANDIDATE_RECORD_ID = _existing_owner_id(
    "candidate", label="Candidate", example="candidate:normalized-obstruction"
)
_EXISTING_BRANCH_RECORD_ID = _existing_owner_id(
    "branch", label="Discovery Branch", example="branch:normalized-obstruction"
)


def _selector(id_schema: Mapping[str, Any]) -> dict[str, Any]:
    return _closed(
        {
            "id": id_schema,
            "revision": {"type": "integer", "minimum": 1},
        },
        required=("id",),
    )


def _synthesis_input_selector(id_schema: Mapping[str, Any]) -> dict[str, Any]:
    return _closed(
        {
            "id": id_schema,
            "role": _TEXT,
            "revision": {"type": "integer", "minimum": 1},
        },
        required=("id", "role"),
    )


_OWNER_SELECTOR = _selector(_OWNER_SELECTOR_RECORD_ID)
_INTERPRETED_OWNER_SELECTOR = _selector(_INTERPRETED_OWNER_SELECTOR_RECORD_ID)
_SYNTHESIS_INPUT_SELECTOR = _synthesis_input_selector(_SYNTHESIS_INPUT_RECORD_ID)
_CANDIDATE_SELECTOR = _selector(_EXISTING_CANDIDATE_RECORD_ID)
_BRANCH_SELECTOR = _selector(_EXISTING_BRANCH_RECORD_ID)
_CONTEXT_SELECTOR = _selector(_EXISTING_CONTEXT_RECORD_ID)
_CONTEXT_SOURCE_SELECTION = {"oneOf": [
    _closed({"mode": {"const": "treatments"},
             "treatment_ids": _array(_TEXT, nonempty=True)}),
    _closed({"mode": {"const": "whole_context"}}),
]}
_CANDIDATE_BASIS_SELECTOR = _closed({
    **deep_thaw(_INTERPRETED_OWNER_SELECTOR["properties"]),
    "selection": _CONTEXT_SOURCE_SELECTION,
}, required=("id",))
_EXACT_OWNER_REFERENCE = _closed({
    "kind": _enum("mission", "strategy", "branch", "candidate", "context",
                  "evidence", "session", "capture-annotation"),
    "identity": _TEXT, "revision": {"type": "integer", "minimum": 1},
    "payload_sha256": _LOWER_SHA256,
})
_EXACT_CONTEXT_REFERENCE = _closed({
    **deep_thaw(_EXACT_OWNER_REFERENCE["properties"]), "kind": {"const": "context"},
})
_SCIENTIFIC_EXPOSURE_CONTEXT_ID = {
    **_TEXT,
    "pattern": r"^(?!context:)",
    "description": (
        "Use the bare identity of the Context selected for exposure. For a read handle "
        "context:context.family-methods@2, this field is context.family-methods. "
        "The neighboring updates[].context_id instead requires the prefixed selector."
    ),
    "examples": ["mission-science", "context.family-methods"],
}
_SCIENTIFIC_EXPOSURE = _closed({"context_id": _SCIENTIFIC_EXPOSURE_CONTEXT_ID, "treatment_id": _TEXT})
_SCIENTIFIC_SOURCE = _closed({
    "reference": _EXACT_OWNER_REFERENCE,
    "selection": _nullable(_CONTEXT_SOURCE_SELECTION),
    "roles": {**_array(_enum("history", "recognition", "reliance"), nonempty=True),
              "description": "Use reliance when a conclusion needs this step, recognition for relevance or comparison, history for provenance. Combine roles when appropriate."},
    "why": {**_TEXT, "description": "Identify the part used and what would change if it failed. Distinguish inspiration or criticism."},
    "dependency": {**_nullable(_closed({
        "observed_current_reference": _EXACT_OWNER_REFERENCE,
        "change_that_matters": _TEXT, "dependent_judgment": _TEXT,
    })), "description": "Use null for a fixed source, even with reliance. Supply the separate current-head guard only if the judgment requires it."},
})


def _scientific_treatment_schema(*, paired: bool = False) -> dict[str, Any]:
    source = deep_thaw(_SCIENTIFIC_SOURCE)
    if paired:
        source["properties"]["reference"] = {"oneOf": [
            _EXACT_OWNER_REFERENCE, _closed({"source": {"const": "this_evidence"}}),
        ]}
    return _closed({"question": _TEXT, "account": _TEXT,
                    "qualifications": {"type": "array", "items": _TEXT},
                    "sources": _array(source)})


_SCIENTIFIC_TREATMENT = _scientific_treatment_schema()
_SCIENTIFIC_REMOVAL_FIELDS = {
    "remove": _array(_closed({"treatment_id": _TEXT, "reason": _TEXT})),
    "exposure_remove": _array(_closed({**_SCIENTIFIC_EXPOSURE["properties"], "reason": _TEXT})),
}
_SCIENTIFIC_METADATA = {
    "purpose": _TEXT, "question": _TEXT, "known_omissions": _TEXTS,
    "restricted_uses": _TEXTS, "restrictions": _TEXTS,
    # This is the existing Context-owned representation, not a second
    # independence schema. The owner validates its nonempty JSON object.
    "independence_treatment": {"type": "object", "minProperties": 1},
}


def _scientific_updates_schema(*, paired: bool = False) -> dict[str, Any]:
    treatments = {"type": "object", "propertyNames": _TEXT,
                  "additionalProperties": _scientific_treatment_schema(paired=paired)}
    document = _closed({
        "schema_version": {"const": 3}, "kind": {"const": "first_class_context"},
        "project_id": _TEXT, "mission_id": _TEXT, "context_id": _TEXT,
        **_SCIENTIFIC_METADATA, "treatments": treatments,
        "exposed_treatments": {**_array(_SCIENTIFIC_EXPOSURE),
                               "description": "Select treatments from other Contexts. The root exposes its own treatments automatically."},
    })
    patch = _closed({
        "insert": treatments, "replace": treatments,
        **_SCIENTIFIC_REMOVAL_FIELDS,
        "exposure_add": {**_array(_SCIENTIFIC_EXPOSURE),
                         "description": "Expose a treatment from another Context. To add a root-local treatment, use insert alone."},
        "metadata_replace": _closed(_SCIENTIFIC_METADATA, required=()),
    })
    return _array({"oneOf": [
        _closed({"context_id": _CONTEXT_RECORD_ID, "expected_head": {"type": "null"},
                 "create": document, "patch": {"type": "null"}}),
        _closed({"context_id": _CONTEXT_RECORD_ID, "expected_head": _EXACT_CONTEXT_REFERENCE,
                 "create": {"type": "null"}, "patch": patch}),
    ]}, nonempty=True)


_SCIENTIFIC_CONTEXT_INPUT = _closed({
    "mode": {"const": "scientific"}, "updates": _scientific_updates_schema(),
    "exposure_required": _array(_SCIENTIFIC_EXPOSURE),
})
_SCIENTIFIC_CONTINUATION = _closed({
    "updates": _scientific_updates_schema(paired=True),
    "exposure_required": _array(_SCIENTIFIC_EXPOSURE, nonempty=True),
})
_EVIDENCE_PUBLICATION_PAIR = (
    "Supply scientific_continuation and expected_head together for atomic Evidence and Context "
    "publication. Omit both fields for standalone Evidence."
)
_EVIDENCE_PUBLICATION_FIELDS = {
    "expected_head": {**_nullable(_closed({
        **_EXACT_OWNER_REFERENCE["properties"], "kind": {"const": "evidence"},
    })), "description": _EVIDENCE_PUBLICATION_PAIR},
    "scientific_continuation": {**_SCIENTIFIC_CONTINUATION, "description": _EVIDENCE_PUBLICATION_PAIR},
}
_REF = _closed({"id": _CURRENT_OWNER_RECORD_ID, "why": _TEXT})
_DEPENDENCY = _closed(
    {
        "id": _CURRENT_OWNER_RECORD_ID,
        "change_that_matters": _TEXT,
        "dependent_judgment": _TEXT,
    }
)
_INDEPENDENCE = _closed(
    {"purpose": _TEXT, "temporarily_withheld": _TEXTS, "collision_condition": _TEXT}
)
_EXISTING_CAPTURE_SCOPE = _closed(
    {
        "captured_material_id": _CAPTURE_RECORD_ID,
        "artifact_ordinal": {"type": "integer", "minimum": 0},
        "exact_scope": _TEXT,
        "coverage": _enum("partial_artifact", "complete_artifact"),
    }
)
_ADOPTED_NATIVE_LINEAGE = _closed(
    {
        "material_kind": _enum("assignment", "output"),
        "parent_thread_id": _TEXT,
        "child_thread_id": _TEXT,
    }
)
_ADOPTED_ROOT_CAPTURE_SCOPE = _closed(
    {
        "adopted_root_material": _closed(
            {
                "channel": _TEXT,
                "content": _TEXT,
                "native_lineage": _ADOPTED_NATIVE_LINEAGE,
            },
            required=("channel", "content"),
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
_COMPARISON_TEXT = {**_TEXT, "pattern": r"\S"}
_SOURCE_COMPARISON = {
    **_closed({
        "citation": _COMPARISON_TEXT,
        "edition": _nullable(_COMPARISON_TEXT),
        "locator": _COMPARISON_TEXT,
        **{key: _COMPARISON_TEXT for key in TRANSFER_ACCOUNT},
        **{key: {**_COMPARISON_TEXT, "description": meaning}
           for key, meaning in COMPARISON_ASPECTS.items()},
    }, required=SOURCE_COMPARISON_LOCATOR),
    "anyOf": [{"required": list(account)} for account in COMPARISON_ACCOUNTS],
}
_CAPTURE_ANNOTATION_INPUT = _closed(
    {
        "judgment": {"const": "reviewed_no_current_semantic_delta"},
        "annotation_id": _CAPTURE_ANNOTATION_RECORD_ID,
        "captured_material_id": _CAPTURE_RECORD_ID,
        "artifact_ordinal": {"type": "integer", "minimum": 0},
        "exact_scope": _TEXT,
        "coverage": {"const": "complete_artifact"},
        "lifecycle": _enum("active", "removed"),
    }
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
        "refs": _array(_CANDIDATE_BASIS_SELECTOR),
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
        "candidate": _CANDIDATE_SELECTOR,
    }
)
_COMPLETE_TARGET_CLAIM = _closed(
    {
        "target": _enum(*(target.selector for target in TARGETS)),
        "disposition": _enum("proof", "disproof"),
    }
)
_CANDIDATE_INPUT = _closed(
    {
        "candidate_id": _CANDIDATE_RECORD_ID,
        "predecessor": {**_CANDIDATE_SELECTOR, "description": (
            "Select the current head by its unsuffixed ID and revision. For a same-ID edit this "
            "pins the revision you read. For a new linked ID use the predecessor's current head "
            "and repeat that exact selector in genealogy. If it advanced, reread before filing."
        )},
        "proposal_kind": _enum(
            "mathematical_statement",
            "lemma",
            "mechanism",
            "construction",
            "proof_architecture",
        ),
        "exact_statement": {**_TEXT, "description": (
            "Copy the current wording verbatim for a same-ID revision. Put an equivalent explanation "
            "in the accompanying argument or Evidence. A changed theorem belongs under a fresh linked ID."
        )},
        "standing": {**_CANDIDATE_STANDING, "description": (
            "Give the current mathematical standing and its basis. Either can change on the same proposal."
        )},
        "mechanism": {**_TEXT, "description": (
            "For a same-ID edit copy the current mechanism verbatim. Put independent checks or "
            "corrected citations in Evidence and cite its exact revision in supporting_refs."
        )},
        "scope_and_reach": _TEXT,
        "objects": _TEXTS,
        "hypotheses": _TEXTS,
        "domain": _TEXT,
        "quantifiers": _TEXTS,
        "normalization": _TEXTS,
        "argument_edges": _array(_ARGUMENT_EDGE),
        "supporting_refs": {**_array(_CANDIDATE_BASIS_SELECTOR), "description": (
            "Supply all support you intend to retain in this revision, including earlier references "
            "that still apply and any new exact Evidence."
        )},
        "obligations": _TEXTS,
        "gaps": _TEXTS,
        "objections": _TEXTS,
        "circularity_risks": _TEXTS,
        "falsifiers": _TEXTS,
        "discriminators": _TEXTS,
        "limitations": {**_TEXTS, "description": (
            "Retain applicable limitations. Append a qualification or notation erratum here to annotate "
            "the existing proposal without editing its defining fields. Identify the affected passage."
        )},
        "non_inferences": _TEXTS,
        "genealogy": {**_array(_CANDIDATE_GENEALOGY), "description": (
            "Describe how this proposal relates to an exact earlier Candidate revision. When filing "
            "a new ID with an explicit predecessor, include that same ID and revision here. Choose "
            "repair_of when the new proposal corrects the named revision: reading that original shows "
            "linked_repair_candidates. Use successor_of for a subsequent development. A "
            "historical link can name an older revision here even after its head has advanced."
        )},
        "complete_target_claim": _COMPLETE_TARGET_CLAIM,
    },
    required=("candidate_id", "proposal_kind", "exact_statement", "standing"),
)
_BRANCH_RELATION = _closed(
    {
        "relationship": _enum(
            "split_from", "successor_of", "supersedes", "merge_of"
        ),
        "branch": _BRANCH_SELECTOR,
    }
)
_BRANCH_GROUNDS = {
    **_array(_OWNER_SELECTOR, nonempty=True),
    "description": (
        "Cite the retained sources supporting this specific judgment. You can develop "
        "an ungrounded idea in a scientific Context treatment without citing a source."
    ),
}
_BRANCH_FAILURE = _closed(
    {"scope": _TEXT, "finding": _TEXT, "owner_refs": _BRANCH_GROUNDS},
)
_BRANCH_NON_EXCLUSION = _closed(
    {"scope": _TEXT, "statement": _TEXT, "owner_refs": _BRANCH_GROUNDS},
)
_BRANCH_RESIDUE = _closed(
    {"residue": _TEXT, "owner_refs": _BRANCH_GROUNDS},
)
_BRANCH_INTERFACE = _closed(
    {"interface": _TEXT, "owner_refs": _array(_OWNER_SELECTOR)},
    required=("interface",),
)
_BRANCH_REVIVAL = _closed(
    {"condition": _TEXT, "owner_refs": _array(_OWNER_SELECTOR)},
    required=("condition",),
)
_BRANCH_INPUT = _closed(
    {
        "branch_id": _BRANCH_RECORD_ID,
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
        "owner_refs": _array(_OWNER_SELECTOR),
    },
    required=("branch_id", "question", "leverage_fingerprint", "target_hook"),
)
_CAUSAL_INPUT = _closed(
    {
        "source": _OWNER_SELECTOR,
        "decision_consequence": _TEXT,
    },
    required=("source", "decision_consequence"),
)
_SERIOUS_ALTERNATIVE = _closed(
    {
        "relationship": _enum("alternative", "complement"),
        "opportunity": _OWNER_SELECTOR,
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
        "context": _CONTEXT_SELECTOR,
    }
)
_SELECTED_BET = {
    **_closed({
        "bet": {**_TEXT, "description": "State the mathematical inquiry and why pursuing it matters."},
        "discriminator": _TEXT,
        "owner_refs": _array(_OWNER_SELECTOR),
        "formal_request": _FORMAL_REQUEST,
    }, required=("bet",)),
    "if": {"required": ["formal_request"]},
    "then": {"required": ["discriminator"]},
}
_BRANCH_ATTENTION = _closed(
    {
        "branch": _BRANCH_SELECTOR,
        "attention": _enum("active", "available", "dormant", "superseded"),
        "consequence": _TEXT,
    }
)
_CONTEXT_TREATMENT = _closed({"context": _CONTEXT_SELECTOR, "treatment": _TEXT})
_CREATIVITY_TREATMENT = _closed(
    {
        "treatment": _TEXT,
        "decision_consequence": _TEXT,
        "owner_refs": _array(_OWNER_SELECTOR),
    },
    required=("treatment", "decision_consequence"),
)
_STRATEGY_CONDITION = _closed(
    {"condition": _TEXT, "owner_refs": _array(_OWNER_SELECTOR)},
    required=("condition",),
)
_STRATEGY_REPLACEMENT = _closed(
    {
        "mission_continuation": {
            "type": "string",
            "enum": ["continue", "closeout"],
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
        "owner_refs": _array(_OWNER_SELECTOR),
    },
    required=(
        "mission_continuation",
        "integrated_comparison",
        "reconsideration_conditions",
    ),
)
_BET_INDEX = {
    "type": "integer", "minimum": 0,
    "description": "Zero-based row in the selected_bets of the exact base_strategy, before any edits.",
}
_BET_CHANGE = {
    **_closed({
        **_SELECTED_BET["properties"],
        "discriminator": _nullable(_TEXT),
        "formal_request": _nullable(_FORMAL_REQUEST),
    }, required=()),
    "minProperties": 1,
}
_STRATEGY_INPUT = {
    **_closed({
        **_STRATEGY_REPLACEMENT["properties"],
        "base_strategy": {
            "type": "string", "pattern": r"^strategy:[A-Za-z0-9][A-Za-z0-9._:-]{0,191}@[1-9][0-9]*(?![\s\S])",
            "description": "Copy the current Strategy handle from orient. Omitted fields retain their exact base values.",
        },
        "bet_edits": _array({"oneOf": [
            _closed({"at": _BET_INDEX, "set": _BET_CHANGE}),
            _closed({"remove_at": _BET_INDEX}),
            _closed({"add": _SELECTED_BET}),
        ]}, nonempty=True),
    }, required=("mission_continuation",)),
    "oneOf": [{
        "required": ["base_strategy"],
        "properties": {"mission_continuation": {"const": "continue"}},
        "minProperties": 3,
        "not": {"required": ["bet_edits", "selected_bets"]},
    }, {
        "required": _STRATEGY_REPLACEMENT["required"],
        "not": {"anyOf": [{"required": ["base_strategy"]}, {"required": ["bet_edits"]}]},
    }],
}
_SYNTHESIS_INPUT = _SYNTHESIS_INPUT_SELECTOR
_EVIDENCE_CONSEQUENCE = _closed(
    {
        "kind": {"const": "evidence"},
        "evidence_id": _EVIDENCE_RECORD_ID,
        "statement": _TEXT,
        "scope": _TEXT,
        "strength": _TEXT,
        "semantic_role": _TEXT,
        "limitations": _TEXTS,
        "non_inferences": _array(_TEXT, nonempty=True),
        "decision_consequence": _TEXT,
        **_EVIDENCE_PUBLICATION_FIELDS,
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


def _locally_validated_consequence_schema(
    schema: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep semantic ID failures local to one synthesis consequence.

    The projected descriptions and examples still teach every exact ID grammar,
    while MissionInterface resolves those IDs inside the independently
    correctable consequence boundary.  Enforcing the regex at the aggregate
    request boundary would make one malformed consequence suppress valid sibling
    writes, contradicting synthesis's accepted partial-result contract.
    """

    def relax(value: Any) -> Any:
        if isinstance(value, Mapping):
            result = {key: relax(item) for key, item in value.items() if key != "pattern"}
            if "pattern" in value and value.get("type") == "string":
                result.setdefault("minLength", 1)
            return result
        if isinstance(value, list):
            return [relax(item) for item in value]
        return value

    return relax(deep_thaw(schema))


_SYNTHESIS_CONSEQUENCE = {
    "oneOf": [
        _locally_validated_consequence_schema(_EVIDENCE_CONSEQUENCE),
        _locally_validated_consequence_schema(_CANDIDATE_CONSEQUENCE),
    ]
}
_LEGACY_RETRIEVE_INPUT_SCHEMA = {
    "oneOf": [
        _closed(
            {
                "mode": {"const": "search"},
                "purpose": _TEXT,
                "query": _RETRIEVAL_SEARCH_QUERY,
            }
        ),
        _closed(
            {
                "mode": {"const": "read"},
                "purpose": _TEXT,
                "ids": _array(_RETRIEVAL_RECORD_ID, nonempty=True),
            }
        ),
    ]
}
DISCOVERY_RETRIEVE_MODES = ("discover", "discover_batch", "source_read", "discovery_status")
ROOT_RETRIEVE_MODES = (
    "read", "search", "inventory", "checkpoint", "changes_since_checkpoint",
    "hooks", "captures", "proof_attention", "publication_result", "canonical_items",
    *HISTORICAL_RETRIEVE_MODES, *DISCOVERY_RETRIEVE_MODES,
)
ROOT_RETRIEVAL_KINDS = (
    "mission", "strategy", "branch", "candidate", "context", "evidence",
    "session", "capture", "capture-annotation",
)
ROOT_HOOK_CLASSES = ("unresolved", "revival", "recombination", "reconsideration", "reversal")
ROOT_CHECKPOINT_SECTIONS = (
    "summary", "transitive_owner_refs", "causal_pointers", "unresolved_pointers",
    "pending_capture_locators",
)
_ROOT_RETRIEVAL_RECORD_ID = {
    **deep_thaw(_RETRIEVAL_RECORD_ID),
    "pattern": _retrieval_id_pattern("mission|session|" + _RETRIEVAL_OWNER_KINDS, canonical_items=True),
    "description": _RETRIEVAL_RECORD_ID["description"] + (
        " Read canonical:claims/<id> for the effective claim at the selected cut, "
        "@0 for its release seed, or @N for a specific published revision. "
        "For a declared obligation, use canonical:obligations/<obligation id> to read its proof requirements."
    ),
}
_ROOT_PAGE_INPUT = {"page_size": _HISTORICAL_PAGE_SIZE, "cursor": _HISTORICAL_CURSOR}


def _root_query_schema(mode: str, properties: Mapping[str, Any], *, required: Sequence[str] = ()) -> dict[str, Any]:
    return _closed(
        {"mode": {"const": mode}, "purpose": _TEXT, **properties, **_ROOT_PAGE_INPUT},
        required=("mode", "purpose", *required),
    )


_DISCOVERY_COLLECTION = {**_enum("project", "shared-library", "mission-archive"),
    "description": "Select one reader. Project contains local work and acquired literature, shared-library contains published sources, mission-archive contains enrolled earlier research including working and corrected material. Keep the collection on reads and continuations. No claim or authority transfers."}
_DISCOVERY_DELIVERY = {**_enum("early", "complete", "progressive"),
    "description": "Participant searches and continuations default to progressive delivery, even in one collection. Early shortens the wait after useful leads. Complete waits for replies unless a Mission hold intervenes. Pass result.coverage.resume as selection for pending bound pages. Change only delivery on that full selection to adjust the wait."}
_DISCOVERY_QUERY_PROPERTIES = {
    "collection": _DISCOVERY_COLLECTION,
    "collections": {**_array(_DISCOVERY_COLLECTION, nonempty=True),
        "description": "Select a distinct list instead of collection. With neither, explore all applicable enrolled collections. Use coverage.collections for per-collection item_offset, item_count, state, selection and next_cursor. Use usage to see current coverage."},
    "query": {**_TEXT, "description": "For new mathematics describe the operation, constraints and needed conclusion in ordinary language. Leave scope open to find methods in other fields. For known work use terms or double-quoted phrases. Check the original argument."},
    "matching": {**_enum("text", "literal", "description", "combined"), "description": "Omit for parallel text and vector previews across multiple collections. One reader, double quotes or text filters default to text. Choose text for indexed terms without inference, literal for a whole substring, description for deeper semantic ranking or combined for semantic plus whole substring. Each method has its own continuation."},
    "ranking_depth": {**_enum("preview", "full"),
        "description": "Only with explicit description or combined. Choose preview for quick first leads in any scope. Full is the existing deeper default. Delivery controls waiting separately."},
    "text_mode": {**_enum("all", "any"), "description": "Text only. Require all clauses (default) or any clause; ranking exposes matched clauses and proximity, not mathematical applicability."},
    "exclude": {**_array(_TEXT, nonempty=True), "description": "Text only. Exclude passages containing any of these literal phrases."},
    "bibliography": {**_closed({
        "title": _TEXT, "author": _TEXT, "identifier": _TEXT,
        "year_from": {"type": "integer", "minimum": 1, "maximum": 9999},
        "year_to": {"type": "integer", "minimum": 1, "maximum": 9999},
    }, required=()), "description": "Text only. Narrow known source metadata: casefolded title/author/identifier substrings and inclusive publication-year bounds (1–9999). Years use explicitly recorded metadata, including exact four-digit strings; unknown years do not match a year filter and dates are never inferred."},
    "corpora": {**_array(_enum("internal", "external"), nonempty=True),
        "description": "With no collection selected, internal alone searches only project work. External alone searches project and shared literature without prior Mission work. An explicitly named archive uses external."},
    "source_ids": {**_array(_TEXT, nonempty=True), "description": "Exact IDs select one collection, project unless explicitly specified."},
    "revision_scope": _enum("retained", "current"),
}


def _discovery_selections(*, observation: bool) -> list[dict[str, Any]]:
    """One scientific vocabulary, with the installed v1 observer's single-reader scope."""
    if observation:
        collection = {**_DISCOVERY_COLLECTION,
            "description": "Default project index, shared-library for external literature, or mission-archive for separately published research from earlier Missions, including working and corrected material. Use discovery_status for actual coverage. Keep the collection on reads and continuations. No claim or authority transfers."}
        query = {name: _DISCOVERY_QUERY_PROPERTIES[name] for name in (
            "query", "matching", "text_mode", "exclude", "bibliography", "revision_scope",
        )}
        query["collection"] = collection
        # The published v1 observer chooses one reader. Its text query and
        # batch semantics are independent of participant exploration guidance.
        query["query"] = {**query["query"], "description":
            "Text matching defaults to whitespace-separated literal terms; double quotes group an exact phrase. "
            "No synonym inference. Inspect original mathematics before reliance."}
        query["matching"] = {**query["matching"], "description":
            "Single-reader observation defaults to text. Literal selects a whole substring. "
            "Description selects vector ranking. Combined adds literal matching to vector ranking."}
        for name in ("corpora", "source_ids"):
            query[name] = {k: v for k, v in _DISCOVERY_QUERY_PROPERTIES[name].items() if k != "description"}
        status_collection = collection
        delivery = {}
        batch_query = {**query, "matching": _enum("text", "literal")}
        batch_description = "Independent text/literal first pages in one tool call and one scientific/library cut. Each result returns its ordinary discover selection and independently signed continuation. Continue through discover; batches never invoke embeddings."
    else:
        collection = _DISCOVERY_COLLECTION
        status_collection = {**collection, "description": "Omit for all configured readers and their individual coverage."}
        query = batch_query = _DISCOVERY_QUERY_PROPERTIES
        delivery = {"delivery": _DISCOVERY_DELIVERY}
        batch_description = "Independent first pages at one scientific cut and one snapshot per reader. Each query can select its own collections and matching. Unqualified multi-reader questions include vector previews. Pass result.coverage.resume as selection to recover that question’s pending bound pages. Each method retains its own details and later pages."
    return [
        _root_query_schema("discover", {**query, **delivery}, required=("query",)),
        _closed({"mode": {"const": "discover_batch"}, "purpose": _TEXT, **delivery,
                 "queries": {**_array(_closed({
                     **batch_query, "page_size": _HISTORICAL_PAGE_SIZE,
                 }, required=("query",)), nonempty=True), "description": batch_description}},
                required=("mode", "purpose", "queries")),
        _closed({"mode": {"const": "source_read"}, "purpose": _TEXT, "collection": collection,
                 "handle": {"type": "string", "pattern": r"^rd1:[0-9a-f]{64}:.+(?![\s\S])"},
                 "representation": _enum("text", "page_image", "original_info"),
                 "page_number": {"type": "integer", "minimum": 1},
                 "before": {"type": "integer", "minimum": 0, "maximum": 20},
                 "after": {"type": "integer", "minimum": 0, "maximum": 20}},
                required=("mode", "purpose", "handle")),
        _closed({"mode": {"const": "discovery_status"}, "purpose": _TEXT,
                 "collection": status_collection}, required=("mode", "purpose")),
    ]


_DISCOVERY_SELECTIONS = _discovery_selections(observation=False)
_OBSERVATION_DISCOVERY_SELECTIONS = _discovery_selections(observation=True)
_PAGE_IMAGES = _closed({
    "schema_version": {"const": "mathematical_research.page_images.v1"},
    "items": _array(_closed({
        "source_id": _TEXT, "source_sha256": _LOWER_SHA256,
        "page_number": {"type": "integer", "minimum": 1}, "context_id": _TEXT,
        "mime_type": {"const": "image/png"}, "sha256": _LOWER_SHA256,
        "bytes": {"type": "integer", "minimum": 1}, "data_base64": _TEXT,
    }), nonempty=True),
})
_DISCOVERY_RESULT = _closed({
    "mode": _enum(*DISCOVERY_RETRIEVE_MODES), "purpose": _TEXT,
    "project_commit_cut": {"type": "integer", "minimum": 0},
    "state": _enum("present", "none", "unavailable"),
    "snapshot": _nullable({"type": "integer", "minimum": 0}),
    "recipe_id": _nullable(_TEXT), "coverage": {"type": "object"},
    "candidate_scope": {"type": "object"}, "items": _array({"type": "object"}),
    "next_cursor": _nullable(_TEXT),
})


_ROOT_RETRIEVE_INPUT_SCHEMA = {
    "oneOf": [
        *deep_thaw(_DISCOVERY_SELECTIONS),
        {**_root_query_schema("canonical_items", {}),
         "description": "List independently adjudicated intermediate claim publications effective at the first page’s cut. Use read with a returned exact handle to inspect the statement, dependencies and standing. Release-only claims are available by exact read."},
        _closed({"mode": {"const": "publication_result"}, "command_id": _TEXT}),
        _closed({"mode": {"const": "read"}, "purpose": _TEXT,
                 "ids": _array(_ROOT_RETRIEVAL_RECORD_ID, nonempty=True)}),
        _root_query_schema("search", {
            "query": _RETRIEVAL_SEARCH_QUERY,
            "kinds": _array(_enum(*ROOT_RETRIEVAL_KINDS), nonempty=True),
            "fields": _array(_enum(*HISTORICAL_SEARCH_FIELDS), nonempty=True),
        }, required=("query",)),
        _root_query_schema("inventory", {
            "kinds": _array(_enum(*ROOT_RETRIEVAL_KINDS), nonempty=True),
        }),
        _root_query_schema("checkpoint", {
            "checkpoint_id": _TEXT, "section": _enum(*ROOT_CHECKPOINT_SECTIONS),
        }, required=("section",)),
        _root_query_schema("changes_since_checkpoint", {
            "checkpoint_id": _TEXT,
            "kinds": _array(_enum(*ROOT_RETRIEVAL_KINDS), nonempty=True),
            "relations": _array(_enum("new", "advanced", "retired"), nonempty=True),
        }),
        _root_query_schema("hooks", {
            "hook_classes": _array(_enum(*ROOT_HOOK_CLASSES), nonempty=True),
            "query": _RETRIEVAL_SEARCH_QUERY,
            "owner_kinds": _array(_enum(*ROOT_RETRIEVAL_KINDS), nonempty=True),
            "strategy_relation": _enum("any", "directly_referenced", "not_directly_referenced"),
        }),
        _root_query_schema("captures", {
            "query": _RETRIEVAL_SEARCH_QUERY,
            "view": _enum("all", "failed_interval_or_late_output"),
            "epoch_ids": _array(_TEXT, nonempty=True),
            "thread_ids": _array(_TEXT, nonempty=True),
            "capture_kinds": _array(_enum("assignment", "output"), nonempty=True),
            "cut_relation": _enum("any", "at_or_before_latest_checkpoint", "after_latest_checkpoint"),
            "origin_epoch_states": _array(_enum("unbound_to_epoch", "epoch_not_terminal", "checkpointed", "failed_before_checkpoint"), nonempty=True),
            "pending_state": _enum("any", "current_pending", "fully_covered"),
            "late_classifications": _array(_enum("unbound_to_epoch", "epoch_not_terminal", "at_or_before_terminal", "after_checkpoint_terminal", "after_failed_terminal"), nonempty=True),
        }),
        _root_query_schema("proof_attention", {}),
    ]
}
_HISTORICAL_RETRIEVE_INPUT_SCHEMA = {
    "oneOf": [
        *deep_thaw(_LEGACY_RETRIEVE_INPUT_SCHEMA["oneOf"]),
        _closed(
            {
                "mode": {"const": "history_inventory"},
                "purpose": _TEXT,
                "revision_scope": _enum("retained_history", "current_at_cut"),
                "source_families": _HISTORICAL_SOURCE_FAMILIES,
                "page_size": _HISTORICAL_PAGE_SIZE,
                "cursor": _HISTORICAL_CURSOR,
            },
            required=("mode", "purpose"),
        ),
        _closed(
            {
                "mode": {"const": "history_search"},
                "purpose": _TEXT,
                "revision_scope": _enum("retained_history", "current_at_cut"),
                "query": _RETRIEVAL_SEARCH_QUERY,
                "fields": _array(_HISTORICAL_SEARCH_FIELD, nonempty=True),
                "source_families": _HISTORICAL_SOURCE_FAMILIES,
                "page_size": _HISTORICAL_PAGE_SIZE,
                "cursor": _HISTORICAL_CURSOR,
            },
            required=("mode", "purpose", "query", "fields"),
        ),
        _closed(
            {
                "mode": {"const": "history_read"},
                "purpose": _TEXT,
                "ids": _array(_RETRIEVAL_RECORD_ID, nonempty=True),
                "include_raw_bodies": {"type": "boolean"},
            },
            required=("mode", "purpose", "ids", "include_raw_bodies"),
        ),
        _closed(
            {
                "mode": {"const": "history_traverse"},
                "purpose": _TEXT,
                "ids": _array(_RETRIEVAL_RECORD_ID, nonempty=True),
                "relationship_kinds": _array(
                    _HISTORICAL_RELATIONSHIP_KIND,
                    nonempty=True,
                ),
                "page_size": _HISTORICAL_PAGE_SIZE,
                "cursor": _HISTORICAL_CURSOR,
            },
            required=("mode", "purpose", "ids", "relationship_kinds"),
        ),
    ]
}
_ROOT_RETRIEVE_INPUT_SCHEMA["oneOf"].extend(
    deep_thaw(schema)
    for schema in _HISTORICAL_RETRIEVE_INPUT_SCHEMA["oneOf"]
    if schema["properties"]["mode"]["const"] in HISTORICAL_RETRIEVE_MODES
)
_INPUT_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    ORIENT: _closed({}),
    RETRIEVE: _ROOT_RETRIEVE_INPUT_SCHEMA,
    RECORD_CONTEXT: {"oneOf": [_SCIENTIFIC_CONTEXT_INPUT, _closed(
        {
            "context_id": _CONTEXT_RECORD_ID,
            "base_revision": {
                "type": "integer", "minimum": 1,
                "description": "For edits, the revision of this Context you read. Omit only when creating it.",
            },
            "subject": _TEXT,
            "question": _TEXT,
            "material": _array(_REF, nonempty=True),
            "known_omissions": {**_TEXTS, "description": "What this Context has yet to cover or establish."},
            "restricted_uses": {**_TEXTS, "description": "Which conclusions or uses its material cannot support."},
            "restrictions": _TEXTS,
            "dependencies": _array(_DEPENDENCY),
            "independence": _nullable(_INDEPENDENCE),
            "historical_advisory": _nullable(_closed(
                {
                    "assignment_mode": _enum(*HISTORICAL_ASSIGNMENT_MODES),
                    "search_lens": _TEXT,
                    "source_families": _HISTORICAL_SOURCE_FAMILIES,
                    "historical_references": _array(
                        _closed(
                            {
                                "id": _OWNER_SELECTOR_RECORD_ID,
                                "revision": {"type": "integer", "minimum": 1},
                                "why": _TEXT,
                            }
                        )
                    ),
                    "untrusted_material_locators": _array(
                        _closed(
                            {
                                "id": _RETRIEVAL_RECORD_ID,
                                "why": _TEXT,
                                "treatment": {
                                    "const": "untrusted_mathematical_material"
                                },
                            }
                        )
                    ),
                    "known_omissions": _TEXTS,
                    "coverage_limits": _TEXTS,
                }
            )),
        },
        required=("context_id", "subject", "question", "material"),
    )]},
    INTERPRET_MATERIAL: {
        "oneOf": [
            _closed(
                {
                    "evidence_id": _EVIDENCE_RECORD_ID,
                    "capture_scopes": _array(_CAPTURE_SCOPE, nonempty=True),
                    "interpretation": _TEXT,
                    "source_comparisons": {**_array(_SOURCE_COMPARISON, nonempty=True), "description": (
                        "Optional authored comparisons. Cite the exact source or id@revision, edition "
                        "(null if unknown) and part in locator. Supply argument, application and consequence "
                        "for a transfer, or any relevant aspect, even just other_distinctions. Omit unknown "
                        "aspects. Citation alone confers no dependency, verification or authority.")},
                    "scope": _TEXT,
                    "strength": _enum(*_DIRECT_EVIDENCE_STRENGTHS),
                    "limitations": _TEXTS,
                    "significance": _TEXT,
                    "answers_closed_finding": _closed({
                        "candidate": _closed(_CANDIDATE_SELECTOR["properties"]),
                        "finding": _closed(_selector(_EVIDENCE_RECORD_ID)["properties"]),
                        "answer_source_ordinals": _array({"type": "integer", "minimum": 0}, nonempty=True),
                    }),
                    **_EVIDENCE_PUBLICATION_FIELDS,
                },
                required=("evidence_id", "capture_scopes", "interpretation", "scope",
                          "strength", "limitations", "significance"),
            ),
            _CAPTURE_ANNOTATION_INPUT,
        ]
    },
    RECORD_CANDIDATE: _CANDIDATE_INPUT,
    RECORD_BRANCH: _BRANCH_INPUT,
    SYNTHESIZE: _closed(
        {
            "relation_question": _TEXT,
            "inputs": {**_array(_SYNTHESIS_INPUT, minimum=2), "description": (
                "Select at least two distinct Evidence or Candidate revisions. A revision can "
                "play more than one role. Give each role its own row."
            )},
            "compatibility_analysis": _TEXT,
            "derivation_or_incompatibility": _TEXT,
            "scope": _TEXT,
            "strength": _TEXT,
            "dependencies": _array(_INTERPRETED_OWNER_SELECTOR),
            "limitations": {**_TEXTS, "description": (
                "Limits of the comparison. Give each consequence its own applicable qualifications."
            )},
            "non_inferences": _TEXTS,
            "edge_survival": _TEXT,
            "consequences": {**_array(_SYNTHESIS_CONSEQUENCE), "description": (
                "Only accepted consequences create scientific records. An Evidence consequence retains "
                "the comparison, including the input roles and limits. A Candidate keeps its own "
                "reasoning and the exact input and dependency references."
            )},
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

def _complete_proof_example(target: ScientificTarget) -> Mapping[str, Any]:
    return {
        "label": f"Preserve a purported complete proof of the {target.title}",
        "input": {
            "candidate_id": "candidate:purported-complete-proof",
            "proposal_kind": "proof_architecture",
            "exact_statement": target.statement,
            "standing": {
                "status": "open",
                "basis": "The purported proof needs independent checking.",
                "scope": f"Complete proof of the {target.title}.",
            },
            "scope_and_reach": target.statement,
            "complete_target_claim": {"target": target.selector, "disposition": "proof"},
            "non_inferences": ["Filing the argument leaves its mathematical correctness open."],
        },
    }


_TWO_SQUARES_EXAMPLE = {
    "candidate_id": "candidate:two-squares-mod-four",
    "proposal_kind": "lemma",
    "exact_statement": "For all integers a and b, a^2 + b^2 is never 3 modulo 4.",
    "domain": "All pairs of integers.",
    "standing": {"status": "open", "basis": "The square residues modulo 4 are 0 and 1."},
    "supporting_refs": [{"id": "evidence:square-residues-mod-four", "revision": 1}],
    "limitations": ["This condition alone does not characterize sums of two squares."],
}


_MODEL_INPUT_EXAMPLES: Mapping[str, Sequence[Mapping[str, Any]]] = {
    ORIENT: (
        {"label": "Read the current Executive orientation", "input": {}},
    ),
    RETRIEVE: (
        {"label": "Find official intermediate claim revisions",
         "input": {"mode": "canonical_items", "purpose": "Find published lemmas and corrections to inspect."}},
        {
            "label": "Resolve one returned worker result by exact child thread id",
            "input": {
                "mode": "search",
                "purpose": "Resolve the automatically captured returned result.",
                "query": "01a00000-0000-7000-8000-000000000001",
            },
        },
        {
            "label": "Read one exact preserved capture artifact",
            "input": {
                "mode": "read",
                "purpose": "Read the exact captured result selected for interpretation.",
                "ids": ["capture-artifact:raw-capture:" + ("a" * 48) + "#0"],
            },
        },
        {
            "label": "Read one Strategy revision to inspect per-bet UTF-8 byte sizes and owner_refs counts via portfolio_metrics",
            "input": {
                "mode": "read",
                "purpose": "Inspect the Strategy's portfolio_metrics (per-bet UTF-8 byte sizes and owner_refs counts).",
                "ids": ["strategy:mission-wide@2"],
            },
        },
        {"label": "Discover current owner handles without loading their bodies", "input": {"mode": "inventory", "purpose": "Select exact current owner material.", "page_size": 25}},
        {"label": "Read exact checkpoint closure selectors", "input": {"mode": "checkpoint", "purpose": "Select retained checkpoint ground.", "section": "transitive_owner_refs", "page_size": 25}},
        {"label": "Discover factual changes across owner kinds since checkpoint", "input": {"mode": "changes_since_checkpoint", "purpose": "Inspect exact changed identities across owner kinds.", "page_size": 25}},
        {"label": "Discover authored hooks outside current Strategy selection", "input": {"mode": "hooks", "purpose": "Inspect authored alternative research hooks.", "strategy_relation": "not_directly_referenced", "page_size": 25}},
        {"label": "Inspect retained failed-interval and late output descriptors", "input": {"mode": "captures", "purpose": "Inspect retained output relevant to failed-epoch continuity.", "view": "failed_interval_or_late_output", "page_size": 25}},
        {"label": "Refresh exact OPEN A1 attention without specialist authority", "input": {"mode": "proof_attention", "purpose": "Select exact unverified complete-claim attention.", "page_size": 25}},
        {"label": "Discover retained Strategy revisions in pieces", "input": {"mode": "history_inventory", "purpose": "Recover the retained progression behind the current Strategy.", "source_families": ["strategies"], "page_size": 10}},
        {"label": "Find retained Evidence for a scientific question", "input": {"mode": "history_search", "purpose": "Recover relevant work, including results saved before the latest checkpoint.", "query": "endpoint obstruction", "fields": ["content"], "source_families": ["evidence"], "page_size": 10}},
        {"label": "Read one exact retained Strategy revision", "input": {"mode": "history_read", "purpose": "Understand the exact earlier decision and its qualifications.", "ids": ["strategy:mission-wide@2"], "include_raw_bodies": False}},
        {"label": "Follow one Strategy revision to its predecessor and authored sources", "input": {"mode": "history_traverse", "purpose": "Trace the selected decision lineage without scanning the archive.", "ids": ["strategy:mission-wide@3"], "relationship_kinds": ["revision_predecessor", "owner_reference", "strategy_hook"], "page_size": 10}},
    ),
    RECORD_CONTEXT: (
        {
            "label": "Record one shared question-shaped Context using unsuffixed current-owner record ids",
            "input": {
                "context_id": "context:shared-research-question",
                "subject": "A shared mathematical question for two research branches.",
                "question": "Which exact obstruction survives the current normalization?",
                "known_omissions": ["The effect of a second normalization remains open."],
                "restricted_uses": ["This obstruction applies only under the tested normalization."],
                "material": [
                    {
                        "id": "evidence:current-obstruction",
                        "why": "It supplies the indispensable current obstruction.",
                    }
                ],
                "dependencies": [
                    {
                        "id": "strategy:mission-wide",
                        "change_that_matters": "A different surviving obstruction becomes primary.",
                        "dependent_judgment": "The Context question must then be reconsidered.",
                    }
                ],
            },
        },
        {
            "label": "Edit the Context read at revision 3, retaining its omitted qualifications and dependencies",
            "input": {
                "context_id": "context:shared-research-question", "base_revision": 3,
                "subject": "The obstruction under the corrected normalization.",
                "question": "Which bound still applies to the original sequence?",
                "material": [{"id": "evidence:current-obstruction", "why": "It proves the bound under this normalization."}],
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
                        "captured_material_id": "capture:raw-capture:" + ("a" * 48),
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
            "label": "Preserve and interpret a selected source passage as Evidence",
            "input": {
                "evidence_id": "evidence:source-definition",
                "capture_scopes": [
                    {
                        "adopted_root_material": {
                            "channel": "web_search",
                            "content": "Exact passage defining the normalization.",
                        },
                        "exact_scope": "The normalization in the selected passage.",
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
                "annotation_id": "capture-annotation:no-current-delta",
                "captured_material_id": "capture:raw-capture:" + ("a" * 48),
                "artifact_ordinal": 0,
                "exact_scope": "The complete captured artifact.",
                "coverage": "complete_artifact",
                "lifecycle": "active",
            },
        },
    ),
    RECORD_CANDIDATE: (
        {"label": "File an ordinary Candidate with its supporting Evidence", "input": _TWO_SQUARES_EXAMPLE},
        {
            "label": "Add independent support to revision 1 of the same claim, retaining its wording and limits",
            "input": {
                **_TWO_SQUARES_EXAMPLE,
                "predecessor": {"id": "candidate:two-squares-mod-four", "revision": 1},
                "supporting_refs": [
                    *_TWO_SQUARES_EXAMPLE["supporting_refs"],
                    {"id": "evidence:two-squares-parity-derivation", "revision": 1},
                ],
            },
        },
        {
            "label": "File the stronger modulo 8 restriction under a fresh ID linked to the current revision 2",
            "input": {
                "candidate_id": "candidate:two-squares-mod-eight",
                "predecessor": {"id": "candidate:two-squares-mod-four", "revision": 2},
                "proposal_kind": "lemma",
                "exact_statement": "For all integers a and b, a^2 + b^2 modulo 8 belongs to {0, 1, 2, 4, 5}.",
                "domain": "All pairs of integers.",
                "standing": {"status": "open", "basis": "Adding pairs of square residues modulo 8 also excludes 6."},
                "supporting_refs": [{"id": "evidence:square-residues-mod-eight", "revision": 1}],
                "limitations": ["This condition alone does not characterize sums of two squares."],
                "genealogy": [{"relation": "successor_of", "candidate": {"id": "candidate:two-squares-mod-four", "revision": 2}}],
            },
        },
        {
            "label": "Repair a reversed divisibility condition in the defining statement of an earlier Candidate",
            "input": {
                "candidate_id": "candidate:squarefree-product-cases-corrected",
                "predecessor": {"id": "candidate:squarefree-product-cases", "revision": 2},
                "proposal_kind": "lemma",
                "exact_statement": "For a squarefree positive integer b and a prime m, the squarefree part "
                                   "of bm is bm if m does not divide b, and b/m if m divides b.",
                "standing": {"status": "open", "basis": "In the second case the two copies of m form a square."},
                "genealogy": [{"relation": "repair_of", "candidate": {"id": "candidate:squarefree-product-cases", "revision": 2}}],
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
            "label": "Preserve why two estimates do not apply together",
            "input": {
                "relation_question": "Can the two estimates apply at the same real x?",
                "inputs": [
                    {"id": "evidence:first-estimate", "revision": 1, "role": "lower bound"},
                    {"id": "evidence:second-estimate", "revision": 2, "role": "upper bound"},
                ],
                "compatibility_analysis": "The first requires x > 0 and the second requires x < 0.",
                "derivation_or_incompatibility": "No real x satisfies both strict inequalities.",
                "scope": "The two stated domains for the same parameter.",
                "strength": "objection",
                "limitations": ["No change of variables was tested."],
                "edge_survival": "Each estimate retains its own domain.",
                "consequences": [
                    {
                        "kind": "evidence",
                        "evidence_id": "evidence:disjoint-estimate-domains",
                        "statement": "The estimates cannot bound the same value at the same x.",
                        "scope": "Direct combination on the given domains.",
                        "strength": "objection",
                        "semantic_role": "incompatibility",
                        "non_inferences": ["Neither estimate is refuted."],
                    }
                ],
            },
        },
    ),
    RECORD_STRATEGY: (
        {
            "label": "Set the distinguishing test once known. Copy the actual handle and zero-based row from orient.",
            "input": {
                "mission_continuation": "continue",
                "base_strategy": "strategy:mission-wide@7",
                "bet_edits": [{"at": 0, "set": {"discriminator": "Test the identity for the full stated domain."}}],
            },
        },
        {
            "label": "Add a grounded exploratory bet while its distinguishing test is still open.",
            "input": {
                "mission_continuation": "continue",
                "base_strategy": "strategy:mission-wide@7",
                "bet_edits": [{"add": {"bet": "Which joint statistic distinguishes the two constructions? Their marginal moments agree."}}],
            },
        },
        {
            "label": "Replace the entire causal_inputs list with one cited revision. All other Strategy fields carry forward.",
            "input": {
                "mission_continuation": "continue",
                "base_strategy": "strategy:mission-wide@7",
                "causal_inputs": [{
                    "source": {"id": "evidence:first-obstruction", "revision": 1},
                    "decision_consequence": "Test whether the normalized obstruction persists.",
                }],
            },
        },
        {
            "label": "Replace the entire Strategy with this one-bet portfolio; omitted collections become empty.",
            "input": {
                "mission_continuation": "continue",
                "integrated_comparison": "The obstruction branch has the sharpest current discriminator.",
                "selected_bets": [{"bet": "Pursue the obstruction.", "discriminator": "Test it on the normalized domain."}],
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
        "completeness": _enum("complete", "bounded_fragment", "structured_view", "descriptor"),
    }
)
_HISTORICAL_MATCH_PROVENANCE = _closed(
    {
        "field": _enum(*HISTORICAL_SEARCH_FIELDS),
        "query": _TEXT,
    }
)
_HISTORICAL_EDGE_PROVENANCE = _closed(
    {
        "relationship_kind": _enum(*HISTORICAL_RELATIONSHIP_KINDS),
        "source_id": _RETRIEVAL_RECORD_ID,
        "target_id": _RETRIEVAL_RECORD_ID,
        "source_path": _TEXT,
    }
)
_LINKED_CANDIDATES = _closed({
    "as_of_project_commit": {"type": "integer", "minimum": 0},
    "handles": _array(_RETRIEVAL_RECORD_ID),
    "search": _closed({"mode": {"const": "search"}, "purpose": _TEXT,
                       "kinds": {"const": ["candidate"]}, "fields": {"const": ["content"]},
                       "query": _RETRIEVAL_SEARCH_QUERY}),
}, required=("as_of_project_commit", "handles"))
_WORKING_RECORD_NAVIGATION = {
    "newer_revision": _closed({
        "as_of_project_commit": {"type": "integer", "minimum": 0},
        "handle": _RETRIEVAL_RECORD_ID,
    }),
    "linked_repair_candidates": _LINKED_CANDIDATES,
    "linked_complete_target_successors": _LINKED_CANDIDATES,
}
_HISTORICAL_READABLE_ITEM = _closed(
    {
        "id": _TEXT,
        "kind": _TEXT,
        "title": _TEXT,
        "readable_content": _TEXT,
        "completeness": _enum("complete", "bounded_fragment", "structured_view", "descriptor"),
        "trust_class": _enum(
            "canonical_semantic_owner",
            "immutable_capture",
            "untrusted_mathematical_material",
            "structured_relationship",
        ),
        "match_provenance": _array(_HISTORICAL_MATCH_PROVENANCE),
        "edge_provenance": _array(_HISTORICAL_EDGE_PROVENANCE),
        **_WORKING_RECORD_NAVIGATION,
    },
    required=("id", "kind", "title", "readable_content", "completeness", "trust_class",
              "match_provenance", "edge_provenance"),
)
_HISTORICAL_READ_RESULT = _closed(
    {
        "view": {"const": "historical"},
        "purpose": _TEXT,
        "mode": _enum(*HISTORICAL_RETRIEVE_MODES),
        "project_commit_cut": {"type": "integer", "minimum": 0},
        "source_families": _HISTORICAL_SOURCE_FAMILIES,
        "coverage": _closed(
            {
                "meaning": _TEXT,
                "omissions": _TEXTS,
                "limits": _TEXTS,
            }
        ),
        "orientation": {"type": "null"},
        "items": _array(_HISTORICAL_READABLE_ITEM),
        "next_cursor": _nullable(_HISTORICAL_CURSOR),
    }
)
_READ_SELECTOR = _closed({"id": _TEXT, "revision": {"type": "integer", "minimum": 1}})
_STRATEGY_CONNECTION = _closed({"json_pointer": _TEXT, "role": _enum(
    "causal_input", "serious_opportunity", "selected_bet_ground", "branch_attention",
    "context_treatment", "creativity_ground", "reconsideration_ground", "reversal_ground",
    "revival_ground", "strategy_owner_ref", "formal_context",
)})
_RETRIEVE_CALL = _closed({"operation": {"const": "retrieve"}, "input": _ROOT_RETRIEVE_INPUT_SCHEMA})
_USAGE_CALL = _closed({"operation": {"const": "usage"}, "input": _closed({"for_operation": _enum("retrieve", "checkpoint")})})
_FORMAL_REQUEST = _closed({"selected_bet_sha256": _LOWER_SHA256, "bet": _TEXT,
    "discriminator": _TEXT, "purpose": _enum("targeted_falsification", "targeted_verification"), "context_retrieval_handle": _TEXT})
_FORMAL_TERMINAL = _closed({"attempt_id": _TEXT, "attempt_state": _TEXT, "raw_capture_handle": _nullable(_TEXT)})
_ADMISSION_READ_REF = _closed({"id": _TEXT, "revision": {"type": "integer", "minimum": 1}, "retrieval_handle": _TEXT})
_ADMITTED_RESULT = _closed({"target": _enum(*(target.selector for target in TARGETS)), "disposition": _enum("proved", "disproved"),
    "theorem_or_counterexample_claim": _TEXT,
    "candidate_ref": _closed({"mission_id": _TEXT, "candidate_id": _TEXT, "revision": {"type": "integer", "minimum": 1}, "digest_sha256": _LOWER_SHA256}),
    "admission_decision_ref": _closed({"decision_id": _TEXT, "digest_sha256": _LOWER_SHA256})})
_OPEN_A1_ATTENTION = _closed({
    "candidate_ref": _closed({"id": _TEXT, "revision": {"type": "integer", "minimum": 1}, "payload_sha256": _LOWER_SHA256}),
    "retrieval_handle": _TEXT, "claim_disposition": _enum("proof", "disproof", "legacy_unspecified"),
    "stage": _enum("awaiting_a1_review", "awaiting_admission_case", "awaiting_admission_review", "awaiting_admission_decision", "awaiting_external_canonical_rebind"),
    "triage": _nullable(_closed({"disposition": _enum("admission_ready"), "evidence_ref": _READ_SELECTOR, "retrieval_handle": _TEXT})),
    "admission": _nullable(_closed({"case": _ADMISSION_READ_REF,
        "review": _nullable(_closed({**_ADMISSION_READ_REF["properties"], "disposition": _enum(*ADMISSION_REVIEW_DISPOSITIONS)})),
        "decision": _nullable(_closed({**_ADMISSION_READ_REF["properties"], "disposition": _enum("authorize_exact_delta")}))})),
})
_PROOF_ATTENTION = _closed({"open_candidate_a1": _array(_OPEN_A1_ATTENTION), "admitted_result": _nullable(_ADMITTED_RESULT)})
_CHECKPOINT_SUMMARY = _closed({"checkpoint_id": _TEXT, "mission_root_handle": _TEXT,
    "strategy_root_handle": _TEXT, "predecessor_checkpoint_id": _nullable(_TEXT)})
_COUNTS = _closed({key: {"type": "integer", "minimum": 0} for key in ("new", "advanced", "retired")})
_PURPOSE_READ = _closed({"objective": _TEXT, "proof_standard": _TEXT, "non_goals": _TEXTS,
    "closeout_conditions": _closed({"strategy_mission_continuation": _TEXT, "semantic_effect": _TEXT})})
_STRATEGY_READ_FIELDS = ("mission_continuation", "integrated_comparison", "causal_inputs", "serious_opportunities", "selected_bets", "attention_actions", "context_treatment", "creativity_treatment", "reconsideration_conditions", "reversal_conditions", "revival_conditions", "owner_refs")
# Source-change qualifications and exact read have different jobs. Each owner
# keeps its declared qualification fields; arbitrary exact-read fields do not
# expand this projection. Authored mathematics remains literal, not scrubbed.
PUBLICATION_QUALIFICATION_FIELDS = (
    "claim_id", "claim", "change_basis", "review_limitations", "review_non_inferences",
    "decision_limitations", "decision_non_inferences",
)
_CLAIM_PREMISE = _closed({"family": {"const": "claims"}, "identity": _TEXT,
                         "revision": {"type": "integer", "minimum": 0}, "payload_sha256": _LOWER_SHA256})
_EVIDENCE_QUALIFICATION_SUBJECTS = {
    "intermediate_canonical_claim": _closed({
        **{field: {} for field in PUBLICATION_QUALIFICATION_FIELDS},
        "premise_conflicts": _array(_closed({"reason": _enum("stale", "missing", "circular"),
            "expected": _CLAIM_PREMISE, "current": _nullable(_CLAIM_PREMISE), "via": _nullable(_TEXT)}), nonempty=True),
    }, required=PUBLICATION_QUALIFICATION_FIELDS),
    "evidence_meaning": _closed(
        {"statement": _TEXT, "semantic_role": _TEXT, "decision_consequence": _TEXT},
        required=("statement", "semantic_role"),
    ),
    "candidate_a1_triage": _closed({field: {} for field in (
        "candidate_ref", "disposition", "review_finding", "cited_basis",
        "concrete_defects", "no_remaining_material_objection", "limitations",
        "non_inferences",
    )}, required=()),
    "complete_claim_admission_case": _closed({field: {} for field in (
        "candidate_ref", "triage_ref", "candidate_disposition", "exact_claim",
        "source_closure",
    )}, required=()),
    "complete_claim_admission_review": _closed({field: {} for field in (
        "candidate_ref", "case_ref", "disposition", "review_finding",
        "objections", "cited_basis", "prior_review_ref", "objection_resolutions", "reconstruction",
    )}, required=()),
    "complete_claim_admission_decision": _closed({field: {} for field in (
        "candidate_ref", "case_ref", "review_ref", "disposition",
        "decision_basis", "objections", "cited_basis", "verified_reconstruction",
    )}, required=()),
    "purported_complete_route": _closed({field: {} for field in (
        "kind", "candidate_id", "claimed_scope",
    )}, required=()),
}
_SOURCE_OWNER_QUALIFICATION_SCHEMAS = {
    "mission": _closed({field: {} for field in (
        "lifecycle", "effective", "autonomous", "purpose", "scientific_context_id",
    )}, required=()),
    "strategy": _closed({
        **{field: {} for field in _STRATEGY_READ_FIELDS},
        "formal_requests": _array(_FORMAL_REQUEST),
    }, required=()),
    "branch": _closed({field: {} for field in (
        "question", "leverage_fingerprint", "target_hook", "genealogy",
        "scoped_failures", "non_exclusions", "retained_residue",
        "composition_interfaces", "recombination_interfaces",
        "revival_conditions", "nonclaims", "owner_refs",
    )}, required=()),
    "candidate": _closed({field: {} for field in (
        "proposal_kind", "exact_statement", "standing", "mechanism",
        "scope_and_reach", "complete_target_claim", "objects", "hypotheses",
        "domain", "quantifiers", "normalization", "supporting_refs",
        "obligations", "gaps", "objections", "circularity_risks", "falsifiers",
        "discriminators", "limitations", "non_inferences", "genealogy",
        "lifecycle", "claimed_scope", "normalizations", "dependencies",
        "component_evidence_refs", "smallest_falsifier", "full_rh_case",
    )}, required=()),
    "session": _closed({field: {} for field in (
        "lifecycle", "mission_ref", "strategy_ref", "selected_bet_sha256",
        "selected_bet", "context_ref", "terminal_binding",
    )}, required=()),
    "capture-annotation": _closed({field: {} for field in (
        "annotation_id", "capture_id", "exact_scope", "lifecycle", "annotation_kind",
    )}, required=()),
}
_ORIENTATION_CONTENT_REF = _closed({"orientation_path": _TEXT})
_SCIENTIFIC_CONTEXT_VIEW = _closed({
    **_SCIENTIFIC_METADATA,
    "treatments": {"type": "object", "propertyNames": _TEXT,
                   "additionalProperties": _SCIENTIFIC_TREATMENT},
    "exposed_treatments": _array(_SCIENTIFIC_EXPOSURE),
})
_SCIENTIFIC_QUALIFICATION_METADATA = _closed({
    field: _SCIENTIFIC_METADATA[field]
    for field in ("known_omissions", "restricted_uses", "restrictions", "independence_treatment")
})
_LEGACY_CONTEXT_VIEW = _closed({field: {} for field in (
    "purpose", "question", "indispensable_ground", "owner_source_references",
    "known_omissions", "restricted_uses", "independence_treatment", "restrictions",
    "invalidation_conditions", "immutable_historical_references",
    "untrusted_material_locators", "historical_advisory_scope",
)}, required=("purpose", "question", "indispensable_ground", "owner_source_references",
              "known_omissions", "restricted_uses", "independence_treatment",
              "restrictions", "invalidation_conditions"))
_SOURCE_EVIDENCE_QUALIFICATION = {"oneOf": [
    _closed({"subtype": {"const": subtype}, "subject": (
        _closed({**subject["properties"], **{field: {} for field in (
            "objects", "hypotheses", "domain", "normalization", "quantifiers",
            "parent_bet_outcome", "standing", "source_comparisons",
        )}}, required=subject["required"])
        if subtype == "evidence_meaning" else subject),
        "exact_scope": {}, "rigor": {}, "limitations": {}, "non_inferences": {}})
    for subtype, subject in _EVIDENCE_QUALIFICATION_SUBJECTS.items()
]}
_SOURCE_QUALIFICATION = {"anyOf": [
    _closed({"selection": _closed({"mode": {"const": "treatments"},
                                    "treatment_ids": _array(_TEXT, nonempty=True)}),
             "treatments": {"type": "object", "propertyNames": _TEXT,
                            "additionalProperties": _SCIENTIFIC_TREATMENT},
             "context_qualifications": _SCIENTIFIC_QUALIFICATION_METADATA}),
    _closed({"selection": _closed({"mode": {"const": "whole_context"}}),
             "context": {"oneOf": [_SCIENTIFIC_CONTEXT_VIEW, _LEGACY_CONTEXT_VIEW]}}),
    # Non-Context projections retain their owning semantic qualification fields;
    # their kind and exact identity are supplied by current_reference.
    _SOURCE_EVIDENCE_QUALIFICATION,
    *_SOURCE_OWNER_QUALIFICATION_SCHEMAS.values(),
]}
_SCIENTIFIC_READ_CALL = _closed({
    "operation": {"const": "retrieve"},
    "input": _closed({"mode": {"const": "read"}, "purpose": _TEXT,
                      "ids": _array(_ROOT_RETRIEVAL_RECORD_ID, nonempty=True)}),
})
_SCIENTIFIC_UNAVAILABLE = {"oneOf": [
    _closed({"kind": {"const": "context"}, "context_id": _TEXT,
             "treatment_id": _nullable(_TEXT),
             "reason_code": _enum("not_found", "wrong_scope", "unsupported_version", "integrity_failure", "access_denied"),
             "read_call": _nullable(_SCIENTIFIC_READ_CALL)}),
    _closed({"kind": {"const": "source"}, "reference": _EXACT_OWNER_REFERENCE,
             "reason_code": _enum("not_found", "wrong_scope", "unsupported_version", "integrity_failure", "access_denied"),
             "read_call": _nullable(_SCIENTIFIC_READ_CALL)}),
]}
_SCIENTIFIC_ACTIVITY_SINCE_ROOT = _closed({
    "new_published_claim_identities": {"type": "integer", "minimum": 0},
    "revised_published_claims": {"type": "integer", "minimum": 0},
    "strategy_revisions": {"type": "integer", "minimum": 0},
})
_SCIENTIFIC_EXPOSED_CHILD_HEAD = _closed({
    "context_id": _TEXT,
    "treatment_id": _TEXT,
    "head_revision": {"type": "integer", "minimum": 1},
    "updated_at": _TEXT,
})
_SCIENTIFIC_CONTEXT = _closed({
    "state": _enum("unbound", "available", "partial", "unavailable"),
    "binding": _nullable(_closed({"context_id": _TEXT})),
    "root_reference": _nullable(_EXACT_CONTEXT_REFERENCE),
    "root_updated_at": _nullable(_TEXT),
    "purpose": _nullable(_TEXT), "question": _nullable(_TEXT),
    "known_omissions": _TEXTS, "restricted_uses": _TEXTS, "restrictions": _TEXTS,
    "independence_treatment": _nullable(_SCIENTIFIC_METADATA["independence_treatment"]),
    "treatments": _array(_closed({
        "context_reference": _EXACT_CONTEXT_REFERENCE,
        "treatment_id": _TEXT,
        "content": _SCIENTIFIC_TREATMENT,
        "context_qualifications": _SCIENTIFIC_QUALIFICATION_METADATA,
    }, required=("context_reference", "treatment_id", "content"))),
    "source_changes": _array(_closed({
        "cited_reference": _EXACT_OWNER_REFERENCE,
        "current_reference": _nullable(_EXACT_OWNER_REFERENCE),
        "selection": _nullable(_CONTEXT_SOURCE_SELECTION),
        "state": _enum("advanced_same_identity", "premises_require_reconciliation", "no_current_head", "current_unavailable"),
        "affected": _array(_closed({"context_reference": _EXACT_CONTEXT_REFERENCE,
                                     "treatment_id": _TEXT,
                                     "roles": _array(_enum("history", "recognition", "reliance"), nonempty=True)}), nonempty=True),
        "qualification": _nullable(_SOURCE_QUALIFICATION),
        "qualification_ref": _nullable(_ORIENTATION_CONTENT_REF),
        "read_call": _nullable(_SCIENTIFIC_READ_CALL),
    })),
    "activity_since_root": _nullable(_SCIENTIFIC_ACTIVITY_SINCE_ROOT),
    "exposed_child_heads": _array(_SCIENTIFIC_EXPOSED_CHILD_HEAD),
    "unavailable": _array(_SCIENTIFIC_UNAVAILABLE),
})
_STRATEGY_FIELD_REVISIONS = _closed({
    "integrated_comparison": {"type": "integer", "minimum": 1},
    "serious_opportunities": {"type": "integer", "minimum": 1},
    "reconsideration_conditions": {"type": "integer", "minimum": 1},
})
_STRATEGY_PORTFOLIO_COUNTS = _closed({
    "selected_bets": {"type": "integer", "minimum": 0},
    "causal_inputs": {"type": "integer", "minimum": 0},
    "owner_refs": {"type": "integer", "minimum": 0},
})
_EXECUTIVE_ORIENTATION = _closed({
    "schema_version": {"const": "mathematical_research.executive_orientation.v3"},
    "target": {"oneOf": [_closed({"target": {"const": target.selector},
                                "statement": {"const": target.statement},
                                "canonical_status": _enum("open", "proved", "disproved")})
                       for target in TARGETS]},
    "mission": _closed({"handle": _TEXT, "lifecycle": _TEXT, "effective": {"type": "boolean"}, "autonomous": {"type": "boolean"}, "purpose": _PURPOSE_READ, "scientific_context_id": _nullable(_TEXT)}),
    "current_strategy": _closed({
        "handle": _TEXT,
        **{field: {} for field in _STRATEGY_READ_FIELDS},
        "field_revisions": _STRATEGY_FIELD_REVISIONS,
        "portfolio_counts": _STRATEGY_PORTFOLIO_COUNTS,
        "formal_requests": _array(_FORMAL_REQUEST),
    }),
    "scientific_context": _SCIENTIFIC_CONTEXT,
    "continuity": _closed({"checkpoint": _nullable(_CHECKPOINT_SUMMARY),
        "mission_relation_to_checkpoint": _enum("no_checkpoint", "same_revision", "advanced_same_identity", "different_lineage"),
        "strategy_relation_to_checkpoint": _enum("no_checkpoint", "same_revision", "advanced_same_identity", "different_lineage"),
        "mission_strategy_changes_since_checkpoint": _closed({"state": _enum("no_checkpoint", "none", "present"),
            "counts_by_kind": _closed({kind: _COUNTS for kind in ("mission", "strategy")}, required=()), "retrieve_call": _nullable(_RETRIEVE_CALL)}),
        "checkpoint_attention": _closed({"unresolved_pointer_count": {"type": "integer", "minimum": 0}, "retrieve_call": _nullable(_RETRIEVE_CALL)})}),
    "proof_attention": _PROOF_ATTENTION,
    "formal_attention": _array(_closed({**_FORMAL_REQUEST["properties"], "session_state": _enum("not_started", "open", "terminal"), "session_handle": _nullable(_TEXT), "terminal": _nullable(_FORMAL_TERMINAL)})),
    "retrieval": _closed({"usage_call": _USAGE_CALL, "available_modes": _array(_enum(*ROOT_RETRIEVE_MODES)), "recommended_calls": _array(_RETRIEVE_CALL)}),
})
_ROOT_READ_OUTCOME = {"oneOf": [
    _closed({"requested_id": _TEXT, "status": {"const": "readable"}, "id": _TEXT, "kind": _TEXT, "title": _TEXT,
        "readable_content": {"type": "string"}, "completeness": _enum("complete", "structured_view", "complete_declared_semantic_projection"),
        "trust_class": _enum("semantic_owner_projection", "untrusted_raw_material", "custody_descriptor", "authenticated_canonical_item"),
        **_WORKING_RECORD_NAVIGATION},
        required=("requested_id", "status", "id", "kind", "title", "readable_content", "completeness", "trust_class")),
    _closed({"requested_id": _TEXT, "status": _enum("not_found", "unavailable"), "reason": _TEXT, "correction": _TEXT}),
]}
_DESCRIPTOR = _closed({"id": _TEXT, "kind": _TEXT, "title": _TEXT,
    "completeness": _enum("descriptor", "preview"), "trust_class": {"const": "semantic_owner_descriptor"},
    "preview": {"type": "string"}, "match_provenance": _array(_HISTORICAL_MATCH_PROVENANCE),
    **_WORKING_RECORD_NAVIGATION},
    required=("id", "kind", "title", "completeness", "trust_class"))
_CAPTURE_DESCRIPTOR = _closed({"id": _TEXT, "kind": {"const": "capture"}, "title": _TEXT,
    "capture_kind": _enum("assignment", "output"), "origin_epoch_id": _nullable(_TEXT),
    "origin_epoch_state": _enum("unbound_to_epoch", "epoch_not_terminal", "checkpointed", "failed_before_checkpoint"),
    "late_classification": _enum("unbound_to_epoch", "epoch_not_terminal", "at_or_before_terminal", "after_checkpoint_terminal", "after_failed_terminal"),
    "cut_relation": _enum("no_checkpoint", "at_or_before_latest_checkpoint", "after_latest_checkpoint"),
    "pending_state": _enum("current_pending", "fully_covered"),
    "native_lineage": _nullable(_closed({key: _TEXT for key in ("parent_thread_id", "child_thread_id", "root_thread_id")}, required=())),
    "artifacts": _array(_closed({"handle": _TEXT, "ordinal": {"type": "integer", "minimum": 0}, "role": _TEXT, "logical_name": _TEXT, "pending": {"type": "boolean"}})),
    "failed_interval_or_late_output": {"type": "boolean"}, "trust_class": {"const": "custody_descriptor"}, "completeness": {"const": "descriptor"},
    "match_provenance": _array(_HISTORICAL_MATCH_PROVENANCE)},
    required=("id", "kind", "title", "capture_kind", "origin_epoch_id", "origin_epoch_state", "late_classification", "cut_relation", "pending_state", "native_lineage", "artifacts", "failed_interval_or_late_output", "trust_class", "completeness"))
_ROOT_QUERY_ITEMS = {
    "read": _ROOT_READ_OUTCOME,
    "canonical_items": _closed({
        "family": {"const": "claims"}, "identity": _TEXT,
        "revision": {"type": "integer", "minimum": 1}, "payload_sha256": _LOWER_SHA256,
        "handle": _TEXT,
    }),
    "search": {"oneOf": [_DESCRIPTOR, _CAPTURE_DESCRIPTOR]},
    "inventory": {"oneOf": [_DESCRIPTOR, _CAPTURE_DESCRIPTOR]},
    "checkpoint": {"oneOf": [
        _closed({**_CHECKPOINT_SUMMARY["properties"], "counts": _closed({key: {"type": "integer", "minimum": 0} for key in ROOT_CHECKPOINT_SECTIONS if key != "summary"})}),
        _closed({"id": _TEXT, "revision": {"type": "integer", "minimum": 1}, "handle": _TEXT}),
        _closed({"owner_handle": _TEXT, "json_pointer": _TEXT}),
        _closed({"capture_handle": _TEXT, "artifact_handle": _TEXT, "role": _TEXT, "logical_name": _TEXT}),
    ]},
    "changes_since_checkpoint": _closed({"kind": _enum(*ROOT_RETRIEVAL_KINDS), "id": _TEXT, "before_handle": _nullable(_TEXT), "current_handle": _nullable(_TEXT), "changes": _array(_enum("new", "advanced", "retired"), nonempty=True)}),
    "hooks": _closed({"hook_class": _enum(*ROOT_HOOK_CLASSES), "owner_handle": _TEXT, "semantic_field": _TEXT, "json_pointer": _TEXT, "value": {}, "strategy_connections": _array(_STRATEGY_CONNECTION)}),
    "captures": _CAPTURE_DESCRIPTOR,
    "proof_attention": _OPEN_A1_ATTENTION,
}
_ROOT_RETRIEVAL_RESULT = {"oneOf": [
    _closed({"mode": {"const": mode}, "purpose": _TEXT,
        "scope": _closed({"basis": _enum("exact_selection", "immutable_checkpoint", "current_at_first_page", "live_proof_attention"),
                          "checkpoint_id": _nullable(_TEXT), "selection": _ROOT_RETRIEVE_INPUT_SCHEMA}),
        "completeness": _enum("page", "exhausted"), "state": _enum("no_checkpoint", "none", "present"),
        "items": _array(_ROOT_QUERY_ITEMS[mode]), "next_cursor": _nullable(_TEXT),
        **({"admitted_result": _nullable(_ADMITTED_RESULT)} if mode == "proof_attention" else {})})
    for mode in ROOT_RETRIEVE_MODES
    if mode != "publication_result" and mode not in (*HISTORICAL_RETRIEVE_MODES, *DISCOVERY_RETRIEVE_MODES)
]}
_HOST_OWNER_REFERENCE = _closed({
    "kind": _enum("mission", "strategy", "branch", "candidate", "context", "evidence", "session", "capture-annotation"),
    "identity": _TEXT,
    "revision": {"type": "integer", "minimum": 1},
    "payload_sha256": _LOWER_SHA256,
})
_HOST_OPEN_A1 = _closed({
    "candidate_ref": _HOST_OWNER_REFERENCE,
    "retrieval_handle": _TEXT,
    "classification": _enum(*(target.a1_classification for target in TARGETS)),
    "disposition": _enum("proof", "disproof", "legacy_unspecified"),
    "hold_lifecycle": {"const": "open"},
    "canonical_effect": {"const": "none"},
    "mathematical_effect": {"const": "none"},
    "triage": {},
    "admission_rejection": {},
}, required=("candidate_ref", "retrieval_handle", "classification", "disposition",
             "hold_lifecycle", "canonical_effect", "mathematical_effect"))
_HOST_CURRENT_STATE = _closed({
    "schema_version": {"const": "mathematical_research.mission_host_current_state.v2"},
    "project_id": _TEXT,
    "mission_id": _TEXT,
    "observed_project_commit": {"type": "integer", "minimum": 0},
    "mission": _closed({
        "reference": _HOST_OWNER_REFERENCE,
        "summary": _closed({
            "lifecycle": _TEXT, "effective": {"type": "boolean"},
            "autonomous": {"type": "boolean"}, "fence_reason": {},
            "fenced_at": {}, "strategy_ids": _array(_TEXT),
            "purpose": {"type": "object"}, "execution_policy": {"type": "object"},
            "scientific_context_id": _nullable(_TEXT),
        }),
    }),
    "strategy": _closed({
        "reference": _HOST_OWNER_REFERENCE,
        "summary": _closed({
            "mission_continuation": _enum("continue", "pause", "closeout"),
            "integrated_comparison": _TEXT,
            "formal_requests": _array(_FORMAL_REQUEST),
        }),
    }),
    "checkpoint": _nullable(_closed({
        "reference": _closed({"checkpoint_id": _TEXT, "payload_sha256": _LOWER_SHA256}),
        "project_commit": {"type": "integer", "minimum": 0},
        "authoring_epoch_id": _TEXT,
    })),
    "latest_executive_epoch": _nullable(_closed({
        "executive_epoch_id": _TEXT,
        "state": _enum("authorized", "bound", "checkpointed", "failed_before_checkpoint"),
        "goal_thread_id": _nullable(_TEXT),
        "last_event_project_commit": {"type": "integer", "minimum": 0},
        "checkpoint_ref": {},
        "reconciliation": {},
    })),
    "open_candidate_a1": _array(_HOST_OPEN_A1),
    "admitted_result": _nullable(_ADMITTED_RESULT),
    "canonical_authority": _closed({
        "source_commit": {"type": "string", "pattern": r"^[0-9a-f]{40}(?![\s\S])"},
        "canonical_state_sha256": _LOWER_SHA256,
        "canonical_authority_digest": _LOWER_SHA256,
    }),
})
_HOST_AUTHORIZATION_CUT = _closed({
    "project_commit": {"type": "integer", "minimum": 0},
    "current_root_digest": _LOWER_SHA256,
    "transition_head_digest": _nullable(_LOWER_SHA256),
    "canonical_authority_digest": _LOWER_SHA256,
})


def executive_orientation_schema() -> Mapping[str, Any]:
    return deep_freeze(deep_thaw(_EXECUTIVE_ORIENTATION))


def mission_host_snapshot_schema() -> Mapping[str, Any]:
    return deep_freeze(_closed({"schema_version": {"const": "mathematical_research.mission_host_snapshot.v4"},
        "authorization_cut": _HOST_AUTHORIZATION_CUT,
        "current_state": _HOST_CURRENT_STATE, "executive_orientation": _EXECUTIVE_ORIENTATION}))


def validate_mission_host_authorization_cut(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate the private Host cut shape without asserting current freshness."""

    schema = deep_thaw(_HOST_AUTHORIZATION_CUT)
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(
            "mission_host_authorization_cut_invalid",
            location,
            message,
        )
    return deep_freeze(deep_thaw(value))


def validate_executive_orientation(value: Mapping[str, Any]) -> Mapping[str, Any]:
    schema = deep_thaw(executive_orientation_schema())
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError("executive_orientation_invalid", location, message)
    try:
        _validate_scientific_orientation_relationships(value)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise MissionOperationContractError(
            "executive_orientation_invalid", "$.scientific_context", str(exc),
        ) from exc
    return deep_freeze(deep_thaw(value))


def _validate_scientific_orientation_relationships(value: Mapping[str, Any]) -> None:
    """Validate closed projection relationships, without judging the science.

    Treatment bodies are inline. Qualification reuse checks a direct same-response
    location, the full exact current source reference and its authored selection.
    The producer additionally requires identical complete qualification content.
    It never resolves a reference using a second owner read or follows chains.
    """
    science = value["scientific_context"]
    binding, root = science["binding"], science["root_reference"]
    if (None if binding is None else binding["context_id"]) != value["mission"]["scientific_context_id"]:
        raise ValueError("scientific Context binding differs from the Mission")
    if root is not None and (binding is None or root["identity"] != binding["context_id"]):
        raise ValueError("scientific Context root differs from the binding")
    if science["state"] == "unbound":
        if any(science[field] is not None for field in ("binding", "root_reference", "root_updated_at", "purpose", "question", "independence_treatment", "activity_since_root")) or any(science[field] for field in ("treatments", "source_changes", "exposed_child_heads", "unavailable", "known_omissions", "restricted_uses", "restrictions")):
            raise ValueError("unbound scientific Context contains selected content")
        return
    if binding is None:
        raise ValueError("selected scientific Context has no binding")
    if science["state"] == "unavailable":
        if science["root_updated_at"] is not None or science["purpose"] is not None or science["question"] is not None or science["independence_treatment"] is not None or science["activity_since_root"] is not None or any(science[field] for field in ("treatments", "source_changes", "exposed_child_heads", "known_omissions", "restricted_uses", "restrictions")) or not science["unavailable"]:
            raise ValueError("unavailable scientific root has inconsistent content")
    elif root is None or science["root_updated_at"] is None or science["purpose"] is None or science["question"] is None or science["independence_treatment"] is None or science["activity_since_root"] is None or ((science["state"] == "available") != (not science["unavailable"])):
        raise ValueError("scientific Context availability differs from its content")
    seen_exposed_heads: set[tuple[str, str]] = set()
    for child_head in science["exposed_child_heads"]:
        pair = (child_head["context_id"], child_head["treatment_id"])
        if pair in seen_exposed_heads:
            raise ValueError("exposed child heads repeat an exact exposed treatment")
        seen_exposed_heads.add(pair)

    def pointer(reference: Mapping[str, Any]) -> list[str]:
        text = reference["orientation_path"]
        if not text.startswith("/"):
            raise ValueError("same-response reference must be a JSON pointer")
        import re
        if re.search(r"~(?![01])", text):
            raise ValueError("same-response reference has invalid escaping")
        return [part.replace("~1", "/").replace("~0", "~") for part in text[1:].split("/")]

    def index(part: str) -> int:
        if not part.isascii() or not part.isdigit() or str(int(part)) != part:
            raise ValueError("same-response reference requires an exact array index")
        return int(part)

    treatments: dict[tuple[Any, ...], Mapping[str, Any]] = {}
    for entry in science["treatments"]:
        is_deeper = context_reference_key(entry["context_reference"]) != context_reference_key(root)
        if ("context_qualifications" in entry) != is_deeper:
            raise ValueError("only deeper exposed treatments require enclosing Context qualifications")
        key = (*context_reference_key(entry["context_reference"]), entry["treatment_id"])
        if key in treatments:
            raise ValueError("scientific exposure repeats an exact treatment")
        content = entry["content"]
        _validate_scientific_treatment(content, "scientific treatment")
        treatments[key] = content
    seen: set[tuple[Any, ...]] = set()
    for change in science["source_changes"]:
        cited, current, selection = change["cited_reference"], change["current_reference"], change["selection"]
        validate_context_source_selection(cited, selection)
        selection_key = None if selection is None else (selection["mode"], tuple(selection.get("treatment_ids", ())))
        key = (*context_reference_key(cited), selection_key)
        if key in seen:
            raise ValueError("source change repeats an exact source selection")
        seen.add(key)
        if current is not None and (current["kind"], current["identity"]) != (cited["kind"], cited["identity"]):
            raise ValueError("source change substitutes another source identity")
        for affected in change["affected"]:
            treatment_key = (*context_reference_key(affected["context_reference"]), affected["treatment_id"])
            treatment = treatments.get(treatment_key)
            if treatment is None or not {"recognition", "reliance"}.intersection(affected["roles"]):
                raise ValueError("source change names an unexposed or history-only use")
            if not any(source["reference"] == cited and source["selection"] == selection and set(affected["roles"]) == set(source["roles"]) for source in treatment["sources"]):
                raise ValueError("source change differs from the treatment's exact authored use")
        if change["state"] not in {"advanced_same_identity", "premises_require_reconciliation"}:
            if (change["state"] == "no_current_head" and current is not None) or change["qualification"] is not None or change["qualification_ref"] is not None:
                raise ValueError("unavailable source has inconsistent qualification")
            continue
        same_head = change["state"] == "premises_require_reconciliation"
        if current is None or (current == cited) != same_head or ((change["qualification"] is None) == (change["qualification_ref"] is None)):
            raise ValueError("changed source requires one current qualification at its declared revision")
        if not same_head and current["revision"] == cited["revision"]:
            raise ValueError("advanced source requires a new revision")
        qualification = change["qualification"]
        if change["qualification_ref"] is not None:
            path = pointer(change["qualification_ref"])
            if len(path) == 4 and path[:2] == ["scientific_context", "source_changes"] and path[3] == "qualification":
                other = science["source_changes"][index(path[2])]
                if other["qualification"] is None or other["qualification_ref"] is not None or other["current_reference"] != current or other["selection"] != selection:
                    raise ValueError("qualification reference is chained or changes source selection")
                qualification = other["qualification"]
            else:
                raise ValueError("qualification reference must name one direct exact source projection")
        if same_head and (current["kind"] != "evidence" or qualification.get("subtype") != "intermediate_canonical_claim"
                          or not qualification["subject"].get("premise_conflicts")):
            raise ValueError("changed premises require conflicts on the same published mathematical claim")
        if current["kind"] == "context":
            if not isinstance(qualification, Mapping) or qualification.get("selection") != selection:
                raise ValueError("Context qualification changed selected use")
            if selection["mode"] == "treatments":
                selected = qualification.get("treatments")
                if not isinstance(selected, Mapping) or not selected or set(selected) - set(selection["treatment_ids"]):
                    raise ValueError("Context qualification escaped or omitted selected treatments")
                for treatment in selected.values():
                    _validate_scientific_treatment(treatment, "source qualification treatment")
                for missing in set(selection["treatment_ids"]) - set(selected):
                    if not any(item["kind"] == "context" and item["context_id"] == current["identity"] and item["treatment_id"] == missing for item in science["unavailable"]):
                        raise ValueError("missing selected qualification lacks exact unavailability")
            elif "context" not in qualification:
                raise ValueError("whole-Context qualification lacks its declared body")
        else:
            selected_schema = deep_thaw(
                _SOURCE_EVIDENCE_QUALIFICATION
                if current["kind"] == "evidence"
                else _SOURCE_OWNER_QUALIFICATION_SCHEMAS[current["kind"]]
            )
            if not isinstance(qualification, Mapping) or not qualification or _schema_violations(
                qualification, selected_schema, selected_schema, "$.qualification",
            ):
                raise ValueError("source qualification differs from its declared owner projection")


def validate_mission_host_snapshot(value: Mapping[str, Any]) -> Mapping[str, Any]:
    schema = deep_thaw(mission_host_snapshot_schema())
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError("mission_host_snapshot_invalid", location, message)
    frozen = deep_freeze(deep_thaw(value))
    validate_executive_orientation(value["executive_orientation"])
    cut = frozen["authorization_cut"]
    current_state = frozen["current_state"]
    if cut["project_commit"] != current_state["observed_project_commit"]:
        raise MissionOperationContractError(
            "mission_host_snapshot_invalid",
            "$.authorization_cut.project_commit",
            "must equal $.current_state.observed_project_commit",
        )
    if (
        cut["canonical_authority_digest"]
        != current_state["canonical_authority"]["canonical_authority_digest"]
    ):
        raise MissionOperationContractError(
            "mission_host_snapshot_invalid",
            "$.authorization_cut.canonical_authority_digest",
            "must equal the current canonical authority digest",
        )
    return frozen


_SCIENTIFIC_PUBLICATION_RESULT = _closed({
    "schema_version": {"const": "mathematical_research.scientific_publication_result.v1"},
    "command_id": _TEXT, "project_commit": {"type": "integer", "minimum": 0},
    "replayed": {"type": "boolean"}, "semantic_noop": {"type": "boolean"},
    "evidence_reference": _nullable(_closed({
        **_EXACT_OWNER_REFERENCE["properties"], "kind": {"const": "evidence"},
    })),
    "context_references": _array(_EXACT_CONTEXT_REFERENCE),
    "changed_treatments": _array(_closed({
        "context_reference": _EXACT_CONTEXT_REFERENCE, "treatment_id": _TEXT,
        "content": _nullable(_SCIENTIFIC_TREATMENT),
    })),
    "exposure_required": _array(_SCIENTIFIC_EXPOSURE),
    "removals": _array(_closed({
        "previous_context_reference": _EXACT_CONTEXT_REFERENCE,
        "context_reference": _EXACT_CONTEXT_REFERENCE,
        **_SCIENTIFIC_REMOVAL_FIELDS,
    }), nonempty=True),
}, required=("schema_version", "command_id", "project_commit", "replayed", "semantic_noop",
             "evidence_reference", "context_references", "changed_treatments", "exposure_required"))
_ORGANIZATION_ACTIVE_BY_HOLDER_STATE = _closed({
    "running": {"type": "integer", "minimum": 0},
    "suspended": {"type": "integer", "minimum": 0},
    "stopped": {"type": "integer", "minimum": 0},
    "other": {"type": "integer", "minimum": 0},
})
_ORGANIZATION_ASSIGNMENT_COUNTS = _closed({
    "active_by_holder_state": _ORGANIZATION_ACTIVE_BY_HOLDER_STATE,
    "suspended": {"type": "integer", "minimum": 0},
    "completed": {"type": "integer", "minimum": 0},
    "withdrawn": {"type": "integer", "minimum": 0},
})
_COVERAGE_COUNT = {"type": "integer", "minimum": 0}
_COVERAGE_TARGET = {
    "kind": _enum("assignment", "responsibility"), "id": _TEXT,
    "revision": {"type": "integer", "minimum": 1},
    "lifecycle": _enum("active", "suspended", "completed", "withdrawn", "closed"),
}
_COVERAGE_ROW = {
    **_COVERAGE_TARGET,
    "responsibility_id": _TEXT, "holder_participant_id": _TEXT,
    "holder_execution_state": _nullable(_enum("running", "stopped", "suspended", "not_started", "failed")),
    "work_disposition": _enum("continue", "suspend", "stop"),
    "blocked_by": _nullable(_closed(_COVERAGE_TARGET)),
    "changed_at": _TEXT, "purpose": _TEXT, "reason": _TEXT,
}
_RESEARCH_COVERAGE = _closed({
    "counts_by_role": _closed({
        role: _closed({state: _COVERAGE_COUNT for state in ("running", "not_running", "blocked", "ended")})
        for role in ("investigation", "researcher", "helper")
    }),
    "running_researchers": _array(_closed({**_COVERAGE_ROW, "kind": {"const": "assignment"},
        "role": {"const": "researcher"}, "group": {"const": "running"},
        "lifecycle": {"const": "active"}, "holder_execution_state": {"const": "running"},
        "work_disposition": {"const": "continue"}, "blocked_by": {"type": "null"}})),
    "recent_inactive": _array(_closed({**_COVERAGE_ROW, "kind": {"const": "assignment"},
        "role": {"const": "researcher"}, "group": _enum("not_running", "blocked")})),
    "investigations": _array(_closed({**_COVERAGE_ROW, "kind": {"const": "responsibility"},
        "role": {"const": "investigation"}, "group": _enum("running", "not_running", "blocked"),
        "running_researchers": _COVERAGE_COUNT, "treatment_indices": _array(_COVERAGE_COUNT),
        "treatment_count": _COVERAGE_COUNT})),
    "strategy_links": _closed({
        "matches": _array(_closed({"investigation_id": _TEXT, "treatment_index": _COVERAGE_COUNT,
              "field": _enum("selected_bets", "serious_opportunities"), "index": _COVERAGE_COUNT,
              "reference": _TEXT})),
        "total": _COVERAGE_COUNT, "basis": _TEXT,
    }),
    "limits": _closed({"proof_development": {"const": "unknown"}, "scientific_progress": {"const": "unknown"},
                       "bet_staffing": {"const": "unknown"}, "interpretation": _TEXT}),
    "details_call": _closed({"operation": {"const": "list"},
                             "input": _closed({"kind": {"const": "research_coverage"}})}),
    "decisions_call": _closed({"operation": {"const": "list"},
                               "input": _closed({"kind": {"const": "research_decisions"}})}),
})
_ORGANIZATION_SUMMARY = _closed({
    "scope": _enum("mission", "responsibility"),
    "research_coverage": _RESEARCH_COVERAGE,
    "responsibilities": _array(_closed({
        "responsibility_id": _TEXT,
        "lifecycle": _TEXT,
        "holder_participant_id": _TEXT,
        "holder_execution_state": _nullable(_TEXT),
        "governed_assignments": _ORGANIZATION_ASSIGNMENT_COUNTS,
        "governed_researchers": _ORGANIZATION_ASSIGNMENT_COUNTS,
        "supervision_researchers": _COVERAGE_COUNT,
        "supervision_stopped": _COVERAGE_COUNT,
    }, required=("responsibility_id", "lifecycle", "holder_participant_id", "holder_execution_state",
                 "governed_assignments", "governed_researchers"))),
    "assignments_by_role": _closed({
        role: _ORGANIZATION_ASSIGNMENT_COUNTS
        for role in (
            "admitter",
            "admission_reviewer",
            "advisory",
            "candidate_a1_reviewer",
            "closeout",
            "helper",
            "researcher",
        )
    }, required=()),
    "active_non_stopped_assignments": _array(_closed({
        "assignment_id": _TEXT,
        "role": _TEXT,
        "responsibility_id": _TEXT,
        "holder_participant_id": _TEXT,
        "holder_execution_state": _nullable(_TEXT),
        "created_at": _TEXT,
        "work_disposition": _enum("continue", "suspend", "stop"),
    }, required=("assignment_id", "role", "responsibility_id", "holder_participant_id",
                 "holder_execution_state", "created_at"))),
    "active_stopped_assignment_count": {"type": "integer", "minimum": 0},
})
_PARTICIPANT_ORIENTATION = _closed({
    "schema_version": {"const": "mathematical_research.participant_orientation.v1"},
    "mission_id": _TEXT,
    "participant": _closed({"schema_version": {"const": 1}, "project_id": _TEXT,
        "root_identity": _TEXT, "canonical_authority_digest": _LOWER_SHA256,
        "mission_id": _TEXT, "binding": _closed({"participant_id": _TEXT,
            "execution_id": _TEXT, "native_thread_id": _TEXT}),
        "authorization": {"type": "object"}}),
    "scientific_inheritance": _EXECUTIVE_ORIENTATION,
    "organization": {"type": "object"},
    "organization_summary": _nullable(_ORGANIZATION_SUMMARY),
    "continuity": {"const": "continuing_responsibility"},
    "historical_checkpoint_is_current_authority": {"const": False},
})

_READ_RESULTS: Mapping[str, Mapping[str, Any]] = {
    ORIENT: {
        "oneOf": [
            _closed({"orientation": _EXECUTIVE_ORIENTATION}),
            _closed({"orientation": _PARTICIPANT_ORIENTATION}),
            _HISTORICAL_READ_RESULT,
        ]
    },
    RETRIEVE: {
        "oneOf": [
            _DISCOVERY_RESULT,
            _ROOT_RETRIEVAL_RESULT,
            _HISTORICAL_READ_RESULT,
            _SCIENTIFIC_PUBLICATION_RESULT,
            _closed({
                "mode": {"const": "publication_result"},
                "command_id": _TEXT,
                "state": {"const": "not_committed_at_observed_cut"},
                "observed_project_commit": {"type": "integer", "minimum": 0},
                "pending_status": {"const": "unknown"},
            }),
        ]
    },
}
_WRITE_RESULT = _closed(
    {
        "record_id": _TEXT,
        "revision": {"type": "integer", "minimum": 1},
        "semantic_summary": _TEXT,
    },
)
_PUBLICATION_WRITE_RESULT = _closed({
    **_WRITE_RESULT["properties"], "publication": _SCIENTIFIC_PUBLICATION_RESULT,
}, required=("record_id", "revision", "semantic_summary"))
_FORMAL_REQUEST_RESULT = _closed(
    {
        "selected_bet_sha256": _LOWER_SHA256,
        "bet": _TEXT,
        "discriminator": _TEXT,
        "purpose": _enum("targeted_falsification", "targeted_verification"),
        "context_retrieval_handle": _TEXT,
    }
)
_STRATEGY_CARRIED_FORWARD_FIELD = _closed(
    {
        "revision": {"type": "integer", "minimum": 1},
        "carried_forward": {"type": "boolean"},
    }
)
_SELECTED_BETS_CHANGES = {
    "oneOf": [
        _closed({"mode": {"const": "unchanged"}}),
        _closed(
            {
                "mode": {"const": "selective_edit"},
                "removed_base_indices": _array({"type": "integer", "minimum": 0}),
                "added_committed_indices": _array({"type": "integer", "minimum": 0}),
                "updated": _array(
                    _closed(
                        {
                            "base_index": {"type": "integer", "minimum": 0},
                            "committed_index": {"type": "integer", "minimum": 0},
                            "changed_fields": _array(_TEXT, nonempty=True),
                        }
                    )
                ),
            }
        ),
        _closed(
            {
                "mode": {"const": "whole_list_replacement"},
                "base_count": {"type": "integer", "minimum": 0},
                "committed_count": {"type": "integer", "minimum": 0},
                "updated_positions": _array(
                    _closed(
                        {
                            "index": {"type": "integer", "minimum": 0},
                            "changed_fields": _array(_TEXT, nonempty=True),
                        }
                    )
                ),
                "added_positions": _array({"type": "integer", "minimum": 0}),
                "removed_positions": _array({"type": "integer", "minimum": 0}),
            }
        ),
    ]
}
_STRATEGY_WRITE_RESULT = _closed(
    {
        "record_id": _TEXT,
        "revision": {"type": "integer", "minimum": 1},
        "semantic_summary": _TEXT,
        "committed_changes": _array(_TEXT),
        "selected_bets_changes": _SELECTED_BETS_CHANGES,
        "carried_forward_revisions": _closed(
            {
                "integrated_comparison": _STRATEGY_CARRIED_FORWARD_FIELD,
                "serious_opportunities": _STRATEGY_CARRIED_FORWARD_FIELD,
                "reconsideration_conditions": _STRATEGY_CARRIED_FORWARD_FIELD,
            }
        ),
        "formal_requests": _array(_FORMAL_REQUEST_RESULT),
    }
)
_CANDIDATE_A1_RESULT = _closed(
    {
        "candidate_ref": _closed(
            {
                "kind": {"const": "candidate"},
                "identity": _TEXT,
                "revision": {"type": "integer", "minimum": 1},
                "payload_sha256": _LOWER_SHA256,
            }
        ),
        "retrieval_handle": _TEXT,
        "classification": _enum(*(target.a1_classification for target in TARGETS)),
        "disposition": _enum("proof", "disproof", "legacy_unspecified"),
        "hold_lifecycle": _enum("open"),
    }
)
_CANDIDATE_WRITE_RESULT = _closed(
    {
        "record_id": _TEXT,
        "revision": {"type": "integer", "minimum": 1},
        "semantic_summary": _TEXT,
        "open_candidate_a1": _nullable(_CANDIDATE_A1_RESULT),
    }
)
_INTERPRET_RESULT = _closed(
    {
        "records": _array(_PUBLICATION_WRITE_RESULT, nonempty=True),
        "semantic_summary": _TEXT,
        "publication": _SCIENTIFIC_PUBLICATION_RESULT,
    }, required=("records", "semantic_summary"),
)
_SYNTHESIS_REJECTION = _closed(
    {
        "consequence_index": {"type": "integer", "minimum": 0},
        "message": _TEXT,
    }
)
_SYNTHESIS_RESULT = _closed(
    {
        "records": _array(_PUBLICATION_WRITE_RESULT),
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
    RECORD_CONTEXT: {"oneOf": [_WRITE_RESULT, _SCIENTIFIC_PUBLICATION_RESULT]},
    RECORD_CANDIDATE: _CANDIDATE_WRITE_RESULT,
    RECORD_STRATEGY: _STRATEGY_WRITE_RESULT,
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
        "Receive or refresh the current decision-relevant Executive orientation. "
        "Root orient supplies the Mission, independent Mission-wide scientific Context, "
        "complete current Strategy with exact references for deliberate source reads, "
        "proof attention and formal attention, not a capture or all-owner inventory.",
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
            "native result to capture:<id> and its artifact handle. For the root console, "
            "bounded inventory, checkpoint, changes_since_checkpoint, hooks and captures "
            "provide additional handles and descriptors; proof_attention selects proof attention. "
            "The root also has history_inventory, history_search, history_read and history_traverse "
            "for retained revisions and explicit predecessor/source relationships, using the "
            "same historical selections as shared research reads. History is not limited to "
            "changes after the latest checkpoint. Historical inventory/search return compact "
            "descriptors with origin commits and exact history_read selections, not the arguments. "
            "Use history_read to read those exact scientific accounts and their qualifications; "
            "raw artifact bodies require include_raw_bodies true. A not-requested body is not "
            "a denied or missing source. Unavailable selections remain explicit local gaps in "
            "request order; shared integrity failures remain errors. Follow returned cursors at the same query "
            "and fixed cut; one-hop relationships do not establish complete scientific coverage. "
            "Search defaults preserve all declared kinds and fields; contribution-centered "
            "mathematical inquiries explicitly select applicable mathematical kinds. "
            "Capture search is metadata-only. Exact publication_result lookup authenticates "
            "the original committed group, not the latest heads. No receipt returns "
            "not_committed_at_observed_cut with pending_status unknown; it does not establish "
            "that the command failed or is not still waiting/running. These lookups read "
            "committed state without waiting for unrelated saves. Capture pending selects "
            "already-saved material awaiting interpretation, not in-flight capture work. "
            "Use canonical_items to enumerate independently admitted intermediate claim heads at one cut. "
            "Read canonical:claims/<id> for its effective meaning or append @revision for its exact "
            "earlier meaning and standing. Revision zero identifies the release seed. "
            "A subject with a separately reviewed proof criterion includes that criterion and its standing. "
            "Use captures with exact thread_ids filters and page_size/cursor paging when "
            "selecting several capture descriptors. Read consumes only exact selected handles. "
            "For a known Mission record use read, search or internal Discovery. For a new method, analogy "
            "or possible precedent, describe what is known, what must follow and what blocks it. Leave "
            "discover unscoped to explore all applicable collections with parallel text and vector previews. "
            "Respect independent openings. Explicit scope is preserved. Each discover_batch query chooses "
            "its own scope and matching. Check each group and other_method for separate states and cursors. "
            "Choose text for indexed terms without inference, description for deeper vector ranking, "
            "literal for a whole substring or combined for literal plus vector. "
            "With description or combined use ranking_depth=preview for fast leads in any scope. "
            "Pass result.coverage.resume as the selection for missing bound pages, or copy one returned "
            "method selection together with its own cursor. "
            "Use source_read for exact context and original pages; search ranking is not "
            "mathematical applicability or proof."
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
            {
                "code": "mission_material_unavailable",
                "property": "selected_material_availability",
                "failure_scope": "call",
                "correction": "continue_other_material_and_report_exact_artifact",
            },
            *({"code": code, "property": "root_retrieval_selection", "failure_scope": "call", "correction": "refresh_exact_query_without_changing_research_state"} for code in (
                "mission_retrieval_cursor_invalid", "mission_retrieval_context_invalid",
                "mission_retrieval_context_required", "mission_retrieval_wrong_mission",
                "mission_retrieval_not_found",
                "research_read_cursor_invalid", "research_discovery_unavailable",
                "research_discovery_request_invalid",
            )),
        ),
    ),
    _operation(
        RECORD_CONTEXT,
        "record-context",
        (
            "Record consequential Context relevance, limits, and dependencies. One "
            "question-shaped Context may ground several workers; exploratory work "
            "needs Context only if it becomes relied on. To edit an ordinary Context, supply "
            "its observed base_revision, subject, question and complete material. Record gaps in "
            "known_omissions and limits on conclusions in restricted_uses. Omitted "
            "qualification lists, independence, dependencies and advisory scope carry forward. "
            "Supply a list to replace it, including [] to clear it. On a stale edit, reread "
            "and reconcile. Scientific mode applies named "
            "create/patch updates against exact heads; unmentioned treatments survive. "
            "A treatment inserted into the root is immediately visible. Use exposure_add on the "
            "root to expose a treatment held in a different Context. Use exposure_required to "
            "assert which root or deeper treatments must be visible after the edit. "
            "Use retrieve with mode publication_result and the returned command_id to recover "
            "the reasons for a removal. Older receipts can lack reasons. Ending exposure "
            "alone leaves the treatment in its source Context. "
            "Exact source roles, selected Context treatments and qualifications "
            "remain distinct from Strategy selection and mathematical proof."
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
            "Create attributable Evidence by interpreting preserved material within your assignment. "
            f"For strength, choose one of {', '.join(_DIRECT_EVIDENCE_STRENGTHS)}. "
            "State the precise mathematical conclusion in interpretation and its hypotheses and range in scope. "
            "Optional source_comparisons can describe a gain, an unresolved case, a changed rule, "
            "a missing implication, shared inputs, an inspiration or an attempted transfer. "
            "Revising an existing Evidence identity requires its maintenance scope. Role1 or a holder "
            "of that scope can use rh_mission_organization grant_maintenance. A native helper can ask "
            "its parent to arrange the grant for the parent's participant or pass the revision to the maintainer. A distinct "
            "finding can use a new Evidence identity and cite the earlier material. One "
            "Evidence meaning may cite several capture scopes; unrelied captures may "
            "remain pending without an annotation. Optional scientific_continuation with "
            "an exact expected Evidence head pairs only this Evidence, its authored "
            "unfinished question and necessary automatic exposure; ordinary Evidence "
            "does not require Context changes."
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
        (
            "Record an attributable mathematical proposal within your assignment. If it purports "
            "to prove or disprove the Mission's target, file the exact complete_target_claim and available support "
            "immediately. It opens Candidate A1 atomically. Notify the responsible participant "
            "and Role1 with the returned identity. Revise the same proposal's support, argument, "
            "gaps or standing with current maintenance authority. Read the current head first and "
            "submit the full authored content for the next revision. Omission drops an optional "
            "field from that revision. Carry forward the "
            "fields you still intend, including qualifications, sources and any complete-target "
            "declaration that still applies. For a citation or independent check, put its exact Evidence "
            "revision in supporting_refs. Record an erratum on the same proposal in limitations. A helper "
            "can pass the Candidate revision, note and Evidence reference to its parent or use rh_mission_message "
            "to reach the responsible executive or maintainer. If a grant is needed, Role1 or a holder of that "
            "scope can use rh_mission_organization operation grant_maintenance for this Candidate. For a "
            "changed defining statement that corrects the earlier mathematics, file a fresh Candidate using "
            "the repair_of example. Reading the original revision shows the linked repair."
        ),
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
        (
            "Relate interpreted meanings. Without consequences the call neither resolves inputs "
            "nor saves research. Use an Evidence consequence to preserve the comparison, even "
            "when the finding is an incompatibility. For a Candidate, include the reasoning "
            "and qualifications in the proposal itself. Inspect records and indexed rejections "
            "and retry only rejected consequences. An Evidence consequence can pair "
            "scientific_continuation with exact expected heads. Failure stays local to that "
            "group and never delays complete-target Candidate/A1 preservation."
        ),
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
            "Revise the single Mission-wide causal research Strategy. For a selective change, "
            "supply base_strategy from orient, mission_continuation='continue', and the fields to change. "
            "When replacing causal_inputs, put each orient row's source_ref selector (id and revision) "
            "under source alongside decision_consequence. Omit causal_inputs to keep it unchanged. Named fields "
            "replace their full value; bet_edits can instead add a bet, remove a base row, "
            "or set just the named fields on a base row. An explicit [] clears a collection "
            "and null removes an edited bet's formal_request or discriminator. For an exploratory "
            "bet, state its question and mathematical grounds. Omit the discriminator until "
            "you can name a distinguishing test. A formal request requires that test. After stale-base rejection "
            "reread and reconsider. Without base_strategy this is a whole-Strategy replacement: "
            "omitted collections are cleared. Explicitly supply selected_bets when replacing a live portfolio. When owner "
            "material changes the decision, cite the exact relied-on owners through "
            "causal_inputs, context_treatment, or owner_refs; empty collections remain "
            "valid when nothing was relied on. Ordinary Executive authoring records "
            "continue; only the exact admitted-result projection records semantic "
            "closeout. Operational stop and suspension do not rewrite Strategy."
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






def research_read_selection_schema(*, observation: bool = False) -> Mapping[str, Any]:
    # The fixed operator transport has a separate, published v1 mode list.
    # Keep its allowed surface stable when adding Mission research tools.
    working = []
    if not observation:
        from .contribution_retrieval import contribution_selection_schema
        from .scientific_comparison import comparison_selection_schema
        working = [comparison_selection_schema(), contribution_selection_schema()]
    return deep_freeze({"oneOf": [
        *deep_thaw(_OBSERVATION_DISCOVERY_SELECTIONS if observation else _DISCOVERY_SELECTIONS),
        *working,
        *[deep_thaw(item) for item in _ROOT_RETRIEVE_INPUT_SCHEMA["oneOf"]
          if item["properties"]["mode"]["const"] in {"read", "search", "canonical_items"}],
        *[deep_thaw(item) for item in _HISTORICAL_RETRIEVE_INPUT_SCHEMA["oneOf"]
          if item["properties"]["mode"]["const"] in HISTORICAL_RETRIEVE_MODES],
        _closed({"mode": {"const": "selected_context"}, "purpose": _TEXT,
                 "id": {"type": "string", "pattern": r"^context:[A-Za-z0-9][A-Za-z0-9._:-]{0,191}@[1-9][0-9]*(?![\s\S])"},
                 "selection": _CONTEXT_SOURCE_SELECTION}),
    ]})


def research_read_request_schema(*, observation: bool = False) -> Mapping[str, Any]:
    return deep_freeze({"oneOf": [
        _closed({"mode": {"const": "usage"},
                 "topics": _array(_enum(*RESEARCH_READ_USAGE_TOPICS), nonempty=True)},
                required=("mode",)),
        _closed({"mode": {"const": "retrieve"},
                 "selection": research_read_selection_schema(observation=observation)}),
    ]})


def _validate_research_read_value(
    value: Mapping[str, Any], schema: Mapping[str, Any], *, code: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MissionOperationContractError(code, "$", "Research read input must be one object.")
    document = deep_thaw(schema)
    violations = _schema_violations(value, document, document, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(code, location, message)
    return deep_freeze(deep_thaw(value))




def validate_research_read_request(value: Mapping[str, Any], *, observation: bool = False) -> Mapping[str, Any]:
    return _validate_research_read_value(value, research_read_request_schema(observation=observation),
                                         code="research_read_request_invalid")


def research_retrieval_result_schema(*, observation: bool = False) -> Mapping[str, Any]:
    """Shared scientific read payload, independent of caller authority envelopes."""
    working = []
    scoped = [deep_thaw(item) for item in _ROOT_RETRIEVAL_RESULT["oneOf"]
              if item["properties"]["mode"]["const"] in {"read", "search", "canonical_items"}]
    if observation:
        # The v1 wire format also repeats the full selector in the scope
        # echoed by each ordinary result. Keep that echo on the same vocabulary.
        selections = {entry["properties"]["mode"]["const"]: entry
                      for entry in _OBSERVATION_DISCOVERY_SELECTIONS}
        for branch in scoped:
            scope = branch["properties"]["scope"]["properties"]["selection"]
            scope["oneOf"] = [selections.get(item["properties"]["mode"]["const"], item)
                              for item in scope["oneOf"]]
    if not observation:
        from .contribution_retrieval import contribution_result_schema
        from .scientific_comparison import comparison_result_schema, source_checks_schema
        for branch in scoped:
            if branch["properties"]["mode"]["const"] == "read":
                branch["properties"]["source_checks"] = source_checks_schema()
        working = [comparison_result_schema(), contribution_result_schema()]
    return deep_freeze({"oneOf": [
        _DISCOVERY_RESULT,
        *working,
        *scoped,
        _HISTORICAL_READ_RESULT,
        _closed({"mode": {"const": "selected_context"}, "purpose": _TEXT,
                 "items": _array(_ROOT_READ_OUTCOME), "next_cursor": {"type": "null"}}),
    ]})


def research_read_result_schema() -> Mapping[str, Any]:
    envelope = {"schema_version": {"const": "mathematical_research.research_read_result.v2"},
                "project_id": _TEXT, "mission_id": _TEXT,
                "executive_epoch_id": _TEXT, "child_thread_id": _TEXT,
                "project_commit_cut": {"type": "integer", "minimum": 0}}
    return deep_freeze({"oneOf": [
        _closed({**envelope, "mode": {"const": "usage"}, "result": _closed({
            "topics": _closed({topic: _TEXT for topic in RESEARCH_READ_USAGE_TOPICS}, required=()),
            "collections": _array({"type": "object"}),
            "selection_schema": {"type": "object"},
            "source_families": _array(_enum(*RESEARCH_SOURCE_FAMILIES), nonempty=True),
        })}),
        _closed({**envelope, "mode": {"const": "retrieve"},
                 "result": research_retrieval_result_schema(), "page_images": _PAGE_IMAGES},
                required=(*envelope, "mode", "result")),
    ]})


def validate_research_read_result(value: Mapping[str, Any]) -> Mapping[str, Any]:
    return _validate_research_read_value(value, research_read_result_schema(),
                                         code="research_read_result_invalid")


def validate_participant_research_read_result(value: Mapping[str, Any]) -> Mapping[str, Any]:
    envelope = {"schema_version": {"const": "mathematical_research.participant_research_read_result.v1"},
                "mission_id": _TEXT, "participant_id": _TEXT,
                "execution_id": _TEXT, "native_thread_id": _TEXT,
                "project_commit_cut": {"type": "integer", "minimum": 0}}
    retained_result = deep_thaw(research_read_result_schema())["oneOf"][1]["properties"]["result"]
    schema = {"oneOf": [
        _closed({**envelope, "mode": {"const": "usage"}, "result": _closed({
            "collections": _array({"type": "object"}),
            # Optional execution-local projection added by the participant Host.
            "open_discovery": _closed({
                "offers": _array(_closed({
                    "query_excerpt": _TEXT,
                    "continue_request": _closed({"mode": {"const": "retrieve"}, "selection": {"type": "object"}}),
                })),
                "more": {"type": "boolean"},
                "retention": _enum("available", "unconfirmed"),
            }),
            "selection_schema": {"type": "object"},
            "source_families": _array(_enum(*RESEARCH_SOURCE_FAMILIES), nonempty=True),
            "authority": _TEXT,
            "exact_read_guide": _closed({
                "usage_call": _closed({"mode": {"const": "usage"}, "topics": {"const": ["reads"]}}),
                "code_mode": _TEXT,
                "published_research": _TEXT,
            }, required=("usage_call",)),
        }, required=("selection_schema", "source_families", "authority", "collections"))}),
        _closed({**envelope, "mode": {"const": "retrieve"}, "result": retained_result,
                 "page_images": _PAGE_IMAGES}, required=(*envelope, "mode", "result")),
    ]}
    return _validate_research_read_value(value, schema, code="research_read_result_invalid")




def candidate_a1_review_grant_input_schema() -> Mapping[str, Any]:
    """Return the closed root input for one exact direct-child A1 review."""

    return deep_freeze(
        _closed(
            {
                "child_thread_id": _TEXT,
                "assignment": _TEXT,
                "context": _closed(
                    {
                        "id": _EXISTING_CONTEXT_RECORD_ID,
                        "revision": {"type": "integer", "minimum": 1},
                    }
                ),
                "candidate_ref": _closed(
                    {
                        "id": _EXISTING_CANDIDATE_RECORD_ID,
                        "revision": {"type": "integer", "minimum": 1},
                        "payload_sha256": _LOWER_SHA256,
                    }
                ),
            }
        )
    )


def validate_candidate_a1_review_grant_request(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate one root-originating A1 review grant request without owner facts."""

    if not isinstance(value, Mapping):
        raise MissionOperationContractError(
            "candidate_a1_review_grant_request_invalid",
            "$",
            "Candidate A1 review grant request must be one object.",
        )
    schema = deep_thaw(candidate_a1_review_grant_input_schema())
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(
            "candidate_a1_review_grant_request_invalid",
            location,
            message,
        )
    return deep_freeze(deep_thaw(value))


def candidate_a1_review_request_schema() -> Mapping[str, Any]:
    """Return the closed child request union for the separate A1 review plane."""

    evidence_ref = _exact_evidence_ref_schema()
    concrete_defect = _closed(
        {
            "exact_defect": _TEXT,
            "affected_scope": _TEXT,
            "sufficiency_basis": _TEXT,
        }
    )
    return deep_freeze(
        {
            "oneOf": [
                _closed({"mode": {"const": "usage"}}),
                _closed(
                    {
                        "mode": {"const": "retrieve"},
                        "page_size": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 50,
                        },
                        "cursor": _TEXT,
                    },
                    required=("mode",),
                ),
                _closed(
                    {
                        "mode": {"const": "submit"},
                        "disposition": _enum(*CANDIDATE_A1_REVIEW_DISPOSITIONS),
                        "review_finding": _TEXT,
                        "cited_basis": _array(evidence_ref),
                        "concrete_defects": _array(concrete_defect),
                        "no_remaining_material_objection": {"type": "boolean"},
                        "limitations": _TEXTS,
                        "non_inferences": _TEXTS,
                    },
                    required=(
                        "mode",
                        "disposition",
                        "review_finding",
                        "no_remaining_material_objection",
                    ),
                ),
            ]
        }
    )


def validate_candidate_a1_review_request(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate one child-originating request without accepting caller facts."""

    if not isinstance(value, Mapping):
        raise MissionOperationContractError(
            "candidate_a1_review_request_invalid",
            "$",
            "Candidate A1 review request must be one object.",
        )
    schema = deep_thaw(candidate_a1_review_request_schema())
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(
            "candidate_a1_review_request_invalid",
            location,
            message,
        )
    return deep_freeze(deep_thaw(value))


def valid_a1_citation_selector(item: Any) -> bool:
    """A diagnostic may look up a well-formed selector even if its digest is wrong."""
    if not isinstance(item, Mapping):
        return False
    fields = _exact_evidence_ref_schema()["properties"]
    selector = _closed({key: fields[key] for key in ("id", "revision")})
    return not _schema_violations({key: item.get(key) for key in ("id", "revision")}, selector, selector, "$")


def _exact_evidence_ref_schema() -> Mapping[str, Any]:
    return _closed(
        {
            "id": _EVIDENCE_RECORD_ID,
            "revision": {"type": "integer", "minimum": 1},
            "payload_sha256": _LOWER_SHA256,
        }
    )


def _admission_owner_revision_ref_schema() -> Mapping[str, Any]:
    return _closed(
        {
            "kind": _enum("evidence", "context", "branch", "candidate"),
            "identity": _TEXT,
            "revision": {"type": "integer", "minimum": 1},
            "payload_sha256": _LOWER_SHA256,
        }
    )


def admission_case_request_schema() -> Mapping[str, Any]:
    return deep_freeze(
        _closed(
            {
                "candidate_ref": _closed(
                    {
                        "id": _EXISTING_CANDIDATE_RECORD_ID,
                        "revision": {"type": "integer", "minimum": 1},
                        "payload_sha256": _LOWER_SHA256,
                    }
                )
            }
        )
    )


def participant_admission_case_request_schema() -> Mapping[str, Any]:
    """A continuing participant may also open an exact intermediate claim Case."""
    claim_id = {"type": "string", "pattern": rf"^{_CANONICAL_CLAIM_ID}(?![\s\S])"}
    claim_ref = _closed({
        "family": {"const": "claims"},
        "identity": claim_id,
        "revision": {"type": "integer", "minimum": 0},
        "payload_sha256": _LOWER_SHA256,
    })
    intermediate = _closed({
        "claim_id": claim_id,
        "expected_head": _nullable(claim_ref),
        "dependencies": _array(claim_ref),
        "change_basis": _TEXT,
        "second_judgment_reason": _SECOND_JUDGMENT_REASON,
    }, required=("claim_id", "expected_head", "dependencies", "change_basis"))
    opening = _closed({
        **admission_case_request_schema()["properties"],
        "intermediate": {**intermediate, "description": (
            "Open intermediate review of the frozen Candidate's exact lemma or mathematical_statement. "
            "If a construction, mechanism or proof_architecture yields a distinct proposition worth reviewing, "
            "file the proposition under a new linked Candidate ID and select its exact revision here. "
            "Complete claims about the Mission target require their admission-ready A1."
        )},
    }, required=["candidate_ref"])
    request_second_judgment = _closed({
        "case_ref": _exact_evidence_ref_schema(),
        "second_judgment_reason": _SECOND_JUDGMENT_REASON,
    })
    return deep_freeze({"oneOf": [opening, request_second_judgment]})


def _validate_admission_contract_request(
    value: Mapping[str, Any],
    *,
    schema: Mapping[str, Any],
    code: str,
    label: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MissionOperationContractError(code, "$", f"{label} must be one object.")
    thawed = deep_thaw(schema)
    violations = _schema_violations(value, thawed, thawed, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(code, location, message)
    return deep_freeze(deep_thaw(value))


def validate_admission_case_request(value: Mapping[str, Any]) -> Mapping[str, Any]:
    return _validate_admission_contract_request(
        value,
        schema=admission_case_request_schema(),
        code="admission_case_request_invalid",
        label="Admission Case request",
    )


def validate_participant_admission_case_request(value: Mapping[str, Any]) -> Mapping[str, Any]:
    return _validate_admission_contract_request(
        value,
        schema=participant_admission_case_request_schema(),
        code="admission_case_request_invalid",
        label="Participant Admission Case request",
    )


def _admission_grant_input_schema() -> Mapping[str, Any]:
    return _closed(
        {
            "child_thread_id": _TEXT,
            "assignment": _TEXT,
            "context": _closed(
                {
                    "id": _EXISTING_CONTEXT_RECORD_ID,
                    "revision": {"type": "integer", "minimum": 1},
                }
            ),
            "case_ref": _exact_evidence_ref_schema(),
        }
    )


def validate_admission_review_grant_request(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    return _validate_admission_contract_request(
        value,
        schema=_admission_grant_input_schema(),
        code="admission_review_grant_request_invalid",
        label="Admission Review grant request",
    )


def validate_admission_decision_grant_request(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    return _validate_admission_contract_request(
        value,
        schema=_admission_grant_input_schema(),
        code="admission_decision_grant_request_invalid",
        label="Admission Decision grant request",
    )


def _admission_material_objection_schema() -> Mapping[str, Any]:
    return _closed(
        {
            "exact_objection": _TEXT,
            "affected_scope": _TEXT,
            "materiality_basis": _TEXT,
        }
    )


INTERMEDIATE_REVIEW_GUIDANCE = (
    "For an intermediate claim, put your mathematical derivation in review_finding and its sources in cited_basis. "
    "Reserve the reconstruction field for a favorable complete-target Review."
)
_SECOND_JUDGMENT_REASON = {
    "type": "string", "minLength": 1, "pattern": r"\S",
    "description": "Where one intermediate Review ordinarily suffices, name the pivotal mathematical issue that warrants a separate admitter.",
}
INTERMEDIATE_DECISION_GUIDANCE = (
    "For an intermediate claim, explain the decisive inference in decision_basis. "
    "Reserve verified_reconstruction for a complete-target authorization."
)


def admission_review_request_schema() -> Mapping[str, Any]:
    return deep_freeze(
        {
            "oneOf": [
                _closed({"mode": {"const": "usage"}}),
                _closed(
                    {
                        "mode": {"const": "retrieve"},
                        "page_size": {"type": "integer", "minimum": 1, "maximum": 50},
                        "cursor": _TEXT,
                    },
                    required=("mode",),
                ),
                _closed(
                    {
                        "mode": {"const": "submit"},
                        "disposition": _enum(*ADMISSION_REVIEW_DISPOSITIONS),
                        "review_finding": {**_TEXT, "description": INTERMEDIATE_REVIEW_GUIDANCE},
                        "second_judgment_reason": _SECOND_JUDGMENT_REASON,
                        "reconstruction": _closed({
                            "hypotheses": {**_TEXT, "description": "State the assumptions and domains actually checked."},
                            "derivation": {**_TEXT, "description": "For a favorable complete-target Review only. Give your independent decisive inference and cite exact sources in cited_basis."},
                            "conclusion": {**_TEXT, "description": "State the result your derivation establishes, including its scope."},
                        }),
                        "objections": _array(_admission_material_objection_schema()),
                        "objection_resolutions": _array(_closed({
                            "objection_index": {"type": "integer", "minimum": 0},
                            "resolution": _TEXT,
                            "cited_basis": _array(_admission_owner_revision_ref_schema(), nonempty=True),
                        }), nonempty=True),
                        "cited_basis": _array(
                            _admission_owner_revision_ref_schema()
                        ),
                        "limitations": _TEXTS,
                        "non_inferences": _TEXTS,
                    },
                    required=("mode", "disposition", "review_finding"),
                ),
            ]
        }
    )


def validate_admission_review_request(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    return _validate_admission_contract_request(
        value,
        schema=admission_review_request_schema(),
        code="admission_review_request_invalid",
        label="Admission Review request",
    )


def admission_decision_request_schema() -> Mapping[str, Any]:
    return deep_freeze(
        {
            "oneOf": [
                _closed({"mode": {"const": "usage"}}),
                _closed(
                    {
                        "mode": {"const": "retrieve"},
                        "page_size": {"type": "integer", "minimum": 1, "maximum": 50},
                        "cursor": _TEXT,
                    },
                    required=("mode",),
                ),
                _closed(
                    {
                        "mode": {"const": "submit"},
                        "disposition": {"const": "authorize_exact_delta"},
                        "decision_basis": {**_TEXT, "description": INTERMEDIATE_DECISION_GUIDANCE},
                        "verified_reconstruction": {**_LOWER_SHA256, "description": "For a complete-target authorization, copy the exact independent Review's payload_sha256 from retrieval. Explain in decision_basis how its reconstruction establishes the frozen claim."},
                        "limitations": _TEXTS,
                        "non_inferences": _TEXTS,
                    },
                    required=("mode", "disposition", "decision_basis"),
                ),
                _closed(
                    {
                        "mode": {"const": "submit"},
                        "disposition": {"const": "reject"},
                        "decision_basis": _TEXT,
                        "objections": _array(
                            _admission_material_objection_schema(), nonempty=True
                        ),
                        "cited_basis": _array(
                            _admission_owner_revision_ref_schema(), nonempty=True
                        ),
                        "limitations": _TEXTS,
                        "non_inferences": _TEXTS,
                    },
                    required=(
                        "mode",
                        "disposition",
                        "decision_basis",
                        "objections",
                        "cited_basis",
                    ),
                ),
            ]
        }
    )


def validate_admission_decision_request(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    return _validate_admission_contract_request(
        value,
        schema=admission_decision_request_schema(),
        code="admission_decision_request_invalid",
        label="Admission Decision request",
    )


def admission_host_grant_input_schema() -> Mapping[str, Any]:
    """Project one root-only selector over the two exact Admission grant owners."""

    grant = deep_thaw(_admission_grant_input_schema())
    return deep_freeze(
        _closed(
            {
                "role": _enum(*ADMISSION_HOST_GRANT_ROLES),
                **grant["properties"],
            }
        )
    )


def admission_child_request_schema() -> Mapping[str, Any]:
    """Project one child alias whose live grant selects reviewer or admitter."""

    review = deep_thaw(admission_review_request_schema())["oneOf"]
    decision = deep_thaw(admission_decision_request_schema())["oneOf"]
    return deep_freeze(
        {
            "oneOf": [
                review[0],
                review[1],
                review[2],
                decision[2],
                decision[3],
            ]
        }
    )


def _semantic_request_schema(
    operation: str,
    *,
    historical_read: bool,
) -> Mapping[str, Any]:
    item = mission_operation(operation)
    input_schema = (
        _HISTORICAL_RETRIEVE_INPUT_SCHEMA
        if historical_read and operation == RETRIEVE
        else item["semantic_input_schema"]
    )
    schema = _closed(
        {
            "schema_version": {"const": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION},
            "operation": {"const": operation},
            "input": input_schema,
        }
    )
    schema["description"] = str(item["purpose"])
    return deep_freeze(schema)


def _project_candidate_subject(operation: str, schema: Mapping[str, Any], target: ScientificTarget) -> Mapping[str, Any]:
    """Display the actual subject wherever the root console can file a Candidate."""
    if operation not in (RECORD_CANDIDATE, SYNTHESIZE):
        return schema
    projected = deep_thaw(schema)
    if operation == SYNTHESIZE:
        variants = projected["properties"]["consequences"]["items"]["oneOf"]
        candidate = next(entry["properties"]["candidate"] for entry in variants if "candidate" in entry["properties"])
    else:
        candidate = projected
    candidate["properties"]["complete_target_claim"]["properties"]["target"] = {"const": target.selector}
    return deep_freeze(projected)


def semantic_request_schema(operation: str, *, project_id: str = RH.project_id) -> Mapping[str, Any]:
    """Return the subject-bound root-console request schema, including retained-history reads."""

    schema = deep_thaw(_semantic_request_schema(operation, historical_read=False))
    schema["properties"]["input"] = _project_candidate_subject(operation, schema["properties"]["input"], for_project(project_id))
    return deep_freeze(schema)


def semantic_result_schema(operation: str) -> Mapping[str, Any]:
    item = mission_operation(operation)
    errors = item["errors"]
    error = _closed(
        {
            "code": _enum(*(entry["code"] for entry in errors)),
            "message": _TEXT,
            "location": _TEXT,
            "property": _enum(*(entry["property"] for entry in errors)),
            "failure_scope": _enum(*(entry["failure_scope"] for entry in errors)),
            "correction": _enum(*(entry["correction"] for entry in errors)),
        },
        required=("code", "message", "property", "failure_scope", "correction"),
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
                        **({"page_images": _PAGE_IMAGES} if operation == RETRIEVE else {}),
                    }, required=(*common, "status", "result", "error"),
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


def _validated_tool_name(tool_name: str) -> str:
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise MissionOperationContractError(
            "mission_operation_projection_invalid",
            "$.tool_name",
            "tool_name must be a non-empty string.",
        )
    return tool_name


def _projected_semantic_input_schema(
    operation: str,
    *,
    target: ScientificTarget,
    historical_read: bool,
    admitted_result_closeout: bool,
) -> Mapping[str, Any]:
    if historical_read and operation == RETRIEVE:
        return _HISTORICAL_RETRIEVE_INPUT_SCHEMA
    schema = mission_operation(operation)["semantic_input_schema"]
    if operation != RECORD_STRATEGY:
        return _project_candidate_subject(operation, schema, target)
    projected = deep_thaw(_STRATEGY_REPLACEMENT if admitted_result_closeout else schema)
    projected["properties"]["mission_continuation"]["enum"] = [
        "closeout" if admitted_result_closeout else "continue"
    ]
    return deep_freeze(projected)


def _model_operation_guide(
    operation: str,
    *,
    tool_name: str,
    target: ScientificTarget,
    historical_read: bool,
    admitted_result_closeout: bool,
) -> dict[str, Any]:
    item = mission_operation(operation)
    examples = []
    inputs = _MODEL_INPUT_EXAMPLES[operation]
    if operation == RECORD_CANDIDATE:
        inputs = (*inputs, _complete_proof_example(target))
    for example in inputs:
        example_input = deep_thaw(example["input"])
        example_label = str(example["label"])
        if operation == RECORD_STRATEGY:
            if admitted_result_closeout and "base_strategy" in example_input:
                continue
            example_input["mission_continuation"] = (
                "closeout" if admitted_result_closeout else "continue"
            )
            if admitted_result_closeout:
                example_input.pop("selected_bets", None)
                example_label = "Record the exact admitted-result Mission closeout"
                example_input["integrated_comparison"] = (
                    "The exact current admitted result resolves the Mission target."
                )
                example_input["reconsideration_conditions"] = [
                    {
                        "condition": (
                            "Reconsider only if the exact admitted-result authority "
                            "is no longer current."
                        )
                    }
                ]
        examples.append(
            {
                "label": example_label,
                "call": {
                    "operation": operation,
                    "input": example_input,
                },
            }
        )
    return {
        "schema_version": MISSION_MODEL_USAGE_SCHEMA_VERSION,
        "tool": tool_name,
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
        "input_schema": deep_thaw(
            _projected_semantic_input_schema(
                operation,
                target=target,
                historical_read=historical_read,
                admitted_result_closeout=admitted_result_closeout,
            )
        ),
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


def _project_model_usage(
    allowed_operations: Iterable[str] | None = None,
    *,
    for_operation: str | None = None,
    tool_name: str = "rh_mission",
    target: ScientificTarget,
    historical_read: bool,
    admitted_result_closeout: bool,
) -> Mapping[str, Any]:
    allowed = _subset(allowed_operations)
    tool_name = _validated_tool_name(tool_name)
    if for_operation is not None:
        if for_operation not in allowed:
            raise MissionOperationContractError(
                "mission_operation_not_allowed",
                "$.input.for_operation",
                f"Operation {for_operation!r} is outside the authorized subset.",
            )
        return deep_freeze(
            _model_operation_guide(
                for_operation,
                tool_name=tool_name,
                target=target,
                historical_read=historical_read,
                admitted_result_closeout=admitted_result_closeout,
            )
        )
    return deep_freeze(
        {
            "schema_version": MISSION_MODEL_USAGE_SCHEMA_VERSION,
            "tool": tool_name,
            "status": "ok",
            "purpose": (
                "Use one zero-effect handshake to learn the exact worker-facing "
                "Mission command grammar before issuing a semantic owner operation."
            ),
            "command_grammar": '{"operation":"<usage-or-semantic-operation>","input":{...}}',
            "safe_first_calls": [
                {
                    "label": "List the authorized semantic operations",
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
                    "meaning": "The selected operation is outside this authorized projection.",
                },
            ],
        }
    )


def project_model_usage(
    allowed_operations: Iterable[str] | None = None,
    *,
    for_operation: str | None = None,
    tool_name: str = "rh_mission",
    project_id: str = RH.project_id,
) -> Mapping[str, Any]:
    """Project the zero-effect root-console handshake from the semantic owner."""

    return _project_model_usage(
        allowed_operations,
        for_operation=for_operation,
        tool_name=tool_name,
        target=for_project(project_id),
        historical_read=False,
        admitted_result_closeout=False,
    )


def _project_model_operations(
    allowed_operations: Iterable[str] | None = None,
    *,
    tool_name: str = "rh_mission",
    target: ScientificTarget,
    historical_read: bool,
    admitted_result_closeout: bool,
) -> Mapping[str, Any]:
    allowed = _subset(allowed_operations)
    tool_name = _validated_tool_name(tool_name)
    input_schema = {
        "type": "object",
        "description": (
            f"{target.title} Mission console. The zero-effect usage command teaches the exact "
            "input for one authorized semantic operation. Every non-usage operation "
            "executes immediately through the Mission owner."
        ),
        "additionalProperties": False,
        "properties": {
            "operation": {
                "type": "string",
                "enum": [MISSION_MODEL_USAGE_OPERATION, *allowed],
                "description": (
                    "Use usage for safe interface discovery; the remaining values "
                    "are the authorized immediate Mission semantic operations."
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
            "index": deep_thaw(
                _project_model_usage(
                    allowed,
                    tool_name=tool_name,
                    target=target,
                    historical_read=historical_read,
                    admitted_result_closeout=admitted_result_closeout,
                )
            ),
            "operation_guides": {
                operation: deep_thaw(
                    _project_model_usage(
                        allowed,
                        for_operation=operation,
                        tool_name=tool_name,
                        target=target,
                        historical_read=historical_read,
                        admitted_result_closeout=admitted_result_closeout,
                    )
                )
                for operation in allowed
            },
        },
    }
    return deep_freeze(projection)


def project_model_operations(
    allowed_operations: Iterable[str] | None = None,
    *,
    tool_name: str = "rh_mission",
    project_id: str = RH.project_id,
) -> Mapping[str, Any]:
    """Project the root console; delegated history is projected only by its owner."""

    return _project_model_operations(
        allowed_operations,
        tool_name=tool_name,
        target=for_project(project_id),
        historical_read=False,
        admitted_result_closeout=False,
    )


def project_mission_host_model_projection(*, project_id: str = RH.project_id) -> Mapping[str, Any]:
    """Project the root console and its separate delegated specialist planes."""

    return deep_freeze(
        {
            "schema_version": MISSION_HOST_MODEL_PROJECTION_SCHEMA_VERSION,
            "root_tool": {
                "name": "rh_mission",
                "model_projection": deep_thaw(project_model_operations(project_id=project_id)),
            },
            "closeout_root_tool": {
                "name": "rh_mission",
                "model_projection": deep_thaw(
                    _project_model_operations(
                        (RECORD_STRATEGY, CHECKPOINT),
                        tool_name="rh_mission",
                        target=for_project(project_id),
                        historical_read=False,
                        admitted_result_closeout=True,
                    )
                ),
            },
            "research_read_tool": {
                "name": "rh_mission_research_read",
                "page_tool_name": "rh_mission_research_read_page",
                "request_schema": deep_thaw(research_read_request_schema()),
            },
            "candidate_a1_review_tool": {
                "name": "rh_mission_a1_review",
                "grant_tool_name": "rh_mission_a1_review_grant",
                "page_tool_name": "rh_mission_a1_review_page",
                "grant_input_schema": deep_thaw(
                    candidate_a1_review_grant_input_schema()
                ),
                "request_schema": deep_thaw(candidate_a1_review_request_schema()),
            },
            "admission_tool": {
                "name": "rh_mission_admission",
                "open_tool_name": "rh_mission_admission_open",
                "grant_tool_name": "rh_mission_admission_grant",
                "page_tool_name": "rh_mission_admission_page",
                "case_input_schema": deep_thaw(admission_case_request_schema()),
                "participant_case_input_schema": deep_thaw(participant_admission_case_request_schema()),
                "grant_input_schema": deep_thaw(
                    admission_host_grant_input_schema()
                ),
                "request_schema": deep_thaw(admission_child_request_schema()),
            },
        }
    )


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
        "helper_reasoning_effort",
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


def _candidate_argument_authority_paths(
    request: Mapping[str, Any],
) -> frozenset[tuple[str | int, ...]]:
    """Locate only the two typed mathematical containers in a root request.

    Shape validation remains with the existing Candidate schema, including its
    synthesis consequence-local selector handling. This is not a schema bypass
    or a recursive exemption for the contents of mathematical authority.
    """
    semantic_input = request.get("input")
    if not isinstance(semantic_input, Mapping):
        return frozenset()
    candidates: list[tuple[tuple[str | int, ...], Mapping[str, Any]]] = []
    if request.get("operation") == RECORD_CANDIDATE:
        candidates.append((("input",), semantic_input))
    elif request.get("operation") == SYNTHESIZE:
        consequences = semantic_input.get("consequences")
        if isinstance(consequences, (list, tuple)):
            for index, consequence in enumerate(consequences):
                if (
                    isinstance(consequence, Mapping)
                    and consequence.get("kind") == "candidate"
                    and isinstance(consequence.get("candidate"), Mapping)
                ):
                    candidates.append((
                        ("input", "consequences", index, "candidate"),
                        consequence["candidate"],
                    ))
    paths: set[tuple[str | int, ...]] = set()
    for parent, candidate in candidates:
        edges = candidate.get("argument_edges")
        if isinstance(edges, (list, tuple)):
            for index, edge in enumerate(edges):
                if isinstance(edge, Mapping):
                    paths.add((*parent, "argument_edges", index, "authority"))
    return frozenset(paths)


def _owner_fact_violation(
    value: Any,
    location: str = "$",
    *,
    mathematical_authority_paths: frozenset[tuple[str | int, ...]] = frozenset(),
    selector_fact_paths: frozenset[tuple[str | int, ...]] = frozenset(),
    _path: tuple[str | int, ...] = (),
) -> tuple[str, str] | None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).lower().lstrip("_")
            path = (*_path, key)
            typed_mathematical_authority = (
                key == "authority" and path in mathematical_authority_paths
            )
            if path not in selector_fact_paths and ((
                normalized in _FORBIDDEN_OWNER_KEYS and not typed_mathematical_authority
            ) or normalized.endswith(
                ("_sha256", "_base64", "_byte_length", "_bytes")
            )):
                return f"{location}.{key}", f"{key} is owner-derived"
            nested = _owner_fact_violation(
                item, f"{location}.{key}",
                mathematical_authority_paths=mathematical_authority_paths,
                selector_fact_paths=selector_fact_paths,
                _path=path,
            )
            if nested is not None:
                return nested
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            nested = _owner_fact_violation(
                item, f"{location}[{index}]",
                mathematical_authority_paths=mathematical_authority_paths,
                selector_fact_paths=selector_fact_paths,
                _path=(*_path, index),
            )
            if nested is not None:
                return nested
    return None


def _scientific_selector_fact_paths(
    request: Mapping[str, Any],
) -> frozenset[tuple[str | int, ...]]:
    """Permit only typed immutable selectors, never caller-supplied authority.

    Complete scientific Context creates retain explicit owner identities, which
    the Context owner checks against the bound Mission. Digests select exact
    returned references; neither they nor publication lookup identities grant a
    writer, epoch, current-state claim or an arbitrary nested exemption.
    """
    value = request.get("input")
    if not isinstance(value, Mapping):
        return frozenset()
    paths: set[tuple[str | int, ...]] = set()
    if request.get("operation") == RETRIEVE and value.get("mode") == "publication_result":
        return frozenset({("input", "command_id")})
    groups: list[tuple[tuple[str | int, ...], Mapping[str, Any]]] = []
    if request.get("operation") == RECORD_CONTEXT and value.get("mode") == "scientific":
        groups.append((("input",), value))
    elif request.get("operation") == INTERPRET_MATERIAL and isinstance(value.get("scientific_continuation"), Mapping):
        groups.append((("input", "scientific_continuation"), value["scientific_continuation"]))
        paths.add(("input", "expected_head", "payload_sha256"))
    elif request.get("operation") == SYNTHESIZE:
        consequences = value.get("consequences")
        for index, item in enumerate(consequences if isinstance(consequences, (list, tuple)) else ()):
            if isinstance(item, Mapping) and item.get("kind") == "evidence" and isinstance(item.get("scientific_continuation"), Mapping):
                base = ("input", "consequences", index)
                groups.append(((*base, "scientific_continuation"), item["scientific_continuation"]))
                paths.add((*base, "expected_head", "payload_sha256"))
    for base, group in groups:
        updates = group.get("updates")
        if not isinstance(updates, (list, tuple)):
            continue
        for index, update in enumerate(updates):
            if not isinstance(update, Mapping):
                continue
            update_path = (*base, "updates", index)
            paths.add((*update_path, "expected_head", "payload_sha256"))
            treatment_maps: list[tuple[tuple[str | int, ...], Any]] = []
            create = update.get("create")
            if isinstance(create, Mapping):
                paths.add((*update_path, "create", "mission_id"))
                treatment_maps.append(((*update_path, "create", "treatments"), create.get("treatments")))
            patch = update.get("patch")
            if isinstance(patch, Mapping):
                for operation in ("insert", "replace"):
                    treatment_maps.append(((*update_path, "patch", operation), patch.get(operation)))
            for treatment_path, treatments in treatment_maps:
                if not isinstance(treatments, Mapping):
                    continue
                for treatment_id, treatment in treatments.items():
                    # A map key is a local treatment identity, not an owner
                    # field. Its value still receives full recursive checking.
                    paths.add((*treatment_path, treatment_id))
                    if not isinstance(treatment, Mapping) or not isinstance(treatment.get("sources"), (list, tuple)):
                        continue
                    for source_index, source in enumerate(treatment["sources"]):
                        if isinstance(source, Mapping):
                            source_path = (*treatment_path, treatment_id, "sources", source_index)
                            paths.add((*source_path, "reference", "payload_sha256"))
                            paths.add((*source_path, "dependency", "observed_current_reference", "payload_sha256"))
    return frozenset(paths)


def _validate_required_exposure_identity_input(group: Any, location: str) -> None:
    """Reject this public shape mistake before source/capture work, without rebasing IDs."""
    if not isinstance(group, Mapping):
        return
    required = group.get("exposure_required")
    if not isinstance(required, (list, tuple)):
        return  # The ordinary schema owns malformed containers and values.
    for index, pair in enumerate(required):
        if not isinstance(pair, Mapping):
            continue
        identity = pair.get("context_id")
        if isinstance(identity, str) and identity.startswith("context:"):
            raise MissionOperationContractError(
                "mission_operation_request_invalid", f"{location}.exposure_required[{index}].context_id",
                "Use the bare Context identity without the context: selector prefix; "
                "only updates[].context_id uses that prefixed selector. Keep the selected Context and treatment unchanged.",
            )


def _validate_evidence_publication_pair(value: Mapping[str, Any], location: str) -> None:
    if ("scientific_continuation" in value) != ("expected_head" in value):
        missing = "expected_head" if "scientific_continuation" in value else "scientific_continuation"
        raise MissionOperationContractError(
            "mission_operation_request_invalid", f"{location}.{missing}", _EVIDENCE_PUBLICATION_PAIR,
        )


def validate_evidence_consequence_input(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate one Evidence consequence inside the independent sibling loop."""
    request = {"operation": SYNTHESIZE, "input": {"consequences": [value]}}
    forbidden = _owner_fact_violation(
        request, selector_fact_paths=_scientific_selector_fact_paths(request),
    )
    if forbidden:
        raise MissionOperationContractError("mission_operation_owner_fact_forbidden", *forbidden)
    _validate_required_exposure_identity_input(
        value.get("scientific_continuation") if isinstance(value, Mapping) else None,
        "$.consequence.scientific_continuation",
    )
    schema = deep_thaw(_EVIDENCE_CONSEQUENCE)
    violations = _schema_violations(value, schema, schema, "$.consequence")
    if violations:
        raise MissionOperationContractError("mission_operation_request_invalid", *violations[0])
    _validate_evidence_publication_pair(value, "$.consequence")
    return deep_freeze(deep_thaw(value))


def _validate_semantic_request(
    value: Mapping[str, Any],
    *,
    allowed_operations: Iterable[str] | None = None,
    historical_read: bool,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MissionOperationContractError(
            "mission_operation_request_invalid", "$", "Request must be one object."
        )
    fact_input = value
    if value.get("operation") == SYNTHESIZE and isinstance(value.get("input"), Mapping):
        # The writer validates these two paired-group containers inside the
        # existing per-consequence try. A malformed group must not suppress an
        # independent complete-target Candidate before that loop even starts.
        fact_input = deep_thaw(value)
        consequences = fact_input["input"].get("consequences")
        if isinstance(consequences, list):
            for consequence in consequences:
                if isinstance(consequence, dict) and consequence.get("kind") == "evidence":
                    consequence.pop("scientific_continuation", None)
                    consequence.pop("expected_head", None)
    forbidden = _owner_fact_violation(
        fact_input, mathematical_authority_paths=_candidate_argument_authority_paths(value),
        selector_fact_paths=_scientific_selector_fact_paths(value),
    )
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
    semantic_input = value.get("input")
    if isinstance(semantic_input, Mapping):
        if operation == RECORD_CONTEXT and semantic_input.get("mode") == "scientific":
            _validate_required_exposure_identity_input(semantic_input, "$.input")
        elif operation == INTERPRET_MATERIAL:
            _validate_required_exposure_identity_input(
                semantic_input.get("scientific_continuation"), "$.input.scientific_continuation",
            )
        # Synthesis retains its existing independent per-consequence boundary.
    # The shared validator evaluates ordinary JSON containers. Contract
    # projections are deeply immutable, so thaw the schema before evaluation;
    # otherwise tuple-backed ``required``/``oneOf`` vocabulary is skipped.
    schema = deep_thaw(
        _semantic_request_schema(
            str(operation),
            historical_read=historical_read,
        )
    )
    if operation == SYNTHESIZE:
        evidence = schema["properties"]["input"]["properties"]["consequences"]["items"]["oneOf"][0]
        evidence["properties"]["scientific_continuation"] = {}
        evidence["properties"]["expected_head"] = {}
    violations = _schema_violations(value, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionOperationContractError(
            "mission_operation_request_invalid", location, message
        )
    if operation == INTERPRET_MATERIAL:
        _validate_evidence_publication_pair(value["input"], "$.input")
    return deep_freeze(deep_thaw(value))


def validate_semantic_request(
    value: Mapping[str, Any],
    *,
    allowed_operations: Iterable[str] | None = None,
    participant: bool = False,
) -> Mapping[str, Any]:
    """Validate a scientific request at its actual participant or executive boundary."""

    parsed = _validate_semantic_request(
        value,
        allowed_operations=allowed_operations,
        historical_read=False,
    )
    if participant and parsed["operation"] == INTERPRET_MATERIAL:
        for index, scope in enumerate(parsed["input"].get("capture_scopes", ())):
            adopted = scope.get("adopted_root_material")
            if adopted is not None and "native_lineage" in adopted:
                raise MissionOperationContractError(
                    "mission_operation_request_invalid",
                    f"$.input.capture_scopes[{index}].adopted_root_material.native_lineage",
                    "To cite a returned helper result, find its output Capture by child thread, "
                    "read the matching artifact and supply captured_material_id and artifact_ordinal. "
                    "For your own derivation or observed calculation, supply its exact text and "
                    "actual channel in adopted_root_material; the Host records authorship.",
                )
    return parsed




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
    if operation in {ORIENT, RETRIEVE} and value.get("status") == "completed" and value.get("result", {}).get("view") != "historical":
        # Closed read-side schemas own the exact effectful A1/Admission/formal
        # selectors and explicit semantic projections. Do not recursively treat
        # authored mathematical JSON as model-authored authority. Request/write
        # validation and the separate delegated history lane remain unchanged.
        if operation == ORIENT:
            orientation = value["result"]["orientation"]
            validate_executive_orientation(orientation["scientific_inheritance"]
                if orientation.get("schema_version") == "mathematical_research.participant_orientation.v1"
                else orientation)
        return deep_freeze(deep_thaw(value))
    owner_fact_view = deep_thaw(value)
    if owner_fact_view.get("status") == "completed":
        result = owner_fact_view["result"]
        # The closed publication result binds authenticated original effects.
        # These digest-bearing exact selectors are not raw custody encodings.
        if operation == RECORD_CONTEXT and result.get("schema_version") == "mathematical_research.scientific_publication_result.v1":
            owner_fact_view["result"] = {}
        elif operation in {INTERPRET_MATERIAL, SYNTHESIZE}:
            result.pop("publication", None)
            for record in result.get("records", ()):
                record.pop("publication", None)
    if operation == RECORD_STRATEGY and owner_fact_view.get("status") == "completed":
        # This one digest is an owner-derived selector for the separate formal
        # execution capability. It is not model-authored Strategy meaning or
        # custody accounting. Keep the generic digest prohibition intact for
        # every other result location and for every semantic request.
        for item in owner_fact_view["result"]["formal_requests"]:
            item.pop("selected_bet_sha256")
    if operation == RECORD_CANDIDATE and owner_fact_view.get("status") == "completed":
        # An OPEN A1 result must name the exact Candidate revision held for
        # review.  Its digest is an owner-derived retrieval selector, not
        # model-authored proof material or general custody accounting.
        open_candidate_a1 = owner_fact_view["result"]["open_candidate_a1"]
        if open_candidate_a1 is not None:
            open_candidate_a1["candidate_ref"].pop("payload_sha256")
    forbidden = _owner_fact_violation(owner_fact_view)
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
    "ADMISSION_DECISION_DISPOSITIONS",
    "ADMISSION_DECISION_MODES",
    "ADMISSION_REVIEW_DISPOSITIONS",
    "ADMISSION_REVIEW_MODES",
    "ADMISSION_HOST_GRANT_ROLES",
    "CANDIDATE_A1_REVIEW_DISPOSITIONS",
    "CANDIDATE_A1_REVIEW_MODES",
    "CHECKPOINT",
    "HISTORICAL_ASSIGNMENT_MODES",
    "HISTORICAL_RELATIONSHIP_KINDS",
    "HISTORICAL_RETRIEVE_MODES",
    "HISTORICAL_SEARCH_FIELDS",
    "HISTORICAL_SOURCE_FAMILIES",
    "INTERPRET_MATERIAL",
    "MISSION_INTERFACE_EXECUTE_METHOD",
    "MISSION_INTERFACE_PREVIEW_METHOD",
    "MISSION_OPERATION_CONTRACT_SCHEMA_VERSION",
    "MISSION_MODEL_PROJECTION_SCHEMA_VERSION",
    "MISSION_MODEL_USAGE_OPERATION",
    "MISSION_MODEL_USAGE_SCHEMA_VERSION",
    "MISSION_HOST_MODEL_PROJECTION_SCHEMA_VERSION",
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
    "RESEARCH_SOURCE_FAMILIES",
    "RESEARCH_READ_USAGE_TOPICS",
    "SYNTHESIZE",
    "mission_operation",
    "mission_operation_contract",
    "mission_operation_ids",
    "operation_from_cli_verb",
    "parse_semantic_request_bytes",
    "project_cli_operations",
    "project_model_operations",
    "project_mission_host_model_projection",
    "project_model_usage",
    "project_operation_capabilities",
    "semantic_request_schema",
    "semantic_result_schema",
    "admission_case_request_schema",
    "participant_admission_case_request_schema",
    "admission_child_request_schema",
    "admission_decision_request_schema",
    "admission_host_grant_input_schema",
    "admission_review_request_schema",
    "candidate_a1_review_grant_input_schema",
    "candidate_a1_review_request_schema",
    "research_read_selection_schema",
    "research_read_request_schema",
    "research_read_result_schema",
    "research_retrieval_result_schema",
    "validate_research_read_request",
    "validate_research_read_result",
    "validate_candidate_a1_review_grant_request",
    "validate_candidate_a1_review_request",
    "validate_admission_case_request",
    "validate_participant_admission_case_request",
    "validate_admission_decision_grant_request",
    "validate_admission_decision_request",
    "validate_admission_review_grant_request",
    "validate_admission_review_request",
    "validate_semantic_request",
    "validate_evidence_consequence_input",
    "validate_semantic_result",
]
