"""Codex-owned Executive Epoch, continuity, and Strategy authority boundary.

The values in this module carry semantic decisions authored by the one
coordinating Codex.  Deterministic code validates their identity, resource and
effect envelopes, persists exact bytes, and rejects stale authority; it never
chooses mathematical Context, Strategy, or continuation.

Mission continuity reuses one ordinary schema-7 Evidence stream per Mission.
Epoch-open and checkpoint-close revisions alternate in that stream.  Durable
records are proof-neutral data.  Only a current Store/CAS read can reissue the
process-local ``ExecutiveEpochAuthority`` used by semantic commands.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Sequence

from .evidence_store import (
    BlobRecord,
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from .historical_replay import resolve_json_pointer
from .json_support import (
    canonical_json_bytes,
    loads_strict_json_object,
)
from .research_model import deep_freeze, deep_thaw
from .workspace_store import (
    CommandOutcome,
    MissionRuntimeStoreSnapshot,
    StaleCommandError,
    StoredRevision,
    VerifiedEvidenceRevision,
    WorkspaceIntegrityError,
    WorkspaceStore,
    WriterLease,
)
from .workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId


LEGACY_TOKEN_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION = 1
LEGACY_TIME_AND_CONCURRENCY_EXECUTIVE_EPOCH_SCHEMA_VERSION = 2
LEGACY_AUXILIARY_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION = 3
EXECUTIVE_EPOCH_SCHEMA_VERSION = 4
CONTINUATION_CHECKPOINT_SCHEMA_VERSION = 1
LEGACY_QUALIFICATION_FAILED_EXECUTIVE_EPOCH_SCHEMA_VERSION = 1
FAILED_EXECUTIVE_EPOCH_SCHEMA_VERSION = 2
EXECUTIVE_STRATEGY_DECISION_SCHEMA_VERSION = 1
MISSION_FRONTIER_RECONSTRUCTION_SCHEMA_VERSION = 1
EXECUTIVE_CONTINUITY_SUBTYPE = "executive_continuity"

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_RECORD_TOKEN = object()
_CHECKPOINT_TOKEN = object()
_FAILED_EPOCH_TOKEN = object()
_ENTRY_TOKEN = object()
_AUTHORITY_TOKEN = object()
_DECISION_TOKEN = object()
_ISSUER_SECRET = os.urandom(32)

_CHECKPOINT_REFERENCE_KEYS = {
    "kind",
    "owner",
    "project_id",
    "root_identity",
    "identity",
    "revision",
    "digest_sha256",
    "head_role",
}
_CHECKPOINT_REFERENCE_OWNERS = {
    "mission": "workspace_revision",
    "strategy": "workspace_revision",
    "branch": "workspace_revision",
    "candidate": "workspace_revision",
    "context": "authored_context_evidence",
    "evidence": "evidence_store",
    "objection": "native_material_evidence",
    "hold": "unversioned_hold",
    "continuation_checkpoint": "executive_continuity",
    "executive_epoch": "executive_continuity",
    "failed_executive_epoch": "executive_continuity",
}
_WORKSPACE_REFERENCE_KINDS = {
    "mission": IdentityKind.MISSION,
    "strategy": IdentityKind.STRATEGY,
    "branch": IdentityKind.BRANCH,
    "candidate": IdentityKind.CANDIDATE,
}
_TYPED_CITATION_KEYS = {
    "mission_id",
    "strategy_id",
    "branch_id",
    "context_id",
    "evidence_id",
    "candidate_id",
    "objection_id",
    "hold_id",
}

_STORE_PRECONDITION_KEYS = {
    "project_commit",
    "root_digest",
    "canonical_authority",
    "canonical_authority_digest",
}
_RESOURCE_LIMIT_KEYS = {
    "allowed_network_scopes",
    "allowed_filesystem_scopes",
    "allowed_effects",
}
_STRATEGY_REFERENCE_KEYS = {
    "strategy_id",
    "strategy_revision",
    "branch_id",
    "branch_revision",
    "strategy_payload_sha256",
}
_CONTINUITY_REFERENCE_KEYS = {
    "evidence_id",
    "evidence_revision",
    "evidence_payload_digest",
    "document_sha256",
    "entry_kind",
    "executive_epoch_id",
}
_EPOCH_DOCUMENT_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "mission_id",
    "mission_revision",
    "mission_bundle_sha256",
    "executive_epoch_id",
    "continuity_evidence_id",
    "continuity_revision",
    "predecessor_checkpoint",
    "objective",
    "non_goals",
    "resource_limits",
    "validation_criteria",
    "stopping_conditions",
    "goal_thread_id",
    "opening_disposition",
    "opening_strategy_reference",
    "opened_at",
    "store_preconditions",
    "canonical_effect",
    "mathematical_effect",
}
_CHECKPOINT_DOCUMENT_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "mission_id",
    "mission_revision",
    "mission_bundle_sha256",
    "executive_epoch_id",
    "executive_epoch_record_sha256",
    "continuity_evidence_id",
    "continuity_revision",
    "strategy",
    "rejected_alternatives",
    "branches",
    "strongest_evidence",
    "objections",
    "failed_mechanisms",
    "proof_obligations",
    "candidates_and_holds",
    "context_and_provenance",
    "resource_posture",
    "stopping_conditions",
    "next_reassessment",
    "unresolved_risks",
    "invalidation_conditions",
    "terminal_fact",
    "authored_at",
    "store_preconditions",
    "canonical_effect",
    "mathematical_effect",
}
_FAILED_EPOCH_DOCUMENT_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "mission_id",
    "mission_revision",
    "mission_bundle_sha256",
    "executive_epoch_id",
    "executive_epoch_record_sha256",
    "continuity_evidence_id",
    "continuity_revision",
    "last_valid_checkpoint",
    "failure_stage",
    "failure_reason",
    "terminal_scope",
    "correction_eligible",
    "interval_opened_at",
    "committed_material_references",
    "failed_at",
    "store_preconditions",
    "canonical_effect",
    "mathematical_effect",
}
_STRATEGY_DECISION_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "mission_id",
    "mission_revision",
    "mission_bundle_sha256",
    "executive_epoch_id",
    "executive_epoch_authority_sha256",
    "continuity_evidence_id",
    "continuity_revision",
    "continuity_payload_digest",
    "target_branch_id",
    "target_branch_revision",
    "target_strategy_id",
    "target_strategy_revision",
    "attention_state",
    "decision_capsule",
    "issued_at",
    "canonical_effect",
    "mathematical_effect",
}


class CheckpointReferenceError(ValueError):
    """Stable fail-closed reason for one unsupported or invalid ledger citation."""

    def __init__(self, code: str, location: str, message: str) -> None:
        self.code = _require_text(code, "checkpoint reference error code")
        self.location = _require_text(location, "checkpoint reference error location")
        super().__init__(f"{self.code}: {self.location}: {message}")


def _sha256(value: Any) -> str:
    raw = value if isinstance(value, bytes) else canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _require_positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _require_nonnegative_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def _require_texts(value: Any, label: str, *, nonempty: bool = True) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"{label} must be an array")
    result = tuple(_require_text(item, f"{label}[{index}]") for index, item in enumerate(value))
    if nonempty and not result:
        raise ValueError(f"{label} must be nonempty")
    if len(result) != len(set(result)):
        raise ValueError(f"{label} cannot contain duplicates")
    return result


def _require_objects(value: Any, label: str) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"{label} must be an array")
    result: list[Mapping[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping) or not item:
            raise ValueError(f"{label}[{index}] must be a non-empty object")
        canonical_json_bytes(item)
        result.append(deep_freeze(item))
    return tuple(result)


def _require_object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f"{label} must be a non-empty object")
    canonical_json_bytes(value)
    return deep_freeze(value)


def _seal(kind: str, material: Mapping[str, Any]) -> str:
    return hmac.new(
        _ISSUER_SECRET,
        canonical_json_bytes({"kind": kind, "material": material}),
        hashlib.sha256,
    ).hexdigest()


def continuity_evidence_id(mission_id: str) -> str:
    return f"mission-continuity:{_require_text(mission_id, 'mission_id')}"


def _validate_store_preconditions(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _STORE_PRECONDITION_KEYS:
        raise ValueError("store_preconditions has the wrong closed shape")
    _require_nonnegative_int(value["project_commit"], "project_commit")
    _require_digest(value["root_digest"], "root_digest")
    authority = _require_object(value["canonical_authority"], "canonical_authority")
    digest = _require_digest(
        value["canonical_authority_digest"], "canonical_authority_digest"
    )
    if _sha256(authority) != digest:
        raise ValueError("canonical authority bytes do not match their digest")
    return deep_freeze(value)


def _validate_resource_limits(
    value: Any,
    *,
    schema_version: int = EXECUTIVE_EPOCH_SCHEMA_VERSION,
) -> Mapping[str, Any]:
    legacy_time_and_concurrency = schema_version in {
        LEGACY_TOKEN_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION,
        LEGACY_TIME_AND_CONCURRENCY_EXECUTIVE_EPOCH_SCHEMA_VERSION,
    }
    legacy_auxiliary_quotas = schema_version in {
        LEGACY_TOKEN_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION,
        LEGACY_TIME_AND_CONCURRENCY_EXECUTIVE_EPOCH_SCHEMA_VERSION,
        LEGACY_AUXILIARY_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION,
    }
    expected_keys = set(_RESOURCE_LIMIT_KEYS)
    if legacy_auxiliary_quotas:
        expected_keys.update({"formal_attempt_limit", "remote_compute_job_limit"})
    if legacy_time_and_concurrency:
        expected_keys.update(
            {"elapsed_time_seconds", "native_subagent_concurrency"}
        )
    if schema_version == LEGACY_TOKEN_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION:
        expected_keys.add("token_budget")
    if not isinstance(value, Mapping) or set(value) != expected_keys:
        raise ValueError("resource_limits has the wrong closed shape")
    if schema_version == LEGACY_TOKEN_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION:
        _require_positive_int(value["token_budget"], "token_budget")
    if legacy_time_and_concurrency:
        _require_positive_int(value["elapsed_time_seconds"], "elapsed_time_seconds")
        _require_positive_int(
            value["native_subagent_concurrency"], "native_subagent_concurrency"
        )
    if legacy_auxiliary_quotas:
        _require_nonnegative_int(value["formal_attempt_limit"], "formal_attempt_limit")
        _require_nonnegative_int(
            value["remote_compute_job_limit"], "remote_compute_job_limit"
        )
    _require_texts(
        value["allowed_network_scopes"], "allowed_network_scopes", nonempty=False
    )
    _require_texts(
        value["allowed_filesystem_scopes"],
        "allowed_filesystem_scopes",
        nonempty=True,
    )
    effects = _require_texts(
        value["allowed_effects"], "allowed_effects", nonempty=False
    )
    forbidden = {
        "canonical_mutation",
        "public_disclosure",
        "authority_expansion",
        "provider_expansion",
        "credential_mutation",
        "destructive_infrastructure",
    }
    if forbidden.intersection(effects):
        raise ValueError("Executive Epoch scope cannot authorize prohibited effects")
    return deep_freeze(value)


def _validate_strategy_reference(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _STRATEGY_REFERENCE_KEYS:
        raise ValueError("opening_strategy_reference has the wrong closed shape")
    for key in ("strategy_id", "branch_id"):
        _require_text(value[key], key)
    for key in ("strategy_revision", "branch_revision"):
        _require_positive_int(value[key], key)
    _require_digest(value["strategy_payload_sha256"], "strategy_payload_sha256")
    return deep_freeze(value)


def _validate_continuity_reference(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _CONTINUITY_REFERENCE_KEYS:
        raise ValueError("continuity reference has the wrong closed shape")
    _require_text(value["evidence_id"], "evidence_id")
    _require_positive_int(value["evidence_revision"], "evidence_revision")
    for key in ("evidence_payload_digest", "document_sha256"):
        _require_digest(value[key], key)
    if value["entry_kind"] not in {
        "continuation_checkpoint",
        "failed_executive_epoch",
    }:
        raise ValueError("predecessor must be a terminal continuity entry")
    _require_text(value["executive_epoch_id"], "executive_epoch_id")
    return deep_freeze(value)


def _validate_checkpoint_reference_shape(
    value: Any,
    *,
    location: str,
    allowed_kinds: frozenset[str] | set[str] | None = None,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _CHECKPOINT_REFERENCE_KEYS:
        raise CheckpointReferenceError(
            "checkpoint_reference_shape_invalid",
            location,
            "exact references require the closed root-bound versioned shape",
        )
    try:
        kind = _require_text(value["kind"], f"{location}.kind")
        owner = _require_text(value["owner"], f"{location}.owner")
        for key in ("project_id", "root_identity", "identity"):
            _require_text(value[key], f"{location}.{key}")
        _require_positive_int(value["revision"], f"{location}.revision")
        _require_digest(value["digest_sha256"], f"{location}.digest_sha256")
        head_role = _require_text(value["head_role"], f"{location}.head_role")
    except ValueError as exc:
        raise CheckpointReferenceError(
            "checkpoint_reference_shape_invalid",
            location,
            str(exc),
        ) from exc
    if kind not in _CHECKPOINT_REFERENCE_OWNERS:
        raise CheckpointReferenceError(
            "checkpoint_reference_kind_unsupported",
            location,
            f"unsupported reference kind {kind!r}",
        )
    if allowed_kinds is not None and kind not in allowed_kinds:
        raise CheckpointReferenceError(
            "checkpoint_reference_kind_mismatch",
            location,
            f"expected {sorted(allowed_kinds)!r}, received {kind!r}",
        )
    if owner != _CHECKPOINT_REFERENCE_OWNERS[kind]:
        raise CheckpointReferenceError(
            "checkpoint_reference_owner_mismatch",
            location,
            f"{kind!r} references belong to {_CHECKPOINT_REFERENCE_OWNERS[kind]!r}",
        )
    if head_role not in {"current", "historical"}:
        raise CheckpointReferenceError(
            "checkpoint_reference_role_invalid",
            location,
            "head_role must be current or historical",
        )
    return deep_freeze(value)


def _reject_implicit_typed_citations(value: Any, *, location: str) -> None:
    """Require structured ledger citations to use the exact reference shape."""

    if isinstance(value, Mapping):
        if set(value) == _CHECKPOINT_REFERENCE_KEYS:
            raise CheckpointReferenceError(
                "checkpoint_reference_shape_invalid",
                location,
                "exact references are allowed only in checkpoint fields with an audited owner",
            )
        collision = sorted(set(value).intersection(_TYPED_CITATION_KEYS))
        if collision:
            raise CheckpointReferenceError(
                "checkpoint_reference_shape_invalid",
                location,
                "typed citation keys must appear only in one exact reference: "
                + ", ".join(collision),
            )
        for key, item in value.items():
            _reject_implicit_typed_citations(
                item,
                location=f"{location}.{key}",
            )
    elif isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        for index, item in enumerate(value):
            _reject_implicit_typed_citations(
                item,
                location=f"{location}[{index}]",
            )


def _require_closed_checkpoint_item(
    value: Any,
    *,
    keys: set[str],
    location: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ValueError(f"{location} has the wrong closed shape")
    canonical_json_bytes(value)
    return value


def _validate_checkpoint_semantic_shape(document: Mapping[str, Any]) -> None:
    strategy = _require_closed_checkpoint_item(
        document["strategy"],
        keys={"reference", "rationale"},
        location="strategy",
    )
    _validate_checkpoint_reference_shape(
        strategy["reference"],
        location="strategy.reference",
        allowed_kinds={"strategy"},
    )
    _require_text(strategy["rationale"], "strategy.rationale")

    for index, item in enumerate(document["rejected_alternatives"]):
        location = f"rejected_alternatives[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{location} must be an object")
        if item.get("kind") == "referenced_strategy":
            _require_closed_checkpoint_item(
                item,
                keys={"kind", "reference", "reason"},
                location=location,
            )
            _validate_checkpoint_reference_shape(
                item["reference"],
                location=f"{location}.reference",
                allowed_kinds={"strategy"},
            )
            _require_text(item["reason"], f"{location}.reason")
        elif item.get("kind") == "unmaterialized_alternative":
            _require_closed_checkpoint_item(
                item,
                keys={"kind", "description", "reason"},
                location=location,
            )
            _require_text(item["description"], f"{location}.description")
            _require_text(item["reason"], f"{location}.reason")
        else:
            raise ValueError(f"{location}.kind is unsupported")

    for index, item in enumerate(document["branches"]):
        location = f"branches[{index}]"
        _require_closed_checkpoint_item(
            item,
            keys={"reference", "posture", "rationale"},
            location=location,
        )
        _validate_checkpoint_reference_shape(
            item["reference"],
            location=f"{location}.reference",
            allowed_kinds={"branch"},
        )
        _require_text(item["posture"], f"{location}.posture")
        _require_text(item["rationale"], f"{location}.rationale")

    for index, item in enumerate(document["strongest_evidence"]):
        location = f"strongest_evidence[{index}]"
        _require_closed_checkpoint_item(
            item,
            keys={"reference", "significance"},
            location=location,
        )
        _validate_checkpoint_reference_shape(
            item["reference"],
            location=f"{location}.reference",
            allowed_kinds={"evidence"},
        )
        _require_text(item["significance"], f"{location}.significance")

    for index, item in enumerate(document["objections"]):
        location = f"objections[{index}]"
        _require_closed_checkpoint_item(
            item,
            keys={"reference", "status", "connection"},
            location=location,
        )
        _validate_checkpoint_reference_shape(
            item["reference"],
            location=f"{location}.reference",
            allowed_kinds={"objection"},
        )
        _require_text(item["status"], f"{location}.status")
        _require_text(item["connection"], f"{location}.connection")

    optional_reference_kinds = {
        "strategy",
        "branch",
        "context",
        "evidence",
        "objection",
        "candidate",
    }
    for field_name, text_key, status_key in (
        ("failed_mechanisms", "description", "reason"),
        ("proof_obligations", "obligation", "status"),
    ):
        for index, item in enumerate(document[field_name]):
            location = f"{field_name}[{index}]"
            _require_closed_checkpoint_item(
                item,
                keys={text_key, status_key, "reference"},
                location=location,
            )
            _require_text(item[text_key], f"{location}.{text_key}")
            _require_text(item[status_key], f"{location}.{status_key}")
            if item["reference"] is not None:
                _validate_checkpoint_reference_shape(
                    item["reference"],
                    location=f"{location}.reference",
                    allowed_kinds=optional_reference_kinds,
                )

    for index, item in enumerate(document["candidates_and_holds"]):
        location = f"candidates_and_holds[{index}]"
        _require_closed_checkpoint_item(
            item,
            keys={"kind", "reference", "posture"},
            location=location,
        )
        item_kind = item["kind"]
        if item_kind not in {"candidate", "hold"}:
            raise ValueError(f"{location}.kind is unsupported")
        _validate_checkpoint_reference_shape(
            item["reference"],
            location=f"{location}.reference",
            allowed_kinds={str(item_kind)},
        )
        _require_text(item["posture"], f"{location}.posture")

    for index, item in enumerate(document["context_and_provenance"]):
        location = f"context_and_provenance[{index}]"
        _require_closed_checkpoint_item(
            item,
            keys={"reference", "purpose"},
            location=location,
        )
        _validate_checkpoint_reference_shape(
            item["reference"],
            location=f"{location}.reference",
            allowed_kinds={"context"},
        )
        _require_text(item["purpose"], f"{location}.purpose")

    for field_name in ("resource_posture", "next_reassessment", "terminal_fact"):
        _reject_implicit_typed_citations(
            document[field_name],
            location=field_name,
        )


def _validate_epoch_document(document: Mapping[str, Any]) -> None:
    if set(document) != _EPOCH_DOCUMENT_KEYS:
        raise ValueError("Executive Epoch record has the wrong closed shape")
    if (
        document["schema_version"]
        not in {
            LEGACY_TOKEN_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION,
            LEGACY_TIME_AND_CONCURRENCY_EXECUTIVE_EPOCH_SCHEMA_VERSION,
            LEGACY_AUXILIARY_QUOTA_EXECUTIVE_EPOCH_SCHEMA_VERSION,
            EXECUTIVE_EPOCH_SCHEMA_VERSION,
        }
        or document["kind"] != "executive_epoch"
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
    ):
        raise ValueError("Executive Epoch identity/effect boundary is invalid")
    for key in (
        "project_id",
        "mission_id",
        "executive_epoch_id",
        "continuity_evidence_id",
        "objective",
        "goal_thread_id",
        "opened_at",
    ):
        _require_text(document[key], key)
    _require_positive_int(document["mission_revision"], "mission_revision")
    _require_positive_int(document["continuity_revision"], "continuity_revision")
    _require_digest(document["mission_bundle_sha256"], "mission_bundle_sha256")
    _require_texts(document["non_goals"], "non_goals")
    _require_texts(document["validation_criteria"], "validation_criteria")
    _require_texts(document["stopping_conditions"], "stopping_conditions")
    _validate_resource_limits(
        document["resource_limits"],
        schema_version=document["schema_version"],
    )
    _validate_strategy_reference(document["opening_strategy_reference"])
    _validate_store_preconditions(document["store_preconditions"])
    disposition = document["opening_disposition"]
    if disposition not in {"initial", "undecided", "adopt", "revise", "stop"}:
        raise ValueError("unsupported Executive Epoch opening disposition")
    predecessor = document["predecessor_checkpoint"]
    if predecessor is None:
        if disposition != "initial" or document["continuity_revision"] != 1:
            raise ValueError("first Executive Epoch must be initial revision 1")
    else:
        reference = _validate_continuity_reference(predecessor)
        if disposition == "initial":
            raise ValueError("successor Executive Epoch cannot be initial")
        if document["continuity_revision"] != reference["evidence_revision"] + 1:
            raise ValueError("successor Executive Epoch does not follow its checkpoint")
    if document["continuity_evidence_id"] != continuity_evidence_id(
        str(document["mission_id"])
    ):
        raise ValueError("Executive Epoch continuity stream identity is invalid")


@dataclass(frozen=True, slots=True)
class ExecutiveEpochRecord:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _RECORD_TOKEN:
            raise ValueError("Executive Epoch records require issuer authority")
        _validate_epoch_document(self.document)
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Executive Epoch digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("executive_epoch", self._seal_material()),
        ):
            raise ValueError("Executive Epoch issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


def executive_epoch_record_from_document(
    document: Mapping[str, Any],
) -> ExecutiveEpochRecord:
    material = deep_thaw(document)
    _validate_epoch_document(material)
    digest = _sha256(material)
    draft = object.__new__(ExecutiveEpochRecord)
    object.__setattr__(draft, "document", deep_freeze(material))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _RECORD_TOKEN)
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal(
            "executive_epoch",
            {"document": material, "digest_sha256": digest},
        ),
    )
    draft.__post_init__()
    return draft


def _validate_checkpoint_document(document: Mapping[str, Any]) -> None:
    if set(document) != _CHECKPOINT_DOCUMENT_KEYS:
        raise ValueError("Continuation Checkpoint has the wrong closed shape")
    if (
        document["schema_version"] != CONTINUATION_CHECKPOINT_SCHEMA_VERSION
        or document["kind"] != "continuation_checkpoint"
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
    ):
        raise ValueError("Continuation Checkpoint identity/effect boundary is invalid")
    for key in (
        "project_id",
        "mission_id",
        "executive_epoch_id",
        "continuity_evidence_id",
        "authored_at",
    ):
        _require_text(document[key], key)
    for key in ("mission_revision", "continuity_revision"):
        _require_positive_int(document[key], key)
    for key in ("mission_bundle_sha256", "executive_epoch_record_sha256"):
        _require_digest(document[key], key)
    for key in (
        "strategy",
        "resource_posture",
        "next_reassessment",
        "terminal_fact",
    ):
        _require_object(document[key], key)
    for key in (
        "rejected_alternatives",
        "branches",
        "strongest_evidence",
        "objections",
        "failed_mechanisms",
        "proof_obligations",
        "candidates_and_holds",
        "context_and_provenance",
    ):
        _require_objects(document[key], key)
    _require_texts(document["stopping_conditions"], "stopping_conditions")
    _require_texts(
        document["unresolved_risks"], "unresolved_risks", nonempty=False
    )
    _require_texts(
        document["invalidation_conditions"], "invalidation_conditions"
    )
    _validate_checkpoint_semantic_shape(document)
    _validate_store_preconditions(document["store_preconditions"])
    if document["continuity_evidence_id"] != continuity_evidence_id(
        str(document["mission_id"])
    ):
        raise ValueError("Continuation Checkpoint stream identity is invalid")
    if document["continuity_revision"] < 2 or document["continuity_revision"] % 2:
        raise ValueError("Continuation Checkpoint must occupy an even revision")


@dataclass(frozen=True, slots=True)
class ContinuationCheckpoint:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _CHECKPOINT_TOKEN:
            raise ValueError("Continuation Checkpoints require issuer authority")
        _validate_checkpoint_document(self.document)
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Continuation Checkpoint digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("continuation_checkpoint", self._seal_material()),
        ):
            raise ValueError("Continuation Checkpoint issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


def continuation_checkpoint_from_document(
    document: Mapping[str, Any],
) -> ContinuationCheckpoint:
    material = deep_thaw(document)
    _validate_checkpoint_document(material)
    digest = _sha256(material)
    draft = object.__new__(ContinuationCheckpoint)
    object.__setattr__(draft, "document", deep_freeze(material))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _CHECKPOINT_TOKEN)
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal(
            "continuation_checkpoint",
            {"document": material, "digest_sha256": digest},
        ),
    )
    draft.__post_init__()
    return draft


def _validate_failed_epoch_document(document: Mapping[str, Any]) -> None:
    schema_version = document.get("schema_version")
    legacy_qualification = (
        schema_version == LEGACY_QUALIFICATION_FAILED_EXECUTIVE_EPOCH_SCHEMA_VERSION
    )
    expected_keys = set(_FAILED_EPOCH_DOCUMENT_KEYS)
    if legacy_qualification:
        expected_keys.add("qualification_consequence")
    if set(document) != expected_keys:
        raise ValueError("failed Executive Epoch record has the wrong closed shape")
    if (
        schema_version
        not in {
            LEGACY_QUALIFICATION_FAILED_EXECUTIVE_EPOCH_SCHEMA_VERSION,
            FAILED_EXECUTIVE_EPOCH_SCHEMA_VERSION,
        }
        or document["kind"] != "failed_executive_epoch"
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
    ):
        raise ValueError("failed Executive Epoch identity/effect boundary is invalid")
    for key in (
        "project_id",
        "mission_id",
        "executive_epoch_id",
        "continuity_evidence_id",
        "failure_stage",
        "failure_reason",
        "terminal_scope",
        "interval_opened_at",
        "failed_at",
    ):
        _require_text(document[key], key)
    for key in ("mission_revision", "continuity_revision"):
        _require_positive_int(document[key], key)
    for key in ("mission_bundle_sha256", "executive_epoch_record_sha256"):
        _require_digest(document[key], key)
    if document["continuity_revision"] < 2 or document["continuity_revision"] % 2:
        raise ValueError("failed Executive Epoch terminal must occupy an even revision")
    if document["terminal_scope"] != "executive_epoch_local":
        raise ValueError("failed Executive Epoch terminal scope must remain local")
    if legacy_qualification and document["qualification_consequence"] != "epoch_not_checkpointed":
        raise ValueError("failed Executive Epoch cannot qualify as a checkpoint")
    if not isinstance(document["correction_eligible"], bool):
        raise ValueError("correction_eligible must be boolean")
    checkpoint = document["last_valid_checkpoint"]
    if checkpoint is not None:
        reference = _validate_continuity_reference(checkpoint)
        if reference["entry_kind"] != "continuation_checkpoint":
            raise ValueError("last_valid_checkpoint must name a real checkpoint")
    material = document["committed_material_references"]
    if isinstance(material, (str, bytes)) or not isinstance(material, Sequence):
        raise TypeError("committed_material_references must be a sequence")
    normalized = []
    for index, reference in enumerate(material):
        normalized.append(
            _validate_checkpoint_reference_shape(
                reference,
                location=f"committed_material_references[{index}]",
                allowed_kinds={"context", "evidence", "objection"},
            )
        )
    keys = [canonical_json_bytes(reference) for reference in normalized]
    if len(keys) != len(set(keys)) or keys != sorted(keys):
        raise ValueError("committed material references must be unique and sorted")
    _validate_store_preconditions(document["store_preconditions"])
    if document["continuity_evidence_id"] != continuity_evidence_id(
        str(document["mission_id"])
    ):
        raise ValueError("failed Executive Epoch continuity stream identity is invalid")


@dataclass(frozen=True, slots=True)
class FailedExecutiveEpochRecord:
    """Terminal, explicitly non-checkpoint close of one failed epoch interval."""

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _FAILED_EPOCH_TOKEN:
            raise ValueError("failed Executive Epoch records require issuer authority")
        _validate_failed_epoch_document(self.document)
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("failed Executive Epoch digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("failed_executive_epoch", self._seal_material()),
        ):
            raise ValueError("failed Executive Epoch issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        if type(self) is not FailedExecutiveEpochRecord:
            raise ValueError("failed Executive Epoch subclasses have no authority")
        self.__post_init__()


def failed_executive_epoch_record_from_document(
    document: Mapping[str, Any],
) -> FailedExecutiveEpochRecord:
    material = deep_thaw(document)
    _validate_failed_epoch_document(material)
    digest = _sha256(material)
    draft = object.__new__(FailedExecutiveEpochRecord)
    object.__setattr__(draft, "document", deep_freeze(material))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _FAILED_EPOCH_TOKEN)
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal(
            "failed_executive_epoch",
            {"document": material, "digest_sha256": digest},
        ),
    )
    draft.__post_init__()
    return draft


@dataclass(frozen=True, slots=True)
class PersistedContinuityEntry:
    record: ExecutiveEpochRecord | ContinuationCheckpoint | FailedExecutiveEpochRecord
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    closure_id: str
    closure_digest: str
    blob_sha256: str
    project_id: str
    root_identity: str
    observed_project_commit: int
    observed_root_digest: str
    canonical_authority_digest: str
    is_current_head: bool
    canonical_effect: str = "none"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _ENTRY_TOKEN:
            raise ValueError("continuity entries require Store/CAS issuance")
        if type(self.record) not in {
            ExecutiveEpochRecord,
            ContinuationCheckpoint,
            FailedExecutiveEpochRecord,
        }:
            raise TypeError("continuity entry has an unsupported record type")
        self.record.verify_issued()
        for key in (
            "evidence_payload_digest",
            "closure_digest",
            "blob_sha256",
            "observed_root_digest",
            "canonical_authority_digest",
        ):
            _require_digest(getattr(self, key), key)
        if self.evidence_id != self.record.document["continuity_evidence_id"]:
            raise ValueError("continuity Evidence id differs from record")
        if self.evidence_revision != self.record.document["continuity_revision"]:
            raise ValueError("continuity Evidence revision differs from record")
        if self.canonical_effect != "none":
            raise ValueError("continuity entries cannot claim canonical effect")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("persisted_continuity_entry", self._seal_material()),
        ):
            raise ValueError("continuity entry issuer seal is stale")

    @property
    def entry_kind(self) -> str:
        return str(self.record.document["kind"])

    @property
    def executive_epoch_id(self) -> str:
        return str(self.record.document["executive_epoch_id"])

    @property
    def document_sha256(self) -> str:
        return self.record.digest_sha256

    def reference(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "evidence_id": self.evidence_id,
                "evidence_revision": self.evidence_revision,
                "evidence_payload_digest": self.evidence_payload_digest,
                "document_sha256": self.document_sha256,
                "entry_kind": self.entry_kind,
                "executive_epoch_id": self.executive_epoch_id,
            }
        )

    def _seal_material(self) -> Mapping[str, Any]:
        return {
            "record_kind": self.entry_kind,
            "record_sha256": self.document_sha256,
            "evidence_id": self.evidence_id,
            "evidence_revision": self.evidence_revision,
            "evidence_payload_digest": self.evidence_payload_digest,
            "closure_id": self.closure_id,
            "closure_digest": self.closure_digest,
            "blob_sha256": self.blob_sha256,
            "project_id": self.project_id,
            "root_identity": self.root_identity,
            "observed_project_commit": self.observed_project_commit,
            "observed_root_digest": self.observed_root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "is_current_head": self.is_current_head,
            "canonical_effect": self.canonical_effect,
        }

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ExecutiveEpochAuthority:
    entry: PersistedContinuityEntry
    mission_revision: int
    mission_bundle_sha256: str
    control_snapshot_sha256: str
    authority_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _AUTHORITY_TOKEN:
            raise ValueError("Executive Epoch authority requires current Store issuance")
        self.entry.verify_issued()
        if (
            self.entry.entry_kind != "executive_epoch"
            or not self.entry.is_current_head
            or self.entry.record.document["opening_disposition"] == "stop"
        ):
            raise ValueError("Executive Epoch authority requires one current open epoch")
        _require_positive_int(self.mission_revision, "mission_revision")
        for value, label in (
            (self.mission_bundle_sha256, "mission_bundle_sha256"),
            (self.control_snapshot_sha256, "control_snapshot_sha256"),
            (self.authority_sha256, "authority_sha256"),
        ):
            _require_digest(value, label)
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("Executive Epoch authority is proof-neutral")
        if self.authority_sha256 != _sha256(self.material()):
            raise ValueError("Executive Epoch authority digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("executive_epoch_authority", self.material()),
        ):
            raise ValueError("Executive Epoch authority seal is stale")

    @property
    def executive_epoch_id(self) -> str:
        return self.entry.executive_epoch_id

    @property
    def mission_id(self) -> str:
        return str(self.entry.record.document["mission_id"])

    def material(self) -> Mapping[str, Any]:
        return {
            "continuity_entry": self.entry._seal_material(),
            "mission_revision": self.mission_revision,
            "mission_bundle_sha256": self.mission_bundle_sha256,
            "control_snapshot_sha256": self.control_snapshot_sha256,
            "canonical_effect": self.canonical_effect,
            "mathematical_effect": self.mathematical_effect,
        }

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ExecutiveStrategyDecision:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _DECISION_TOKEN:
            raise ValueError("Strategy decisions require Executive Epoch authority")
        if set(self.document) != _STRATEGY_DECISION_KEYS:
            raise ValueError("Executive Strategy decision has the wrong closed shape")
        if (
            self.document["schema_version"]
            != EXECUTIVE_STRATEGY_DECISION_SCHEMA_VERSION
            or self.document["kind"] != "executive_strategy_decision"
            or self.document["canonical_effect"] != "none"
            or self.document["mathematical_effect"] != "none"
        ):
            raise ValueError("Executive Strategy decision identity/effect is invalid")
        for key in (
            "project_id",
            "mission_id",
            "executive_epoch_id",
            "continuity_evidence_id",
            "target_branch_id",
            "target_strategy_id",
            "attention_state",
            "issued_at",
        ):
            _require_text(self.document[key], key)
        for key in (
            "mission_revision",
            "continuity_revision",
            "target_branch_revision",
            "target_strategy_revision",
        ):
            _require_positive_int(self.document[key], key)
        for key in (
            "mission_bundle_sha256",
            "executive_epoch_authority_sha256",
            "continuity_payload_digest",
        ):
            _require_digest(self.document[key], key)
        _require_object(self.document["decision_capsule"], "decision_capsule")
        if self.document["attention_state"] not in {
            "active",
            "ready_unallocated",
            "dormant",
        }:
            raise ValueError("Executive Strategy attention state is unsupported")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Executive Strategy decision digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("executive_strategy_decision", self._seal_material()),
        ):
            raise ValueError("Executive Strategy decision seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContinuityCommitResult:
    outcome: CommandOutcome
    entry: PersistedContinuityEntry
    authority: ExecutiveEpochAuthority | None


def _mission(
    snapshot: MissionRuntimeStoreSnapshot,
    mission_id: str,
) -> Mapping[str, Any]:
    if type(snapshot) is not MissionRuntimeStoreSnapshot:
        raise TypeError("Executive operations require a Store-issued Mission snapshot")
    snapshot.verify_issued()
    matches = [
        item
        for item in snapshot.mission_bundle.document["missions"]
        if item["mission_id"] == mission_id
    ]
    if len(matches) != 1:
        raise StaleCommandError("Executive Mission is absent or ambiguous")
    mission = matches[0]
    if mission["lifecycle"] != "active" or not mission["effective"]:
        raise StaleCommandError("Executive Mission is not active and effective")
    return mission


def _store_preconditions(
    store: WorkspaceStore,
    snapshot: MissionRuntimeStoreSnapshot,
) -> Mapping[str, Any]:
    metadata = store.read_metadata()
    if (
        int(metadata["current_project_commit"]) != snapshot.project_commit
        or str(metadata["current_root_digest"]) != snapshot.root_digest
        or str(metadata["canonical_authority_digest"])
        != snapshot.canonical_authority_digest
    ):
        raise StaleCommandError("Mission snapshot changed while preparing executive state")
    authority = loads_strict_json_object(str(metadata["canonical_authority_json"]))
    if _sha256(authority) != snapshot.canonical_authority_digest:
        raise WorkspaceIntegrityError("Store canonical authority bytes are stale")
    return deep_freeze(
        {
            "project_commit": snapshot.project_commit,
            "root_digest": snapshot.root_digest,
            "canonical_authority": authority,
            "canonical_authority_digest": snapshot.canonical_authority_digest,
        }
    )


def _strategy_reference(
    snapshot: MissionRuntimeStoreSnapshot,
    *,
    strategy_id: str,
) -> Mapping[str, Any]:
    strategies = [
        item
        for item in snapshot.mission_bundle.document["strategies"]
        if item["strategy_id"] == strategy_id
    ]
    if len(strategies) != 1:
        raise ValueError("opening Strategy is absent or ambiguous")
    strategy = strategies[0]
    branches = [
        item
        for item in snapshot.mission_bundle.document["branches"]
        if item["branch_id"] == strategy["branch_id"]
        and item["current_strategy_id"] == strategy_id
    ]
    if len(branches) != 1:
        raise ValueError("opening Strategy is not one current Branch head")
    branch = branches[0]
    return deep_freeze(
        {
            "strategy_id": strategy_id,
            "strategy_revision": int(strategy["revision"]),
            "branch_id": str(branch["branch_id"]),
            "branch_revision": int(branch["revision"]),
            "strategy_payload_sha256": _sha256(strategy),
        }
    )


def read_continuity_entry(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
    revision: int | None = None,
) -> PersistedContinuityEntry:
    verified = store.read_verified_evidence_revision(
        cas=cas,
        evidence_id=continuity_evidence_id(mission_id),
        revision=revision,
    )
    verified.verify_issued()
    evidence = verified.evidence
    if (
        evidence.subtype != EXECUTIVE_CONTINUITY_SUBTYPE
        or set(evidence.subject)
        != {
            "project_id",
            "mission_id",
            "entry_kind",
            "executive_epoch_id",
            "document_sha256",
        }
        or evidence.subject["project_id"] != verified.project_id
        or evidence.subject["mission_id"] != mission_id
        or len(verified.blob_bytes) != 1
    ):
        raise WorkspaceIntegrityError("continuity Evidence descriptor is invalid")
    role, blob_sha256, raw = verified.blob_bytes[0]
    try:
        document = loads_strict_json_object(raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise WorkspaceIntegrityError(
            "continuity CAS bytes are not one strict JSON document"
        ) from exc
    entry_kind = str(evidence.subject["entry_kind"])
    if entry_kind == "executive_epoch" and role == "executive_epoch_record":
        record: ExecutiveEpochRecord | ContinuationCheckpoint | FailedExecutiveEpochRecord = (
            executive_epoch_record_from_document(document)
        )
    elif (
        entry_kind == "continuation_checkpoint"
        and role == "continuation_checkpoint"
    ):
        record = continuation_checkpoint_from_document(document)
    elif (
        entry_kind == "failed_executive_epoch"
        and role == "failed_executive_epoch_record"
    ):
        record = failed_executive_epoch_record_from_document(document)
    else:
        raise WorkspaceIntegrityError("continuity Evidence Blob role is invalid")
    if (
        record.digest_sha256 != evidence.subject["document_sha256"]
        or record.document["executive_epoch_id"]
        != evidence.subject["executive_epoch_id"]
        or record.document["continuity_revision"] != evidence.revision
    ):
        raise WorkspaceIntegrityError("continuity Evidence differs from its record")
    draft = object.__new__(PersistedContinuityEntry)
    values = {
        "record": record,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "evidence_payload_digest": verified.payload_digest,
        "closure_id": verified.closure.manifest.closure_id,
        "closure_digest": verified.closure.manifest.manifest_sha256,
        "blob_sha256": blob_sha256,
        "project_id": verified.project_id,
        "root_identity": verified.root_identity,
        "observed_project_commit": verified.project_commit,
        "observed_root_digest": verified.project_root_digest,
        "canonical_authority_digest": verified.canonical_authority_digest,
        "is_current_head": verified.is_current_head,
        "canonical_effect": "none",
        "_issuer_token": _ENTRY_TOKEN,
    }
    for key, value in values.items():
        object.__setattr__(draft, key, value)
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal("persisted_continuity_entry", draft._seal_material()),
    )
    draft.__post_init__()
    return draft


def _observed_head_role(*, selected_revision: int, head_revision: int) -> str:
    if selected_revision == head_revision:
        return "current"
    if selected_revision < head_revision:
        return "historical"
    raise WorkspaceIntegrityError("durable revision is ahead of its current head")


def _native_material_document(
    verified: VerifiedEvidenceRevision,
    *,
    location: str,
) -> Mapping[str, Any]:
    records = [
        raw
        for role, _digest_value, raw in verified.blob_bytes
        if role
        in {
            "native_evidence_record",
            "native_capture_record",
            "native_interpretation_record",
        }
    ]
    if len(records) != 1:
        raise CheckpointReferenceError(
            "checkpoint_reference_kind_mismatch",
            location,
            "native material Evidence requires one exact semantic-record Blob",
        )
    try:
        document = loads_strict_json_object(records[0])
    except (TypeError, ValueError, UnicodeError) as exc:
        raise CheckpointReferenceError(
            "checkpoint_reference_digest_mismatch",
            location,
            "native material record is not strict JSON",
        ) from exc
    schema_kind = (document.get("schema_version"), document.get("kind"))
    if (
        canonical_json_bytes(document) != records[0]
        or schema_kind
        not in {
            (1, "native_material_evidence"),
            (2, "captured_native_material"),
            (2, "native_material_interpretation"),
        }
        or document.get("project_id") != verified.project_id
        or document.get("evidence_id") != verified.evidence.evidence_id
        or document.get("evidence_revision") != verified.evidence.revision
        or document.get("canonical_effect") != "none"
        or document.get("mathematical_effect") != "none"
        or document.get("strategy_effect") != "none"
    ):
        raise CheckpointReferenceError(
            "checkpoint_reference_digest_mismatch",
            location,
            "native material record differs from its Store/CAS Evidence identity",
        )
    return document


def _authored_context_mission_id(
    verified: VerifiedEvidenceRevision,
    *,
    location: str,
) -> str:
    subject = verified.evidence.subject
    if (
        tuple(role for role, _digest_value, _raw in verified.blob_bytes)
        != ("context_selection", "context_manifest")
        or subject.get("project_id") != verified.project_id
        or not isinstance(subject.get("mission_id"), str)
        or not subject["mission_id"]
    ):
        raise CheckpointReferenceError(
            "checkpoint_reference_kind_mismatch",
            location,
            "authored Context Evidence has no exact Mission or Blob-role binding",
        )
    role_bytes = {
        role: raw for role, _digest_value, raw in verified.blob_bytes
    }
    try:
        selection = loads_strict_json_object(role_bytes["context_selection"])
        manifest = loads_strict_json_object(role_bytes["context_manifest"])
    except (TypeError, ValueError, UnicodeError) as exc:
        raise CheckpointReferenceError(
            "checkpoint_reference_digest_mismatch",
            location,
            "authored Context bytes are not strict JSON",
        ) from exc
    if (
        canonical_json_bytes(selection) != role_bytes["context_selection"]
        or canonical_json_bytes(manifest) != role_bytes["context_manifest"]
        or _sha256(selection) != subject.get("context_selection_sha256")
        or _sha256(manifest) != subject.get("context_manifest_sha256")
        or manifest.get("mission_id") != subject["mission_id"]
        or manifest.get("assignment_id") != subject.get("assignment_id")
        or str(manifest.get("assignment_revision"))
        != subject.get("assignment_revision")
        or manifest.get("executive_epoch_id")
        != subject.get("executive_epoch_id")
    ):
        raise CheckpointReferenceError(
            "checkpoint_reference_digest_mismatch",
            location,
            "authored Context subject, selection, and manifest bindings differ",
        )
    return str(subject["mission_id"])


def _verified_evidence_mission_id(
    store: WorkspaceStore,
    verified: VerifiedEvidenceRevision,
    *,
    location: str,
) -> str:
    subtype = verified.evidence.subtype
    subject = verified.evidence.subject
    if subtype == "native_material":
        document = _native_material_document(verified, location=location)
        mission_id = document.get("mission_id")
    elif subtype == "authored_context_selection":
        return _authored_context_mission_id(verified, location=location)
    elif subtype == EXECUTIVE_CONTINUITY_SUBTYPE:
        mission_id = subject.get("mission_id")
    elif subtype == "research_attempt_result":
        session_id = subject.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            mission_id = None
        else:
            attempt = store.read_mission_attempt_snapshot(session_id=session_id)
            intent = attempt.intent
            mission_id = (
                intent.get("mission_id") if isinstance(intent, Mapping) else None
            )
    else:
        mission_id = subject.get("mission_id")
    if not isinstance(mission_id, str) or not mission_id:
        raise CheckpointReferenceError(
            "checkpoint_reference_mission_unbound",
            location,
            "Evidence has no exact durable Mission binding",
        )
    return mission_id


def _validate_workspace_reference_mission(
    store: WorkspaceStore,
    *,
    kind: str,
    selected: StoredRevision,
    mission_id: str,
    location: str,
) -> None:
    payload = selected.payload
    if kind == "mission":
        bound_mission_id = payload.get("mission_id")
    elif kind == "strategy":
        bound_mission_id = payload.get("mission_id")
    elif kind == "candidate":
        author = payload.get("author")
        bound_mission_id = (
            author.get("mission_id") if isinstance(author, Mapping) else None
        )
    elif kind == "branch":
        strategy_id = payload.get("current_strategy_id")
        try:
            strategy_object_id = (
                TypedWorkspaceId(IdentityKind.STRATEGY, str(strategy_id))
                if isinstance(strategy_id, str) and strategy_id
                else None
            )
        except ValueError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_mission_unbound",
                location,
                "Branch has a malformed durable Strategy owner",
            ) from exc
        strategy = (
            store.get_head(strategy_object_id)
            if strategy_object_id is not None
            else None
        )
        if (
            strategy is None
            or strategy.payload.get("branch_id")
            != selected.reference.object_id.value
        ):
            raise CheckpointReferenceError(
                "checkpoint_reference_mission_unbound",
                location,
                "Branch has no exact durable Strategy owner",
            )
        bound_mission_id = strategy.payload.get("mission_id")
    else:
        raise AssertionError(f"unsupported workspace reference kind {kind!r}")
    if bound_mission_id != mission_id:
        raise CheckpointReferenceError(
            "checkpoint_reference_foreign",
            location,
            "reference belongs to another Mission",
        )


def _resolve_checkpoint_reference(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
    reference: Mapping[str, Any],
    location: str,
    allowed_kinds: set[str] | frozenset[str] | None = None,
    enforce_head_role: bool = True,
) -> str:
    normalized = _validate_checkpoint_reference_shape(
        reference,
        location=location,
        allowed_kinds=allowed_kinds,
    )
    kind = str(normalized["kind"])
    if kind == "hold":
        raise CheckpointReferenceError(
            "checkpoint_hold_reference_unversioned",
            location,
            "durable holds have identity and state but no versioned hold owner",
        )
    if (
        normalized["project_id"] != store.project_id
        or normalized["root_identity"] != store.paths.root_identity
        or cas.root != store.paths.root
    ):
        raise CheckpointReferenceError(
            "checkpoint_reference_foreign",
            location,
            "reference belongs to another project, workspace root, or CAS",
        )

    selected_revision = int(normalized["revision"])
    if kind in _WORKSPACE_REFERENCE_KINDS:
        try:
            object_id = TypedWorkspaceId(
                _WORKSPACE_REFERENCE_KINDS[kind],
                str(normalized["identity"]),
            )
        except ValueError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                location,
                "workspace reference identity is malformed",
            ) from exc
        selected = store.get_revision(RevisionRef(object_id, selected_revision))
        head = store.get_head(object_id)
        if selected is None or head is None:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                location,
                "workspace revision or its current head is absent",
            )
        if selected.payload_digest != normalized["digest_sha256"]:
            raise CheckpointReferenceError(
                "checkpoint_reference_digest_mismatch",
                location,
                "workspace revision digest differs from the cited digest",
            )
        _validate_workspace_reference_mission(
            store,
            kind=kind,
            selected=selected,
            mission_id=mission_id,
            location=location,
        )
        observed_role = _observed_head_role(
            selected_revision=selected_revision,
            head_revision=head.reference.revision,
        )
    elif kind in {"context", "evidence", "objection"}:
        try:
            verified = store.read_verified_evidence_revision(
                cas=cas,
                evidence_id=str(normalized["identity"]),
                revision=selected_revision,
            )
        except WorkspaceIntegrityError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                location,
                "Store/CAS Evidence revision is absent or unreadable",
            ) from exc
        verified.verify_issued()
        if verified.payload_digest != normalized["digest_sha256"]:
            raise CheckpointReferenceError(
                "checkpoint_reference_digest_mismatch",
                location,
                "Evidence payload digest differs from the cited digest",
            )
        if kind == "context":
            if verified.evidence.subtype != "authored_context_selection":
                raise CheckpointReferenceError(
                    "checkpoint_reference_kind_mismatch",
                    location,
                    "Context references require authored Context Evidence",
                )
            bound_mission_id = _authored_context_mission_id(
                verified,
                location=location,
            )
        elif kind == "objection":
            if verified.evidence.subtype != "native_material":
                raise CheckpointReferenceError(
                    "checkpoint_reference_kind_mismatch",
                    location,
                    "objections require native material Evidence",
                )
            document = _native_material_document(verified, location=location)
            if document.get("material_kind") != "objection":
                raise CheckpointReferenceError(
                    "checkpoint_reference_kind_mismatch",
                    location,
                    "native material is not an objection",
                )
            bound_mission_id = str(document.get("mission_id", ""))
        else:
            bound_mission_id = _verified_evidence_mission_id(
                store,
                verified,
                location=location,
            )
        if bound_mission_id != mission_id:
            raise CheckpointReferenceError(
                "checkpoint_reference_foreign",
                location,
                "Evidence reference belongs to another Mission",
            )
        observed_role = "current" if verified.is_current_head else "historical"
    elif kind in {
        "continuation_checkpoint",
        "executive_epoch",
        "failed_executive_epoch",
    }:
        try:
            entry = read_continuity_entry(
                store,
                cas=cas,
                mission_id=mission_id,
                revision=selected_revision,
            )
        except WorkspaceIntegrityError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                location,
                "continuity revision is absent or unreadable",
            ) from exc
        if (
            entry.evidence_id != normalized["identity"]
            or entry.entry_kind != kind
            or entry.document_sha256 != normalized["digest_sha256"]
        ):
            raise CheckpointReferenceError(
                "checkpoint_reference_digest_mismatch",
                location,
                "continuity identity, kind, or document digest differs",
            )
        observed_role = "current" if entry.is_current_head else "historical"
    else:
        raise AssertionError(f"unsupported checkpoint reference kind {kind!r}")

    if enforce_head_role and observed_role != normalized["head_role"]:
        raise CheckpointReferenceError(
            "checkpoint_reference_role_mismatch",
            location,
            f"reference declares {normalized['head_role']!r} but is {observed_role!r}",
        )
    return observed_role


def prepare_checkpoint_reference(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
    kind: str,
    identity: str,
    revision: int | None = None,
) -> Mapping[str, Any]:
    """Build one exact root-bound reference from durable Store/CAS state."""

    if type(store) is not WorkspaceStore or type(cas) is not EvidenceCAS:
        raise TypeError("checkpoint references require exact Store and CAS")
    mission_id = _require_text(mission_id, "mission_id")
    kind = _require_text(kind, "kind")
    identity = _require_text(identity, "identity")
    if kind not in _CHECKPOINT_REFERENCE_OWNERS:
        raise CheckpointReferenceError(
            "checkpoint_reference_kind_unsupported",
            "reference",
            f"unsupported reference kind {kind!r}",
        )
    if kind == "hold":
        raise CheckpointReferenceError(
            "checkpoint_hold_reference_unversioned",
            "reference",
            "durable holds have identity and state but no versioned hold owner",
        )
    if revision is not None:
        _require_positive_int(revision, "revision")

    if kind in _WORKSPACE_REFERENCE_KINDS:
        try:
            object_id = TypedWorkspaceId(
                _WORKSPACE_REFERENCE_KINDS[kind],
                identity,
            )
        except ValueError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                "reference",
                "workspace reference identity is malformed",
            ) from exc
        selected = (
            store.get_head(object_id)
            if revision is None
            else store.get_revision(RevisionRef(object_id, revision))
        )
        head = store.get_head(object_id)
        if selected is None or head is None:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                "reference",
                "workspace revision or its current head is absent",
            )
        selected_revision = selected.reference.revision
        digest = selected.payload_digest
        role = _observed_head_role(
            selected_revision=selected_revision,
            head_revision=head.reference.revision,
        )
    elif kind in {"context", "evidence", "objection"}:
        try:
            verified = store.read_verified_evidence_revision(
                cas=cas,
                evidence_id=identity,
                revision=revision,
            )
        except WorkspaceIntegrityError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                "reference",
                "Store/CAS Evidence revision is absent or unreadable",
            ) from exc
        selected_revision = verified.evidence.revision
        digest = verified.payload_digest
        role = "current" if verified.is_current_head else "historical"
    else:
        try:
            entry = read_continuity_entry(
                store,
                cas=cas,
                mission_id=mission_id,
                revision=revision,
            )
        except WorkspaceIntegrityError as exc:
            raise CheckpointReferenceError(
                "checkpoint_reference_unknown",
                "reference",
                "continuity revision is absent or unreadable",
            ) from exc
        if entry.evidence_id != identity or entry.entry_kind != kind:
            raise CheckpointReferenceError(
                "checkpoint_reference_kind_mismatch",
                "reference",
                "continuity identity or entry kind differs",
            )
        selected_revision = entry.evidence_revision
        digest = entry.document_sha256
        role = "current" if entry.is_current_head else "historical"

    reference = deep_freeze(
        {
            "kind": kind,
            "owner": _CHECKPOINT_REFERENCE_OWNERS[kind],
            "project_id": store.project_id,
            "root_identity": store.paths.root_identity,
            "identity": identity,
            "revision": selected_revision,
            "digest_sha256": digest,
            "head_role": role,
        }
    )
    _resolve_checkpoint_reference(
        store,
        cas=cas,
        mission_id=mission_id,
        reference=reference,
        location="reference",
        allowed_kinds={kind},
    )
    return reference


def _checkpoint_reference_bindings(
    document: Mapping[str, Any],
) -> tuple[tuple[str, Mapping[str, Any], set[str], bool], ...]:
    bindings: list[tuple[str, Mapping[str, Any], set[str], bool]] = [
        ("strategy.reference", document["strategy"]["reference"], {"strategy"}, True)
    ]
    for index, item in enumerate(document["rejected_alternatives"]):
        if item["kind"] == "referenced_strategy":
            bindings.append(
                (
                    f"rejected_alternatives[{index}].reference",
                    item["reference"],
                    {"strategy"},
                    False,
                )
            )
    for index, item in enumerate(document["branches"]):
        bindings.append(
            (f"branches[{index}].reference", item["reference"], {"branch"}, True)
        )
    for index, item in enumerate(document["strongest_evidence"]):
        bindings.append(
            (
                f"strongest_evidence[{index}].reference",
                item["reference"],
                {"evidence"},
                False,
            )
        )
    for index, item in enumerate(document["objections"]):
        bindings.append(
            (
                f"objections[{index}].reference",
                item["reference"],
                {"objection"},
                False,
            )
        )
    for field_name in ("failed_mechanisms", "proof_obligations"):
        for index, item in enumerate(document[field_name]):
            if item["reference"] is not None:
                bindings.append(
                    (
                        f"{field_name}[{index}].reference",
                        item["reference"],
                        {
                            "strategy",
                            "branch",
                            "context",
                            "evidence",
                            "objection",
                            "candidate",
                        },
                        False,
                    )
                )
    for index, item in enumerate(document["candidates_and_holds"]):
        bindings.append(
            (
                f"candidates_and_holds[{index}].reference",
                item["reference"],
                {str(item["kind"])},
                False,
            )
        )
    for index, item in enumerate(document["context_and_provenance"]):
        bindings.append(
            (
                f"context_and_provenance[{index}].reference",
                item["reference"],
                {"context"},
                False,
            )
        )
    return tuple(bindings)


def _validate_checkpoint_references(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    checkpoint: ContinuationCheckpoint,
    enforce_head_role: bool,
) -> tuple[tuple[Mapping[str, Any], str], ...]:
    checkpoint.verify_issued()
    mission_id = str(checkpoint.document["mission_id"])
    verified: list[tuple[Mapping[str, Any], str]] = []
    for location, reference, kinds, must_declare_current in (
        _checkpoint_reference_bindings(checkpoint.document)
    ):
        if must_declare_current and reference["head_role"] != "current":
            raise CheckpointReferenceError(
                "checkpoint_reference_role_mismatch",
                location,
                "current Strategy and Branch posture must declare current head_role",
            )
        observed_role = _resolve_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            reference=reference,
            location=location,
            allowed_kinds=kinds,
            enforce_head_role=enforce_head_role,
        )
        verified.append((deep_freeze(reference), observed_role))
    return tuple(verified)


def _try_current_entry(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
) -> PersistedContinuityEntry | None:
    try:
        return read_continuity_entry(
            store,
            cas=cas,
            mission_id=mission_id,
        )
    except WorkspaceIntegrityError as exc:
        if str(exc) == "Evidence head is absent":
            return None
        raise


def prepare_executive_epoch_record(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
    executive_epoch_id: str,
    objective: str,
    non_goals: Sequence[str],
    resource_limits: Mapping[str, Any],
    validation_criteria: Sequence[str],
    stopping_conditions: Sequence[str],
    goal_thread_id: str,
    opening_disposition: str,
    strategy_id: str,
    opened_at: str,
) -> ExecutiveEpochRecord:
    """Issue one Codex-authored epoch record against an exact current Store view."""

    if type(store) is not WorkspaceStore or type(cas) is not EvidenceCAS:
        raise TypeError("Executive Epoch preparation requires exact Store and CAS")
    current = _try_current_entry(store, cas=cas, mission_id=mission_id)
    if current is not None:
        current.verify_issued()
        if not current.is_current_head or current.entry_kind not in {
            "continuation_checkpoint",
            "failed_executive_epoch",
        }:
            raise StaleCommandError(
                "a successor Executive Epoch requires one current terminal entry"
            )
        predecessor = current.reference()
        continuity_revision = current.evidence_revision + 1
    else:
        predecessor = None
        continuity_revision = 1
    snapshot = store.read_mission_runtime_snapshot()
    mission = _mission(snapshot, mission_id)
    preconditions = _store_preconditions(store, snapshot)
    document = {
        "schema_version": EXECUTIVE_EPOCH_SCHEMA_VERSION,
        "kind": "executive_epoch",
        "project_id": snapshot.project_id,
        "mission_id": mission_id,
        "mission_revision": int(mission["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": _require_text(
            executive_epoch_id, "executive_epoch_id"
        ),
        "continuity_evidence_id": continuity_evidence_id(mission_id),
        "continuity_revision": continuity_revision,
        "predecessor_checkpoint": deep_thaw(predecessor),
        "objective": _require_text(objective, "objective"),
        "non_goals": list(_require_texts(non_goals, "non_goals")),
        "resource_limits": deep_thaw(_validate_resource_limits(resource_limits)),
        "validation_criteria": list(
            _require_texts(validation_criteria, "validation_criteria")
        ),
        "stopping_conditions": list(
            _require_texts(stopping_conditions, "stopping_conditions")
        ),
        "goal_thread_id": _require_text(goal_thread_id, "goal_thread_id"),
        "opening_disposition": opening_disposition,
        "opening_strategy_reference": deep_thaw(
            _strategy_reference(snapshot, strategy_id=strategy_id)
        ),
        "opened_at": _require_text(opened_at, "opened_at"),
        "store_preconditions": deep_thaw(preconditions),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    return executive_epoch_record_from_document(document)


def _continuity_evidence_bundle(
    *,
    cas: EvidenceCAS,
    record: ExecutiveEpochRecord | ContinuationCheckpoint | FailedExecutiveEpochRecord,
    actor: str,
) -> tuple[
    EvidenceItemRevision,
    tuple[BlobRecord, ...],
    Mapping[str, Any],
    Mapping[str, Any],
    Any,
]:
    record.verify_issued()
    document = record.document
    raw = canonical_json_bytes(document)
    timestamp = str(
        document["opened_at"]
        if document["kind"] == "executive_epoch"
        else (
            document["authored_at"]
            if document["kind"] == "continuation_checkpoint"
            else document["failed_at"]
        )
    )
    installed = cas.ingest_bytes(
        raw,
        original_name=(
            f"{document['executive_epoch_id']}.{document['kind']}.json"
        ),
        media_type="application/json",
        encoding="utf-8",
    )
    blob = replace(
        installed.record,
        availability_state="verified_available",
        first_verified_at=timestamp,
        last_verified_at=timestamp,
    )
    role = {
        "executive_epoch": "executive_epoch_record",
        "continuation_checkpoint": "continuation_checkpoint",
        "failed_executive_epoch": "failed_executive_epoch_record",
    }[str(document["kind"])]
    evidence = EvidenceItemRevision(
        evidence_id=str(document["continuity_evidence_id"]),
        revision=int(document["continuity_revision"]),
        subtype=EXECUTIVE_CONTINUITY_SUBTYPE,
        subject={
            "project_id": str(document["project_id"]),
            "mission_id": str(document["mission_id"]),
            "entry_kind": str(document["kind"]),
            "executive_epoch_id": str(document["executive_epoch_id"]),
            "document_sha256": record.digest_sha256,
        },
        exact_scope="noncanonical Mission executive continuity",
        rigor="executive_authored_state",
        limitations=("semantic state is not canonical mathematics",),
        non_inferences=(
            "does not establish RH or authorize canonical/public effects",
        ),
        security_classification="internal",
        retention="retain_mission_continuity",
        blob_roles=((role, blob.sha256),),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(evidence.to_payload())
    suffix = f"{document['continuity_revision']}:{record.digest_sha256}"
    provenance_id = f"provenance:mission-continuity:{_sha256(suffix)[:32]}"
    disclosure_id = f"independence:mission-continuity:{_sha256('i:' + suffix)[:32]}"
    dependency_contract = {
        "kind": "mission_continuity_predecessor",
        "project_id": document["project_id"],
        "mission_id": document["mission_id"],
        "predecessor": deep_thaw(
            document.get("predecessor_checkpoint")
            if document["kind"] == "executive_epoch"
            else {
                "entry_kind": "executive_epoch",
                "executive_epoch_id": document["executive_epoch_id"],
                "document_sha256": document["executive_epoch_record_sha256"],
                "evidence_revision": document["continuity_revision"] - 1,
            }
        ),
    }
    dependency_digest = _sha256(dependency_contract)
    dependency_id = f"dependency:mission-continuity:{dependency_digest}"
    provenance = {
        "provenance_id": provenance_id,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "origin": {"source": "coordinating_codex_executive"},
        "activity": {"kind": str(document["kind"])},
        "agent": {"id": _require_text(actor, "actor")},
        "tool": {"id": "mission-executive"},
        "input": {"mission_bundle_sha256": document["mission_bundle_sha256"]},
        "transformation": {"kind": "canonical_json_bytes"},
        "custody": {"state": "store_cas_verified"},
    }
    independence = {
        "disclosure_id": disclosure_id,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "model": {"role": "coordinating_codex"},
        "exposure": {"goal_thread_id": document.get("goal_thread_id")},
        "method": {"kind": "executive_authored_continuity"},
        "sources": [],
        "implementation": {"shared_mission_ledger": True},
        "environment": {"host": "workstation"},
        "correlation": {"independent_review": False},
    }
    members = (
        ClosureMember(
            "evidence",
            evidence.evidence_id,
            evidence.revision,
            evidence_digest,
            references=(
                ClosureReference("blob", "blob", blob.sha256),
                ClosureReference("provenance", "provenance", provenance_id, 1),
                ClosureReference(
                    "independence_disclosure",
                    "independence_disclosure",
                    disclosure_id,
                    1,
                ),
                ClosureReference("dependency", "dependency", dependency_id, 1),
            ),
        ),
        ClosureMember("blob", blob.sha256, None, blob.sha256),
        ClosureMember(
            "provenance",
            provenance_id,
            1,
            _sha256(provenance),
        ),
        ClosureMember(
            "independence_disclosure",
            disclosure_id,
            1,
            _sha256(independence),
        ),
        ClosureMember(
            "dependency",
            dependency_id,
            1,
            dependency_digest,
        ),
    )
    preconditions = document["store_preconditions"]
    closure = build_closure_manifest(
        closure_id=(
            f"closure:mission-continuity:{document['mission_id']}:"
            f"{document['continuity_revision']}:{record.digest_sha256[:16]}"
        ),
        root=ClosureReference(
            "evidence", "evidence", evidence.evidence_id, evidence.revision
        ),
        members=members,
        blobs={blob.sha256: blob},
        cas=cas,
        canonical_pre_state=preconditions["canonical_authority"],
    )
    return evidence, (blob,), provenance, independence, closure


def _issue_authority(
    entry: PersistedContinuityEntry,
    snapshot: MissionRuntimeStoreSnapshot,
) -> ExecutiveEpochAuthority:
    mission = _mission(snapshot, str(entry.record.document["mission_id"]))
    material = {
        "continuity_entry": entry._seal_material(),
        "mission_revision": int(mission["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "control_snapshot_sha256": snapshot.research_control.digest_sha256,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    draft = object.__new__(ExecutiveEpochAuthority)
    values = {
        "entry": entry,
        "mission_revision": int(mission["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "control_snapshot_sha256": snapshot.research_control.digest_sha256,
        "authority_sha256": _sha256(material),
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "_issuer_token": _AUTHORITY_TOKEN,
    }
    for key, value in values.items():
        object.__setattr__(draft, key, value)
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal("executive_epoch_authority", material),
    )
    draft.__post_init__()
    return draft


def read_current_executive_epoch_authority(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
) -> ExecutiveEpochAuthority:
    entry = read_continuity_entry(store, cas=cas, mission_id=mission_id)
    if (
        entry.entry_kind != "executive_epoch"
        or not entry.is_current_head
        or entry.record.document["opening_disposition"] == "stop"
    ):
        raise StaleCommandError("Mission has no current open Executive Epoch")
    snapshot = store.read_mission_runtime_snapshot()
    if snapshot.project_id != entry.project_id:
        raise WorkspaceIntegrityError("Executive Epoch belongs to another project")
    return _issue_authority(entry, snapshot)


def assert_executive_epoch_authority_current(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
) -> MissionRuntimeStoreSnapshot:
    if type(authority) is not ExecutiveEpochAuthority:
        raise TypeError("currentness check requires ExecutiveEpochAuthority")
    authority.verify_issued()
    current = read_continuity_entry(
        store,
        cas=cas,
        mission_id=authority.mission_id,
    )
    if (
        not current.is_current_head
        or current.entry_kind != "executive_epoch"
        or current.evidence_id != authority.entry.evidence_id
        or current.evidence_revision != authority.entry.evidence_revision
        or current.evidence_payload_digest
        != authority.entry.evidence_payload_digest
        or current.document_sha256 != authority.entry.document_sha256
        or current.root_identity != authority.entry.root_identity
    ):
        raise StaleCommandError("Executive Epoch authority is stale or foreign")
    snapshot = store.read_mission_runtime_snapshot()
    _mission(snapshot, authority.mission_id)
    current_authority = _issue_authority(current, snapshot)
    if current_authority.authority_sha256 != authority.authority_sha256:
        raise StaleCommandError(
            "Executive Epoch authority must be reissued from current Store state"
        )
    return snapshot


def commit_executive_epoch(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    record: ExecutiveEpochRecord,
    lease: WriterLease,
    command_id: str,
    actor: str,
) -> ContinuityCommitResult:
    record.verify_issued()
    document = record.document
    current_snapshot = store.read_mission_runtime_snapshot()
    mission = _mission(current_snapshot, str(document["mission_id"]))
    preconditions = document["store_preconditions"]
    if (
        current_snapshot.project_id != document["project_id"]
        or int(mission["revision"]) != int(document["mission_revision"])
        or current_snapshot.mission_bundle.digest_sha256
        != document["mission_bundle_sha256"]
    ):
        # Exact retries after a committed command are handled by the Store
        # replay seam below; this early check is skipped only when the target
        # revision is already durable.
        try:
            existing = read_continuity_entry(
                store,
                cas=cas,
                mission_id=str(document["mission_id"]),
                revision=int(document["continuity_revision"]),
            )
        except WorkspaceIntegrityError:
            existing = None
        if existing is None or existing.document_sha256 != record.digest_sha256:
            raise StaleCommandError("Executive Epoch Mission snapshot is stale")
    evidence, blobs, provenance, independence, closure = (
        _continuity_evidence_bundle(cas=cas, record=record, actor=actor)
    )
    predecessor = document["predecessor_checkpoint"]
    outcome = store.commit_executive_continuity_revision(
        closure=closure,
        record=record,
        evidence=evidence,
        blobs=blobs,
        provenance=provenance,
        independence=independence,
        expected_head_revision=(
            int(predecessor["evidence_revision"])
            if predecessor is not None
            else None
        ),
        expected_head_payload_digest=(
            str(predecessor["evidence_payload_digest"])
            if predecessor is not None
            else None
        ),
        lease=lease,
        command_id=command_id,
        actor=actor,
        expected_project_commit=int(preconditions["project_commit"]),
        expected_root_digest=str(preconditions["root_digest"]),
        expected_canonical_authority_digest=str(
            preconditions["canonical_authority_digest"]
        ),
    )
    entry = read_continuity_entry(
        store,
        cas=cas,
        mission_id=str(document["mission_id"]),
        revision=int(document["continuity_revision"]),
    )
    authority: ExecutiveEpochAuthority | None = None
    if entry.is_current_head and document["opening_disposition"] != "stop":
        authority = read_current_executive_epoch_authority(
            store,
            cas=cas,
            mission_id=str(document["mission_id"]),
        )
    return ContinuityCommitResult(outcome, entry, authority)


def prepare_failed_executive_epoch_record(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    failure_stage: str,
    failure_reason: str,
    committed_material_references: Sequence[Mapping[str, Any]] = (),
    correction_eligible: bool = True,
    failed_at: str,
) -> FailedExecutiveEpochRecord:
    """Terminalize one failed epoch without fabricating a checkpoint."""

    snapshot = assert_executive_epoch_authority_current(
        store, cas=cas, authority=authority
    )
    mission = _mission(snapshot, authority.mission_id)
    epoch_document = authority.entry.record.document
    last_checkpoint = epoch_document.get("predecessor_checkpoint")
    if (
        last_checkpoint is not None
        and last_checkpoint["entry_kind"] == "failed_executive_epoch"
    ):
        failed_predecessor = read_continuity_entry(
            store,
            cas=cas,
            mission_id=authority.mission_id,
            revision=int(last_checkpoint["evidence_revision"]),
        )
        if type(failed_predecessor.record) is not FailedExecutiveEpochRecord:
            raise WorkspaceIntegrityError("failed predecessor record kind changed")
        last_checkpoint = failed_predecessor.record.document["last_valid_checkpoint"]
    material = sorted(
        (deep_thaw(reference) for reference in committed_material_references),
        key=canonical_json_bytes,
    )
    if len({canonical_json_bytes(reference) for reference in material}) != len(material):
        raise ValueError("committed material references contain duplicates")
    for index, reference in enumerate(material):
        _resolve_checkpoint_reference(
            store,
            cas=cas,
            mission_id=authority.mission_id,
            reference=reference,
            location=f"committed_material_references[{index}]",
            allowed_kinds={"context", "evidence", "objection"},
            enforce_head_role=False,
        )
    document = {
        "schema_version": FAILED_EXECUTIVE_EPOCH_SCHEMA_VERSION,
        "kind": "failed_executive_epoch",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "mission_revision": int(mission["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": authority.executive_epoch_id,
        "executive_epoch_record_sha256": authority.entry.document_sha256,
        "continuity_evidence_id": authority.entry.evidence_id,
        "continuity_revision": authority.entry.evidence_revision + 1,
        "last_valid_checkpoint": deep_thaw(last_checkpoint),
        "failure_stage": _require_text(failure_stage, "failure_stage"),
        "failure_reason": _require_text(failure_reason, "failure_reason"),
        "terminal_scope": "executive_epoch_local",
        "correction_eligible": correction_eligible,
        "interval_opened_at": epoch_document["opened_at"],
        "committed_material_references": material,
        "failed_at": _require_text(failed_at, "failed_at"),
        "store_preconditions": deep_thaw(_store_preconditions(store, snapshot)),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    return failed_executive_epoch_record_from_document(document)


def commit_failed_executive_epoch(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    record: FailedExecutiveEpochRecord,
    lease: WriterLease,
    actor: str,
) -> ContinuityCommitResult:
    """Persist the local failed interval as a terminal non-checkpoint entry."""

    authority.verify_issued()
    record.verify_issued()
    document = record.document
    if (
        document["executive_epoch_id"] != authority.executive_epoch_id
        or document["executive_epoch_record_sha256"]
        != authority.entry.document_sha256
        or document["continuity_evidence_id"] != authority.entry.evidence_id
        or document["continuity_revision"] != authority.entry.evidence_revision + 1
    ):
        raise ValueError("failed Executive Epoch record targets another epoch")
    current = True
    try:
        assert_executive_epoch_authority_current(store, cas=cas, authority=authority)
    except StaleCommandError:
        current = False
    evidence, blobs, provenance, independence, closure = _continuity_evidence_bundle(
        cas=cas,
        record=record,
        actor=actor,
    )
    preconditions = document["store_preconditions"]
    outcome = store.commit_executive_continuity_revision(
        closure=closure,
        record=record,
        evidence=evidence,
        blobs=blobs,
        provenance=provenance,
        independence=independence,
        expected_head_revision=authority.entry.evidence_revision,
        expected_head_payload_digest=authority.entry.evidence_payload_digest,
        lease=lease,
        command_id=f"fail-executive-epoch:{record.digest_sha256}",
        actor=actor,
        expected_project_commit=int(preconditions["project_commit"]),
        expected_root_digest=str(preconditions["root_digest"]),
        expected_canonical_authority_digest=str(
            preconditions["canonical_authority_digest"]
        ),
    )
    if not current and not outcome.replayed:
        raise StaleCommandError("stale epoch authority cannot create a failure terminal")
    entry = read_continuity_entry(
        store,
        cas=cas,
        mission_id=authority.mission_id,
        revision=int(document["continuity_revision"]),
    )
    return ContinuityCommitResult(outcome, entry, None)


def prepare_continuation_checkpoint(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    strategy: Mapping[str, Any],
    rejected_alternatives: Sequence[Mapping[str, Any]],
    branches: Sequence[Mapping[str, Any]],
    strongest_evidence: Sequence[Mapping[str, Any]],
    objections: Sequence[Mapping[str, Any]],
    failed_mechanisms: Sequence[Mapping[str, Any]],
    proof_obligations: Sequence[Mapping[str, Any]],
    candidates_and_holds: Sequence[Mapping[str, Any]],
    context_and_provenance: Sequence[Mapping[str, Any]],
    resource_posture: Mapping[str, Any],
    stopping_conditions: Sequence[str],
    next_reassessment: Mapping[str, Any],
    unresolved_risks: Sequence[str],
    invalidation_conditions: Sequence[str],
    terminal_fact: Mapping[str, Any],
    authored_at: str,
) -> ContinuationCheckpoint:
    snapshot = assert_executive_epoch_authority_current(
        store, cas=cas, authority=authority
    )
    mission = _mission(snapshot, authority.mission_id)
    preconditions = _store_preconditions(store, snapshot)
    document = {
        "schema_version": CONTINUATION_CHECKPOINT_SCHEMA_VERSION,
        "kind": "continuation_checkpoint",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "mission_revision": int(mission["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": authority.executive_epoch_id,
        "executive_epoch_record_sha256": authority.entry.document_sha256,
        "continuity_evidence_id": authority.entry.evidence_id,
        "continuity_revision": authority.entry.evidence_revision + 1,
        "strategy": deep_thaw(_require_object(strategy, "strategy")),
        "rejected_alternatives": [
            deep_thaw(item)
            for item in _require_objects(
                rejected_alternatives, "rejected_alternatives"
            )
        ],
        "branches": [deep_thaw(item) for item in _require_objects(branches, "branches")],
        "strongest_evidence": [
            deep_thaw(item)
            for item in _require_objects(strongest_evidence, "strongest_evidence")
        ],
        "objections": [
            deep_thaw(item) for item in _require_objects(objections, "objections")
        ],
        "failed_mechanisms": [
            deep_thaw(item)
            for item in _require_objects(failed_mechanisms, "failed_mechanisms")
        ],
        "proof_obligations": [
            deep_thaw(item)
            for item in _require_objects(proof_obligations, "proof_obligations")
        ],
        "candidates_and_holds": [
            deep_thaw(item)
            for item in _require_objects(candidates_and_holds, "candidates_and_holds")
        ],
        "context_and_provenance": [
            deep_thaw(item)
            for item in _require_objects(
                context_and_provenance, "context_and_provenance"
            )
        ],
        "resource_posture": deep_thaw(
            _require_object(resource_posture, "resource_posture")
        ),
        "stopping_conditions": list(
            _require_texts(stopping_conditions, "stopping_conditions")
        ),
        "next_reassessment": deep_thaw(
            _require_object(next_reassessment, "next_reassessment")
        ),
        "unresolved_risks": list(
            _require_texts(unresolved_risks, "unresolved_risks", nonempty=False)
        ),
        "invalidation_conditions": list(
            _require_texts(invalidation_conditions, "invalidation_conditions")
        ),
        "terminal_fact": deep_thaw(
            _require_object(terminal_fact, "terminal_fact")
        ),
        "authored_at": _require_text(authored_at, "authored_at"),
        "store_preconditions": deep_thaw(preconditions),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    checkpoint = continuation_checkpoint_from_document(document)
    _validate_checkpoint_references(
        store,
        cas=cas,
        checkpoint=checkpoint,
        enforce_head_role=True,
    )
    # A reference read spans several owner APIs; fail if any writer commit
    # changed the pinned Mission snapshot during that deterministic audit.
    _store_preconditions(store, snapshot)
    return checkpoint


def commit_continuation_checkpoint(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    checkpoint: ContinuationCheckpoint,
    lease: WriterLease,
    command_id: str,
    actor: str,
) -> ContinuityCommitResult:
    authority.verify_issued()
    checkpoint.verify_issued()
    document = checkpoint.document
    if (
        document["executive_epoch_id"] != authority.executive_epoch_id
        or document["executive_epoch_record_sha256"]
        != authority.entry.document_sha256
        or document["continuity_evidence_id"] != authority.entry.evidence_id
        or document["continuity_revision"] != authority.entry.evidence_revision + 1
    ):
        raise ValueError("Continuation Checkpoint targets another Executive Epoch")
    # A replay is allowed to proceed to the Store's historical command result;
    # a first commit must still have the exact current epoch head.
    exact_replay = False
    try:
        assert_executive_epoch_authority_current(store, cas=cas, authority=authority)
    except StaleCommandError:
        try:
            existing = read_continuity_entry(
                store,
                cas=cas,
                mission_id=authority.mission_id,
                revision=int(document["continuity_revision"]),
            )
        except WorkspaceIntegrityError:
            existing = None
        if existing is None or existing.document_sha256 != checkpoint.digest_sha256:
            raise
        exact_replay = True
    _validate_checkpoint_references(
        store,
        cas=cas,
        checkpoint=checkpoint,
        # A committed command already crossed this exact role/currentness
        # audit.  Replay still rechecks every durable identity and digest, but
        # a once-current cited head is allowed to have become historical.
        enforce_head_role=not exact_replay,
    )
    evidence, blobs, provenance, independence, closure = (
        _continuity_evidence_bundle(cas=cas, record=checkpoint, actor=actor)
    )
    preconditions = document["store_preconditions"]
    outcome = store.commit_executive_continuity_revision(
        closure=closure,
        record=checkpoint,
        evidence=evidence,
        blobs=blobs,
        provenance=provenance,
        independence=independence,
        expected_head_revision=authority.entry.evidence_revision,
        expected_head_payload_digest=authority.entry.evidence_payload_digest,
        lease=lease,
        command_id=command_id,
        actor=actor,
        expected_project_commit=int(preconditions["project_commit"]),
        expected_root_digest=str(preconditions["root_digest"]),
        expected_canonical_authority_digest=str(
            preconditions["canonical_authority_digest"]
        ),
    )
    entry = read_continuity_entry(
        store,
        cas=cas,
        mission_id=authority.mission_id,
        revision=int(document["continuity_revision"]),
    )
    return ContinuityCommitResult(outcome, entry, None)


def reconstruct_mission_frontier(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
) -> Mapping[str, Any]:
    """Rebuild one proof-neutral frontier from durable Store/CAS state only.

    This projection deliberately returns plain immutable data.  It does not
    reissue predecessor semantic authority, consume a transcript, judge cited
    mathematics, or choose an adopt/revise/stop disposition.
    """

    if type(store) is not WorkspaceStore or type(cas) is not EvidenceCAS:
        raise TypeError("Mission frontier reconstruction requires exact Store and CAS")
    mission_id = _require_text(mission_id, "mission_id")
    snapshot = store.read_mission_runtime_snapshot()
    mission = _mission(snapshot, mission_id)
    _store_preconditions(store, snapshot)

    mission_reference = prepare_checkpoint_reference(
        store,
        cas=cas,
        mission_id=mission_id,
        kind="mission",
        identity=mission_id,
        revision=int(mission["revision"]),
    )
    continuity_head = _try_current_entry(store, cas=cas, mission_id=mission_id)
    checkpoint_entry: PersistedContinuityEntry | None = None
    failed_epoch_entry: PersistedContinuityEntry | None = None

    def checkpoint_from_reference(
        reference: Mapping[str, Any] | None,
    ) -> PersistedContinuityEntry | None:
        if reference is None:
            return None
        selected = read_continuity_entry(
            store,
            cas=cas,
            mission_id=mission_id,
            revision=int(reference["evidence_revision"]),
        )
        if (
            selected.entry_kind != "continuation_checkpoint"
            or selected.evidence_id != reference["evidence_id"]
            or selected.evidence_payload_digest
            != reference["evidence_payload_digest"]
            or selected.document_sha256 != reference["document_sha256"]
            or selected.executive_epoch_id != reference["executive_epoch_id"]
        ):
            raise WorkspaceIntegrityError(
                "last real checkpoint differs from durable continuity history"
            )
        return selected

    if continuity_head is not None:
        continuity_head.verify_issued()
        if continuity_head.entry_kind == "continuation_checkpoint":
            checkpoint_entry = continuity_head
        elif continuity_head.entry_kind == "failed_executive_epoch":
            failed_epoch_entry = continuity_head
            checkpoint_entry = checkpoint_from_reference(
                continuity_head.record.document["last_valid_checkpoint"]
            )
        elif continuity_head.entry_kind == "executive_epoch":
            predecessor = continuity_head.record.document.get(
                "predecessor_checkpoint"
            )
            if predecessor is not None:
                terminal_entry = read_continuity_entry(
                    store,
                    cas=cas,
                    mission_id=mission_id,
                    revision=int(predecessor["evidence_revision"]),
                )
                if (
                    terminal_entry.evidence_id != predecessor["evidence_id"]
                    or terminal_entry.evidence_payload_digest
                    != predecessor["evidence_payload_digest"]
                    or terminal_entry.document_sha256
                    != predecessor["document_sha256"]
                    or terminal_entry.executive_epoch_id
                    != predecessor["executive_epoch_id"]
                    or terminal_entry.entry_kind != predecessor["entry_kind"]
                ):
                    raise WorkspaceIntegrityError(
                        "current Executive Epoch predecessor terminal differs from durable history"
                    )
                if terminal_entry.entry_kind == "continuation_checkpoint":
                    checkpoint_entry = terminal_entry
                elif terminal_entry.entry_kind == "failed_executive_epoch":
                    failed_epoch_entry = terminal_entry
                    checkpoint_entry = checkpoint_from_reference(
                        terminal_entry.record.document["last_valid_checkpoint"]
                    )
                else:
                    raise WorkspaceIntegrityError(
                        "current Executive Epoch predecessor is not terminal"
                    )
        else:
            raise WorkspaceIntegrityError("continuity head has an unsupported entry kind")

    current_checkpoint: Mapping[str, Any] | None = None
    checkpoint_bindings: tuple[
        tuple[str, Mapping[str, Any], set[str], bool], ...
    ] = ()
    if checkpoint_entry is not None:
        if type(checkpoint_entry.record) is not ContinuationCheckpoint:
            raise WorkspaceIntegrityError(
                "reconstructed checkpoint entry has the wrong record type"
            )
        checkpoint_reference = prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            kind="continuation_checkpoint",
            identity=checkpoint_entry.evidence_id,
            revision=checkpoint_entry.evidence_revision,
        )
        current_checkpoint = deep_freeze(
            {
                "reference": deep_thaw(checkpoint_reference),
                "document": deep_thaw(checkpoint_entry.record.document),
            }
        )
        checkpoint_bindings = _checkpoint_reference_bindings(
            checkpoint_entry.record.document
        )

    failed_epoch_interval: Mapping[str, Any] | None = None
    if failed_epoch_entry is not None:
        if type(failed_epoch_entry.record) is not FailedExecutiveEpochRecord:
            raise WorkspaceIntegrityError("failed interval entry has the wrong record type")
        failed_reference = prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            kind="failed_executive_epoch",
            identity=failed_epoch_entry.evidence_id,
            revision=failed_epoch_entry.evidence_revision,
        )
        failed_epoch_interval = deep_freeze(
            {
                "reference": deep_thaw(failed_reference),
                "document": deep_thaw(failed_epoch_entry.record.document),
            }
        )

    indexed: dict[str, dict[bytes, dict[str, Any]]] = {
        "strategy": {},
        "branch": {},
        "context": {},
        "evidence": {},
        "objection": {},
        "candidate": {},
    }

    def add_indexed_reference(
        reference: Mapping[str, Any],
        *,
        source: str,
        observed_role: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        kind = str(reference["kind"])
        if kind not in indexed:
            return
        key = canonical_json_bytes(reference)
        current = indexed[kind].get(key)
        if current is None:
            current = {
                "reference": deep_thaw(reference),
                "observed_head_role": observed_role,
                "sources": [source],
            }
            if payload is not None:
                current["payload"] = deep_thaw(payload)
            indexed[kind][key] = current
        elif source not in current["sources"]:
            current["sources"].append(source)

    for strategy in snapshot.mission_bundle.document["strategies"]:
        if strategy["mission_id"] != mission_id:
            continue
        reference = prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            kind="strategy",
            identity=str(strategy["strategy_id"]),
            revision=int(strategy["revision"]),
        )
        add_indexed_reference(
            reference,
            source="current_mission_head",
            observed_role="current",
            payload=strategy,
        )
    mission_branch_ids = {
        str(strategy["branch_id"])
        for strategy in snapshot.mission_bundle.document["strategies"]
        if strategy["mission_id"] == mission_id
    }
    for branch in snapshot.mission_bundle.document["branches"]:
        if branch["branch_id"] not in mission_branch_ids:
            continue
        reference = prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            kind="branch",
            identity=str(branch["branch_id"]),
            revision=int(branch["revision"]),
        )
        add_indexed_reference(
            reference,
            source="current_mission_head",
            observed_role="current",
            payload=branch,
        )
    for candidate in snapshot.mission_bundle.document["candidates"]:
        author = candidate.get("author")
        if not isinstance(author, Mapping) or author.get("mission_id") != mission_id:
            continue
        reference = prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            kind="candidate",
            identity=str(candidate["candidate_id"]),
            revision=int(candidate["revision"]),
        )
        add_indexed_reference(
            reference,
            source="current_mission_head",
            observed_role="current",
            payload=candidate,
        )

    for location, reference, allowed_kinds, _must_be_current in checkpoint_bindings:
        observed_role = _resolve_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            reference=reference,
            location=f"reconstruction.{location}",
            allowed_kinds=allowed_kinds,
            # Currentness in the checkpoint is the role at checkpoint time.
            # Reconstruction separately reports the role observed now.
            enforce_head_role=False,
        )
        payload: Mapping[str, Any] | None = None
        kind = str(reference["kind"])
        if kind in _WORKSPACE_REFERENCE_KINDS:
            stored = store.get_revision(
                RevisionRef(
                    TypedWorkspaceId(
                        _WORKSPACE_REFERENCE_KINDS[kind],
                        str(reference["identity"]),
                    ),
                    int(reference["revision"]),
                )
            )
            if stored is None:
                raise WorkspaceIntegrityError(
                    "checkpoint reference disappeared during reconstruction"
                )
            payload = stored.payload
        add_indexed_reference(
            reference,
            source=f"checkpoint:{location}",
            observed_role=observed_role,
            payload=payload,
        )

    if failed_epoch_entry is not None:
        for index, reference in enumerate(
            failed_epoch_entry.record.document["committed_material_references"]
        ):
            observed_role = _resolve_checkpoint_reference(
                store,
                cas=cas,
                mission_id=mission_id,
                reference=reference,
                location=f"failed_epoch_interval.committed_material_references[{index}]",
                allowed_kinds={"context", "evidence", "objection"},
                enforce_head_role=False,
            )
            add_indexed_reference(
                reference,
                source=f"failed_epoch_interval:committed_material[{index}]",
                observed_role=observed_role,
            )

    control_source = snapshot.research_control.source_snapshot.document
    durable_hold_state = []
    for hold in control_source["holds"]:
        durable_hold_state.append(
            {
                "record": deep_thaw(hold),
                "record_sha256": _sha256(hold),
            }
        )
    holds = {
        "reference_support": "unavailable_unversioned",
        "blocker_code": "checkpoint_hold_reference_unversioned",
        "control_source_snapshot_sha256": (
            snapshot.research_control.source_snapshot.digest_sha256
        ),
        "durable_state": durable_hold_state,
    }

    continuity_head_reference = None
    if continuity_head is not None:
        continuity_head_reference = prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=mission_id,
            kind=continuity_head.entry_kind,
            identity=continuity_head.evidence_id,
            revision=continuity_head.evidence_revision,
        )

    body = {
        "schema_version": MISSION_FRONTIER_RECONSTRUCTION_SCHEMA_VERSION,
        "kind": "mission_frontier_reconstruction",
        "project_id": snapshot.project_id,
        "mission": {
            "reference": deep_thaw(mission_reference),
            "payload": deep_thaw(mission),
            "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        },
        "continuity_head": deep_thaw(continuity_head_reference),
        "current_checkpoint": deep_thaw(current_checkpoint),
        "failed_epoch_interval": deep_thaw(failed_epoch_interval),
        "strategies": [
            indexed["strategy"][key]
            for key in sorted(indexed["strategy"])
        ],
        "branches": [
            indexed["branch"][key]
            for key in sorted(indexed["branch"])
        ],
        "contexts": [
            indexed["context"][key]
            for key in sorted(indexed["context"])
        ],
        "evidence": [
            indexed["evidence"][key]
            for key in sorted(indexed["evidence"])
        ],
        "objections": [
            indexed["objection"][key]
            for key in sorted(indexed["objection"])
        ],
        "candidates": [
            indexed["candidate"][key]
            for key in sorted(indexed["candidate"])
        ],
        "holds": holds,
        "store_binding": {
            "root_identity": snapshot.root_identity,
            "project_commit": snapshot.project_commit,
            "root_digest": snapshot.root_digest,
            "canonical_authority_digest": snapshot.canonical_authority_digest,
            "research_control_snapshot_sha256": (
                snapshot.research_control.digest_sha256
            ),
        },
        "transcript_required": False,
        "nonclaims": [
            "does not recreate predecessor semantic authority",
            "does not judge mathematical quality or sufficiency",
            "does not choose an adopt, revise, or stop disposition",
            "does not establish RH or authorize canonical or public effects",
            "hold state is exact current state but not a versioned checkpoint reference",
        ],
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    # Prove that no writer changed the pinned Mission/control view while the
    # reconstruction followed its exact historical references.
    _store_preconditions(store, snapshot)
    projection = {
        **body,
        "projection_sha256": _sha256(body),
    }
    return deep_freeze(projection)


def issue_executive_strategy_decision(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    target_strategy_id: str,
    expected_strategy_revision: int,
    expected_branch_revision: int,
    attention_state: str,
    decision_capsule: Mapping[str, Any],
    issued_at: str,
) -> ExecutiveStrategyDecision:
    snapshot = assert_executive_epoch_authority_current(
        store, cas=cas, authority=authority
    )
    mission = _mission(snapshot, authority.mission_id)
    strategies = [
        item
        for item in snapshot.mission_bundle.document["strategies"]
        if item["strategy_id"] == target_strategy_id
        and item["revision"] == expected_strategy_revision
    ]
    if len(strategies) != 1:
        raise StaleCommandError("Executive Strategy target is stale or absent")
    strategy = strategies[0]
    branches = [
        item
        for item in snapshot.mission_bundle.document["branches"]
        if item["branch_id"] == strategy["branch_id"]
        and item["revision"] == expected_branch_revision
        and item["current_strategy_id"] == target_strategy_id
    ]
    if len(branches) != 1:
        raise StaleCommandError("Executive Strategy Branch target is stale or absent")
    document = {
        "schema_version": EXECUTIVE_STRATEGY_DECISION_SCHEMA_VERSION,
        "kind": "executive_strategy_decision",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "mission_revision": int(mission["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": authority.executive_epoch_id,
        "executive_epoch_authority_sha256": authority.authority_sha256,
        "continuity_evidence_id": authority.entry.evidence_id,
        "continuity_revision": authority.entry.evidence_revision,
        "continuity_payload_digest": authority.entry.evidence_payload_digest,
        "target_branch_id": str(branches[0]["branch_id"]),
        "target_branch_revision": int(branches[0]["revision"]),
        "target_strategy_id": str(strategy["strategy_id"]),
        "target_strategy_revision": int(strategy["revision"]),
        "attention_state": attention_state,
        "decision_capsule": deep_thaw(
            _require_object(decision_capsule, "decision_capsule")
        ),
        "issued_at": _require_text(issued_at, "issued_at"),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    digest = _sha256(document)
    draft = object.__new__(ExecutiveStrategyDecision)
    object.__setattr__(draft, "document", deep_freeze(document))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _DECISION_TOKEN)
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal(
            "executive_strategy_decision",
            {"document": document, "digest_sha256": digest},
        ),
    )
    draft.__post_init__()
    return draft


# Successor direct-checkpoint domain. Store integration selects current roots,
# persists the cut, and validates predecessor and capture custody.

DIRECT_CONTINUATION_CHECKPOINT_SCHEMA_VERSION = 1
_DIRECT_OWNER_KINDS = frozenset(
    {"mission", "strategy", "branch", "context", "candidate", "evidence"}
)
_DIRECT_REF_KEYS = {"kind", "identity", "revision", "payload_sha256"}
_DIRECT_CHECKPOINT_KEYS = {
    "schema_version",
    "kind",
    "checkpoint_id",
    "mission_root",
    "strategy_root",
    "transitive_owner_refs",
    "causal_pointers",
    "unresolved_pointers",
    "pending_capture_locators",
    "predecessor_checkpoint",
    "authoring_epoch_id",
    "project_commit",
}


class DirectCheckpointError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        self.code = code
        self.location = location
        super().__init__(f"{code} at {location}: {message}")


def _direct_sequence(value: Any, location: str) -> tuple[Any, ...]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise ValueError(f"{location} must be an array")
    return tuple(value)


def _direct_closed(
    value: Any,
    keys: set[str],
    location: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ValueError(f"{location} has the wrong closed shape")
    return value


@dataclass(frozen=True, slots=True, order=True)
class OwnerRevisionRef:
    """One exact immutable direct-owner revision."""

    kind: str
    identity: str
    revision: int
    payload_sha256: str

    def __post_init__(self) -> None:
        if self.kind not in _DIRECT_OWNER_KINDS:
            raise DirectCheckpointError(
                "checkpoint_owner_kind_unknown",
                "owner_ref.kind",
                f"unsupported owner kind {self.kind!r}",
            )
        try:
            _require_text(self.identity, "owner_ref.identity")
            _require_positive_int(self.revision, "owner_ref.revision")
            _require_digest(self.payload_sha256, "owner_ref.payload_sha256")
        except ValueError as exc:
            raise DirectCheckpointError(
                "checkpoint_owner_ref_malformed",
                "owner_ref",
                str(exc),
            ) from exc

    @property
    def revision_identity(self) -> tuple[str, str, int]:
        return self.kind, self.identity, self.revision

    def to_mapping(self) -> Mapping[str, Any]:
        return deep_freeze(
            {
                "kind": self.kind,
                "identity": self.identity,
                "revision": self.revision,
                "payload_sha256": self.payload_sha256,
            }
        )


def owner_revision_ref_from_mapping(value: Mapping[str, Any]) -> OwnerRevisionRef:
    try:
        item = _direct_closed(value, _DIRECT_REF_KEYS, "owner_ref")
        return OwnerRevisionRef(
            item["kind"],
            item["identity"],
            item["revision"],
            item["payload_sha256"],
        )
    except (TypeError, ValueError) as exc:
        if isinstance(exc, DirectCheckpointError):
            raise
        raise DirectCheckpointError(
            "checkpoint_owner_ref_malformed",
            "owner_ref",
            str(exc),
        ) from exc


def _owner_ref(value: Any, location: str) -> OwnerRevisionRef:
    if type(value) is OwnerRevisionRef:
        return value
    try:
        return owner_revision_ref_from_mapping(value)
    except (TypeError, ValueError) as exc:
        code = (
            exc.code
            if isinstance(exc, DirectCheckpointError)
            else "checkpoint_owner_ref_malformed"
        )
        raise DirectCheckpointError(code, location, str(exc)) from exc


def _canonical_refs(
    values: Sequence[Any],
    location: str,
) -> tuple[OwnerRevisionRef, ...]:
    unique: dict[tuple[str, str, int], OwnerRevisionRef] = {}
    for index, value in enumerate(_direct_sequence(values, location)):
        reference = _owner_ref(value, f"{location}[{index}]")
        prior = unique.get(reference.revision_identity)
        if prior is not None and prior.payload_sha256 != reference.payload_sha256:
            raise DirectCheckpointError(
                "checkpoint_reference_digest_conflict",
                location,
                f"{reference.revision_identity} has two expected digests",
            )
        unique[reference.revision_identity] = reference
    return tuple(sorted(unique.values()))


@dataclass(frozen=True, slots=True)
class ResolvedOwnerRevision:
    """Canonical owner-reader result; the pure cut does not parse owner schemas."""

    reference: OwnerRevisionRef
    mission_id: str
    validated_document: Mapping[str, Any]
    outgoing_refs: tuple[OwnerRevisionRef, ...] = ()
    is_current_head: bool = False

    def __post_init__(self) -> None:
        if type(self.reference) is not OwnerRevisionRef:
            raise TypeError("resolved owner requires an exact OwnerRevisionRef")
        mission_id = _require_text(self.mission_id, "resolved owner mission_id")
        if not isinstance(self.validated_document, Mapping):
            raise TypeError("resolved owner validated_document must be an object")
        document = deep_freeze(self.validated_document)
        if _sha256(document) != self.reference.payload_sha256:
            raise DirectCheckpointError(
                "checkpoint_reference_digest_mismatch",
                str(self.reference.revision_identity),
                "validated owner document does not match its reference",
            )
        if any(type(item) is not OwnerRevisionRef for item in self.outgoing_refs):
            raise TypeError("resolved outgoing refs require OwnerRevisionRef values")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("resolved current-head fact must be boolean")
        object.__setattr__(self, "mission_id", mission_id)
        object.__setattr__(self, "validated_document", document)
        object.__setattr__(
            self,
            "outgoing_refs",
            _canonical_refs(self.outgoing_refs, "resolved outgoing_refs"),
        )


def _owner_closure(
    roots: Sequence[OwnerRevisionRef],
    resolver: Any,
    *,
    mission_id: str,
) -> tuple[
    tuple[OwnerRevisionRef, ...],
    Mapping[tuple[str, str, int], ResolvedOwnerRevision],
]:
    if not callable(resolver):
        raise TypeError("direct checkpoint resolver must be callable")
    pending = list(_canonical_refs(roots, "checkpoint roots"))
    root_keys = {item.revision_identity for item in pending}
    expected = {item.revision_identity: item for item in pending}
    resolved_rows: dict[tuple[str, str, int], ResolvedOwnerRevision] = {}
    cursor = 0
    while cursor < len(pending):
        requested = pending[cursor]
        cursor += 1
        key = requested.revision_identity
        if key in resolved_rows:
            continue
        location = f"{requested.kind}:{requested.identity}@{requested.revision}"
        try:
            resolved = resolver(requested)
        except LookupError as exc:
            raise DirectCheckpointError(
                "checkpoint_reference_missing",
                location,
                "resolver has no exact owner revision",
            ) from exc
        if type(resolved) is not ResolvedOwnerRevision:
            raise DirectCheckpointError(
                "checkpoint_resolver_malformed",
                location,
                "resolver must return ResolvedOwnerRevision",
            )
        if resolved.reference.revision_identity != key:
            raise DirectCheckpointError(
                "checkpoint_resolver_malformed",
                location,
                "resolver returned another owner revision",
            )
        if resolved.reference.payload_sha256 != requested.payload_sha256:
            raise DirectCheckpointError(
                "checkpoint_reference_digest_mismatch",
                location,
                "resolver returned another digest",
            )
        if resolved.mission_id != mission_id:
            raise DirectCheckpointError(
                "checkpoint_reference_foreign_mission",
                location,
                f"does not belong to Mission {mission_id}",
            )
        if key in root_keys and not resolved.is_current_head:
            raise DirectCheckpointError(
                "checkpoint_root_historical",
                location,
                "checkpoint roots must be current owner heads",
            )
        resolved_rows[key] = resolved
        for child in resolved.outgoing_refs:
            prior = expected.get(child.revision_identity)
            if prior is not None and prior.payload_sha256 != child.payload_sha256:
                raise DirectCheckpointError(
                    "checkpoint_reference_digest_conflict",
                    str(child.revision_identity),
                    "owner graph has two expected digests",
                )
            if prior is None:
                expected[child.revision_identity] = child
                pending.append(child)
    return tuple(sorted(expected.values())), resolved_rows


def _checkpoint_pointers(
    values: Sequence[Mapping[str, Any]],
    location: str,
) -> tuple[Mapping[str, Any], ...]:
    result: list[Mapping[str, Any]] = []
    for index, value in enumerate(_direct_sequence(values, location)):
        item = _direct_closed(
            value,
            {"owner_ref", "json_pointer"},
            f"{location}[{index}]",
        )
        pointer = item["json_pointer"]
        if not isinstance(pointer, str) or (
            pointer and not pointer.startswith("/")
        ):
            raise DirectCheckpointError(
                "checkpoint_json_pointer_invalid",
                f"{location}[{index}]",
                "pointer must be empty or start with /",
            )
        result.append(
            deep_freeze(
                {
                    "owner_ref": _owner_ref(
                        item["owner_ref"],
                        f"{location}[{index}].owner_ref",
                    ).to_mapping(),
                    "json_pointer": pointer,
                }
            )
        )
    encoded = [canonical_json_bytes(item) for item in result]
    if len(encoded) != len(set(encoded)):
        raise ValueError(f"{location} contains duplicate pointers")
    return tuple(item for _, item in sorted(zip(encoded, result)))


def _pending_captures(
    values: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    result: dict[tuple[str, int], Mapping[str, Any]] = {}
    for index, value in enumerate(
        _direct_sequence(values, "pending_capture_locators")
    ):
        item = _direct_closed(
            value,
            {"capture_id", "artifact_ordinal"},
            f"pending_capture_locators[{index}]",
        )
        locator = (
            _require_text(item["capture_id"], "capture_id"),
            _require_nonnegative_int(item["artifact_ordinal"], "artifact_ordinal"),
        )
        if locator in result:
            raise ValueError("pending_capture_locators contains duplicates")
        result[locator] = deep_freeze(
            {"capture_id": locator[0], "artifact_ordinal": locator[1]}
        )
    return tuple(result[key] for key in sorted(result))


def _predecessor(value: Any) -> Mapping[str, Any] | None:
    if value is None:
        return None
    item = _direct_closed(
        value,
        {"checkpoint_id", "payload_sha256"},
        "predecessor_checkpoint",
    )
    return deep_freeze(
        {
            "checkpoint_id": _require_text(item["checkpoint_id"], "checkpoint_id"),
            "payload_sha256": _require_digest(
                item["payload_sha256"],
                "payload_sha256",
            ),
        }
    )


def _checkpoint_id(mission_id: str, epoch_id: str) -> str:
    return f"checkpoint:{_sha256({'mission_id': mission_id, 'epoch_id': epoch_id})}"


def _normalize_direct_continuation_checkpoint(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("direct checkpoint must be an object")
    document = _direct_closed(
        value,
        _DIRECT_CHECKPOINT_KEYS,
        "direct checkpoint",
    )
    if (
        type(document["schema_version"]) is not int
        or document["schema_version"]
        != DIRECT_CONTINUATION_CHECKPOINT_SCHEMA_VERSION
        or document["kind"] != "direct_continuation_checkpoint"
    ):
        raise ValueError("direct checkpoint identity is invalid")

    mission = _owner_ref(document["mission_root"], "mission_root")
    strategy = _owner_ref(document["strategy_root"], "strategy_root")
    if (mission.kind, strategy.kind) != ("mission", "strategy"):
        raise DirectCheckpointError(
            "checkpoint_root_kind_invalid",
            "checkpoint roots",
            "require Mission and Strategy owner revisions",
        )

    transitive_values = _direct_sequence(
        document["transitive_owner_refs"],
        "transitive_owner_refs",
    )
    transitive = _canonical_refs(
        transitive_values,
        "transitive_owner_refs",
    )
    if len(transitive) != len(transitive_values):
        raise ValueError("transitive_owner_refs contains duplicate revisions")
    roots = {
        mission.revision_identity: mission,
        strategy.revision_identity: strategy,
    }
    included = dict(roots)
    for reference in transitive:
        root = roots.get(reference.revision_identity)
        if root is not None:
            if root.payload_sha256 != reference.payload_sha256:
                raise DirectCheckpointError(
                    "checkpoint_reference_digest_conflict",
                    "transitive_owner_refs",
                    f"{reference.revision_identity} has two expected digests",
                )
            raise ValueError("transitive_owner_refs repeats a checkpoint root")
        included[reference.revision_identity] = reference

    causal = _checkpoint_pointers(
        document["causal_pointers"],
        "causal_pointers",
    )
    unresolved = _checkpoint_pointers(
        document["unresolved_pointers"],
        "unresolved_pointers",
    )
    for location, pointers in (
        ("causal_pointers", causal),
        ("unresolved_pointers", unresolved),
    ):
        for index, pointer in enumerate(pointers):
            reference = owner_revision_ref_from_mapping(pointer["owner_ref"])
            if included.get(reference.revision_identity) != reference:
                raise DirectCheckpointError(
                    "checkpoint_pointer_outside_closure",
                    f"{location}[{index}]",
                    "pointer owner is not present in the declared owner cut",
                )

    epoch = _require_text(document["authoring_epoch_id"], "authoring_epoch_id")
    checkpoint_id = _require_text(document["checkpoint_id"], "checkpoint_id")
    if checkpoint_id != _checkpoint_id(mission.identity, epoch):
        raise ValueError("direct checkpoint identifier is stale")
    return deep_freeze(
        {
            "schema_version": DIRECT_CONTINUATION_CHECKPOINT_SCHEMA_VERSION,
            "kind": "direct_continuation_checkpoint",
            "checkpoint_id": checkpoint_id,
            "mission_root": mission.to_mapping(),
            "strategy_root": strategy.to_mapping(),
            "transitive_owner_refs": tuple(
                reference.to_mapping() for reference in transitive
            ),
            "causal_pointers": causal,
            "unresolved_pointers": unresolved,
            "pending_capture_locators": _pending_captures(
                document["pending_capture_locators"]
            ),
            "predecessor_checkpoint": _predecessor(
                document["predecessor_checkpoint"]
            ),
            "authoring_epoch_id": epoch,
            "project_commit": _require_nonnegative_int(
                document["project_commit"],
                "project_commit",
            ),
        }
    )


@dataclass(frozen=True, slots=True)
class DirectContinuationCheckpoint:
    """Immutable digest-checked proof-neutral owner cut."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        document = _normalize_direct_continuation_checkpoint(self.document)
        if self.digest_sha256 != _sha256(document):
            raise ValueError("direct checkpoint digest is stale")
        object.__setattr__(self, "document", document)

    def to_reference(self) -> Mapping[str, Any]:
        self.verify_integrity()
        return deep_freeze(
            {
                "checkpoint_id": self.document["checkpoint_id"],
                "payload_sha256": self.digest_sha256,
            }
        )

    def verify_integrity(self) -> None:
        if type(self) is not DirectContinuationCheckpoint:
            raise TypeError("direct checkpoint subclasses are not exact values")
        self.__post_init__()


def prepare_direct_continuation_checkpoint(
    *,
    mission_root: OwnerRevisionRef | Mapping[str, Any],
    strategy_root: OwnerRevisionRef | Mapping[str, Any],
    resolver: Any,
    causal_pointers: Sequence[Mapping[str, Any]] = (),
    unresolved_pointers: Sequence[Mapping[str, Any]] = (),
    pending_capture_locators: Sequence[Mapping[str, Any]] = (),
    predecessor_checkpoint: Mapping[str, Any] | None,
    authoring_epoch_id: str,
    project_commit: int,
) -> DirectContinuationCheckpoint:
    """Build a current Mission + Strategy cut through explicit owner edges only."""

    mission = _owner_ref(mission_root, "mission_root")
    strategy = _owner_ref(strategy_root, "strategy_root")
    if (mission.kind, strategy.kind) != ("mission", "strategy"):
        raise DirectCheckpointError(
            "checkpoint_root_kind_invalid",
            "checkpoint roots",
            "require Mission and Strategy owner revisions",
        )
    closure, resolved = _owner_closure(
        (mission, strategy),
        resolver,
        mission_id=mission.identity,
    )
    causal = _checkpoint_pointers(causal_pointers, "causal_pointers")
    unresolved = _checkpoint_pointers(
        unresolved_pointers,
        "unresolved_pointers",
    )
    included = {item.revision_identity: item for item in closure}
    for location, pointers in (
        ("causal_pointers", causal),
        ("unresolved_pointers", unresolved),
    ):
        for index, pointer in enumerate(pointers):
            reference = owner_revision_ref_from_mapping(pointer["owner_ref"])
            expected = included.get(reference.revision_identity)
            if expected != reference:
                raise DirectCheckpointError(
                    "checkpoint_pointer_outside_closure",
                    f"{location}[{index}]",
                    "pointer owner is not reachable from the two roots",
                )
            try:
                resolve_json_pointer(
                    resolved[reference.revision_identity].validated_document,
                    pointer["json_pointer"],
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise DirectCheckpointError(
                    "checkpoint_json_pointer_invalid",
                    f"{location}[{index}]",
                    str(exc),
                ) from exc

    root_keys = {mission.revision_identity, strategy.revision_identity}
    transitive = [
        item.to_mapping()
        for item in closure
        if item.revision_identity not in root_keys
    ]
    epoch = _require_text(authoring_epoch_id, "authoring_epoch_id")
    document = deep_freeze(
        {
            "schema_version": DIRECT_CONTINUATION_CHECKPOINT_SCHEMA_VERSION,
            "kind": "direct_continuation_checkpoint",
            "checkpoint_id": _checkpoint_id(mission.identity, epoch),
            "mission_root": mission.to_mapping(),
            "strategy_root": strategy.to_mapping(),
            "transitive_owner_refs": transitive,
            "causal_pointers": causal,
            "unresolved_pointers": unresolved,
            "pending_capture_locators": _pending_captures(
                pending_capture_locators
            ),
            "predecessor_checkpoint": _predecessor(predecessor_checkpoint),
            "authoring_epoch_id": epoch,
            "project_commit": _require_nonnegative_int(
                project_commit,
                "project_commit",
            ),
        }
    )
    digest = _sha256(document)
    return DirectContinuationCheckpoint(document, digest)


# Pure direct Executive Epoch facts. Physical ordering and persistence remain
# Store-owned; these values contain no research meaning or lifecycle policy.

DIRECT_EXECUTIVE_EPOCH_EVENT_SCHEMA_VERSION = 1
_DIRECT_EPOCH_EVENT_KINDS = frozenset(
    {"authorized", "bound", "checkpointed", "failed_before_checkpoint"}
)
_DIRECT_EPOCH_EVENT_COMMON_KEYS = {
    "schema_version",
    "kind",
    "executive_epoch_id",
    "mission_id",
}
_DIRECT_EPOCH_EVENT_KEYS = {
    "authorized": _DIRECT_EPOCH_EVENT_COMMON_KEYS
    | {"mission_root", "predecessor_checkpoint"},
    "bound": _DIRECT_EPOCH_EVENT_COMMON_KEYS
    | {"goal_thread_id", "workspace_root"},
    "checkpointed": _DIRECT_EPOCH_EVENT_COMMON_KEYS | {"checkpoint_ref"},
    "failed_before_checkpoint": _DIRECT_EPOCH_EVENT_COMMON_KEYS
    | {"reconciliation"},
}
_DIRECT_FAILURE_RECONCILIATION_KEYS = {"stage", "failure_reason"}
_DIRECT_FAILURE_STAGES = {"authorization_only", "goal_runtime"}
_DIRECT_EVENT_READBACK_KEYS = {
    "executive_epoch_id",
    "event_ordinal",
    "mission_id",
    "project_commit_no",
    "event_kind",
    "event",
    "event_digest",
    "predecessor_event_ordinal",
    "predecessor_event_digest",
    "created_actor",
    "created_at",
    "row_digest",
}
_DIRECT_EPOCH_AUTHORITY_KEYS = {
    "project_id",
    "root_identity",
    "canonical_authority_digest",
    "executive_epoch_id",
    "mission_id",
    "mission_root",
    "predecessor_checkpoint",
    "bound_event_ordinal",
    "bound_event_digest",
    "goal_thread_id",
    "workspace_root",
}


def _checkpoint_ref(value: Any, location: str) -> Mapping[str, Any]:
    item = _direct_closed(
        value,
        {"checkpoint_id", "payload_sha256"},
        location,
    )
    return deep_freeze(
        {
            "checkpoint_id": _require_text(
                item["checkpoint_id"],
                f"{location}.checkpoint_id",
            ),
            "payload_sha256": _require_digest(
                item["payload_sha256"],
                f"{location}.payload_sha256",
            ),
        }
    )


def _normalize_direct_epoch_event(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("direct Executive Epoch event must be an object")
    kind = value.get("kind")
    if kind not in _DIRECT_EPOCH_EVENT_KINDS:
        raise ValueError("direct Executive Epoch event kind is unsupported")
    document = _direct_closed(
        value,
        _DIRECT_EPOCH_EVENT_KEYS[str(kind)],
        f"{kind} event",
    )
    if (
        type(document["schema_version"]) is not int
        or document["schema_version"]
        != DIRECT_EXECUTIVE_EPOCH_EVENT_SCHEMA_VERSION
    ):
        raise ValueError("direct Executive Epoch event identity is invalid")
    epoch_id = _require_text(
        document["executive_epoch_id"],
        "executive_epoch_id",
    )
    mission_id = _require_text(document["mission_id"], "mission_id")
    normalized = {
        key: document[key] for key in _DIRECT_EPOCH_EVENT_COMMON_KEYS
    }
    if kind == "authorized":
        mission_root = _owner_ref(document["mission_root"], "mission_root")
        if mission_root.kind != "mission" or mission_root.identity != mission_id:
            raise ValueError("authorized event requires its exact Mission root")
        normalized.update(
            {
                "mission_root": mission_root.to_mapping(),
                "predecessor_checkpoint": _predecessor(
                    document["predecessor_checkpoint"]
                ),
            }
        )
    elif kind == "bound":
        normalized.update(
            {
                "goal_thread_id": _require_text(
                    document["goal_thread_id"],
                    "goal_thread_id",
                ),
                "workspace_root": _require_text(
                    document["workspace_root"],
                    "workspace_root",
                ),
            }
        )
    elif kind == "checkpointed":
        normalized["checkpoint_ref"] = _checkpoint_ref(
            document["checkpoint_ref"],
            "checkpoint_ref",
        )
    else:
        reconciliation = _direct_closed(
            document["reconciliation"],
            _DIRECT_FAILURE_RECONCILIATION_KEYS,
            "reconciliation",
        )
        stage = _require_text(reconciliation["stage"], "reconciliation.stage")
        if stage not in _DIRECT_FAILURE_STAGES:
            raise ValueError("reconciliation.stage is not a factual failure stage")
        normalized["reconciliation"] = deep_freeze(
            {
                "stage": stage,
                "failure_reason": _require_text(
                    reconciliation["failure_reason"],
                    "reconciliation.failure_reason",
                ),
            }
        )
    normalized["executive_epoch_id"] = epoch_id
    normalized["mission_id"] = mission_id
    return deep_freeze(normalized)


@dataclass(frozen=True, slots=True)
class DirectExecutiveEpochEvent:
    """Immutable digest-checked fact in one direct epoch lifecycle."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        document = _normalize_direct_epoch_event(self.document)
        if self.digest_sha256 != _sha256(document):
            raise ValueError("direct Executive Epoch event digest is stale")
        object.__setattr__(self, "document", document)

    @property
    def event_kind(self) -> str:
        return str(self.document["kind"])

    @property
    def executive_epoch_id(self) -> str:
        return str(self.document["executive_epoch_id"])

    @property
    def mission_id(self) -> str:
        return str(self.document["mission_id"])

    def verify_integrity(self) -> None:
        if type(self) is not DirectExecutiveEpochEvent:
            raise TypeError("direct Executive Epoch event subclasses are not exact values")
        self.__post_init__()


def parse_direct_executive_epoch_event(
    document: Mapping[str, Any],
) -> DirectExecutiveEpochEvent:
    normalized = _normalize_direct_epoch_event(deep_thaw(document))
    digest = _sha256(normalized)
    return DirectExecutiveEpochEvent(normalized, digest)


def _direct_epoch_event_document(
    *,
    kind: str,
    executive_epoch_id: str,
    mission_id: str,
    specific: Mapping[str, Any],
) -> Mapping[str, Any]:
    return {
        "schema_version": DIRECT_EXECUTIVE_EPOCH_EVENT_SCHEMA_VERSION,
        "kind": kind,
        "executive_epoch_id": _require_text(
            executive_epoch_id,
            "executive_epoch_id",
        ),
        "mission_id": _require_text(mission_id, "mission_id"),
        **specific,
    }


def prepare_direct_executive_epoch_authorized_event(
    *,
    executive_epoch_id: str,
    mission_root: OwnerRevisionRef,
    predecessor_checkpoint: Mapping[str, Any] | None,
) -> DirectExecutiveEpochEvent:
    if type(mission_root) is not OwnerRevisionRef or mission_root.kind != "mission":
        raise TypeError("authorized event requires an exact Mission OwnerRevisionRef")
    return parse_direct_executive_epoch_event(
        _direct_epoch_event_document(
            kind="authorized",
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_root.identity,
            specific={
                "mission_root": mission_root.to_mapping(),
                "predecessor_checkpoint": _predecessor(
                    predecessor_checkpoint
                ),
            },
        )
    )


def prepare_direct_executive_epoch_bound_event(
    *,
    executive_epoch_id: str,
    mission_id: str,
    goal_thread_id: str,
    workspace_root: str,
) -> DirectExecutiveEpochEvent:
    return parse_direct_executive_epoch_event(
        _direct_epoch_event_document(
            kind="bound",
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_id,
            specific={
                "goal_thread_id": _require_text(
                    goal_thread_id,
                    "goal_thread_id",
                ),
                "workspace_root": _require_text(
                    workspace_root,
                    "workspace_root",
                ),
            },
        )
    )


def prepare_direct_executive_epoch_checkpointed_event(
    checkpoint: DirectContinuationCheckpoint,
) -> DirectExecutiveEpochEvent:
    if type(checkpoint) is not DirectContinuationCheckpoint:
        raise TypeError("checkpointed event requires DirectContinuationCheckpoint")
    checkpoint.verify_integrity()
    mission_root = owner_revision_ref_from_mapping(
        checkpoint.document["mission_root"]
    )
    return parse_direct_executive_epoch_event(
        _direct_epoch_event_document(
            kind="checkpointed",
            executive_epoch_id=str(
                checkpoint.document["authoring_epoch_id"]
            ),
            mission_id=mission_root.identity,
            specific={"checkpoint_ref": checkpoint.to_reference()},
        )
    )


def prepare_direct_executive_epoch_failed_before_checkpoint_event(
    *,
    executive_epoch_id: str,
    mission_id: str,
    reconciliation: Mapping[str, Any],
) -> DirectExecutiveEpochEvent:
    return parse_direct_executive_epoch_event(
        _direct_epoch_event_document(
            kind="failed_before_checkpoint",
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_id,
            specific={"reconciliation": reconciliation},
        )
    )


def _direct_event_readback(
    value: Mapping[str, Any],
    location: str,
) -> Mapping[str, Any]:
    item = _direct_closed(value, _DIRECT_EVENT_READBACK_KEYS, location)
    event = parse_direct_executive_epoch_event(item["event"])
    epoch_id = _require_text(
        item["executive_epoch_id"],
        f"{location}.executive_epoch_id",
    )
    mission_id = _require_text(item["mission_id"], f"{location}.mission_id")
    event_kind = _require_text(
        item["event_kind"],
        f"{location}.event_kind",
    )
    if (
        epoch_id != event.executive_epoch_id
        or mission_id != event.mission_id
        or event_kind != event.event_kind
    ):
        raise ValueError(f"{location} identity or kind differs from its document")
    digest = _require_digest(item["event_digest"], f"{location}.event_digest")
    if digest != event.digest_sha256:
        raise ValueError(f"{location} event digest differs from its document")
    ordinal = _require_positive_int(
        item["event_ordinal"],
        f"{location}.event_ordinal",
    )
    predecessor_ordinal = item["predecessor_event_ordinal"]
    if predecessor_ordinal is not None:
        predecessor_ordinal = _require_positive_int(
            predecessor_ordinal,
            f"{location}.predecessor_event_ordinal",
        )
    predecessor_digest = item["predecessor_event_digest"]
    if predecessor_digest is not None:
        predecessor_digest = _require_digest(
            predecessor_digest,
            f"{location}.predecessor_event_digest",
        )
    project_commit_no = _require_nonnegative_int(
        item["project_commit_no"],
        f"{location}.project_commit_no",
    )
    created_actor = _require_text(
        item["created_actor"],
        f"{location}.created_actor",
    )
    created_at = _require_text(item["created_at"], f"{location}.created_at")
    row_digest = _require_digest(item["row_digest"], f"{location}.row_digest")
    return deep_freeze(
        {
            "executive_epoch_id": epoch_id,
            "event_ordinal": ordinal,
            "mission_id": mission_id,
            "project_commit_no": project_commit_no,
            "event_kind": event_kind,
            "event": event,
            "event_digest": digest,
            "predecessor_event_ordinal": predecessor_ordinal,
            "predecessor_event_digest": predecessor_digest,
            "created_actor": created_actor,
            "created_at": created_at,
            "row_digest": row_digest,
        }
    )


@dataclass(frozen=True, slots=True)
class DirectExecutiveEpochAuthority:
    """Immutable digest-checked projection of one exact bound event head."""

    material: Mapping[str, Any]
    authority_sha256: str

    def __post_init__(self) -> None:
        material = _direct_closed(
            self.material,
            _DIRECT_EPOCH_AUTHORITY_KEYS,
            "direct Executive Epoch authority",
        )
        for key in (
            "project_id",
            "root_identity",
            "executive_epoch_id",
            "mission_id",
            "goal_thread_id",
            "workspace_root",
        ):
            _require_text(material[key], key)
        _require_digest(
            material["canonical_authority_digest"],
            "canonical_authority_digest",
        )
        _require_digest(material["bound_event_digest"], "bound_event_digest")
        _require_positive_int(
            material["bound_event_ordinal"],
            "bound_event_ordinal",
        )
        mission_root = _owner_ref(material["mission_root"], "mission_root")
        if (
            mission_root.kind != "mission"
            or mission_root.identity != material["mission_id"]
        ):
            raise ValueError("authority Mission root is invalid")
        _predecessor(material["predecessor_checkpoint"])
        frozen = deep_freeze(material)
        if self.authority_sha256 != _sha256(frozen):
            raise ValueError("direct Executive Epoch authority digest is stale")
        object.__setattr__(self, "material", frozen)

    @property
    def mission_id(self) -> str:
        return str(self.material["mission_id"])

    @property
    def executive_epoch_id(self) -> str:
        return str(self.material["executive_epoch_id"])

    @property
    def project_id(self) -> str:
        return str(self.material["project_id"])

    @property
    def root_identity(self) -> str:
        return str(self.material["root_identity"])

    @property
    def canonical_authority_digest(self) -> str:
        return str(self.material["canonical_authority_digest"])

    @property
    def mission_root(self) -> Mapping[str, Any]:
        return self.material["mission_root"]

    @property
    def predecessor_checkpoint(self) -> Mapping[str, Any] | None:
        return self.material["predecessor_checkpoint"]

    @property
    def goal_thread_id(self) -> str:
        return str(self.material["goal_thread_id"])

    @property
    def workspace_root(self) -> str:
        return str(self.material["workspace_root"])

    @property
    def bound_event_ordinal(self) -> int:
        return int(self.material["bound_event_ordinal"])

    @property
    def bound_event_digest(self) -> str:
        return str(self.material["bound_event_digest"])

    def verify_integrity(self) -> None:
        if type(self) is not DirectExecutiveEpochAuthority:
            raise TypeError(
                "direct Executive Epoch authority subclasses are not exact values"
            )
        self.__post_init__()


def reissue_direct_executive_epoch_authority(
    *,
    event_readbacks: Sequence[Mapping[str, Any]],
    project_id: str,
    root_identity: str,
    canonical_authority_digest: str,
) -> DirectExecutiveEpochAuthority:
    readbacks = _direct_sequence(event_readbacks, "event_readbacks")
    if len(readbacks) != 2:
        raise ValueError("authority requires exactly authorized then bound readbacks")
    authorized = _direct_event_readback(readbacks[0], "event_readbacks[0]")
    bound = _direct_event_readback(readbacks[1], "event_readbacks[1]")
    authorized_event = authorized["event"]
    bound_event = bound["event"]
    assert type(authorized_event) is DirectExecutiveEpochEvent
    assert type(bound_event) is DirectExecutiveEpochEvent
    if (
        authorized_event.event_kind != "authorized"
        or bound_event.event_kind != "bound"
        or authorized["event_ordinal"] != 1
        or authorized["predecessor_event_ordinal"] is not None
        or authorized["predecessor_event_digest"] is not None
        or bound["event_ordinal"] != 2
        or bound["predecessor_event_ordinal"] != 1
        or bound["predecessor_event_digest"] != authorized["event_digest"]
    ):
        raise ValueError("event readbacks are not the exact current authorized-bound chain")
    if (
        authorized_event.executive_epoch_id != bound_event.executive_epoch_id
        or authorized_event.mission_id != bound_event.mission_id
    ):
        raise ValueError("event readbacks cross an Executive Epoch or Mission")
    material = deep_freeze(
        {
            "project_id": _require_text(project_id, "project_id"),
            "root_identity": _require_text(root_identity, "root_identity"),
            "canonical_authority_digest": _require_digest(
                canonical_authority_digest,
                "canonical_authority_digest",
            ),
            "executive_epoch_id": bound_event.executive_epoch_id,
            "mission_id": bound_event.mission_id,
            "mission_root": authorized_event.document["mission_root"],
            "predecessor_checkpoint": authorized_event.document[
                "predecessor_checkpoint"
            ],
            "bound_event_ordinal": bound["event_ordinal"],
            "bound_event_digest": bound["event_digest"],
            "goal_thread_id": bound_event.document["goal_thread_id"],
            "workspace_root": bound_event.document["workspace_root"],
        }
    )
    return DirectExecutiveEpochAuthority(
        material,
        _sha256(material),
    )
