"""Neutral Context catalog and Codex-authored Context selection boundary.

Deterministic code enumerates exact canonical, projection, Mission,
semantic-contract, and Store/CAS-verified Evidence owners.  The one current
coordinating Codex Executive Epoch authors every inclusion and omission.  This
module validates the resulting complete partition, universal controls,
dependencies, and budgets; it never infers mathematical applicability or
chooses relevance.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import quote, unquote

from .context_manifest import (
    ContextManifest,
    NativeContextJudgment,
    NativeContextStaleness,
    assess_native_context_judgment_staleness,
    issue_context_manifest,
    issue_native_context_judgment_document,
    validate_context_manifest_document,
)
from .evidence_store import (
    BlobRecord,
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_model import (
    MISSION_SUPPORT_SESSION_FUNCTIONS,
    MissionBundle,
    session_function_allowed_for_topology,
    validate_mission_bundle,
)
from .mission_semantic_output import (
    SemanticOutputContract,
)
from .mission_executive import (
    ExecutiveEpochAuthority,
    assert_executive_epoch_authority_current,
    prepare_checkpoint_reference,
)
from .research_model import (
    CanonicalStateSnapshot,
    OperationFailure,
    OperationResult,
    ProjectionBundle,
    deep_freeze,
    deep_thaw,
)
from .research_projections import autonomous_projection_bundle_failure
from .research_semantics import SessionFunction


CONTEXT_CATALOG_CONTRACT_VERSION = 1
CONTEXT_ASSIGNMENT_CONTRACT_VERSION = 1
CONTEXT_SELECTION_POLICY_VERSION = 1
CONTEXT_SELECTION_SCHEMA_VERSION = 1
CONTEXT_EXECUTION_POLICY_SCHEMA_VERSION = 2
CONTEXT_REVISION_SCHEMA_VERSION = 1
EXECUTIVE_AUTHORED_PARTITION_POLICY_NAME = "executive_authored_partition_v1"
AUTHORED_CONTEXT_EVIDENCE_SUBTYPE = "authored_context_selection"
NATIVE_CONTEXT_JUDGMENT_EVIDENCE_SUBTYPE = "native_context_judgment"

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CATALOG_ISSUER_TOKEN = object()
_SOURCE_SNAPSHOT_ISSUER_TOKEN = object()
_ASSIGNMENT_ISSUER_TOKEN = object()
_POLICY_ISSUER_TOKEN = object()
_SELECTION_ISSUER_TOKEN = object()
_EXECUTION_POLICY_ISSUER_TOKEN = object()
_COMPOSED_ISSUER_TOKEN = object()
_EVIDENCE_MATERIAL_ISSUER_TOKEN = object()
_PERSISTED_CONTEXT_ISSUER_TOKEN = object()
_NATIVE_PANORAMA_ISSUER_TOKEN = object()
_NATIVE_RETRIEVAL_ISSUER_TOKEN = object()
_CONTEXT_REVISION_ISSUER_TOKEN = object()
_ISSUER_SECRET = os.urandom(32)

_REFERENCE_KEYS = {"kind", "identity", "revision", "payload_sha256"}
_ORDINARY_INPUT_KEYS = {"kind", "identity", "revision"}
_EVIDENCE_INPUT_KEYS = {
    "kind",
    "identity",
    "revision",
    "digest_sha256",
    "closure_id",
    "closure_digest",
    "blob_sha256",
    "blob_byte_length",
}
_EVIDENCE_MATERIAL_KEYS = {
    "evidence_id",
    "revision",
    "payload",
    "payload_sha256",
    "closure_id",
    "closure_digest",
    "blobs",
    "relations",
    "provenance",
    "independence_disclosures",
    "is_current_head",
    "reachability",
    "owner_snapshot_sha256",
}
_CANDIDATE_MATERIAL_KEYS = {
    "candidate_id",
    "revision",
    "payload",
    "payload_sha256",
    "is_current_head",
    "reachability",
    "owner_snapshot_sha256",
}
_EVIDENCE_BLOB_KEYS = {
    "role",
    "ordinal",
    "sha256",
    "byte_length",
    "media_type",
    "encoding",
    "inline_utf8",
    "attachment",
}
_ATTACHMENT_KEYS = {"logical_name"}
_REACHABILITY_KEYS = {"reason", "path"}
_RESOLUTION_REQUIREMENT_KEYS = {
    "relation_id",
    "requirement_evidence_id",
    "requirement_revision",
    "requirement_kind",
}
_INPUT_KINDS = {"program", "branch", "candidate", "evidence"}
_SUPPORT_FUNCTIONS = {
    function.value for function in MISSION_SUPPORT_SESSION_FUNCTIONS
}
_CONTEXT_REVISION_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "mission_id",
    "context_id",
    "purpose",
    "question",
    "indispensable_ground",
    "owner_source_references",
    "known_omissions",
    "restricted_uses",
    "independence_treatment",
    "restrictions",
    "invalidation_conditions",
}
_CONTEXT_GROUND_KEYS = {"reference", "why"}
_CONTEXT_SOURCE_KEYS = {"reference", "retrieval", "provenance"}
_CONTEXT_INVALIDATION_KEYS = {"reference", "condition"}


def _sha256(value: Any) -> str:
    raw = value if isinstance(value, bytes) else canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code=code, location=location, message=message),
    )


def _require_text(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location} must be a non-empty string")
    return value


def _require_object(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f"{location} must be a non-empty object")
    return value


def _require_positive_int(value: Any, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{location} must be a positive integer")
    return value


def _require_nonnegative_int(value: Any, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{location} must be a nonnegative integer")
    return value


def _require_sha256(value: Any, location: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{location} must be a lowercase SHA-256")
    return value


def context_reference_key(reference: Mapping[str, Any]) -> tuple[str, str, int, str]:
    """Return the complete immutable Context-reference identity."""

    if not isinstance(reference, Mapping) or set(reference) != _REFERENCE_KEYS:
        raise ValueError("Context reference must have kind, identity, revision, and digest")
    return (
        _require_text(reference["kind"], "reference.kind"),
        _require_text(reference["identity"], "reference.identity"),
        _require_positive_int(reference["revision"], "reference.revision"),
        _require_sha256(reference["payload_sha256"], "reference.payload_sha256"),
    )


def render_native_context_handle(reference: Mapping[str, Any]) -> str:
    """Render the sole readable stable native Context handle grammar."""

    kind, identity, revision, digest = context_reference_key(reference)
    return f"ctxh1/{quote(kind, safe='')}/{quote(identity, safe='')}/{revision}/{digest}"


def parse_native_context_handle(handle: str) -> Mapping[str, Any]:
    """Parse and canonical-round-trip one owner-rendered native Context handle."""

    text = _require_text(handle, "native Context handle")
    parts = text.split("/")
    if len(parts) != 5 or parts[0] != "ctxh1":
        raise ValueError("native Context handle has an unsupported grammar")
    try:
        revision = int(parts[3])
    except ValueError as exc:
        raise ValueError("native Context handle revision is invalid") from exc
    reference = deep_freeze(
        {
            "kind": unquote(parts[1]),
            "identity": unquote(parts[2]),
            "revision": revision,
            "payload_sha256": parts[4],
        }
    )
    context_reference_key(reference)
    if render_native_context_handle(reference) != text:
        raise ValueError("native Context handle is not canonical")
    return reference


def _native_reference(value: str | Mapping[str, Any]) -> Mapping[str, Any]:
    return parse_native_context_handle(value) if isinstance(value, str) else value


def _reference(
    *, kind: str, identity: str, revision: int, payload: Mapping[str, Any]
) -> Mapping[str, Any]:
    return deep_freeze(
        {
            "kind": kind,
            "identity": identity,
            "revision": revision,
            "payload_sha256": _sha256(payload),
        }
    )


def _seal(kind: str, material: Mapping[str, Any]) -> str:
    return hmac.new(
        _ISSUER_SECRET,
        canonical_json_bytes({"kind": kind, "material": material}),
        hashlib.sha256,
    ).hexdigest()


def _require_mapping_sequence(value: Any, location: str) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    result: list[Mapping[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise ValueError(f"{location}[{index}] must be an object")
        result.append(item)
    return tuple(result)


def _require_text_sequence(value: Any, location: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    result = tuple(_require_text(item, f"{location}[{index}]") for index, item in enumerate(value))
    if result != tuple(sorted(result)) or len(result) != len(set(result)):
        raise ValueError(f"{location} must be unique and sorted")
    return result


def _validate_first_class_context_document(document: Mapping[str, Any]) -> None:
    if not isinstance(document, Mapping) or set(document) != _CONTEXT_REVISION_KEYS:
        raise ValueError("first-class Context has the wrong closed shape")
    if document["schema_version"] != CONTEXT_REVISION_SCHEMA_VERSION:
        raise ValueError("first-class Context schema version is unsupported")
    if document["kind"] != "first_class_context":
        raise ValueError("first-class Context kind is invalid")
    for key in ("project_id", "mission_id", "context_id", "purpose", "question"):
        _require_text(document[key], key)

    sources = _require_mapping_sequence(
        document["owner_source_references"], "owner_source_references"
    )
    source_keys: set[tuple[str, str, int, str]] = set()
    for index, item in enumerate(sources):
        if set(item) != _CONTEXT_SOURCE_KEYS:
            raise ValueError(
                f"owner_source_references[{index}] has the wrong closed shape"
            )
        reference_key = context_reference_key(item["reference"])
        if reference_key in source_keys:
            raise ValueError("owner_source_references must not repeat a reference")
        source_keys.add(reference_key)
        _require_text(item["retrieval"], f"owner_source_references[{index}].retrieval")
        _require_text(item["provenance"], f"owner_source_references[{index}].provenance")

    ground = _require_mapping_sequence(
        document["indispensable_ground"], "indispensable_ground"
    )
    if not ground:
        raise ValueError("indispensable_ground must not be empty")
    ground_keys: set[tuple[str, str, int, str]] = set()
    for index, item in enumerate(ground):
        if set(item) != _CONTEXT_GROUND_KEYS:
            raise ValueError(f"indispensable_ground[{index}] has the wrong closed shape")
        reference_key = context_reference_key(item["reference"])
        if reference_key not in source_keys:
            raise ValueError("indispensable ground must name an exact owner/source reference")
        if reference_key in ground_keys:
            raise ValueError("indispensable_ground must not repeat a reference")
        ground_keys.add(reference_key)
        _require_text(item["why"], f"indispensable_ground[{index}].why")

    for key in ("known_omissions", "restricted_uses", "restrictions"):
        _require_text_sequence(document[key], key)
    independence = _require_object(
        document["independence_treatment"], "independence_treatment"
    )
    canonical_json_bytes(independence)

    invalidations = _require_mapping_sequence(
        document["invalidation_conditions"], "invalidation_conditions"
    )
    invalidation_keys: set[tuple[str, str, int, str]] = set()
    for index, item in enumerate(invalidations):
        if set(item) != _CONTEXT_INVALIDATION_KEYS:
            raise ValueError(
                f"invalidation_conditions[{index}] has the wrong closed shape"
            )
        reference_key = context_reference_key(item["reference"])
        if reference_key not in source_keys:
            raise ValueError(
                "invalidation conditions must name an exact owner/source reference"
            )
        if reference_key in invalidation_keys:
            raise ValueError("invalidation_conditions must not repeat a reference")
        invalidation_keys.add(reference_key)
        _require_text(item["condition"], f"invalidation_conditions[{index}].condition")


def _context_dependency_heads(
    document: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    references = {
        context_reference_key(item["reference"]): deep_freeze(item["reference"])
        for item in document["owner_source_references"]
    }
    return tuple(references[key] for key in sorted(references))


def context_attachment_logical_name(blob_sha256: str) -> str:
    """Return the sole provider-safe logical delivery name for a Context Blob."""

    digest = _require_sha256(blob_sha256, "blob_sha256")
    return f"evidence/blobs/sha256/{digest}"


def _validate_evidence_material_document(document: Mapping[str, Any]) -> None:
    if not isinstance(document, Mapping) or set(document) != _EVIDENCE_MATERIAL_KEYS:
        raise ValueError("Context Evidence material has the wrong closed shape")
    _require_text(document["evidence_id"], "evidence_id")
    _require_positive_int(document["revision"], "revision")
    payload = document["payload"]
    if not isinstance(payload, Mapping):
        raise ValueError("Evidence payload must be an object")
    payload_digest = _require_sha256(document["payload_sha256"], "payload_sha256")
    if payload_digest != _sha256(payload):
        raise ValueError("Evidence payload digest is stale")
    if (
        payload.get("evidence_id") != document["evidence_id"]
        or payload.get("revision") != document["revision"]
    ):
        raise ValueError("Evidence descriptor identity differs from its exact payload")
    if payload.get("availability_state") != "verified_available":
        raise ValueError("Context Evidence requires verified Store/CAS availability")
    if payload.get("canonical_effect") != "none":
        raise ValueError("cataloged Evidence has no canonical effect")
    _require_text(document["closure_id"], "closure_id")
    _require_sha256(document["closure_digest"], "closure_digest")
    blobs = _require_mapping_sequence(document["blobs"], "blobs")
    if not blobs:
        raise ValueError("Context Evidence must bind at least one verified blob")
    ordinals: list[int] = []
    for index, blob in enumerate(blobs):
        if set(blob) != _EVIDENCE_BLOB_KEYS:
            raise ValueError(f"blobs[{index}] has the wrong closed shape")
        _require_text(blob["role"], f"blobs[{index}].role")
        ordinal = blob["ordinal"]
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 0:
            raise ValueError(f"blobs[{index}].ordinal must be a nonnegative integer")
        ordinals.append(ordinal)
        _require_sha256(blob["sha256"], f"blobs[{index}].sha256")
        byte_length = blob["byte_length"]
        if (
            isinstance(byte_length, bool)
            or not isinstance(byte_length, int)
            or byte_length < 0
        ):
            raise ValueError(
                f"blobs[{index}].byte_length must be a nonnegative integer"
            )
        _require_text(blob["media_type"], f"blobs[{index}].media_type")
        encoding = blob["encoding"]
        if encoding is not None:
            _require_text(encoding, f"blobs[{index}].encoding")
        inline = blob["inline_utf8"]
        attachment = blob["attachment"]
        if inline is not None and attachment is not None:
            raise ValueError(
                f"blobs[{index}] cannot carry both inline and attachment content"
            )
        if inline is not None:
            if not isinstance(inline, str):
                raise ValueError(f"blobs[{index}].inline_utf8 must be text or null")
            raw = inline.encode("utf-8")
            if len(raw) != byte_length or _sha256(raw) != blob["sha256"]:
                raise ValueError(f"blobs[{index}] inline bytes do not match Blob truth")
        elif attachment is not None:
            if not isinstance(attachment, Mapping) or set(attachment) != _ATTACHMENT_KEYS:
                raise ValueError(f"blobs[{index}].attachment has the wrong closed shape")
            logical_name = _require_text(
                attachment["logical_name"],
                f"blobs[{index}].attachment.logical_name",
            )
            if logical_name != context_attachment_logical_name(blob["sha256"]):
                raise ValueError(
                    f"blobs[{index}].attachment.logical_name is not digest-derived"
                )
    if ordinals != list(range(len(blobs))):
        raise ValueError("Evidence blobs must have complete deterministic ordinal order")
    for field_name in ("relations", "provenance", "independence_disclosures"):
        _require_mapping_sequence(document[field_name], field_name)
    if not isinstance(document["is_current_head"], bool):
        raise ValueError("is_current_head must be boolean")
    _validate_reachability(document["reachability"])
    _require_sha256(document["owner_snapshot_sha256"], "owner_snapshot_sha256")


def _validate_reachability(value: Any) -> tuple[Mapping[str, Any], ...]:
    records = _require_mapping_sequence(value, "reachability")
    if not records:
        raise ValueError("reachability must name at least one exact Store path")
    keys: list[bytes] = []
    for index, record in enumerate(records):
        if set(record) != _REACHABILITY_KEYS:
            raise ValueError(f"reachability[{index}] has the wrong closed shape")
        _require_text(record["reason"], f"reachability[{index}].reason")
        path = _require_mapping_sequence(record["path"], f"reachability[{index}].path")
        if not path:
            raise ValueError(f"reachability[{index}].path must be nonempty")
        for path_index, reference in enumerate(path):
            if set(reference) != _REFERENCE_KEYS:
                raise ValueError(
                    f"reachability[{index}].path[{path_index}] has the wrong shape"
                )
            context_reference_key(reference)
        keys.append(canonical_json_bytes(record))
    if keys != sorted(keys) or len(keys) != len(set(keys)):
        raise ValueError("reachability must be unique and deterministically sorted")
    return records


def _validate_candidate_material_document(document: Mapping[str, Any]) -> None:
    if not isinstance(document, Mapping) or set(document) != _CANDIDATE_MATERIAL_KEYS:
        raise ValueError("Context Candidate material has the wrong closed shape")
    _require_text(document["candidate_id"], "candidate_id")
    _require_positive_int(document["revision"], "revision")
    payload = document["payload"]
    if not isinstance(payload, Mapping):
        raise ValueError("Candidate payload must be an object")
    if (
        payload.get("candidate_id") != document["candidate_id"]
        or payload.get("revision") != document["revision"]
        or payload.get("canonical_effect") != "none"
    ):
        raise ValueError("Candidate descriptor differs from its exact payload")
    if _require_sha256(document["payload_sha256"], "payload_sha256") != _sha256(
        payload
    ):
        raise ValueError("Candidate payload digest is stale")
    if not isinstance(document["is_current_head"], bool):
        raise ValueError("is_current_head must be boolean")
    _validate_reachability(document["reachability"])
    _require_sha256(document["owner_snapshot_sha256"], "owner_snapshot_sha256")


def _material_inventory_rows(
    evidence_materials: Sequence["ContextEvidenceMaterial"],
    candidate_materials: Sequence[Mapping[str, Any]],
    *,
    current: bool,
) -> list[Mapping[str, Any]]:
    rows = [
        {
            "kind": "evidence",
            "identity": item.document["evidence_id"],
            "revision": item.document["revision"],
            "payload_sha256": item.document["payload_sha256"],
            "material_sha256": item.digest_sha256,
        }
        for item in evidence_materials
        if bool(item.document["is_current_head"]) is current
    ]
    rows.extend(
        {
            "kind": "candidate",
            "identity": item["candidate_id"],
            "revision": item["revision"],
            "payload_sha256": item["payload_sha256"],
            "material_sha256": _sha256(item),
        }
        for item in candidate_materials
        if bool(item["is_current_head"]) is current
    )
    return sorted(
        rows,
        key=lambda item: (
            str(item["kind"]),
            str(item["identity"]),
            int(item["revision"]),
            str(item["payload_sha256"]),
        ),
    )


@dataclass(frozen=True, slots=True)
class ContextAssignment:
    """Issuer-derived identity and semantic contract for one future Session."""

    document: Mapping[str, Any]
    digest_sha256: str
    execution_policy: "ContextExecutionPolicy"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if type(self.execution_policy) is not ContextExecutionPolicy:
            raise TypeError("Context assignment requires an exact execution policy")
        self.execution_policy.verify_issued()
        if self._issuer_token is not _ASSIGNMENT_ISSUER_TOKEN:
            raise ValueError("Context assignments are issued only from an exact Mission")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context assignment digest is stale")
        if (
            self.document["execution_policy_sha256"]
            != self.execution_policy.digest_sha256
        ):
            raise ValueError("Context assignment execution policy is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_assignment", self._seal_material()),
        ):
            raise ValueError("Context assignment issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContextExecutionPolicy:
    """Issuer-sealed delivery/principal and information-eligibility boundary.

    Provider-backed policies retain the provider capability fields.  The fixed
    ``codex_goal/native_subagent`` variant records only executive-internal
    delivery constraints because model selection has already occurred.
    """

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _EXECUTION_POLICY_ISSUER_TOKEN:
            raise ValueError("Context execution policies require exact issuer authority")
        common_keys = {
            "schema_version",
            "kind",
            "source_kind",
            "provider_id",
            "provider_profile",
            "principal_id",
            "allowed_security_classifications",
            "execution_policy_requirements",
            "supported_media_types",
            "supported_encodings",
            "binary_encoding_supported",
            "staged_input_supported",
            "prompt_transport",
            "prompt_measurement_profile",
            "mission_authorization_sha256",
            "mathematical_effect",
        }
        is_native_codex = (
            self.document.get("provider_id"),
            self.document.get("provider_profile"),
        ) == ("codex_goal", "native_subagent")
        provider_keys = {
            "model_profile",
            "reasoning_effort",
            "max_prompt_bytes",
            "max_prompt_units",
            "qualification_receipt_sha256",
            "provider_input_capability_sha256",
        }
        expected_keys = common_keys if is_native_codex else common_keys | provider_keys
        if set(self.document) != expected_keys:
            raise ValueError("Context execution policy has the wrong closed shape")
        if (
            self.document["schema_version"]
            != CONTEXT_EXECUTION_POLICY_SCHEMA_VERSION
            or self.document["kind"]
            != (
            "research_context_execution_policy"
            )
        ):
            raise ValueError("Context execution policy identity is invalid")
        if self.document["source_kind"] not in {
            "workspace_store_effective",
            "test_fixture",
        }:
            raise ValueError("Context execution policy source is unsupported")
        for field_name in (
            "provider_id",
            "provider_profile",
            "principal_id",
            "prompt_transport",
            "prompt_measurement_profile",
        ):
            _require_text(self.document[field_name], field_name)
        if not is_native_codex:
            for field_name in ("model_profile", "reasoning_effort"):
                _require_text(self.document[field_name], field_name)
        for field_name in (
            "allowed_security_classifications",
            "supported_media_types",
            "supported_encodings",
        ):
            values = _require_text_sequence(self.document[field_name], field_name)
            if field_name != "supported_encodings" and not values:
                raise ValueError(f"{field_name} must be nonempty")
        requirements = self.document["execution_policy_requirements"]
        if not isinstance(requirements, Mapping) or set(requirements) != {
            "resource_minimum",
            "tool_minimum",
            "network_minimum",
            "sandbox_minimum",
        }:
            raise ValueError("execution-policy requirements have the wrong closed shape")
        if any(
            value not in {"unsupported", "best_effort", "hard"}
            for value in requirements.values()
        ):
            raise ValueError("execution-policy requirements are invalid")
        for field_name in (
            "binary_encoding_supported",
            "staged_input_supported",
        ):
            if not isinstance(self.document[field_name], bool):
                raise ValueError(f"{field_name} must be boolean")
        if not is_native_codex:
            _require_nonnegative_int(
                self.document["max_prompt_bytes"], "max_prompt_bytes"
            )
            _require_nonnegative_int(
                self.document["max_prompt_units"], "max_prompt_units"
            )
            qualification = self.document["qualification_receipt_sha256"]
            if qualification is not None:
                _require_sha256(qualification, "qualification_receipt_sha256")
            _require_sha256(
                self.document["provider_input_capability_sha256"],
                "provider_input_capability_sha256",
            )
        _require_sha256(
            self.document["mission_authorization_sha256"],
            "mission_authorization_sha256",
        )
        if self.document["mathematical_effect"] != "none":
            raise ValueError("Context execution policy has no mathematical effect")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context execution policy digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_execution_policy", self._seal_material()),
        ):
            raise ValueError("Context execution policy issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContextSelectionValidationPolicy:
    """Closed universal-control and fail-closed budget policy.

    This policy can reject a Codex-authored partition.  It cannot create,
    rank, trim, or otherwise change that partition.
    """

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _POLICY_ISSUER_TOKEN:
            raise ValueError("Context policy must be issued by the Context owner")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context policy digest is stale")
        base_keys = {
            "schema_version",
            "kind",
            "policy_name",
            "partition_rule",
            "universal_control_rule",
            "budget_behavior",
            "source_kind",
            "owner_snapshot_sha256",
            "execution_policy_sha256",
            "mathematical_effect",
        }
        limit_keys = {
            "max_utf8_bytes",
            "max_selected_references",
            "max_attachment_count",
            "max_attachment_bytes",
        }
        budget_behavior = self.document.get("budget_behavior")
        expected_keys = (
            base_keys
            if budget_behavior == "no_repository_ceiling"
            else base_keys | limit_keys
        )
        if set(self.document) != expected_keys:
            raise ValueError("Context selection policy has the wrong closed shape")
        if (
            self.document["schema_version"] != CONTEXT_SELECTION_POLICY_VERSION
            or self.document["kind"]
            != "research_context_selection_validation_policy"
            or self.document["policy_name"]
            != EXECUTIVE_AUTHORED_PARTITION_POLICY_NAME
            or self.document["partition_rule"]
            != "executive_authored_every_catalog_member_exactly_once"
            or self.document["universal_control_rule"]
            != "require_exact_inclusion_or_block"
            or budget_behavior
            not in {
                "block_without_ranking_trimming_or_truncation",
                "no_repository_ceiling",
            }
            or self.document["mathematical_effect"] != "none"
        ):
            raise ValueError("Context selection policy semantics are invalid")
        if self.document["source_kind"] not in {
            "workspace_store_effective",
            "test_fixture",
        }:
            raise ValueError("Context composition policy source is unsupported")
        _require_sha256(self.document["owner_snapshot_sha256"], "owner_snapshot_sha256")
        _require_sha256(
            self.document["execution_policy_sha256"],
            "execution_policy_sha256",
        )
        if budget_behavior != "no_repository_ceiling":
            for field_name in ("max_utf8_bytes", "max_selected_references"):
                _require_positive_int(self.document[field_name], field_name)
            for field_name in ("max_attachment_count", "max_attachment_bytes"):
                _require_nonnegative_int(self.document[field_name], field_name)
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_policy", self._seal_material()),
        ):
            raise ValueError("Context policy issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContextCatalog:
    """Immutable issuer-derived universe for one exact Context assignment."""

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _CATALOG_ISSUER_TOKEN:
            raise ValueError("Context catalogs are issued only from exact source owners")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context catalog digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_catalog", self._seal_material()),
        ):
            raise ValueError("Context catalog issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContextSelection:
    """Issuer-sealed exact partition authored by one current Codex epoch."""

    document: Mapping[str, Any]
    digest_sha256: str
    authority: ExecutiveEpochAuthority
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if type(self.authority) is not ExecutiveEpochAuthority:
            raise TypeError("Context selection requires exact ExecutiveEpochAuthority")
        self.authority.verify_issued()
        if self._issuer_token is not _SELECTION_ISSUER_TOKEN:
            raise ValueError("Context selections require current Executive Epoch issuance")
        expected_keys = {
            "schema_version",
            "kind",
            "catalog_sha256",
            "assignment_sha256",
            "executive_epoch_id",
            "executive_epoch_authority_sha256",
            "inclusions",
            "omissions",
            "authored_at",
            "canonical_effect",
            "mathematical_effect",
        }
        if set(self.document) != expected_keys:
            raise ValueError("Context selection has the wrong closed shape")
        if (
            self.document["schema_version"] != CONTEXT_SELECTION_SCHEMA_VERSION
            or self.document["kind"] != "research_context_selection"
            or self.document["executive_epoch_id"]
            != self.authority.executive_epoch_id
            or self.document["executive_epoch_authority_sha256"]
            != self.authority.authority_sha256
            or self.document["canonical_effect"] != "none"
            or self.document["mathematical_effect"] != "none"
        ):
            raise ValueError("Context selection authority/effect binding is invalid")
        for field_name in (
            "catalog_sha256",
            "assignment_sha256",
            "executive_epoch_authority_sha256",
        ):
            _require_sha256(self.document[field_name], field_name)
        _require_text(self.document["executive_epoch_id"], "executive_epoch_id")
        _require_text(self.document["authored_at"], "authored_at")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context selection digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_selection", self._seal_material()),
        ):
            raise ValueError("Context selection issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {
            "document": self.document,
            "digest_sha256": self.digest_sha256,
            "executive_epoch_authority_sha256": self.authority.authority_sha256,
        }

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContextEvidenceMaterial:
    """One Store/CAS-verified current Evidence head prepared for Context.

    The descriptor is generic: ordinary Evidence, A1 requirements, reviews,
    corrections, formal artifacts, and Session outputs all use the same exact
    metadata/closure/blob/provenance representation.  Semantic-output bindings
    may appear in ``payload`` but do not define which heads exist.
    """

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _EVIDENCE_MATERIAL_ISSUER_TOKEN:
            raise ValueError("Context Evidence material must be issued after Store/CAS verification")
        _validate_evidence_material_document(self.document)
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context Evidence material digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_evidence_material", self._seal_material()),
        ):
            raise ValueError("Context Evidence material issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {"document": self.document, "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class NativeContextPanorama:
    """Deterministic orientation over available native Context material.

    A panorama exposes stable handles and structural capsules.  It does not
    decide relevance, claim inspection, or require the Executive to classify
    every available record before mathematical work can begin.
    """

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _NATIVE_PANORAMA_ISSUER_TOKEN:
            raise ValueError("native Context panorama requires owner issuance")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("native Context panorama digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal(
                "native_context_panorama",
                {"document": self.document, "digest_sha256": self.digest_sha256},
            ),
        ):
            raise ValueError("native Context panorama issuer seal is stale")

    def verify_issued(self) -> None:
        if type(self) is not NativeContextPanorama:
            raise ValueError("native Context panorama subclasses have no authority")
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class NativeContextRetrieval:
    """Lossless, readable retrieval of explicitly requested panorama handles."""

    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _NATIVE_RETRIEVAL_ISSUER_TOKEN:
            raise ValueError("native Context retrieval requires owner issuance")
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("native Context retrieval digest is stale")
        for item in self.document["items"]:
            raw = str(item["canonical_utf8"]).encode("utf-8")
            if (
                len(raw) != item["byte_length"]
                or hashlib.sha256(raw).hexdigest() != item["sha256"]
                or raw != canonical_json_bytes(item["record"])
            ):
                raise ValueError("native Context retrieval is not lossless")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal(
                "native_context_retrieval",
                {"document": self.document, "digest_sha256": self.digest_sha256},
            ),
        ):
            raise ValueError("native Context retrieval issuer seal is stale")

    def verify_issued(self) -> None:
        if type(self) is not NativeContextRetrieval:
            raise ValueError("native Context retrieval subclasses have no authority")
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class PersistedNativeContextJudgment:
    judgment: NativeContextJudgment
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.judgment) is not NativeContextJudgment:
            raise TypeError("persisted native Context requires exact judgment")
        self.judgment.verify_issued()
        _require_text(self.evidence_id, "evidence_id")
        _require_positive_int(self.evidence_revision, "evidence_revision")
        _require_sha256(self.evidence_payload_digest, "evidence_payload_digest")


@dataclass(frozen=True, slots=True)
class ContextSourceSnapshot:
    """Exhaustive issuer-sealed material captured by the future Store owner.

    No public constructor currently turns an arbitrary Evidence sequence into
    this value.  The WorkspaceStore integration must enumerate and attest the
    complete current Evidence-head set in the same read boundary as its Mission
    heads before a live source snapshot can be issued.
    """

    canonical_snapshot: CanonicalStateSnapshot
    projections: ProjectionBundle
    mission_bundle: MissionBundle
    assignment: ContextAssignment
    execution_policy: ContextExecutionPolicy
    semantic_contract: SemanticOutputContract
    validation_policy: ContextSelectionValidationPolicy
    evidence_materials: tuple[ContextEvidenceMaterial, ...]
    candidate_materials: tuple[Mapping[str, Any], ...]
    source_kind: str
    owner_snapshot_sha256: str
    mission_runtime_snapshot_sha256: str
    current_head_attestation_sha256: str
    current_head_count: int
    reachable_history_attestation_sha256: str
    reachable_history_count: int
    policy_exclusions_present: bool
    digest_sha256: str
    live_eligible: bool
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_materials", tuple(self.evidence_materials))
        object.__setattr__(
            self,
            "candidate_materials",
            tuple(deep_freeze(deep_thaw(item)) for item in self.candidate_materials),
        )
        if self._issuer_token is not _SOURCE_SNAPSHOT_ISSUER_TOKEN:
            raise ValueError("Context source snapshots require exhaustive owner issuance")
        if type(self.canonical_snapshot) is not CanonicalStateSnapshot:
            raise TypeError("Context source requires an exact canonical snapshot")
        if type(self.projections) is not ProjectionBundle:
            raise TypeError("Context source requires exact autonomous projections")
        projection_failure = autonomous_projection_bundle_failure(
            self.canonical_snapshot,
            self.projections,
        )
        if projection_failure is not None:
            raise ValueError(projection_failure.message)
        bundle = _validated_bundle(self.mission_bundle)
        self.assignment.verify_issued()
        if type(self.execution_policy) is not ContextExecutionPolicy:
            raise TypeError("Context source requires an exact execution policy")
        self.execution_policy.verify_issued()
        if self.assignment.execution_policy is not self.execution_policy:
            raise ValueError("Context source assignment and execution policy differ")
        if type(self.semantic_contract) is not SemanticOutputContract:
            raise TypeError("Context source requires an exact semantic contract")
        if type(self.validation_policy) is not ContextSelectionValidationPolicy:
            raise TypeError("Context source requires an exact selection policy")
        self.validation_policy.verify_issued()
        if (
            self.assignment.document["mission_bundle_sha256"]
            != bundle.digest_sha256
            or self.assignment.document["semantic_contract_sha256"]
            != self.semantic_contract.schema_sha256
            or self.assignment.document["semantic_output_kind"]
            != self.semantic_contract.kind
            or self.assignment.document["project_id"]
            != bundle.document["project_id"]
        ):
            raise ValueError("Context source owners do not share one exact assignment")
        for item in self.evidence_materials:
            if type(item) is not ContextEvidenceMaterial:
                raise TypeError("Context source Evidence must be exact Store material")
            item.verify_issued()
            if item.document["owner_snapshot_sha256"] != self.owner_snapshot_sha256:
                raise ValueError("Context Evidence material belongs to another owner snapshot")
        for item in self.candidate_materials:
            _validate_candidate_material_document(item)
            if item["owner_snapshot_sha256"] != self.owner_snapshot_sha256:
                raise ValueError("Context Candidate material belongs to another owner snapshot")
        current_rows = _material_inventory_rows(
            self.evidence_materials,
            self.candidate_materials,
            current=True,
        )
        history_rows = _material_inventory_rows(
            self.evidence_materials,
            self.candidate_materials,
            current=False,
        )
        identities = [(str(item["kind"]), str(item["identity"])) for item in current_rows]
        if len(identities) != len(set(identities)):
            raise ValueError("Context source contains more than one current head per identity")
        versioned = [
            (str(item["kind"]), str(item["identity"]), int(item["revision"]))
            for item in current_rows + history_rows
        ]
        if len(versioned) != len(set(versioned)):
            raise ValueError("Context current and historical material overlap")
        _require_sha256(self.owner_snapshot_sha256, "owner_snapshot_sha256")
        _require_sha256(self.mission_runtime_snapshot_sha256, "mission_runtime_snapshot_sha256")
        _require_sha256(self.current_head_attestation_sha256, "current_head_attestation_sha256")
        _require_sha256(
            self.reachable_history_attestation_sha256,
            "reachable_history_attestation_sha256",
        )
        if (
            isinstance(self.current_head_count, bool)
            or not isinstance(self.current_head_count, int)
            or self.current_head_count < 0
            or self.current_head_count != len(current_rows)
        ):
            raise ValueError("Context source current-head count is not exhaustive")
        if (
            isinstance(self.reachable_history_count, bool)
            or not isinstance(self.reachable_history_count, int)
            or self.reachable_history_count < 0
            or self.reachable_history_count != len(history_rows)
        ):
            raise ValueError("Context source reachable-history count is incomplete")
        if self.current_head_attestation_sha256 != _sha256(current_rows):
            raise ValueError("Context source current-head attestation is stale")
        if self.reachable_history_attestation_sha256 != _sha256(history_rows):
            raise ValueError("Context source reachable-history attestation is stale")
        if not isinstance(self.policy_exclusions_present, bool):
            raise ValueError("policy_exclusions_present must be boolean")
        if self.source_kind not in {
            "workspace_store_exhaustive",
            "test_fixture_exhaustive",
        }:
            raise ValueError("Context source kind is unsupported")
        if self.live_eligible != (self.source_kind == "workspace_store_exhaustive"):
            raise ValueError("Context source live-eligibility is stale")
        expected_policy_kind = (
            "workspace_store_effective" if self.live_eligible else "test_fixture"
        )
        if (
            self.validation_policy.document["source_kind"] != expected_policy_kind
            or self.validation_policy.document["owner_snapshot_sha256"]
            != self.owner_snapshot_sha256
            or self.validation_policy.document["execution_policy_sha256"]
            != self.execution_policy.digest_sha256
        ):
            raise ValueError("Context source selection policy belongs to another owner")
        if self.digest_sha256 != _sha256(self._digest_material()):
            raise ValueError("Context source digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("context_source_snapshot", self._seal_material()),
        ):
            raise ValueError("Context source issuer seal is stale")

    def _digest_material(self) -> Mapping[str, Any]:
        return {
            "canonical_authority_vector": self.canonical_snapshot.authority_vector.to_mapping(),
            "projection_bundle_sha256": self.projections.digest_sha256,
            "mission_bundle_sha256": self.mission_bundle.digest_sha256,
            "assignment_sha256": self.assignment.digest_sha256,
            "execution_policy_sha256": self.execution_policy.digest_sha256,
            "semantic_contract_sha256": self.semantic_contract.schema_sha256,
            "selection_policy_sha256": self.validation_policy.digest_sha256,
            "source_kind": self.source_kind,
            "owner_snapshot_sha256": self.owner_snapshot_sha256,
            "mission_runtime_snapshot_sha256": self.mission_runtime_snapshot_sha256,
            "current_head_attestation_sha256": self.current_head_attestation_sha256,
            "current_heads": _material_inventory_rows(
                self.evidence_materials,
                self.candidate_materials,
                current=True,
            ),
            "reachable_history_attestation_sha256": self.reachable_history_attestation_sha256,
            "reachable_history": _material_inventory_rows(
                self.evidence_materials,
                self.candidate_materials,
                current=False,
            ),
            "policy_exclusions_present": self.policy_exclusions_present,
            "live_eligible": self.live_eligible,
        }

    def _seal_material(self) -> Mapping[str, Any]:
        return {**self._digest_material(), "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ContextRevisionRecord:
    """Executive-issued semantic Context, independent of Session/rendering state."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(item) for item in self.dependency_heads),
        )
        if self._issuer_token is not _CONTEXT_REVISION_ISSUER_TOKEN:
            raise ValueError("Context revision requires executive issuance")
        _validate_first_class_context_document(self.document)
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context revision digest is stale")
        if self.dependency_heads != _context_dependency_heads(self.document):
            raise ValueError("Context revision dependency heads are stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("first_class_context_revision", self._seal_material()),
        ):
            raise ValueError("Context revision issuer seal is stale")

    def _seal_material(self) -> Mapping[str, Any]:
        return {
            "document": self.document,
            "digest_sha256": self.digest_sha256,
            "dependency_heads": self.dependency_heads,
        }

    def verify_issued(self) -> None:
        if type(self) is not ContextRevisionRecord:
            raise ValueError("Context revision subclasses have no authority")
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class PersistedContextRevision:
    """One Store-owned first-class Context revision and its owner metadata."""

    record: ContextRevisionRecord
    revision: int
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.record) is not ContextRevisionRecord:
            raise TypeError("persisted Context requires an exact ContextRevisionRecord")
        self.record.verify_issued()
        _require_positive_int(self.revision, "Context revision")
        if self.predecessor_revision is not None:
            _require_positive_int(
                self.predecessor_revision,
                "Context predecessor revision",
            )
            if self.predecessor_revision != self.revision - 1:
                raise ValueError("Context predecessor revision is not contiguous")
        elif self.revision != 1:
            raise ValueError("only the first Context revision may lack a predecessor")
        if _require_sha256(self.payload_digest, "Context payload digest") != (
            self.record.digest_sha256
        ):
            raise ValueError("persisted Context payload digest is stale")
        _require_text(self.created_actor, "Context created_actor")
        _require_text(self.created_at, "Context created_at")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("Context current-head state must be boolean")


def _issue_context_revision_record(
    document: Mapping[str, Any],
) -> ContextRevisionRecord:
    draft = object.__new__(ContextRevisionRecord)
    object.__setattr__(draft, "document", deep_freeze(deep_thaw(document)))
    object.__setattr__(draft, "digest_sha256", _sha256(document))
    object.__setattr__(draft, "dependency_heads", _context_dependency_heads(document))
    object.__setattr__(draft, "_issuer_token", _CONTEXT_REVISION_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal("first_class_context_revision", draft._seal_material()),
    )
    draft.__post_init__()
    return draft


def issue_context_revision(
    store: Any,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    context_id: str,
    purpose: str,
    question: str,
    indispensable_ground: Sequence[Mapping[str, Any]],
    owner_source_references: Sequence[Mapping[str, Any]],
    known_omissions: Sequence[str],
    restricted_uses: Sequence[str],
    independence_treatment: Mapping[str, Any],
    restrictions: Sequence[str],
    invalidation_conditions: Sequence[Mapping[str, Any]],
) -> ContextRevisionRecord:
    """Issue one first-class Context meaning under the current Executive Epoch."""

    snapshot = assert_executive_epoch_authority_current(
        store,
        cas=cas,
        authority=authority,
    )

    def ordered_mapping_sequence(
        values: Sequence[Mapping[str, Any]], label: str
    ) -> list[Mapping[str, Any]]:
        items = _require_mapping_sequence(values, label)
        return [deep_thaw(item) for item in sorted(items, key=canonical_json_bytes)]

    def ordered_text_sequence(values: Sequence[str], label: str) -> list[str]:
        if isinstance(values, (str, bytes, bytearray)):
            raise ValueError(f"{label} must be an array")
        result = tuple(_require_text(item, label) for item in values)
        if len(result) != len(set(result)):
            raise ValueError(f"{label} must not contain duplicates")
        return sorted(result)

    document = {
        "schema_version": CONTEXT_REVISION_SCHEMA_VERSION,
        "kind": "first_class_context",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "context_id": _require_text(context_id, "context_id"),
        "purpose": _require_text(purpose, "purpose"),
        "question": _require_text(question, "question"),
        "indispensable_ground": ordered_mapping_sequence(
            indispensable_ground, "indispensable_ground"
        ),
        "owner_source_references": ordered_mapping_sequence(
            owner_source_references, "owner_source_references"
        ),
        "known_omissions": ordered_text_sequence(
            known_omissions, "known_omissions"
        ),
        "restricted_uses": ordered_text_sequence(
            restricted_uses, "restricted_uses"
        ),
        "independence_treatment": deep_thaw(
            _require_object(independence_treatment, "independence_treatment")
        ),
        "restrictions": ordered_text_sequence(restrictions, "restrictions"),
        "invalidation_conditions": ordered_mapping_sequence(
            invalidation_conditions, "invalidation_conditions"
        ),
    }
    return _issue_context_revision_record(document)


def _context_store_dependency_heads(
    record: ContextRevisionRecord,
) -> Mapping[str, tuple[int, str]]:
    """Project only mutable Store-owner references into concurrency guards."""

    owner_prefixes = {
        "mission": "mission",
        "branch": "branch",
        "strategy": "strategy",
        "context": "context",
        "candidate": "candidate",
        "evidence": "evidence",
    }
    dependencies: dict[str, tuple[int, str]] = {}
    for reference in record.dependency_heads:
        kind, identity, revision, digest = context_reference_key(reference)
        prefix = owner_prefixes.get(kind)
        if prefix is not None:
            dependencies[f"{prefix}:{identity}"] = (revision, digest)
    return deep_freeze(dict(sorted(dependencies.items())))


def commit_context_revision(
    store: Any,
    *,
    authority: ExecutiveEpochAuthority,
    record: ContextRevisionRecord,
    lease: Any,
    actor: str,
    expected_head_revision: int | None = None,
    expected_head_payload_digest: str | None = None,
    command_id: str | None = None,
) -> Any:
    """Commit one first-class Context through its sole target-local Store owner."""

    if type(record) is not ContextRevisionRecord:
        raise TypeError("commit_context_revision requires ContextRevisionRecord")
    record.verify_issued()
    authority.verify_issued()
    if (
        record.document["project_id"] != authority.entry.project_id
        or record.document["mission_id"] != authority.mission_id
    ):
        raise ValueError("Context revision belongs to another current Mission")
    if (expected_head_revision is None) != (
        expected_head_payload_digest is None
    ):
        raise ValueError("expected Context head revision and digest travel together")
    if expected_head_revision is not None:
        _require_positive_int(expected_head_revision, "expected Context head revision")
        _require_sha256(
            expected_head_payload_digest,
            "expected Context head payload digest",
        )
    dependency_heads = {
        key: (int(value[0]), str(value[1]))
        for key, value in _context_store_dependency_heads(record).items()
    }
    executive_head_key = f"evidence:{authority.entry.evidence_id}"
    executive_head = (
        authority.entry.evidence_revision,
        authority.entry.evidence_payload_digest,
    )
    if (
        executive_head_key in dependency_heads
        and tuple(dependency_heads[executive_head_key]) != executive_head
    ):
        raise ValueError("Context dependency conflicts with Executive Epoch authority")
    dependency_heads[executive_head_key] = executive_head
    return store.commit_context_revision(
        context_id=str(record.document["context_id"]),
        payload=record.document,
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        dependency_heads=dependency_heads,
        lease=lease,
        command_id=(
            command_id
            or f"context:{record.document['context_id']}:{record.digest_sha256}"
        ),
        actor=_require_text(actor, "Context actor"),
        expected_canonical_authority_digest=(
            authority.entry.canonical_authority_digest
        ),
    )


def read_context_revision(
    store: Any,
    *,
    context_id: str,
    revision: int | None = None,
) -> PersistedContextRevision:
    """Read one current or historical first-class Context owner revision."""

    context_id = _require_text(context_id, "context_id")
    if revision is not None:
        _require_positive_int(revision, "Context revision")
    stored = store.read_context_revision(context_id, revision=revision)
    record = _issue_context_revision_record(stored["payload"])
    if record.document["context_id"] != context_id:
        raise ValueError("stored Context payload identity differs from its owner key")
    current = stored if revision is None else store.read_context_revision(context_id)
    return PersistedContextRevision(
        record=record,
        revision=int(stored["revision"]),
        payload_digest=str(stored["payload_digest"]),
        predecessor_revision=(
            None
            if stored["predecessor_revision"] is None
            else int(stored["predecessor_revision"])
        ),
        created_actor=str(stored["created_actor"]),
        created_at=str(stored["created_at"]),
        is_current_head=(
            int(current["revision"]) == int(stored["revision"])
            and str(current["payload_digest"]) == str(stored["payload_digest"])
        ),
    )


@dataclass(frozen=True, slots=True)
class ComposedContext:
    """One sealed catalog, authored selection, policy, and manifest binding."""

    catalog: ContextCatalog
    assignment: ContextAssignment
    policy: ContextSelectionValidationPolicy
    selection: ContextSelection
    manifest: ContextManifest
    digest_sha256: str
    mathematical_effect: str = "none"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.catalog) is not ContextCatalog:
            raise TypeError("Composed Context requires an exact ContextCatalog")
        if type(self.assignment) is not ContextAssignment:
            raise TypeError("Composed Context requires an exact ContextAssignment")
        if type(self.policy) is not ContextSelectionValidationPolicy:
            raise TypeError("Composed Context requires an exact selection policy")
        if type(self.selection) is not ContextSelection:
            raise TypeError("Composed Context requires an exact ContextSelection")
        if type(self.manifest) is not ContextManifest:
            raise TypeError("Composed Context requires an exact ContextManifest")
        for value in (self.catalog, self.assignment, self.policy, self.selection):
            value.verify_issued()
        if (
            self.selection.document["catalog_sha256"] != self.catalog.digest_sha256
            or self.selection.document["assignment_sha256"]
            != self.assignment.digest_sha256
            or self.manifest.document["authored_selection_sha256"]
            != self.selection.digest_sha256
            or self.manifest.document["executive_epoch_id"]
            != self.selection.authority.executive_epoch_id
            or self.manifest.document["executive_epoch_authority_sha256"]
            != self.selection.authority.authority_sha256
        ):
            raise ValueError("Composed Context selection binding is stale")
        if self.manifest.digest_sha256 != _sha256(self.manifest.document):
            raise ValueError("Composed Context manifest digest is stale")
        if self._issuer_token is not _COMPOSED_ISSUER_TOKEN:
            raise ValueError("Composed Context values are issued only by composition")
        if self.mathematical_effect != "none":
            raise ValueError("Context composition has no mathematical effect")
        if self.digest_sha256 != _sha256(self._digest_material()):
            raise ValueError("Composed Context digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("composed_context", self._seal_material()),
        ):
            raise ValueError("Composed Context issuer seal is stale")

    def _digest_material(self) -> Mapping[str, Any]:
        return {
            "catalog_sha256": self.catalog.digest_sha256,
            "assignment_sha256": self.assignment.digest_sha256,
            "execution_policy_sha256": self.assignment.execution_policy.digest_sha256,
            "selection_policy_sha256": self.policy.digest_sha256,
            "authored_selection_sha256": self.selection.digest_sha256,
            "executive_epoch_id": self.selection.authority.executive_epoch_id,
            "executive_epoch_authority_sha256": (
                self.selection.authority.authority_sha256
            ),
            "manifest_sha256": self.manifest.digest_sha256,
            "mathematical_effect": self.mathematical_effect,
        }

    def _seal_material(self) -> Mapping[str, Any]:
        return {**self._digest_material(), "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class PersistedAuthoredContext:
    """Store/CAS-verified authored Context identity and exact durable bytes."""

    assignment: ContextAssignment
    selection: ContextSelection
    manifest: ContextManifest
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    selection_bytes: bytes
    manifest_bytes: bytes
    digest_sha256: str
    is_current_head: bool
    canonical_effect: str = "none"
    mathematical_effect: str = "none"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.assignment) is not ContextAssignment:
            raise TypeError("persisted Context requires exact ContextAssignment")
        if type(self.selection) is not ContextSelection:
            raise TypeError("persisted Context requires exact ContextSelection")
        if type(self.manifest) is not ContextManifest:
            raise TypeError("persisted Context requires exact ContextManifest")
        self.assignment.verify_issued()
        self.selection.verify_issued()
        if self._issuer_token is not _PERSISTED_CONTEXT_ISSUER_TOKEN:
            raise ValueError("persisted Context requires Store/CAS verification")
        if (
            self.selection.document["assignment_sha256"]
            != self.assignment.digest_sha256
            or self.manifest.document["assignment_sha256"]
            != self.assignment.digest_sha256
            or self.manifest.document["authored_selection_sha256"]
            != self.selection.digest_sha256
            or self.manifest.document["assignment_kind"]
            != self.assignment.document["assignment_kind"]
            or self.manifest.document["assignment_id"]
            != self.assignment.document["assignment_id"]
            or self.manifest.document["assignment_revision"]
            != self.assignment.document["assignment_revision"]
            or self.manifest.document["executive_epoch_authority_sha256"]
            != self.selection.authority.authority_sha256
        ):
            raise ValueError("persisted Context owner binding is stale")
        _require_text(self.evidence_id, "evidence_id")
        _require_positive_int(self.evidence_revision, "evidence_revision")
        _require_sha256(self.evidence_payload_digest, "evidence_payload_digest")
        if self.selection_bytes != canonical_json_bytes(self.selection.document):
            raise ValueError("persisted Context selection bytes are stale")
        if self.manifest_bytes != canonical_json_bytes(self.manifest.document):
            raise ValueError("persisted Context manifest bytes are stale")
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("persisted Context is proof-neutral")
        if self.digest_sha256 != _sha256(self._digest_material()):
            raise ValueError("persisted Context digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("persisted_authored_context", self._seal_material()),
        ):
            raise ValueError("persisted Context issuer seal is stale")

    def _digest_material(self) -> Mapping[str, Any]:
        return {
            "assignment_sha256": self.assignment.digest_sha256,
            "assignment_kind": self.assignment.document["assignment_kind"],
            "assignment_id": self.assignment.document["assignment_id"],
            "assignment_revision": self.assignment.document["assignment_revision"],
            "authored_selection_sha256": self.selection.digest_sha256,
            "context_manifest_sha256": self.manifest.digest_sha256,
            "executive_epoch_authority_sha256": self.selection.authority.authority_sha256,
            "evidence_id": self.evidence_id,
            "evidence_revision": self.evidence_revision,
            "evidence_payload_digest": self.evidence_payload_digest,
            "selection_blob_sha256": _sha256(self.selection_bytes),
            "manifest_blob_sha256": _sha256(self.manifest_bytes),
            "is_current_head": self.is_current_head,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def _seal_material(self) -> Mapping[str, Any]:
        return {**self._digest_material(), "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class PersistedAuthoredContextReference:
    """Fresh-process Store/CAS-issued reference to exact authored Context bytes."""

    project_id: str
    mission_id: str
    assignment_kind: str
    assignment_id: str
    assignment_revision: int
    assignment_sha256: str
    executive_epoch_id: str
    executive_epoch_authority_sha256: str
    context_selection_sha256: str
    context_manifest_sha256: str
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    selection_bytes: bytes
    manifest_bytes: bytes
    is_current_head: bool
    digest_sha256: str
    canonical_effect: str = "none"
    mathematical_effect: str = "none"
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        for value, location in (
            (self.project_id, "project_id"),
            (self.mission_id, "mission_id"),
            (self.assignment_kind, "assignment_kind"),
            (self.assignment_id, "assignment_id"),
            (self.executive_epoch_id, "executive_epoch_id"),
            (self.evidence_id, "evidence_id"),
        ):
            _require_text(value, location)
        if self.assignment_kind not in {"native_delegation", "formal_session"}:
            raise ValueError("persisted Context assignment kind is unsupported")
        _require_positive_int(self.assignment_revision, "assignment_revision")
        _require_positive_int(self.evidence_revision, "evidence_revision")
        for value, location in (
            (self.assignment_sha256, "assignment_sha256"),
            (
                self.executive_epoch_authority_sha256,
                "executive_epoch_authority_sha256",
            ),
            (self.context_selection_sha256, "context_selection_sha256"),
            (self.context_manifest_sha256, "context_manifest_sha256"),
            (self.evidence_payload_digest, "evidence_payload_digest"),
            (self.digest_sha256, "digest_sha256"),
        ):
            _require_sha256(value, location)
        if self._issuer_token is not _PERSISTED_CONTEXT_ISSUER_TOKEN:
            raise ValueError("persisted Context reference requires Store/CAS issuance")
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("persisted Context reference is proof-neutral")
        if self.digest_sha256 != _sha256(self._digest_material()):
            raise ValueError("persisted Context reference digest is stale")
        if not hmac.compare_digest(
            self._issuer_seal,
            _seal("persisted_authored_context_reference", self._seal_material()),
        ):
            raise ValueError("persisted Context reference seal is stale")

    def _digest_material(self) -> Mapping[str, Any]:
        return {
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "assignment_kind": self.assignment_kind,
            "assignment_id": self.assignment_id,
            "assignment_revision": self.assignment_revision,
            "assignment_sha256": self.assignment_sha256,
            "executive_epoch_id": self.executive_epoch_id,
            "executive_epoch_authority_sha256": self.executive_epoch_authority_sha256,
            "context_selection_sha256": self.context_selection_sha256,
            "context_manifest_sha256": self.context_manifest_sha256,
            "evidence_id": self.evidence_id,
            "evidence_revision": self.evidence_revision,
            "evidence_payload_digest": self.evidence_payload_digest,
            "selection_blob_sha256": _sha256(self.selection_bytes),
            "manifest_blob_sha256": _sha256(self.manifest_bytes),
            "is_current_head": self.is_current_head,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def _seal_material(self) -> Mapping[str, Any]:
        return {**self._digest_material(), "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        self.__post_init__()


def _issue_execution_policy(
    document: Mapping[str, Any],
) -> ContextExecutionPolicy:
    digest = _sha256(document)
    value = ContextExecutionPolicy(
        document=document,
        digest_sha256=digest,
        _issuer_token=_EXECUTION_POLICY_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "context_execution_policy",
            {"document": document, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_test_context_execution_policy(
    *,
    mission_authorization: Mapping[str, Any],
    provider_id: str,
    provider_profile: str,
    model_profile: str,
    reasoning_effort: str,
    principal_id: str,
    allowed_security_classifications: Sequence[str],
    execution_policy_requirements: Mapping[str, str],
    supported_media_types: Sequence[str],
    supported_encodings: Sequence[str],
    binary_encoding_supported: bool,
    staged_input_supported: bool,
    prompt_transport: str,
    prompt_measurement_profile: str,
    max_prompt_bytes: int,
    max_prompt_units: int,
    qualification_receipt_sha256: str | None,
    provider_input_capability_sha256: str,
) -> ContextExecutionPolicy:
    """Private non-live issuer used only by pure Context contract tests."""

    classifications = tuple(sorted(set(allowed_security_classifications)))
    media_types = tuple(sorted(set(supported_media_types)))
    encodings = tuple(sorted(set(supported_encodings)))
    authorization_digest = _sha256(mission_authorization)
    return _issue_execution_policy(
        {
            "schema_version": CONTEXT_EXECUTION_POLICY_SCHEMA_VERSION,
            "kind": "research_context_execution_policy",
            "source_kind": "test_fixture",
            "provider_id": _require_text(provider_id, "provider_id"),
            "provider_profile": _require_text(provider_profile, "provider_profile"),
            "model_profile": _require_text(model_profile, "model_profile"),
            "reasoning_effort": _require_text(
                reasoning_effort,
                "reasoning_effort",
            ),
            "principal_id": _require_text(principal_id, "principal_id"),
            "allowed_security_classifications": list(classifications),
            "execution_policy_requirements": deep_thaw(
                execution_policy_requirements
            ),
            "supported_media_types": list(media_types),
            "supported_encodings": list(encodings),
            "binary_encoding_supported": binary_encoding_supported,
            "staged_input_supported": staged_input_supported,
            "prompt_transport": _require_text(prompt_transport, "prompt_transport"),
            "prompt_measurement_profile": _require_text(
                prompt_measurement_profile,
                "prompt_measurement_profile",
            ),
            "max_prompt_bytes": _require_nonnegative_int(
                max_prompt_bytes,
                "max_prompt_bytes",
            ),
            "max_prompt_units": _require_nonnegative_int(
                max_prompt_units,
                "max_prompt_units",
            ),
            "qualification_receipt_sha256": (
                _require_sha256(
                    qualification_receipt_sha256,
                    "qualification_receipt_sha256",
                )
                if qualification_receipt_sha256 is not None
                else None
            ),
            "provider_input_capability_sha256": _require_sha256(
                provider_input_capability_sha256,
                "provider_input_capability_sha256",
            ),
            "mission_authorization_sha256": authorization_digest,
            "mathematical_effect": "none",
        }
    )


def _issue_store_context_execution_policy(
    *,
    mission_authorization: Mapping[str, Any],
    provider_input_capability: object,
    principal_id: str,
    execution_policy_requirements: Mapping[str, str],
) -> ContextExecutionPolicy:
    """Issue live policy only from exact Mission and provider-owned capability truth."""

    try:
        from research_attempt_adapter import ProviderInputCapability
    except ImportError as exc:
        raise ValueError("Workstation provider capability owner is unavailable") from exc
    if type(provider_input_capability) is not ProviderInputCapability:
        raise TypeError("live Context policy requires exact ProviderInputCapability")
    capability = provider_input_capability
    profile = (
        capability.provider_id,
        capability.provider_profile,
        capability.model_profile,
        capability.reasoning_effort,
    )
    authorized_profiles = {
        (
            item["provider_id"],
            item["provider_profile"],
            item["model_profile"],
            item["reasoning_effort"],
        )
        for item in mission_authorization["allowed_execution_profiles"]
    }
    if profile not in authorized_profiles:
        raise ValueError("provider capability profile is outside Mission authority")
    return _issue_execution_policy(
        {
            "schema_version": CONTEXT_EXECUTION_POLICY_SCHEMA_VERSION,
            "kind": "research_context_execution_policy",
            "source_kind": "workspace_store_effective",
            "provider_id": capability.provider_id,
            "provider_profile": capability.provider_profile,
            "model_profile": capability.model_profile,
            "reasoning_effort": capability.reasoning_effort,
            "principal_id": _require_text(principal_id, "principal_id"),
            "allowed_security_classifications": deep_thaw(
                mission_authorization["allowed_security_classifications"]
            ),
            "execution_policy_requirements": deep_thaw(
                execution_policy_requirements
            ),
            "supported_media_types": list(capability.supported_media_types),
            "supported_encodings": list(capability.supported_encodings),
            "binary_encoding_supported": capability.binary_encoding_supported,
            "staged_input_supported": capability.staged_input_supported,
            "prompt_transport": capability.prompt_transport.value,
            "prompt_measurement_profile": capability.prompt_measurement_profile.value,
            "max_prompt_bytes": capability.max_prompt_bytes,
            "max_prompt_units": capability.max_prompt_units,
            "qualification_receipt_sha256": (
                capability.qualification_receipt_sha256
            ),
            "provider_input_capability_sha256": capability.digest,
            "mission_authorization_sha256": _sha256(mission_authorization),
            "mathematical_effect": "none",
        }
    )


def _issue_store_native_context_execution_policy(
    *,
    mission_authorization: Mapping[str, Any],
    authority: ExecutiveEpochAuthority,
    execution_policy_requirements: Mapping[str, str],
) -> ContextExecutionPolicy:
    """Issue the fixed native-Codex delivery boundary for one current epoch.

    This is a Context-delivery policy only.  It creates no provider,
    Session, Attempt, dispatch authority, or mathematical authority.
    """

    if type(authority) is not ExecutiveEpochAuthority:
        raise TypeError("native Context policy requires ExecutiveEpochAuthority")
    authority.verify_issued()
    return _issue_execution_policy(
        {
            "schema_version": CONTEXT_EXECUTION_POLICY_SCHEMA_VERSION,
            "kind": "research_context_execution_policy",
            "source_kind": "workspace_store_effective",
            "provider_id": "codex_goal",
            "provider_profile": "native_subagent",
            "principal_id": "coordinating_codex_executive",
            "allowed_security_classifications": deep_thaw(
                mission_authorization["allowed_security_classifications"]
            ),
            "execution_policy_requirements": deep_thaw(
                execution_policy_requirements
            ),
            "supported_media_types": ["application/json", "text/plain"],
            "supported_encodings": ["utf-8"],
            "binary_encoding_supported": False,
            "staged_input_supported": True,
            "prompt_transport": "native_subagent_context",
            "prompt_measurement_profile": "utf8_bytes_v1",
            "mission_authorization_sha256": _sha256(mission_authorization),
            "mathematical_effect": "none",
        }
    )


def _issue_assignment(
    document: Mapping[str, Any], execution_policy: ContextExecutionPolicy
) -> ContextAssignment:
    digest = _sha256(document)
    value = ContextAssignment(
        document=document,
        digest_sha256=digest,
        execution_policy=execution_policy,
        _issuer_token=_ASSIGNMENT_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "context_assignment",
            {"document": document, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_policy(document: Mapping[str, Any]) -> ContextSelectionValidationPolicy:
    digest = _sha256(document)
    value = ContextSelectionValidationPolicy(
        document=document,
        digest_sha256=digest,
        _issuer_token=_POLICY_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "context_policy",
            {"document": document, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_selection(
    document: Mapping[str, Any],
    authority: ExecutiveEpochAuthority,
) -> ContextSelection:
    digest = _sha256(document)
    material = {
        "document": document,
        "digest_sha256": digest,
        "executive_epoch_authority_sha256": authority.authority_sha256,
    }
    value = ContextSelection(
        document=document,
        digest_sha256=digest,
        authority=authority,
        _issuer_token=_SELECTION_ISSUER_TOKEN,
        _issuer_seal=_seal("context_selection", material),
    )
    value.verify_issued()
    return value


def _issue_catalog(document: Mapping[str, Any]) -> ContextCatalog:
    digest = _sha256(document)
    value = ContextCatalog(
        document=document,
        digest_sha256=digest,
        _issuer_token=_CATALOG_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "context_catalog",
            {"document": document, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_composed(
    catalog: ContextCatalog,
    assignment: ContextAssignment,
    policy: ContextSelectionValidationPolicy,
    selection: ContextSelection,
    manifest: ContextManifest,
) -> ComposedContext:
    material = {
        "catalog_sha256": catalog.digest_sha256,
        "assignment_sha256": assignment.digest_sha256,
        "execution_policy_sha256": assignment.execution_policy.digest_sha256,
        "selection_policy_sha256": policy.digest_sha256,
        "authored_selection_sha256": selection.digest_sha256,
        "executive_epoch_id": selection.authority.executive_epoch_id,
        "executive_epoch_authority_sha256": selection.authority.authority_sha256,
        "manifest_sha256": manifest.digest_sha256,
        "mathematical_effect": "none",
    }
    digest = _sha256(material)
    value = ComposedContext(
        catalog=catalog,
        assignment=assignment,
        policy=policy,
        selection=selection,
        manifest=manifest,
        digest_sha256=digest,
        _issuer_token=_COMPOSED_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "composed_context",
            {**material, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_persisted_context(
    assignment: ContextAssignment,
    selection: ContextSelection,
    manifest: ContextManifest,
    *,
    evidence_id: str,
    evidence_revision: int,
    evidence_payload_digest: str,
    selection_bytes: bytes,
    manifest_bytes: bytes,
    is_current_head: bool,
) -> PersistedAuthoredContext:
    material = {
        "assignment_sha256": assignment.digest_sha256,
        "assignment_kind": assignment.document["assignment_kind"],
        "assignment_id": assignment.document["assignment_id"],
        "assignment_revision": assignment.document["assignment_revision"],
        "authored_selection_sha256": selection.digest_sha256,
        "context_manifest_sha256": manifest.digest_sha256,
        "executive_epoch_authority_sha256": selection.authority.authority_sha256,
        "evidence_id": evidence_id,
        "evidence_revision": evidence_revision,
        "evidence_payload_digest": evidence_payload_digest,
        "selection_blob_sha256": _sha256(selection_bytes),
        "manifest_blob_sha256": _sha256(manifest_bytes),
        "is_current_head": is_current_head,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    digest = _sha256(material)
    value = PersistedAuthoredContext(
        assignment=assignment,
        selection=selection,
        manifest=manifest,
        evidence_id=evidence_id,
        evidence_revision=evidence_revision,
        evidence_payload_digest=evidence_payload_digest,
        selection_bytes=selection_bytes,
        manifest_bytes=manifest_bytes,
        digest_sha256=digest,
        is_current_head=is_current_head,
        _issuer_token=_PERSISTED_CONTEXT_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "persisted_authored_context",
            {**material, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_persisted_context_reference(
    material: Mapping[str, Any],
    *,
    selection_bytes: bytes,
    manifest_bytes: bytes,
) -> PersistedAuthoredContextReference:
    digest_material = {
        **deep_thaw(material),
        "selection_blob_sha256": _sha256(selection_bytes),
        "manifest_blob_sha256": _sha256(manifest_bytes),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    digest = _sha256(digest_material)
    value = PersistedAuthoredContextReference(
        **deep_thaw(material),
        selection_bytes=selection_bytes,
        manifest_bytes=manifest_bytes,
        digest_sha256=digest,
        _issuer_token=_PERSISTED_CONTEXT_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "persisted_authored_context_reference",
            {**digest_material, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_evidence_material(document: Mapping[str, Any]) -> ContextEvidenceMaterial:
    candidate = deep_freeze(deep_thaw(document))
    _validate_evidence_material_document(candidate)
    digest = _sha256(candidate)
    value = ContextEvidenceMaterial(
        document=candidate,
        digest_sha256=digest,
        _issuer_token=_EVIDENCE_MATERIAL_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "context_evidence_material",
            {"document": candidate, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_source_snapshot(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    mission_bundle: MissionBundle,
    assignment: ContextAssignment,
    semantic_contract: SemanticOutputContract,
    *,
    evidence_materials: Sequence[ContextEvidenceMaterial],
    candidate_materials: Sequence[Mapping[str, Any]],
    source_kind: str,
    owner_snapshot_sha256: str,
    mission_runtime_snapshot_sha256: str,
    policy_exclusions_present: bool,
    context_budget_ceilings: Mapping[str, int],
) -> ContextSourceSnapshot:
    evidence = tuple(evidence_materials)
    candidates = tuple(deep_freeze(deep_thaw(item)) for item in candidate_materials)
    current_rows = _material_inventory_rows(evidence, candidates, current=True)
    history_rows = _material_inventory_rows(evidence, candidates, current=False)
    policy = _issue_policy(
        _selection_policy_document(
            source_kind=(
                "workspace_store_effective"
                if source_kind == "workspace_store_exhaustive"
                else "test_fixture"
            ),
            owner_snapshot_sha256=owner_snapshot_sha256,
            execution_policy_sha256=assignment.execution_policy.digest_sha256,
            max_utf8_bytes=context_budget_ceilings.get("max_utf8_bytes"),
            max_references=context_budget_ceilings.get("max_references"),
            max_attachment_count=context_budget_ceilings.get(
                "max_attachment_count"
            ),
            max_attachment_bytes=context_budget_ceilings.get(
                "max_attachment_bytes"
            ),
        )
    )
    material = {
        "canonical_authority_vector": snapshot.authority_vector.to_mapping(),
        "projection_bundle_sha256": projections.digest_sha256,
        "mission_bundle_sha256": mission_bundle.digest_sha256,
        "assignment_sha256": assignment.digest_sha256,
        "execution_policy_sha256": assignment.execution_policy.digest_sha256,
        "semantic_contract_sha256": semantic_contract.schema_sha256,
        "selection_policy_sha256": policy.digest_sha256,
        "source_kind": source_kind,
        "owner_snapshot_sha256": owner_snapshot_sha256,
        "mission_runtime_snapshot_sha256": mission_runtime_snapshot_sha256,
        "current_head_attestation_sha256": _sha256(current_rows),
        "current_heads": current_rows,
        "reachable_history_attestation_sha256": _sha256(history_rows),
        "reachable_history": history_rows,
        "policy_exclusions_present": policy_exclusions_present,
        "live_eligible": source_kind == "workspace_store_exhaustive",
    }
    digest = _sha256(material)
    value = ContextSourceSnapshot(
        canonical_snapshot=snapshot,
        projections=projections,
        mission_bundle=mission_bundle,
        assignment=assignment,
        execution_policy=assignment.execution_policy,
        semantic_contract=semantic_contract,
        validation_policy=policy,
        evidence_materials=evidence,
        candidate_materials=candidates,
        source_kind=source_kind,
        owner_snapshot_sha256=owner_snapshot_sha256,
        mission_runtime_snapshot_sha256=mission_runtime_snapshot_sha256,
        current_head_attestation_sha256=_sha256(current_rows),
        current_head_count=len(current_rows),
        reachable_history_attestation_sha256=_sha256(history_rows),
        reachable_history_count=len(history_rows),
        policy_exclusions_present=policy_exclusions_present,
        digest_sha256=digest,
        live_eligible=source_kind == "workspace_store_exhaustive",
        _issuer_token=_SOURCE_SNAPSHOT_ISSUER_TOKEN,
        _issuer_seal=_seal(
            "context_source_snapshot",
            {**material, "digest_sha256": digest},
        ),
    )
    value.verify_issued()
    return value


def _issue_context_source_snapshot_from_store_source(
    store_source: object,
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    assignment: ContextAssignment,
    semantic_contract: SemanticOutputContract,
) -> ContextSourceSnapshot:
    """Consume one exact Store-sealed Context authority without subset selection."""

    # Local import prevents the pure Context contract from owning Store startup.
    from .workspace_store import ContextSourceStoreSnapshot

    if type(store_source) is not ContextSourceStoreSnapshot:
        raise TypeError("live Context issuance requires an exact Store source snapshot")
    store_source.verify_issued()
    owner = store_source.mission_snapshot
    owner.verify_issued()
    source_document = store_source.document
    if (
        owner.mission_bundle.digest_sha256 != assignment.document["mission_bundle_sha256"]
        or owner.canonical_state_sha256
        != snapshot.authority_vector.canonical_state_sha256
        or source_document["mission_runtime_snapshot_sha256"] != owner.digest_sha256
        or source_document["mission_bundle_sha256"] != owner.mission_bundle.digest_sha256
    ):
        raise ValueError("Store, canonical, Mission, and assignment owners differ")
    evidence_materials = tuple(
        _issue_evidence_material(
            {
                **deep_thaw(document),
                "owner_snapshot_sha256": source_document[
                    "provider_visible_snapshot_sha256"
                ],
            }
        )
        for document in source_document["evidence_materials"]
    )
    candidate_materials = tuple(
        deep_freeze(
            {
                **deep_thaw(document),
                "owner_snapshot_sha256": source_document[
                    "provider_visible_snapshot_sha256"
                ],
            }
        )
        for document in source_document["candidate_materials"]
    )
    return _issue_source_snapshot(
        snapshot,
        projections,
        owner.mission_bundle,
        assignment,
        semantic_contract,
        evidence_materials=evidence_materials,
        candidate_materials=candidate_materials,
        source_kind="workspace_store_exhaustive",
        owner_snapshot_sha256=source_document["provider_visible_snapshot_sha256"],
        mission_runtime_snapshot_sha256=owner.digest_sha256,
        policy_exclusions_present=bool(
            source_document["policy_exclusions_present"]
        ),
        context_budget_ceilings=source_document["context_budget_ceilings"],
    )


def _validated_bundle(value: MissionBundle) -> MissionBundle:
    if type(value) is not MissionBundle:
        raise TypeError("Context assignment requires an exact MissionBundle")
    validated = validate_mission_bundle(deep_thaw(value.document))
    if (
        not validated.ok
        or validated.value is None
        or validated.value.digest_sha256 != value.digest_sha256
    ):
        raise ValueError("Mission bundle cannot be revalidated for Context")
    return value


def _normalized_input_references(
    references: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    normalized: list[Mapping[str, Any]] = []
    keys: list[tuple[str, str, int]] = []
    for index, raw in enumerate(references):
        if not isinstance(raw, Mapping):
            raise ValueError(f"input_references[{index}] must be an object")
        kind = _require_text(raw.get("kind"), f"input_references[{index}].kind")
        if kind not in _INPUT_KINDS:
            raise ValueError(f"input_references[{index}].kind is unsupported")
        expected = _EVIDENCE_INPUT_KEYS if kind == "evidence" else _ORDINARY_INPUT_KEYS
        if set(raw) != expected:
            raise ValueError(f"input_references[{index}] has the wrong closed shape")
        identity = _require_text(
            raw.get("identity"), f"input_references[{index}].identity"
        )
        revision = _require_positive_int(
            raw.get("revision"), f"input_references[{index}].revision"
        )
        if kind == "evidence":
            for field_name in (
                "digest_sha256",
                "closure_digest",
                "blob_sha256",
            ):
                _require_sha256(
                    raw[field_name], f"input_references[{index}].{field_name}"
                )
            _require_text(
                raw["closure_id"], f"input_references[{index}].closure_id"
            )
            length = raw["blob_byte_length"]
            if isinstance(length, bool) or not isinstance(length, int) or length < 0:
                raise ValueError(
                    f"input_references[{index}].blob_byte_length must be nonnegative"
                )
        normalized.append(deep_freeze(deep_thaw(raw)))
        keys.append((kind, identity, revision))
    if keys != sorted(keys) or len(keys) != len(set(keys)):
        raise ValueError("input references must be unique and sorted")
    return tuple(normalized)


def _normalized_resolution_requirement(
    value: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != _RESOLUTION_REQUIREMENT_KEYS:
        raise ValueError("resolution_requirement_ref has the wrong closed shape")
    _require_text(value["relation_id"], "resolution_requirement_ref.relation_id")
    _require_text(
        value["requirement_evidence_id"],
        "resolution_requirement_ref.requirement_evidence_id",
    )
    _require_positive_int(
        value["requirement_revision"],
        "resolution_requirement_ref.requirement_revision",
    )
    _require_text(
        value["requirement_kind"],
        "resolution_requirement_ref.requirement_kind",
    )
    return deep_freeze(deep_thaw(value))


def _program_reference_revision(value: str) -> int:
    try:
        _identity, raw_revision = value.rsplit("@", 1)
        revision = int(raw_revision)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Program revision must end with @<positive integer>") from exc
    return _require_positive_int(revision, "program_revision")


def _execution_policy_matches_authorization(
    execution_policy: ContextExecutionPolicy,
    authorization: Mapping[str, Any],
) -> bool:
    policy = execution_policy.document
    is_native_codex = (
        policy["provider_id"],
        policy["provider_profile"],
    ) == ("codex_goal", "native_subagent")
    if is_native_codex:
        # The current ExecutiveEpochAuthority supplied to native issuance and
        # revalidated by assignment owns this already-selected delivery route.
        authorized_profile = True
    else:
        profile = (
            policy["provider_id"],
            policy["provider_profile"],
            policy["model_profile"],
            policy["reasoning_effort"],
        )
        allowed_profiles = {
            (
                item["provider_id"],
                item["provider_profile"],
                item["model_profile"],
                item["reasoning_effort"],
            )
            for item in authorization["allowed_execution_profiles"]
        }
        authorized_profile = profile in allowed_profiles
    return (
        authorized_profile
        and policy["mission_authorization_sha256"] == _sha256(authorization)
        and tuple(policy["allowed_security_classifications"])
        == tuple(authorization["allowed_security_classifications"])
    )


def issue_context_assignment(
    mission_bundle: MissionBundle,
    semantic_contract: SemanticOutputContract,
    execution_policy: ContextExecutionPolicy,
    *,
    topology: str,
    session_id: str,
    strategy_id: str | None = None,
    mission_id: str | None = None,
    program_revision: str | None = None,
    support_function: str | None = None,
    exact_question: str | None = None,
    input_references: Sequence[Mapping[str, Any]] = (),
    resolution_requirement_ref: Mapping[str, Any] | None = None,
) -> OperationResult[ContextAssignment]:
    """Derive one assignment from current Mission topology and output schema."""

    try:
        bundle = _validated_bundle(mission_bundle)
        if type(semantic_contract) is not SemanticOutputContract:
            raise TypeError("semantic contract must be exact")
        if type(execution_policy) is not ContextExecutionPolicy:
            raise TypeError("execution policy must be exact")
        execution_policy.verify_issued()
        assignment_id = _require_text(session_id, "session_id")
        document = bundle.document
        project_id = str(document["project_id"])
        references = _normalized_input_references(input_references)
        supplied_requirement = _normalized_resolution_requirement(
            resolution_requirement_ref
        )
        if topology == "branch_work":
            if references:
                raise ValueError("branch_work input references must be empty")
            wanted_strategy = _require_text(strategy_id, "strategy_id")
            strategies = [
                item
                for item in document["strategies"]
                if item["strategy_id"] == wanted_strategy
            ]
            if len(strategies) != 1:
                raise ValueError("strategy_id does not resolve exactly once")
            strategy = strategies[0]
            branches = [
                item
                for item in document["branches"]
                if item["branch_id"] == strategy["branch_id"]
            ]
            missions = [
                item
                for item in document["missions"]
                if item["mission_id"] == strategy["mission_id"]
            ]
            if len(branches) != 1 or len(missions) != 1:
                raise ValueError("Strategy topology is unresolved")
            branch, mission = branches[0], missions[0]
            ready = strategy["decision_capsule"]["selected_ready_unit"]
            if (
                not strategy["is_current"]
                or strategy["lifecycle"] != "active"
                or branch["current_strategy_id"] != strategy["strategy_id"]
                or branch["lifecycle"] != "active"
                or mission["lifecycle"] != "active"
                or not mission["effective"]
                or ready is None
            ):
                raise ValueError("Strategy has no current effective ready unit")
            function = SessionFunction(str(ready["unit_kind"]))
            if not session_function_allowed_for_topology(topology, function):
                raise ValueError(
                    f"{function.value} is Mission-support work"
                )
            if ready["output_contract_sha256"] != semantic_contract.schema_sha256:
                raise ValueError("ready unit and semantic output schema differ")
            program = _require_text(program_revision, "program_revision")
            _program_reference_revision(program)
            authorizations = [
                item
                for item in document["authorizations"]
                if item["authorization_id"] == mission["authorization_id"]
            ]
            if (
                len(authorizations) != 1
                or program.split("@", 1)[0]
                not in set(authorizations[0]["allowed_program_ids"])
                or not _execution_policy_matches_authorization(
                    execution_policy,
                    authorizations[0],
                )
            ):
                raise ValueError("program revision is outside Mission authority")
            assignment = {
                "schema_version": CONTEXT_ASSIGNMENT_CONTRACT_VERSION,
                "kind": "research_context_assignment",
                "assignment_kind": "formal_session",
                "assignment_id": assignment_id,
                "assignment_revision": 1,
                "assignment_function": function.value,
                "mission_bundle_sha256": bundle.digest_sha256,
                "project_id": project_id,
                "mission_id": mission["mission_id"],
                "mission_revision": mission["revision"],
                "session_id": assignment_id,
                "session_revision": 1,
                "topology": topology,
                "session_function": function.value,
                "role": f"autonomous_{function.value}",
                "exact_question": ready["question"],
                "program_revision": program,
                "branch_id": branch["branch_id"],
                "branch_revision": branch["revision"],
                "strategy_id": strategy["strategy_id"],
                "strategy_revision": strategy["revision"],
                "input_references": [],
                "resolution_requirement_ref": deep_thaw(
                    ready["resolution_requirement_ref"]
                ),
                "semantic_contract_sha256": semantic_contract.schema_sha256,
                "semantic_output_kind": semantic_contract.kind,
                "execution_policy_sha256": execution_policy.digest_sha256,
                "mathematical_effect": "none",
            }
        elif topology == "mission_support":
            if not references:
                raise ValueError("mission_support input references must be nonempty")
            wanted_mission = _require_text(mission_id, "mission_id")
            missions = [
                item
                for item in document["missions"]
                if item["mission_id"] == wanted_mission
            ]
            if len(missions) != 1:
                raise ValueError("mission_id does not resolve exactly once")
            mission = missions[0]
            authorizations = [
                item
                for item in document["authorizations"]
                if item["authorization_id"] == mission["authorization_id"]
            ]
            function = _require_text(support_function, "support_function")
            if (
                len(authorizations) != 1
                or mission["lifecycle"] != "active"
                or not mission["effective"]
                or function not in _SUPPORT_FUNCTIONS
                or not authorizations[0]["allow_no_program"]
                or not _execution_policy_matches_authorization(
                    execution_policy,
                    authorizations[0],
                )
            ):
                raise ValueError("Mission-support topology is not effective")
            question = _require_text(exact_question, "exact_question")
            assignment = {
                "schema_version": CONTEXT_ASSIGNMENT_CONTRACT_VERSION,
                "kind": "research_context_assignment",
                "assignment_kind": "formal_session",
                "assignment_id": assignment_id,
                "assignment_revision": 1,
                "assignment_function": function,
                "mission_bundle_sha256": bundle.digest_sha256,
                "project_id": project_id,
                "mission_id": mission["mission_id"],
                "mission_revision": mission["revision"],
                "session_id": assignment_id,
                "session_revision": 1,
                "topology": topology,
                "session_function": function,
                "role": f"autonomous_{function}",
                "exact_question": question,
                "program_revision": None,
                "branch_id": None,
                "branch_revision": None,
                "strategy_id": None,
                "strategy_revision": None,
                "input_references": [deep_thaw(item) for item in references],
                "resolution_requirement_ref": deep_thaw(supplied_requirement),
                "semantic_contract_sha256": semantic_contract.schema_sha256,
                "semantic_output_kind": semantic_contract.kind,
                "execution_policy_sha256": execution_policy.digest_sha256,
                "mathematical_effect": "none",
            }
        else:
            raise ValueError("topology must be branch_work or mission_support")
        if topology == "branch_work" and supplied_requirement is not None:
            raise ValueError(
                "branch_work resolution requirement is derived only from the ready unit"
            )
        return OperationResult(
            value=_issue_assignment(assignment, execution_policy)
        )
    except (KeyError, TypeError, ValueError) as exc:
        return _failure(
            "context_assignment_invalid", "context_assignment", str(exc)
        )


def issue_native_delegation_context_assignment(
    mission_bundle: MissionBundle,
    semantic_contract: SemanticOutputContract,
    execution_policy: ContextExecutionPolicy,
    authority: ExecutiveEpochAuthority,
    *,
    store: Any,
    cas: Any,
    delegation_id: str,
    delegation_function: str,
    exact_question: str,
    role: str,
    input_references: Sequence[Mapping[str, Any]] = (),
    resolution_requirement_ref: Mapping[str, Any] | None = None,
) -> OperationResult[ContextAssignment]:
    """Issue Context identity for native Codex delegation without a Session.

    The coordinating Codex authors the assignment under one current Executive
    Epoch.  This records no Session, Attempt, provider execution, or Strategy
    choice; it only binds the exact native delegation that will consume the
    authored Context.
    """

    try:
        bundle = _validated_bundle(mission_bundle)
        if type(semantic_contract) is not SemanticOutputContract:
            raise TypeError("semantic contract must be exact")
        if type(execution_policy) is not ContextExecutionPolicy:
            raise TypeError("execution policy must be exact")
        execution_policy.verify_issued()
        if type(authority) is not ExecutiveEpochAuthority:
            raise TypeError("native delegation requires ExecutiveEpochAuthority")
        authority.verify_issued()
        snapshot = assert_executive_epoch_authority_current(
            store,
            cas=cas,
            authority=authority,
        )
        if (
            snapshot.mission_bundle.digest_sha256 != bundle.digest_sha256
            or authority.mission_bundle_sha256 != bundle.digest_sha256
        ):
            raise ValueError("Executive Epoch authority belongs to another Mission bundle")
        missions = [
            item
            for item in bundle.document["missions"]
            if item["mission_id"] == authority.mission_id
        ]
        if (
            len(missions) != 1
            or missions[0]["revision"] != authority.mission_revision
            or missions[0]["lifecycle"] != "active"
            or not missions[0]["effective"]
        ):
            raise ValueError("native delegation Mission is not current and effective")
        authorizations = [
            item
            for item in bundle.document["authorizations"]
            if item["authorization_id"] == missions[0]["authorization_id"]
        ]
        if (
            len(authorizations) != 1
            or not _execution_policy_matches_authorization(
                execution_policy, authorizations[0]
            )
        ):
            raise ValueError("native delegation execution policy is outside Mission authority")
        references = _normalized_input_references(input_references)
        requirement = _normalized_resolution_requirement(
            resolution_requirement_ref
        )
        delegation = _require_text(delegation_id, "delegation_id")
        function = _require_text(delegation_function, "delegation_function")
        document = {
            "schema_version": CONTEXT_ASSIGNMENT_CONTRACT_VERSION,
            "kind": "research_context_assignment",
            "assignment_kind": "native_delegation",
            "assignment_id": delegation,
            "assignment_revision": 1,
            "assignment_function": function,
            "mission_bundle_sha256": bundle.digest_sha256,
            "project_id": bundle.document["project_id"],
            "mission_id": authority.mission_id,
            "mission_revision": authority.mission_revision,
            "session_id": None,
            "session_revision": None,
            "topology": None,
            "session_function": None,
            "role": _require_text(role, "role"),
            "exact_question": _require_text(exact_question, "exact_question"),
            "program_revision": None,
            "branch_id": None,
            "branch_revision": None,
            "strategy_id": None,
            "strategy_revision": None,
            "input_references": [deep_thaw(item) for item in references],
            "resolution_requirement_ref": deep_thaw(requirement),
            "semantic_contract_sha256": semantic_contract.schema_sha256,
            "semantic_output_kind": semantic_contract.kind,
            "execution_policy_sha256": execution_policy.digest_sha256,
            "executive_epoch_id": authority.executive_epoch_id,
            "executive_epoch_authority_sha256": authority.authority_sha256,
            "mathematical_effect": "none",
        }
        return OperationResult(value=_issue_assignment(document, execution_policy))
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        return _failure(
            "context_assignment_invalid",
            "context_assignment",
            str(exc),
        )


def _selection_policy_document(
    *,
    source_kind: str,
    owner_snapshot_sha256: str,
    execution_policy_sha256: str,
    max_utf8_bytes: int | None,
    max_references: int | None,
    max_attachment_count: int | None,
    max_attachment_bytes: int | None,
) -> Mapping[str, Any]:
    limits = (
        max_utf8_bytes,
        max_references,
        max_attachment_count,
        max_attachment_bytes,
    )
    if any(value is None for value in limits) and not all(
        value is None for value in limits
    ):
        raise ValueError("Context selection limits must be all present or all absent")
    document = {
        "schema_version": CONTEXT_SELECTION_POLICY_VERSION,
        "kind": "research_context_selection_validation_policy",
        "policy_name": EXECUTIVE_AUTHORED_PARTITION_POLICY_NAME,
        "partition_rule": "executive_authored_every_catalog_member_exactly_once",
        "universal_control_rule": "require_exact_inclusion_or_block",
        "budget_behavior": (
            "no_repository_ceiling"
            if max_utf8_bytes is None
            else "block_without_ranking_trimming_or_truncation"
        ),
        "source_kind": source_kind,
        "owner_snapshot_sha256": owner_snapshot_sha256,
        "execution_policy_sha256": execution_policy_sha256,
        "mathematical_effect": "none",
    }
    if max_utf8_bytes is not None:
        document.update(
            {
                "max_utf8_bytes": _require_positive_int(
                    max_utf8_bytes, "max_utf8_bytes"
                ),
                "max_selected_references": _require_positive_int(
                    max_references, "max_references"
                ),
                "max_attachment_count": _require_nonnegative_int(
                    max_attachment_count, "max_attachment_count"
                ),
                "max_attachment_bytes": _require_nonnegative_int(
                    max_attachment_bytes, "max_attachment_bytes"
                ),
            }
        )
    return document


def _issue_test_context_source_snapshot(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    mission_bundle: MissionBundle,
    assignment: ContextAssignment,
    semantic_contract: SemanticOutputContract,
    *,
    evidence_documents: Sequence[Mapping[str, Any]] = (),
    context_budget_ceilings: Mapping[str, int] | None = None,
) -> ContextSourceSnapshot:
    """Private non-live issuer used only by focused pure contract tests."""

    owner_snapshot_sha256 = _sha256(
        {
            "kind": "non_live_context_test_fixture",
            "canonical_authority_vector": snapshot.authority_vector.to_mapping(),
            "mission_bundle_sha256": mission_bundle.digest_sha256,
        }
    )
    evidence = tuple(
        _issue_evidence_material(
            {
                **deep_thaw(document),
                "owner_snapshot_sha256": owner_snapshot_sha256,
            }
        )
        for document in evidence_documents
    )
    evidence = tuple(
        sorted(
            evidence,
            key=lambda item: (
                str(item.document["evidence_id"]),
                int(item.document["revision"]),
            ),
        )
    )
    candidates = tuple(
        {
            "candidate_id": document["candidate_id"],
            "revision": document["revision"],
            "payload": deep_thaw(document),
            "payload_sha256": _sha256(document),
            "is_current_head": True,
            "reachability": [
                {
                    "reason": "current_candidate_head",
                    "path": [
                        {
                            "kind": "candidate",
                            "identity": document["candidate_id"],
                            "revision": document["revision"],
                            "payload_sha256": _sha256(document),
                        }
                    ],
                }
            ],
            "owner_snapshot_sha256": owner_snapshot_sha256,
        }
        for document in sorted(
            mission_bundle.document["candidates"],
            key=lambda item: (str(item["candidate_id"]), int(item["revision"])),
        )
    )
    ceilings = (
        {
            "max_utf8_bytes": 10_000_000,
            "max_references": 10_000,
            "max_attachment_count": 100,
            "max_attachment_bytes": 128 * 1024 * 1024,
        }
        if context_budget_ceilings is None
        else dict(context_budget_ceilings)
    )
    return _issue_source_snapshot(
        snapshot,
        projections,
        mission_bundle,
        assignment,
        semantic_contract,
        evidence_materials=evidence,
        candidate_materials=candidates,
        source_kind="test_fixture_exhaustive",
        owner_snapshot_sha256=owner_snapshot_sha256,
        mission_runtime_snapshot_sha256=owner_snapshot_sha256,
        policy_exclusions_present=False,
        context_budget_ceilings=ceilings,
    )


def _entry(
    *,
    kind: str,
    identity: str,
    revision: int,
    record: Mapping[str, Any],
    record_family: str,
    requirement_kind: str | None = None,
) -> Mapping[str, Any]:
    reference = _reference(
        kind=kind,
        identity=identity,
        revision=revision,
        payload=record,
    )
    return deep_freeze(
        {
            "reference": reference,
            "record_family": record_family,
            "requirement_kind": (
                _require_text(requirement_kind, "requirement_kind")
                if requirement_kind is not None
                else None
            ),
            "record": deep_thaw(record),
        }
    )


def _canonical_entries(
    snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
) -> list[Mapping[str, Any]]:
    state = snapshot.state
    revision = snapshot.schema_version
    entries = [
        _entry(
            kind="canonical_project",
            identity=str(state["project"]["id"]),
            revision=revision,
            record=state["project"],
            record_family="canonical_control",
            requirement_kind="canonical_project_control",
        ),
        _entry(
            kind="canonical_status_model",
            identity="status_model",
            revision=revision,
            record=state["status_model"],
            record_family="canonical_control",
            requirement_kind="canonical_proof_status_control",
        ),
    ]
    families = (
        ("canonical_object", "canonical_objects", "canonical_state"),
        ("canonical_obligation", "obligations", "canonical_state"),
        ("canonical_claim", "claims", "canonical_state"),
        ("canonical_counterexample", "counterexamples", "canonical_state"),
        ("canonical_source", "sources", "canonical_provenance"),
        ("canonical_receipt", "audit_receipts", "canonical_provenance"),
    )
    for kind, family, record_family in families:
        for record in state[family]:
            entries.append(
                _entry(
                    kind=kind,
                    identity=str(record["id"]),
                    revision=revision,
                    record=record,
                    record_family=record_family,
                )
            )
    for nested, kind in (("nodes", "canonical_dag_node"), ("edges", "canonical_dag_edge")):
        for record in state["dag"][nested]:
            entries.append(
                _entry(
                    kind=kind,
                    identity=str(record["id"]),
                    revision=revision,
                    record=record,
                    record_family="canonical_state",
                )
            )
    for name in (
        "universal_proof_kernel",
        "certified_frontier",
        "refutation_view",
        "canonical_current_view",
    ):
        view = projections.views[name]
        record = {
            "name": view.name,
            "authority_class": view.authority_class,
            "source_vector": view.source_vector.to_mapping(),
            "digest_sha256": view.digest_sha256,
            "payload": view.payload,
        }
        entries.append(
            _entry(
                kind="canonical_projection",
                identity=name,
                revision=1,
                record=record,
                record_family="canonical_projection",
            )
        )
    return entries


def _mission_entries(
    mission_bundle: MissionBundle,
    assignment: ContextAssignment,
) -> list[Mapping[str, Any]]:
    document = mission_bundle.document
    assignment_doc = assignment.document
    entries: list[Mapping[str, Any]] = []
    selected_missions = [
        item
        for item in document["missions"]
        if item["mission_id"] == assignment_doc["mission_id"]
    ]
    if len(selected_missions) != 1:
        raise ValueError("assignment Mission is absent from the exact bundle")
    selected_mission = selected_missions[0]
    authorizations = {
        str(item["authorization_id"]): item for item in document["authorizations"]
    }
    chain: list[Mapping[str, Any]] = []
    next_id: str | None = str(selected_mission["authorization_id"])
    visited: set[str] = set()
    while next_id is not None:
        if next_id in visited or next_id not in authorizations:
            raise ValueError("Mission authorization ancestor chain is unresolved")
        visited.add(next_id)
        authorization = authorizations[next_id]
        chain.append(authorization)
        parent = authorization["parent_authorization_id"]
        next_id = str(parent) if parent is not None else None
    chain.reverse()
    control_envelope = {
        "coordination_epoch": document["coordination_epoch"],
        "effective_authorization_id": document["effective_authorization_id"],
        "authorization_ancestor_chain": [deep_thaw(item) for item in chain],
        "active_mission_control": deep_thaw(selected_mission),
    }
    entries.append(
        _entry(
            kind="mission_control_envelope",
            identity=str(selected_mission["mission_id"]),
            revision=int(selected_mission["revision"]),
            record=control_envelope,
            record_family="mission_control",
            requirement_kind="mission_control_envelope",
        )
    )
    for mission in document["missions"]:
        entries.append(
            _entry(
                kind="mission",
                identity=str(mission["mission_id"]),
                revision=int(mission["revision"]),
                record=mission,
                record_family="mission_state",
            )
        )
    for branch in document["branches"]:
        entries.append(
            _entry(
                kind="branch",
                identity=str(branch["branch_id"]),
                revision=int(branch["revision"]),
                record=branch,
                record_family="mission_state",
            )
        )
    for strategy in document["strategies"]:
        entries.append(
            _entry(
                kind="strategy",
                identity=str(strategy["strategy_id"]),
                revision=int(strategy["revision"]),
                record=strategy,
                record_family="mission_state",
            )
        )
    contexts = {str(item["context_id"]): item for item in document["contexts"]}
    attempts_by_session: dict[str, list[Mapping[str, Any]]] = {}
    for item in document["attempt_references"]:
        attempts_by_session.setdefault(str(item["session_id"]), []).append(item)
    settlements_by_session = {
        str(item["session_id"]): item for item in document["settlements"]
    }
    for session in document["sessions"]:
        context = contexts.get(str(session["context_id"]))
        if context is None:
            raise ValueError("Session Context identity is unresolved")
        execution_join = {
            "session": {
                key: deep_thaw(session[key])
                for key in (
                    "session_id",
                    "revision",
                    "mission_id",
                    "mission_revision",
                    "authorization_id",
                    "authorization_revision",
                    "control_revision",
                    "topology",
                    "session_function",
                    "branch_id",
                    "branch_revision",
                    "strategy_id",
                    "strategy_revision",
                    "role",
                    "question",
                    "output_contract_sha256",
                    "planned_session_digest",
                    "candidate_revisions",
                    "explicit_no_candidate",
                    "input_references",
                    "resolution_requirement_ref",
                    "lifecycle",
                    "semantic_outcome_binding",
                )
            },
            "context_binding": {
                "context_id": context["context_id"],
                "revision": context["revision"],
                "context_manifest_sha256": context["context_manifest_sha256"],
                "context_packet_sha256": context["context_packet"]["sha256"],
                "context_packet_byte_length": context["context_packet"]["byte_length"],
                "context_renderer_contract_version": context["context_packet"][
                    "renderer_contract_version"
                ],
            },
            "attempt_references": [
                deep_thaw(item)
                for item in sorted(
                    attempts_by_session.get(str(session["session_id"]), []),
                    key=lambda item: str(item["attempt_id"]),
                )
            ],
            "settlement": deep_thaw(
                settlements_by_session.get(str(session["session_id"]))
            ),
        }
        entries.append(
            _entry(
                kind="session_execution_provenance",
                identity=str(session["session_id"]),
                revision=int(session["revision"]),
                record=execution_join,
                record_family="mission_execution_history",
            )
        )
    for hold in document["holds"]:
        if hold["status"] != "active":
            continue
        entries.append(
            _entry(
                kind="open_mission_hold",
                identity=str(hold["hold_id"]),
                revision=1,
                record=hold,
                record_family="mission_control",
                requirement_kind="active_mission_hold",
            )
        )
    for authorization_id, authorization in sorted(authorizations.items()):
        reservations = [
            item
            for item in document["reservations"]
            if any(
                session["session_id"] == item["session_id"]
                and session["authorization_id"] == authorization_id
                for session in document["sessions"]
            )
        ]
        reserved: dict[str, float | int] = {}
        for item in reservations:
            if item["status"] in {"reserved", "held"}:
                kind = str(item["resource_kind"])
                reserved[kind] = reserved.get(kind, 0) + item["amount"]
        ceilings = deep_thaw(authorization["resource_ceilings"])
        resource_ledger = {
            "authorization_id": authorization_id,
            "authorization_revision": authorization["authorization_revision"],
            "ceilings": ceilings,
            "reserved": {key: reserved[key] for key in sorted(reserved)},
            "remaining": {
                key: ceilings[key] - reserved.get(key, 0) for key in sorted(ceilings)
            },
            "reservations": [
                deep_thaw(item)
                for item in sorted(
                    reservations, key=lambda item: str(item["reservation_id"])
                )
            ],
        }
        entries.append(
            _entry(
                kind="mission_resource_ledger",
                identity=authorization_id,
                revision=int(authorization["authorization_revision"]),
                record=resource_ledger,
                record_family="mission_resource_state",
                requirement_kind=(
                    "effective_resource_control"
                    if authorization_id == document["effective_authorization_id"]
                    else None
                ),
            )
        )
    program_revision = assignment_doc["program_revision"]
    if program_revision is not None:
        record = {
            "kind": "opaque_program_reference",
            "reference": {
                "kind": "program",
                "identity": program_revision,
                "revision": _program_reference_revision(program_revision),
            },
            "content_authority": "none",
            "mathematical_content_included": False,
        }
        entries.append(
            _entry(
                kind="program",
                identity=str(program_revision),
                revision=_program_reference_revision(program_revision),
                record=record,
                record_family="program_reference",
            )
        )
    for reference in assignment_doc["input_references"]:
        if reference["kind"] != "program":
            continue
        record = {
            "kind": "opaque_program_reference",
            "reference": reference,
            "content_authority": "none",
            "mathematical_content_included": False,
        }
        entries.append(
            _entry(
                kind="program",
                identity=str(reference["identity"]),
                revision=int(reference["revision"]),
                record=record,
                record_family="program_reference",
            )
        )
    return entries


def _evidence_material_entries(
    materials: Sequence[ContextEvidenceMaterial],
) -> list[Mapping[str, Any]]:
    entries: list[Mapping[str, Any]] = []
    for material in materials:
        if type(material) is not ContextEvidenceMaterial:
            raise TypeError("Evidence catalog inputs must be exact Store materials")
        material.verify_issued()
        record = material.document
        # Evidence handles name the durable Store/CAS payload, not this Context
        # descriptor wrapper.  That keeps one identity stable across capture,
        # interpretation, retrieval, checkpoint citation, and semantic review.
        entries.append(
            deep_freeze(
                {
                    "reference": {
                        "kind": "evidence",
                        "identity": str(record["evidence_id"]),
                        "revision": int(record["revision"]),
                        "payload_sha256": str(record["payload_sha256"]),
                    },
                    "record_family": "evidence_material",
                    "requirement_kind": None,
                    "record": deep_thaw(record),
                }
            )
        )
    return entries


def _candidate_material_entries(
    materials: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    entries: list[Mapping[str, Any]] = []
    for material in materials:
        _validate_candidate_material_document(material)
        entries.append(
            _entry(
                kind="candidate",
                identity=str(material["candidate_id"]),
                revision=int(material["revision"]),
                record=material,
                record_family="candidate_material",
            )
        )
    return entries


def _input_reference_matches_entry(
    reference: Mapping[str, Any], entry: Mapping[str, Any]
) -> bool:
    catalog_reference = entry["reference"]
    if (
        catalog_reference["kind"] != reference["kind"]
        or catalog_reference["identity"] != reference["identity"]
        or catalog_reference["revision"] != reference["revision"]
    ):
        return False
    if reference["kind"] != "evidence":
        return True
    record = entry["record"]
    blobs = record["blobs"]
    return (
        record["payload_sha256"] == reference["digest_sha256"]
        and record["closure_id"] == reference["closure_id"]
        and record["closure_digest"] == reference["closure_digest"]
        and any(
            blob["sha256"] == reference["blob_sha256"]
            and blob["byte_length"] == reference["blob_byte_length"]
            for blob in blobs
        )
    )


def _resolution_requirement_matches_entry(
    reference: Mapping[str, Any], entry: Mapping[str, Any]
) -> bool:
    if entry["reference"]["kind"] != "evidence":
        return False
    record = entry["record"]
    if (
        record["evidence_id"] != reference["requirement_evidence_id"]
        or record["revision"] != reference["requirement_revision"]
    ):
        return False
    for relation in record["relations"]:
        scope = relation.get("scope")
        if (
            relation.get("relation_id") == reference["relation_id"]
            and relation.get("relation_kind") == "resolution_requirement"
            and relation.get("target_evidence_id")
            == reference["requirement_evidence_id"]
            and relation.get("target_revision") == reference["requirement_revision"]
            and isinstance(scope, Mapping)
            and scope.get("requirement_kind") == reference["requirement_kind"]
        ):
            return True
    return False


def issue_context_catalog(
    source: ContextSourceSnapshot,
) -> OperationResult[ContextCatalog]:
    """Issue a closed catalog only from one exhaustive owner snapshot."""

    try:
        if type(source) is not ContextSourceSnapshot:
            raise TypeError("catalog requires an exact ContextSourceSnapshot")
        source.verify_issued()
        snapshot = source.canonical_snapshot
        projections = source.projections
        mission_bundle = source.mission_bundle
        assignment = source.assignment
        semantic_contract = source.semantic_contract
        evidence_materials = source.evidence_materials
        candidate_materials = source.candidate_materials
        projection_failure = autonomous_projection_bundle_failure(snapshot, projections)
        if projection_failure is not None:
            return _failure(
                projection_failure.code,
                projection_failure.location,
                projection_failure.message,
            )
        bundle = _validated_bundle(mission_bundle)
        if type(assignment) is not ContextAssignment:
            raise TypeError("catalog requires an exact ContextAssignment")
        assignment.verify_issued()
        if assignment.document["mission_bundle_sha256"] != bundle.digest_sha256:
            raise ValueError("assignment names another Mission bundle")
        if type(semantic_contract) is not SemanticOutputContract:
            raise TypeError("catalog requires an exact semantic output contract")
        if (
            assignment.document["semantic_contract_sha256"]
            != semantic_contract.schema_sha256
            or assignment.document["semantic_output_kind"] != semantic_contract.kind
        ):
            raise ValueError("assignment names another semantic output contract")

        entries = _canonical_entries(snapshot, projections)
        entries.extend(_mission_entries(bundle, assignment))
        entries.extend(_candidate_material_entries(candidate_materials))
        entries.extend(_evidence_material_entries(evidence_materials))
        execution_policy_record = deep_thaw(source.execution_policy.document)
        entries.append(
            _entry(
                kind="context_execution_policy",
                identity=assignment.document["assignment_id"],
                revision=1,
                record=execution_policy_record,
                record_family="execution_policy",
                requirement_kind="context_execution_policy",
            )
        )
        semantic_record = deep_thaw(semantic_contract.to_mapping())
        entries.append(
            _entry(
                kind="semantic_output_contract",
                identity=semantic_contract.kind,
                revision=1,
                record=semantic_record,
                record_family="semantic_contract",
                requirement_kind="semantic_output_contract",
            )
        )
        entries.sort(key=lambda item: context_reference_key(item["reference"]))
        complete_keys = [context_reference_key(item["reference"]) for item in entries]
        identity_keys = [key[:3] for key in complete_keys]
        if len(complete_keys) != len(set(complete_keys)) or len(identity_keys) != len(
            set(identity_keys)
        ):
            raise ValueError("catalog contains a reference identity collision")
        for input_reference in assignment.document["input_references"]:
            if not any(
                _input_reference_matches_entry(input_reference, entry)
                for entry in entries
            ):
                raise ValueError(
                    "Session input reference is absent or stale in the issued catalog"
                )
        resolution_reference = assignment.document["resolution_requirement_ref"]
        if resolution_reference is not None and not any(
            _resolution_requirement_matches_entry(resolution_reference, entry)
            for entry in entries
        ):
            raise ValueError(
                "resolution requirement is absent or stale in the issued catalog"
            )
        source_bindings = {
            "context_source_snapshot_sha256": source.digest_sha256,
            "source_kind": source.source_kind,
            "source_live_eligible": source.live_eligible,
            "owner_snapshot_sha256": source.owner_snapshot_sha256,
            "mission_runtime_snapshot_sha256": source.mission_runtime_snapshot_sha256,
            "canonical_baseline_sha256": snapshot.authority_vector.canonical_state_sha256,
            "canonical_authority_vector_sha256": _sha256(
                snapshot.authority_vector.to_mapping()
            ),
            "projection_bundle_sha256": projections.digest_sha256,
            "mission_bundle_sha256": bundle.digest_sha256,
            "assignment_sha256": assignment.digest_sha256,
            "semantic_contract_sha256": semantic_contract.schema_sha256,
            "execution_policy_sha256": assignment.execution_policy.digest_sha256,
            "policy_exclusions_present": source.policy_exclusions_present,
            "current_head_attestation_sha256": source.current_head_attestation_sha256,
            "current_head_count": source.current_head_count,
            "current_heads": _material_inventory_rows(
                evidence_materials,
                candidate_materials,
                current=True,
            ),
            "reachable_history_attestation_sha256": source.reachable_history_attestation_sha256,
            "reachable_history_count": source.reachable_history_count,
            "reachable_history": _material_inventory_rows(
                evidence_materials,
                candidate_materials,
                current=False,
            ),
        }
        source_sha256 = _sha256(source_bindings)
        catalog_document = {
            "schema_version": CONTEXT_CATALOG_CONTRACT_VERSION,
            "kind": "research_context_catalog",
            "catalog_id": f"catalog:{assignment.document['assignment_id']}",
            "source_sha256": source_sha256,
            "source_bindings": source_bindings,
            "entries": [deep_thaw(item) for item in entries],
            "entry_count": len(entries),
            "mathematical_effect": "none",
        }
        return OperationResult(
            value=_issue_catalog(catalog_document),
            authority_vector=snapshot.authority_vector,
            metrics={"entry_count": len(entries)},
        )
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("context_catalog_invalid", "context_catalog", str(exc))


def _issue_native_panorama(document: Mapping[str, Any]) -> NativeContextPanorama:
    material = deep_thaw(document)
    digest = _sha256(material)
    draft = object.__new__(NativeContextPanorama)
    object.__setattr__(draft, "document", deep_freeze(material))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _NATIVE_PANORAMA_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal(
            "native_context_panorama",
            {"document": draft.document, "digest_sha256": digest},
        ),
    )
    draft.__post_init__()
    return draft


def issue_native_context_panorama(
    source: ContextSourceSnapshot,
) -> OperationResult[NativeContextPanorama]:
    """Expose a role-oriented panorama without authoring a partition."""

    try:
        if type(source) is not ContextSourceSnapshot:
            raise TypeError("native panorama requires an exact ContextSourceSnapshot")
        source.verify_issued()
        catalog_result = issue_context_catalog(source)
        if not catalog_result.ok or catalog_result.value is None:
            return OperationResult(value=None, failure=catalog_result.failure)
        catalog = catalog_result.value
        family_counts: dict[str, int] = {}
        family_entries: dict[str, list[Mapping[str, Any]]] = {}
        for entry in catalog.document["entries"]:
            family = str(entry["record_family"])
            family_counts[family] = family_counts.get(family, 0) + 1
            family_entries.setdefault(family, []).append(entry)

        def capsules(
            family: str,
            *,
            kinds: set[str] | None = None,
            predicate: Any | None = None,
        ) -> list[Mapping[str, Any]]:
            result = []
            for entry in family_entries.get(family, []):
                reference = deep_thaw(entry["reference"])
                record = deep_thaw(entry["record"])
                if kinds is not None and str(reference["kind"]) not in kinds:
                    continue
                if predicate is not None and not predicate(record):
                    continue
                result.append(
                    {
                        "handle": render_native_context_handle(reference),
                        "kind": reference["kind"],
                        "identity": reference["identity"],
                        "revision": reference["revision"],
                        "record": record,
                    }
                )
            return result

        mission_id = source.assignment.document["mission_id"]
        active_mission = capsules(
            "mission_state",
            kinds={"mission"},
            predicate=lambda record: (
                record.get("mission_id") == mission_id
                and record.get("lifecycle") == "active"
            ),
        )
        strategies = capsules(
            "mission_state",
            kinds={"strategy"},
            predicate=lambda record: (
                record.get("mission_id") == mission_id
                and record.get("is_current") is True
            ),
        )
        current_branch_ids = {
            str(item["record"]["branch_id"])
            for item in strategies
            if item["record"].get("branch_id")
        }
        branches = capsules(
            "mission_state",
            kinds={"branch"},
            predicate=lambda record: (
                record.get("branch_id") in current_branch_ids
                and record.get("lifecycle") == "active"
            ),
        )
        candidates = capsules(
            "candidate_material",
            predicate=lambda record: record.get("is_current_head") is True,
        )
        continuity_entries = [
            entry
            for entry in family_entries.get("evidence_material", [])
            if entry["record"].get("payload", {}).get("subtype")
            == "executive_continuity"
            and entry["record"].get("payload", {}).get("subject", {}).get(
                "mission_id"
            )
            == mission_id
        ]
        current_continuity = [
            entry
            for entry in continuity_entries
            if entry["record"].get("is_current_head") is True
        ]
        checkpoint_history = [
            entry
            for entry in continuity_entries
            if entry["record"].get("payload", {}).get("subject", {}).get(
                "entry_kind"
            )
            == "continuation_checkpoint"
        ]
        selected_continuity = list(current_continuity)
        if checkpoint_history:
            selected_continuity.append(
                max(
                    checkpoint_history,
                    key=lambda item: int(item["reference"]["revision"]),
                )
            )
        continuity_heads = []
        handled_continuity: set[str] = set()
        for entry in selected_continuity:
            reference = deep_thaw(entry["reference"])
            handle = render_native_context_handle(reference)
            if handle in handled_continuity:
                continue
            handled_continuity.add(handle)
            subject = deep_thaw(
                entry["record"].get("payload", {}).get("subject", {})
            )
            continuity_heads.append(
                {
                    "handle": handle,
                    "kind": reference["kind"],
                    "semantic_kind": subject.get("entry_kind"),
                    "identity": reference["identity"],
                    "revision": reference["revision"],
                    "reference": reference,
                    "subject": subject,
                }
            )
        capture_origins: dict[str, Mapping[str, Any]] = {}
        for entry in family_entries.get("evidence_material", []):
            payload = entry["record"].get("payload", {})
            roles = {
                str(blob.get("role"))
                for blob in entry["record"].get("blobs", ())
                if isinstance(blob, Mapping)
            }
            if (
                payload.get("subtype") == "native_material"
                and "native_capture_record" in roles
                and isinstance(payload.get("subject"), Mapping)
            ):
                capture_origins[str(entry["reference"]["identity"])] = deep_thaw(
                    payload["subject"]
                )
        current_native_captures = []
        for entry in family_entries.get("evidence_material", []):
            payload = entry["record"].get("payload", {})
            subject = payload.get("subject", {})
            blob_roles = {
                str(blob.get("role"))
                for blob in entry["record"].get("blobs", ())
                if isinstance(blob, Mapping)
            }
            if (
                payload.get("subtype") == "native_material"
                and entry["record"].get("is_current_head") is True
                and blob_roles.intersection(
                    {"native_capture_record", "native_interpretation_record"}
                )
                and capture_origins.get(
                    str(entry["reference"]["identity"]), {}
                ).get("mission_id")
                == mission_id
            ):
                reference = deep_thaw(entry["reference"])
                capture_subject = capture_origins[reference["identity"]]
                current_native_captures.append(
                    {
                        "handle": render_native_context_handle(reference),
                        "kind": reference["kind"],
                        "semantic_kind": "captured_native_material",
                        "identity": reference["identity"],
                        "revision": reference["revision"],
                        "observation_id": capture_subject.get("observation_id"),
                        "executive_epoch_id": capture_subject.get(
                            "executive_epoch_id"
                        ),
                        "subject": deep_thaw(subject),
                        "readable_summary": payload.get("exact_scope"),
                    }
                )
        resources = capsules("mission_resource_state")
        document = {
            "schema_version": 1,
            "kind": "native_context_panorama",
            "project_id": source.assignment.document["project_id"],
            "mission_id": source.assignment.document["mission_id"],
            "assignment_id": source.assignment.document["assignment_id"],
            "assignment_sha256": source.assignment.digest_sha256,
            "source_sha256": source.digest_sha256,
            "sections": {
                "mission_and_objective": active_mission,
                "proof_standard": capsules("canonical_control"),
                "frontier": {
                    "current_strategies": strategies,
                    "current_branches": branches,
                    "current_candidates": candidates,
                },
                "evidence_and_objections": {
                    "available_count": family_counts.get("evidence_material", 0),
                    "current_native_captures": current_native_captures,
                    "search_hint": "use search_native_context then retrieve_native_context",
                },
                "failed_routes": {
                    "search_hint": "search failed, rejected, superseded, or dormant routes",
                },
                "checkpoint": continuity_heads,
                "resource_posture": resources,
            },
            "families": [
                {"record_family": key, "available_count": family_counts[key]}
                for key in sorted(family_counts)
            ],
            "retrieval_routes": {
                "search": "search_native_context(source, query)",
                "read": "retrieve_native_context(source, references=[handle])",
                "checkpoint": "resolve_native_context_handle_for_checkpoint(...)"
            },
            "available_count": len(catalog.document["entries"]),
            "selection_effect": "none",
            "mathematical_effect": "none",
        }
        return OperationResult(
            value=_issue_native_panorama(document),
            metrics={"available_count": len(catalog.document["entries"])},
        )
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("native_context_panorama_invalid", "context_panorama", str(exc))


def issue_executive_context_source(
    store: Any,
    *,
    snapshot: Any,
    canonical_snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    semantic_contract: SemanticOutputContract,
    authority: ExecutiveEpochAuthority,
) -> ContextSourceSnapshot:
    """Build the Executive's source without caller-authored delegation metadata.

    The retained Store enumerator currently consumes an assignment-shaped
    internal owner binding.  This helper derives that binding entirely from
    current Mission/Epoch identity, so Orient/Retrieve expose no delegation id,
    question, role, byte limit, or partition decision to the model.
    """

    if type(authority) is not ExecutiveEpochAuthority:
        raise TypeError("executive Context source requires exact epoch authority")
    authority.verify_issued()
    epoch = authority.executive_epoch_id
    mission = authority.mission_id
    source = store.read_native_context_source_snapshot(
        snapshot=snapshot,
        canonical_snapshot=canonical_snapshot,
        projections=projections,
        semantic_contract=semantic_contract,
        executive_authority=authority,
        delegation_id=f"executive-context:{mission}:{epoch}",
        delegation_function="executive_context_construction",
        exact_question="Orient the current Mission and retrieve material as needed.",
        role="coordinating_codex_executive",
        input_references=(),
        resolution_requirement_ref=None,
    )
    if type(source) is not ContextSourceSnapshot:
        raise TypeError("Store did not issue an exact ContextSourceSnapshot")
    source.verify_issued()
    return source


def _issue_native_retrieval(document: Mapping[str, Any]) -> NativeContextRetrieval:
    material = deep_thaw(document)
    digest = _sha256(material)
    draft = object.__new__(NativeContextRetrieval)
    object.__setattr__(draft, "document", deep_freeze(material))
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _NATIVE_RETRIEVAL_ISSUER_TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    object.__setattr__(
        draft,
        "_issuer_seal",
        _seal(
            "native_context_retrieval",
            {"document": draft.document, "digest_sha256": digest},
        ),
    )
    draft.__post_init__()
    return draft


def search_native_context(
    source: ContextSourceSnapshot,
    *,
    query: str,
) -> OperationResult[Mapping[str, Any]]:
    """Deterministically search owner-side material without a result cap."""

    try:
        if type(source) is not ContextSourceSnapshot:
            raise TypeError("native search requires an exact ContextSourceSnapshot")
        source.verify_issued()
        terms = tuple(
            term.casefold()
            for term in _require_text(query, "query").split()
            if term.strip()
        )
        result = issue_context_catalog(source)
        if not result.ok or result.value is None:
            return OperationResult(value=None, failure=result.failure)
        matches = []
        for entry in result.value.document["entries"]:
            haystack = canonical_json_bytes(
                {
                    "reference": entry["reference"],
                    "record_family": entry["record_family"],
                    "record": entry["record"],
                }
            ).decode("utf-8").casefold()
            if all(term in haystack for term in terms):
                reference = deep_thaw(entry["reference"])
                matches.append(
                    {
                        "handle": render_native_context_handle(reference),
                        "reference": reference,
                        "record_family": entry["record_family"],
                        "capsule": {
                            "kind": reference["kind"],
                            "identity": reference["identity"],
                            "revision": reference["revision"],
                            "top_level_fields": sorted(
                                str(key) for key in entry["record"]
                            ),
                            "canonical_byte_length": len(
                                canonical_json_bytes(entry["record"])
                            ),
                        },
                    }
                )
        document = deep_freeze(
            {
                "schema_version": 1,
                "kind": "native_context_search_results",
                "source_sha256": source.digest_sha256,
                "query": query,
                "matches": matches,
                "match_count": len(matches),
                "truncated": False,
                "mathematical_effect": "none",
            }
        )
        return OperationResult(value=document, metrics={"match_count": len(matches)})
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("native_context_search_invalid", "context_search", str(exc))


def retrieve_native_context(
    source: ContextSourceSnapshot,
    *,
    references: Sequence[str | Mapping[str, Any]],
) -> OperationResult[NativeContextRetrieval]:
    """Return every requested exact record with readable canonical UTF-8.

    There is no model-visible byte budget, ranking, trimming, or silent
    truncation at this owner seam.  A missing or stale handle fails the request.
    """

    try:
        if type(source) is not ContextSourceSnapshot:
            raise TypeError("native retrieval requires an exact ContextSourceSnapshot")
        source.verify_issued()
        if isinstance(references, (str, bytes)) or not isinstance(references, Sequence):
            raise TypeError("references must be a sequence")
        catalog_result = issue_context_catalog(source)
        if not catalog_result.ok or catalog_result.value is None:
            return OperationResult(value=None, failure=catalog_result.failure)
        catalog = catalog_result.value
        _entries, index = _catalog_entry_index(catalog)
        normalized_references = [_native_reference(reference) for reference in references]
        keys = [context_reference_key(reference) for reference in normalized_references]
        if len(keys) != len(set(keys)):
            raise ValueError("native retrieval contains duplicate references")
        items = []
        for reference, key in zip(normalized_references, keys):
            entry = index.get(key)
            if entry is None:
                raise ValueError("native retrieval reference is absent or stale")
            record = deep_thaw(entry["record"])
            raw = canonical_json_bytes(record)
            items.append(
                {
                    "reference": deep_thaw(reference),
                    "handle": render_native_context_handle(reference),
                    "record_family": entry["record_family"],
                    "record": record,
                    "canonical_utf8": raw.decode("utf-8"),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "byte_length": len(raw),
                    "complete": True,
                }
            )
        document = {
            "schema_version": 1,
            "kind": "native_context_retrieval",
            "source_sha256": source.digest_sha256,
            "assignment_sha256": source.assignment.digest_sha256,
            "items": items,
            "requested_count": len(keys),
            "returned_count": len(items),
            "truncated": False,
            "mathematical_effect": "none",
        }
        return OperationResult(
            value=_issue_native_retrieval(document),
            metrics={"returned_count": len(items)},
        )
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("native_context_retrieval_invalid", "context_retrieval", str(exc))


def issue_native_context_judgment(
    source: ContextSourceSnapshot,
    authority: ExecutiveEpochAuthority,
    *,
    context_id: str,
    subject: str,
    active_material_references: Sequence[Mapping[str, Any]],
    invalidation_dependencies: Sequence[Mapping[str, Any]],
    known_omissions: Sequence[Mapping[str, str]] = (),
    independence_treatment: Mapping[str, Any] | None,
) -> OperationResult[NativeContextJudgment]:
    """Author one material native Context without exhaustive partitioning."""

    try:
        if type(source) is not ContextSourceSnapshot:
            raise TypeError("native Context requires an exact source snapshot")
        if type(authority) is not ExecutiveEpochAuthority:
            raise TypeError("native Context requires exact Executive Epoch authority")
        source.verify_issued()
        authority.verify_issued()
        assignment = source.assignment
        assignment.verify_issued()
        if (
            assignment.document["assignment_kind"] != "native_delegation"
            or assignment.document["project_id"] != authority.entry.project_id
            or assignment.document["mission_id"] != authority.mission_id
            or assignment.document["mission_revision"] != authority.mission_revision
            or assignment.document["executive_epoch_id"]
            != authority.executive_epoch_id
            or assignment.document["executive_epoch_authority_sha256"]
            != authority.authority_sha256
        ):
            raise ValueError("native Context assignment and epoch authority differ")
        catalog_result = issue_context_catalog(source)
        if not catalog_result.ok or catalog_result.value is None:
            return OperationResult(value=None, failure=catalog_result.failure)
        _entries, index = _catalog_entry_index(catalog_result.value)
        active = sorted(
            (
                {
                    "reference": deep_thaw(item["reference"]),
                    "why": _require_text(item["why"], "active material why"),
                }
                for item in active_material_references
            ),
            key=lambda item: context_reference_key(item["reference"]),
        )
        for item in active:
            if context_reference_key(item["reference"]) not in index:
                raise ValueError("active native Context reference is absent or stale")
        dependencies = sorted(
            (
                {
                    "reference": deep_thaw(item["reference"]),
                    "change_that_matters": _require_text(
                        item["change_that_matters"], "change_that_matters"
                    ),
                    "dependent_judgment": _require_text(
                        item["dependent_judgment"], "dependent_judgment"
                    ),
                }
                for item in invalidation_dependencies
            ),
            key=lambda item: context_reference_key(item["reference"]),
        )
        for item in dependencies:
            if context_reference_key(item["reference"]) not in index:
                raise ValueError("native Context dependency is absent or stale")
        document = {
            "schema_version": 1,
            "kind": "native_context_judgment",
            "context_id": _require_text(context_id, "context_id"),
            "project_id": assignment.document["project_id"],
            "mission_id": assignment.document["mission_id"],
            "mission_revision": assignment.document["mission_revision"],
            "mission_bundle_sha256": assignment.document["mission_bundle_sha256"],
            "assignment_kind": assignment.document["assignment_kind"],
            "assignment_id": assignment.document["assignment_id"],
            "assignment_revision": assignment.document["assignment_revision"],
            "assignment_sha256": assignment.digest_sha256,
            "executive_epoch_id": authority.executive_epoch_id,
            "executive_epoch_authority_sha256": authority.authority_sha256,
            "source_sha256": source.digest_sha256,
            "subject": _require_text(subject, "subject"),
            "active_material_references": active,
            "invalidation_dependencies": dependencies,
            "known_omissions": [
                {
                    "description": _require_text(
                        item["description"], "known omission description"
                    ),
                    "possible_consequence": _require_text(
                        item["possible_consequence"],
                        "known omission possible consequence",
                    ),
                }
                for item in known_omissions
            ],
            "independence_treatment": deep_thaw(independence_treatment),
            "authored_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        return OperationResult(value=issue_native_context_judgment_document(document))
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("native_context_judgment_invalid", "context_judgment", str(exc))


def assess_native_context_staleness(
    judgment: NativeContextJudgment,
    source: ContextSourceSnapshot,
) -> NativeContextStaleness:
    """Assess only the dependencies the Executive said could stale Context."""

    if type(source) is not ContextSourceSnapshot:
        raise TypeError("native Context staleness requires exact source snapshot")
    source.verify_issued()
    result = issue_context_catalog(source)
    if not result.ok or result.value is None:
        assert result.failure is not None
        raise ValueError(result.failure.message)
    return assess_native_context_judgment_staleness(
        judgment,
        current_references=[
            entry["reference"] for entry in result.value.document["entries"]
        ],
    )


def _native_context_judgment_evidence_bundle(
    judgment: NativeContextJudgment,
    *,
    cas: EvidenceCAS,
    evidence_revision: int,
    canonical_authority: Mapping[str, Any],
    actor: str,
    recorded_at: str,
) -> tuple[EvidenceItemRevision, tuple[BlobRecord, ...], Mapping[str, Any], Mapping[str, Any], Any]:
    judgment.verify_issued()
    document = judgment.document
    evidence_id = f"context-judgment:{document['context_id']}"
    installed = cas.ingest_bytes(
        canonical_json_bytes(document),
        original_name=f"{document['context_id']}.native-context.json",
        media_type="application/json",
        encoding="utf-8",
    )
    blob = replace(
        installed.record,
        availability_state="verified_available",
        first_verified_at=recorded_at,
        last_verified_at=recorded_at,
    )
    evidence = EvidenceItemRevision(
        evidence_id=evidence_id,
        revision=evidence_revision,
        subtype=NATIVE_CONTEXT_JUDGMENT_EVIDENCE_SUBTYPE,
        subject={
            "project_id": str(document["project_id"]),
            "mission_id": str(document["mission_id"]),
            "context_id": str(document["context_id"]),
            "executive_epoch_id": str(document["executive_epoch_id"]),
            "judgment_sha256": judgment.digest_sha256,
        },
        exact_scope="one material native Context judgment",
        rigor="executive_authored_material_context",
        limitations=("not an exhaustive available-material partition",),
        non_inferences=("does not establish mathematical truth or canonical state",),
        security_classification="workspace_internal",
        retention="mission_evidence",
        blob_roles=(("native_context_judgment", blob.sha256),),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(evidence.to_payload())
    suffix = f"{evidence_id}:{evidence_revision}:{judgment.digest_sha256}"
    provenance_id = f"provenance:native-context:{_sha256(suffix)[:32]}"
    disclosure_id = f"independence:native-context:{_sha256('i:' + suffix)[:32]}"
    dependency_id = f"dependency:native-context:{_sha256('d:' + suffix)}"
    provenance = {
        "provenance_id": provenance_id,
        "evidence_id": evidence_id,
        "evidence_revision": evidence_revision,
        "origin": {"source": "coordinating_codex_executive"},
        "activity": {"kind": "record_native_context_judgment"},
        "agent": {"id": _require_text(actor, "actor")},
        "tool": {"id": "context-catalog"},
        "input": {
            "assignment_sha256": document["assignment_sha256"],
            "source_sha256": document["source_sha256"],
        },
        "transformation": {"kind": "canonical_json_bytes"},
        "custody": {"state": "store_cas_verified"},
    }
    independence = {
        "disclosure_id": disclosure_id,
        "evidence_id": evidence_id,
        "evidence_revision": evidence_revision,
        "model": {"role": "coordinating_codex"},
        "exposure": {"executive_epoch_id": document["executive_epoch_id"]},
        "method": deep_thaw(document["independence_treatment"] or {}),
        "sources": [],
        "implementation": {"shared_context_and_mission_ledger": True},
        "environment": {},
        "correlation": {},
    }
    dependency = {
        "kind": "native_context_judgment_dependencies",
        "mission_id": document["mission_id"],
        "executive_epoch_id": document["executive_epoch_id"],
        "judgment_sha256": judgment.digest_sha256,
        "invalidation_dependencies": deep_thaw(document["invalidation_dependencies"]),
    }
    members = (
        ClosureMember(
            "evidence",
            evidence_id,
            evidence_revision,
            evidence_digest,
            references=(
                ClosureReference("blob", "blob", blob.sha256),
                ClosureReference("provenance", "provenance", provenance_id, 1),
                ClosureReference("independence_disclosure", "independence_disclosure", disclosure_id, 1),
                ClosureReference("dependency", "dependency", dependency_id, 1),
            ),
        ),
        ClosureMember("blob", blob.sha256, None, blob.sha256),
        ClosureMember("provenance", provenance_id, 1, _sha256(provenance)),
        ClosureMember("independence_disclosure", disclosure_id, 1, _sha256(independence)),
        ClosureMember("dependency", dependency_id, 1, _sha256(dependency)),
    )
    closure = build_closure_manifest(
        closure_id=f"closure:native-context:{_sha256(suffix)}",
        root=ClosureReference("evidence", "evidence", evidence_id, evidence_revision),
        members=members,
        blobs={blob.sha256: blob},
        cas=cas,
        canonical_pre_state=deep_thaw(canonical_authority),
    )
    return evidence, (blob,), provenance, independence, closure


def commit_native_context_judgment(
    store: Any,
    judgment: NativeContextJudgment,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    lease: Any,
    actor: str,
) -> tuple[Any, PersistedNativeContextJudgment]:
    """Durably append one executive Context judgment through Evidence/CAS."""

    judgment.verify_issued()
    assert_executive_epoch_authority_current(store, cas=cas, authority=authority)
    document = judgment.document
    if (
        document["project_id"] != authority.entry.project_id
        or document["mission_id"] != authority.mission_id
        or document["executive_epoch_id"] != authority.executive_epoch_id
        or document["executive_epoch_authority_sha256"] != authority.authority_sha256
    ):
        raise ValueError("native Context judgment authority binding is stale")
    evidence_id = f"context-judgment:{document['context_id']}"
    from .workspace_store import WorkspaceIntegrityError

    try:
        head = store.read_verified_evidence_revision(cas=cas, evidence_id=evidence_id)
    except WorkspaceIntegrityError as exc:
        if str(exc) != "Evidence head is absent":
            raise
        head = None
    revision = 1 if head is None else head.evidence.revision + 1
    recorded_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    evidence, blobs, provenance, independence, closure = _native_context_judgment_evidence_bundle(
        judgment,
        cas=cas,
        evidence_revision=revision,
        canonical_authority=authority.entry.record.document["store_preconditions"]["canonical_authority"],
        actor=actor,
        recorded_at=recorded_at,
    )
    outcome = store.commit_verified_evidence_revision(
        closure=closure,
        evidence=evidence,
        blobs=blobs,
        provenance=provenance,
        independence=independence,
        expected_head_revision=None if head is None else head.evidence.revision,
        expected_head_payload_digest=None if head is None else head.payload_digest,
        lease=lease,
        command_id=f"record-native-context:{judgment.digest_sha256}",
        actor=actor,
        expected_project_commit=authority.entry.observed_project_commit,
        expected_root_digest=authority.entry.observed_root_digest,
        expected_canonical_authority_digest=authority.entry.canonical_authority_digest,
    )
    return outcome, read_native_context_judgment(store, cas=cas, evidence_id=evidence_id)


def read_native_context_judgment(
    store: Any,
    *,
    cas: EvidenceCAS,
    evidence_id: str,
    revision: int | None = None,
) -> PersistedNativeContextJudgment:
    verified = store.read_verified_evidence_revision(
        cas=cas,
        evidence_id=_require_text(evidence_id, "evidence_id"),
        revision=revision,
    )
    verified.verify_issued()
    if verified.evidence.subtype != NATIVE_CONTEXT_JUDGMENT_EVIDENCE_SUBTYPE:
        raise ValueError("Evidence is not a native Context judgment")
    roles = {role: raw for role, _digest, raw in verified.blob_bytes}
    if set(roles) != {"native_context_judgment"}:
        raise ValueError("native Context judgment has the wrong Blob roles")
    document = loads_strict_json_object(roles["native_context_judgment"])
    judgment = issue_native_context_judgment_document(document)
    if judgment.digest_sha256 != verified.evidence.subject.get("judgment_sha256"):
        raise ValueError("native Context judgment subject binding is stale")
    return PersistedNativeContextJudgment(
        judgment=judgment,
        evidence_id=verified.evidence.evidence_id,
        evidence_revision=verified.evidence.revision,
        evidence_payload_digest=verified.payload_digest,
        is_current_head=verified.is_current_head,
    )


def resolve_native_context_handle_for_checkpoint(
    store: Any,
    *,
    cas: EvidenceCAS,
    mission_id: str,
    source: ContextSourceSnapshot,
    handle: str | Mapping[str, Any],
) -> Mapping[str, Any]:
    """Resolve one exact panorama handle into the continuity owner shape."""

    if type(source) is not ContextSourceSnapshot:
        raise TypeError("checkpoint handle resolution requires exact source snapshot")
    source.verify_issued()
    result = issue_context_catalog(source)
    if not result.ok or result.value is None:
        assert result.failure is not None
        raise ValueError(result.failure.message)
    _entries, index = _catalog_entry_index(result.value)
    reference = _native_reference(handle)
    key = context_reference_key(reference)
    if key not in index:
        if reference["kind"] != "evidence":
            raise ValueError("native Context handle is absent or stale in its owner source")
        verified = store.read_verified_evidence_revision(
            cas=cas,
            evidence_id=str(reference["identity"]),
            revision=int(reference["revision"]),
        )
        if verified.payload_digest != reference["payload_sha256"]:
            raise ValueError("native Evidence handle differs from exact Store/CAS state")
        # Context source snapshots are immutable orientation views.  Semantic
        # work may capture or interpret Evidence after that view was issued;
        # checkpoint resolution therefore reopens the exact durable Evidence
        # handle rather than forcing it to have existed in the earlier view.
        return prepare_checkpoint_reference(
            store,
            cas=cas,
            mission_id=_require_text(mission_id, "mission_id"),
            kind="evidence",
            identity=str(reference["identity"]),
            revision=int(reference["revision"]),
        )
    catalog_kind, identity, revision, _payload_sha256 = key
    checkpoint_kind = {
        "mission": "mission",
        "strategy": "strategy",
        "branch": "branch",
        "candidate": "candidate",
        "evidence": "evidence",
    }.get(catalog_kind)
    if checkpoint_kind is None:
        raise ValueError(
            f"native Context handle kind {catalog_kind!r} has no durable checkpoint owner"
        )
    return prepare_checkpoint_reference(
        store,
        cas=cas,
        mission_id=_require_text(mission_id, "mission_id"),
        kind=checkpoint_kind,
        identity=identity,
        revision=revision,
    )


def _selection_rows(
    items: Sequence[Mapping[str, Any]],
    *,
    location: str,
) -> tuple[list[Mapping[str, Any]], list[tuple[str, str, int, str]]]:
    if isinstance(items, (str, bytes, bytearray)) or not isinstance(items, Sequence):
        raise TypeError(f"{location} must be a sequence")
    rows: list[Mapping[str, Any]] = []
    keys: list[tuple[str, str, int, str]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping) or set(item) != {"reference", "reason"}:
            raise ValueError(f"{location}[{index}] has the wrong closed shape")
        reason = _require_text(item["reason"], f"{location}[{index}].reason")
        key = context_reference_key(item["reference"])
        rows.append({"reference": deep_thaw(item["reference"]), "reason": reason})
        keys.append(key)
    if len(keys) != len(set(keys)):
        raise ValueError(f"{location} contains duplicate references")
    if keys != sorted(keys):
        raise ValueError(f"{location} must use canonical reference order")
    return rows, keys


def _catalog_entry_index(
    catalog: ContextCatalog,
) -> tuple[list[Mapping[str, Any]], dict[tuple[str, str, int, str], Mapping[str, Any]]]:
    entries = list(catalog.document["entries"])
    index: dict[tuple[str, str, int, str], Mapping[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != {
            "reference",
            "record_family",
            "requirement_kind",
            "record",
        }:
            raise ValueError("catalog entry has the wrong neutral closed shape")
        key = context_reference_key(entry["reference"])
        if key in index:
            raise ValueError("catalog contains duplicate complete reference keys")
        expected_payload_sha256 = (
            entry["record"].get("payload_sha256")
            if entry["record_family"] == "evidence_material"
            else _sha256(entry["record"])
        )
        if expected_payload_sha256 != entry["reference"]["payload_sha256"]:
            raise ValueError("catalog record payload digest is stale")
        requirement = entry["requirement_kind"]
        if requirement is not None:
            _require_text(requirement, "requirement_kind")
        index[key] = entry
    if list(index) != sorted(index):
        raise ValueError("catalog entries are not in canonical reference order")
    return entries, index


def _required_selection_keys(
    entries: Sequence[Mapping[str, Any]],
    assignment: ContextAssignment,
) -> set[tuple[str, str, int, str]]:
    required = {
        context_reference_key(entry["reference"])
        for entry in entries
        if entry["requirement_kind"] is not None
    }
    for input_reference in assignment.document["input_references"]:
        matches = [
            entry
            for entry in entries
            if _input_reference_matches_entry(input_reference, entry)
        ]
        if len(matches) != 1:
            raise ValueError("Session input does not resolve to one catalog reference")
        required.add(context_reference_key(matches[0]["reference"]))
    resolution = assignment.document["resolution_requirement_ref"]
    if resolution is not None:
        matches = [
            entry
            for entry in entries
            if _resolution_requirement_matches_entry(resolution, entry)
        ]
        if len(matches) != 1:
            raise ValueError("resolution requirement does not resolve exactly once")
        required.add(context_reference_key(matches[0]["reference"]))
    return required


def _assert_current_executive_binding(
    store: Any,
    cas: Any,
    authority: ExecutiveEpochAuthority,
    assignment: ContextAssignment,
) -> Any:
    if type(authority) is not ExecutiveEpochAuthority:
        raise TypeError("Context authorship requires exact ExecutiveEpochAuthority")
    authority.verify_issued()
    snapshot = assert_executive_epoch_authority_current(
        store,
        cas=cas,
        authority=authority,
    )
    mission_matches = [
        item
        for item in snapshot.mission_bundle.document["missions"]
        if item["mission_id"] == assignment.document["mission_id"]
    ]
    if (
        authority.mission_id != assignment.document["mission_id"]
        or authority.mission_revision != assignment.document["mission_revision"]
        or authority.mission_bundle_sha256
        != assignment.document["mission_bundle_sha256"]
        or snapshot.project_id != assignment.document["project_id"]
        or snapshot.mission_bundle.digest_sha256
        != assignment.document["mission_bundle_sha256"]
        or len(mission_matches) != 1
        or mission_matches[0]["revision"] != assignment.document["mission_revision"]
    ):
        raise ValueError("Executive Epoch authority belongs to another Context assignment")
    if assignment.document["assignment_kind"] == "native_delegation" and (
        assignment.document["executive_epoch_id"] != authority.executive_epoch_id
        or assignment.document["executive_epoch_authority_sha256"]
        != authority.authority_sha256
    ):
        raise ValueError("native Context assignment belongs to another Executive Epoch")
    return snapshot


def issue_context_selection(
    catalog: ContextCatalog,
    assignment: ContextAssignment,
    policy: ContextSelectionValidationPolicy,
    authority: ExecutiveEpochAuthority,
    *,
    store: Any,
    cas: Any,
    inclusions: Sequence[Mapping[str, Any]],
    omissions: Sequence[Mapping[str, Any]],
    authored_at: str,
) -> OperationResult[ContextSelection]:
    """Validate and seal, without changing, one Codex-authored partition."""

    try:
        if type(catalog) is not ContextCatalog:
            raise TypeError("selection requires an exact ContextCatalog")
        if type(assignment) is not ContextAssignment:
            raise TypeError("selection requires an exact ContextAssignment")
        if type(policy) is not ContextSelectionValidationPolicy:
            raise TypeError("selection requires an exact validation policy")
        catalog.verify_issued()
        assignment.verify_issued()
        policy.verify_issued()
        _assert_current_executive_binding(store, cas, authority, assignment)
        source = catalog.document["source_bindings"]
        if (
            source["assignment_sha256"] != assignment.digest_sha256
            or source["mission_bundle_sha256"]
            != assignment.document["mission_bundle_sha256"]
            or policy.document["owner_snapshot_sha256"]
            != source["owner_snapshot_sha256"]
            or policy.document["execution_policy_sha256"]
            != assignment.execution_policy.digest_sha256
        ):
            raise ValueError("catalog, assignment, and validation policy do not agree")
        entries, entry_index = _catalog_entry_index(catalog)
        included_rows, included_keys = _selection_rows(
            inclusions, location="inclusions"
        )
        omitted_rows, omitted_keys = _selection_rows(omissions, location="omissions")
        included_set = set(included_keys)
        omitted_set = set(omitted_keys)
        catalog_set = set(entry_index)
        if included_set & omitted_set:
            raise ValueError("one catalog reference is both included and omitted")
        if included_set | omitted_set != catalog_set:
            missing = catalog_set - included_set - omitted_set
            unknown = included_set | omitted_set - catalog_set
            raise ValueError(
                "authored partition must cover the catalog exactly once "
                f"(missing={len(missing)}, unknown={len(unknown)})"
            )
        required = _required_selection_keys(entries, assignment)
        if not required.issubset(included_set):
            raise ValueError("authored selection omits a universal control or dependency")
        if (
            "max_selected_references" in policy.document
            and len(included_rows)
            > int(policy.document["max_selected_references"])
        ):
            return _failure(
                "context_budget_exceeded",
                "context_policy.max_selected_references",
                "authored inclusions exceed the reference budget; nothing was ranked or trimmed",
            )
        document = {
            "schema_version": CONTEXT_SELECTION_SCHEMA_VERSION,
            "kind": "research_context_selection",
            "catalog_sha256": catalog.digest_sha256,
            "assignment_sha256": assignment.digest_sha256,
            "executive_epoch_id": authority.executive_epoch_id,
            "executive_epoch_authority_sha256": authority.authority_sha256,
            "inclusions": included_rows,
            "omissions": omitted_rows,
            "authored_at": _require_text(authored_at, "authored_at"),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        return OperationResult(
            value=_issue_selection(document, authority),
            metrics={
                "catalog_count": len(entries),
                "included_count": len(included_rows),
                "omitted_count": len(omitted_rows),
                "required_control_count": len(required),
            },
        )
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        return _failure("context_selection_invalid", "context_selection", str(exc))


def _attachment_inventory(
    entries: Sequence[Mapping[str, Any]],
    included_keys: set[tuple[str, str, int, str]],
) -> dict[str, tuple[int, str, str | None]]:
    inventory: dict[str, tuple[int, str, str | None]] = {}
    for entry in entries:
        if (
            entry["reference"]["kind"] != "evidence"
            or context_reference_key(entry["reference"]) not in included_keys
        ):
            continue
        for blob in entry["record"]["blobs"]:
            if blob["attachment"] is None:
                continue
            digest = str(blob["sha256"])
            metadata = (
                int(blob["byte_length"]),
                str(blob["media_type"]),
                str(blob["encoding"]) if blob["encoding"] is not None else None,
            )
            previous = inventory.get(digest)
            if previous is not None and previous != metadata:
                raise ValueError("one attachment digest has conflicting exact metadata")
            inventory[digest] = metadata
    return inventory


def compose_authored_context(
    catalog: ContextCatalog,
    assignment: ContextAssignment,
    policy: ContextSelectionValidationPolicy,
    semantic_contract: SemanticOutputContract,
    selection: ContextSelection,
    *,
    store: Any,
    cas: Any,
    context_id: str,
    revision: int = 1,
    repo_root: Any = None,
) -> OperationResult[ComposedContext]:
    """Render one exact Codex-authored partition into a durable manifest."""

    try:
        if type(catalog) is not ContextCatalog:
            raise TypeError("composition requires an exact ContextCatalog")
        if type(assignment) is not ContextAssignment:
            raise TypeError("composition requires an exact ContextAssignment")
        if type(policy) is not ContextSelectionValidationPolicy:
            raise TypeError("composition requires an exact validation policy")
        if type(semantic_contract) is not SemanticOutputContract:
            raise TypeError("composition requires an exact semantic output contract")
        if type(selection) is not ContextSelection:
            raise TypeError("composition requires an exact ContextSelection")
        catalog.verify_issued()
        assignment.verify_issued()
        policy.verify_issued()
        selection.verify_issued()
        _assert_current_executive_binding(
            store, cas, selection.authority, assignment
        )
        _require_text(context_id, "context_id")
        _require_positive_int(revision, "revision")
        source = catalog.document["source_bindings"]
        if (
            selection.document["catalog_sha256"] != catalog.digest_sha256
            or selection.document["assignment_sha256"] != assignment.digest_sha256
            or source["assignment_sha256"] != assignment.digest_sha256
            or source["mission_bundle_sha256"]
            != assignment.document["mission_bundle_sha256"]
            or source["semantic_contract_sha256"] != semantic_contract.schema_sha256
            or assignment.document["semantic_contract_sha256"]
            != semantic_contract.schema_sha256
            or source["execution_policy_sha256"]
            != assignment.execution_policy.digest_sha256
            or policy.document["execution_policy_sha256"]
            != assignment.execution_policy.digest_sha256
            or policy.document["owner_snapshot_sha256"]
            != source["owner_snapshot_sha256"]
            or bool(source["source_live_eligible"])
            != (policy.document["source_kind"] == "workspace_store_effective")
        ):
            raise ValueError("Context owners do not share one exact identity")
        entries, entry_index = _catalog_entry_index(catalog)
        inclusions, included_keys = _selection_rows(
            selection.document["inclusions"], location="inclusions"
        )
        omissions, omitted_keys = _selection_rows(
            selection.document["omissions"], location="omissions"
        )
        included_set = set(included_keys)
        if (
            included_set & set(omitted_keys)
            or included_set | set(omitted_keys) != set(entry_index)
        ):
            raise ValueError("sealed authored partition no longer covers the catalog")
        required_keys = _required_selection_keys(entries, assignment)
        if not required_keys.issubset(included_set):
            raise ValueError("sealed authored partition omits a required control")
        if (
            "max_selected_references" in policy.document
            and len(inclusions)
            > int(policy.document["max_selected_references"])
        ):
            return _failure(
                "context_budget_exceeded",
                "context_policy.max_selected_references",
                "authored inclusions exceed the reference budget; nothing was ranked or trimmed",
            )
        attachments = _attachment_inventory(entries, included_set)
        attachment_count = len(attachments)
        attachment_bytes = sum(value[0] for value in attachments.values())
        if (
            "max_attachment_count" in policy.document
            and attachment_count > int(policy.document["max_attachment_count"])
        ):
            return _failure(
                "context_budget_exceeded",
                "context_policy.max_attachment_count",
                "selected attachments exceed the count budget; nothing was omitted",
            )
        if (
            "max_attachment_bytes" in policy.document
            and attachment_bytes > int(policy.document["max_attachment_bytes"])
        ):
            return _failure(
                "context_budget_exceeded",
                "context_policy.max_attachment_bytes",
                "selected attachments exceed the byte budget; nothing was truncated",
            )
        universe = [deep_thaw(entry["reference"]) for entry in entries]
        required_controls = [
            deep_thaw(entry_index[key]["reference"]) for key in sorted(required_keys)
        ]
        partition_attestation = _sha256(
            {
                "catalog_sha256": catalog.digest_sha256,
                "catalog_universe": universe,
                "authored_selection_sha256": selection.digest_sha256,
                "inclusions": inclusions,
                "omissions": omissions,
            }
        )
        manifest_document = {
            "schema_version": 1,
            "kind": "research_context_manifest",
            "contract_schema_sha256": "0" * 64,
            "context_id": context_id,
            "revision": revision,
            "profile": "executive_authored_complete_partition",
            "source_sha256": catalog.document["source_sha256"],
            "catalog_sha256": catalog.digest_sha256,
            "assignment_sha256": assignment.digest_sha256,
            "selection_policy_sha256": policy.digest_sha256,
            "authored_selection_sha256": selection.digest_sha256,
            "selection_authored_at": selection.document["authored_at"],
            "executive_epoch_id": selection.authority.executive_epoch_id,
            "executive_epoch_authority_sha256": (
                selection.authority.authority_sha256
            ),
            "execution_policy_sha256": assignment.execution_policy.digest_sha256,
            "semantic_contract_sha256": semantic_contract.schema_sha256,
            "canonical_baseline_sha256": source["canonical_baseline_sha256"],
            "projection_bundle_sha256": source["projection_bundle_sha256"],
            "mission_bundle_sha256": source["mission_bundle_sha256"],
            "project_id": assignment.document["project_id"],
            "mission_id": assignment.document["mission_id"],
            "mission_revision": assignment.document["mission_revision"],
            "assignment_kind": assignment.document["assignment_kind"],
            "assignment_id": assignment.document["assignment_id"],
            "assignment_revision": assignment.document["assignment_revision"],
            "assignment_function": assignment.document["assignment_function"],
            "session_id": assignment.document["session_id"],
            "session_revision": assignment.document["session_revision"],
            "topology": assignment.document["topology"],
            "session_function": assignment.document["session_function"],
            "role": assignment.document["role"],
            "exact_question": assignment.document["exact_question"],
            "input_references": deep_thaw(assignment.document["input_references"]),
            "resolution_requirement_ref": deep_thaw(
                assignment.document["resolution_requirement_ref"]
            ),
            "policy_exclusions_present": bool(source["policy_exclusions_present"]),
            "inclusions": inclusions,
            "omissions": omissions,
            "catalog_universe": universe,
            "required_control_references": required_controls,
            "catalog_partition_attestation": partition_attestation,
            "retrieval_permissions": [],
            "expansion_history": [],
            "permitted_heuristics": [],
            "prohibited_circular_inputs": list(
                next(
                    entry["record"]["prohibited_inputs"]
                    for entry in entries
                    if entry["reference"]["kind"] == "canonical_status_model"
                )
            ),
            "trust_authority": {
                "canonical_references": "canonical_only",
                "workspace_references": "non_authoritative",
                "heuristics": "explicit_only",
            },
            "write_authority": "none",
            "invalidation_conditions": [
                {"kind": kind, "expected_sha256": digest, "reason": reason}
                for kind, digest, reason in (
                    (
                        "canonical_baseline_changed",
                        source["canonical_baseline_sha256"],
                        "canonical mathematics is part of Context identity",
                    ),
                    (
                        "projection_bundle_changed",
                        source["projection_bundle_sha256"],
                        "derived canonical navigation is part of Context identity",
                    ),
                    (
                        "mission_bundle_changed",
                        source["mission_bundle_sha256"],
                        "Mission topology is part of Context identity",
                    ),
                    (
                        "catalog_changed",
                        catalog.digest_sha256,
                        "the enumerated catalog is immutable",
                    ),
                    (
                        "assignment_changed",
                        assignment.digest_sha256,
                        "the exact Session assignment is immutable",
                    ),
                    (
                        "selection_policy_changed",
                        policy.digest_sha256,
                        "universal controls and budgets are immutable",
                    ),
                    (
                        "authored_selection_changed",
                        selection.digest_sha256,
                        "the Codex-authored partition is immutable",
                    ),
                    (
                        "executive_epoch_authority_changed",
                        selection.authority.authority_sha256,
                        "Context authorship belongs to one exact Executive Epoch",
                    ),
                    (
                        "execution_policy_changed",
                        assignment.execution_policy.digest_sha256,
                        "provider and information eligibility are immutable",
                    ),
                    (
                        "semantic_contract_changed",
                        semantic_contract.schema_sha256,
                        "the output schema is part of Session identity",
                    ),
                )
            ],
            "budgets": (
                {
                    "max_utf8_bytes": policy.document["max_utf8_bytes"],
                    "max_selected_references": policy.document[
                        "max_selected_references"
                    ],
                    "max_attachment_count": policy.document[
                        "max_attachment_count"
                    ],
                    "max_attachment_bytes": policy.document[
                        "max_attachment_bytes"
                    ],
                }
                if "max_utf8_bytes" in policy.document
                else {}
            ),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        issued = issue_context_manifest(manifest_document, repo_root=repo_root)
        if not issued.ok or issued.value is None:
            return issued
        composed = _issue_composed(
            catalog, assignment, policy, selection, issued.value
        )
        return OperationResult(
            value=composed,
            metrics={
                "catalog_count": len(entries),
                "included_count": len(inclusions),
                "omitted_count": len(omissions),
                "required_control_count": len(required_controls),
            },
        )
    except (KeyError, RuntimeError, StopIteration, TypeError, ValueError) as exc:
        return _failure("context_composition_invalid", "context_composition", str(exc))


def rebind_composed_context(
    catalog: ContextCatalog,
    assignment: ContextAssignment,
    policy: ContextSelectionValidationPolicy,
    semantic_contract: SemanticOutputContract,
    selection: ContextSelection,
    persisted_manifest: Mapping[str, Any],
    *,
    store: Any,
    cas: Any,
    repo_root: Any = None,
) -> OperationResult[ComposedContext]:
    """Rebind exact authored bytes without recreating a Context decision."""

    try:
        context_id = str(persisted_manifest["context_id"])
        revision = int(persisted_manifest["revision"])
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("context_rebind_invalid", "persisted_manifest", str(exc))
    rebuilt = compose_authored_context(
        catalog,
        assignment,
        policy,
        semantic_contract,
        selection,
        store=store,
        cas=cas,
        context_id=context_id,
        revision=revision,
        repo_root=repo_root,
    )
    if not rebuilt.ok or rebuilt.value is None:
        return rebuilt
    if canonical_json_bytes(rebuilt.value.manifest.document) != canonical_json_bytes(
        persisted_manifest
    ):
        return _failure(
            "context_rebind_mismatch",
            "persisted_manifest",
            "persisted Context does not equal the exact authored-selection binding",
        )
    return rebuilt


def _authored_context_evidence_bundle(
    composed: ComposedContext,
    *,
    cas: EvidenceCAS,
    actor: str,
    recorded_at: str,
) -> tuple[
    EvidenceItemRevision,
    tuple[BlobRecord, ...],
    Mapping[str, Any],
    Mapping[str, Any],
    Any,
]:
    composed.verify_issued()
    assignment = composed.assignment
    selection = composed.selection
    manifest = composed.manifest
    selection_bytes = canonical_json_bytes(selection.document)
    manifest_bytes = canonical_json_bytes(manifest.document)
    installed_selection = cas.ingest_bytes(
        selection_bytes,
        original_name=f"{assignment.document['assignment_id']}.selection.json",
        media_type="application/json",
        encoding="utf-8",
    )
    installed_manifest = cas.ingest_bytes(
        manifest_bytes,
        original_name=f"{assignment.document['assignment_id']}.context-manifest.json",
        media_type="application/json",
        encoding="utf-8",
    )
    blobs = tuple(
        replace(
            installed.record,
            availability_state="verified_available",
            first_verified_at=_require_text(recorded_at, "recorded_at"),
            last_verified_at=recorded_at,
        )
        for installed in (installed_selection, installed_manifest)
    )
    evidence_id = f"context-evidence:{assignment.document['assignment_id']}"
    evidence = EvidenceItemRevision(
        evidence_id=evidence_id,
        revision=1,
        subtype=AUTHORED_CONTEXT_EVIDENCE_SUBTYPE,
        subject={
            "project_id": str(assignment.document["project_id"]),
            "mission_id": str(assignment.document["mission_id"]),
            "assignment_kind": str(assignment.document["assignment_kind"]),
            "assignment_id": str(assignment.document["assignment_id"]),
            "assignment_revision": str(assignment.document["assignment_revision"]),
            "executive_epoch_id": selection.authority.executive_epoch_id,
            "executive_epoch_authority_sha256": selection.authority.authority_sha256,
            "context_selection_sha256": selection.digest_sha256,
            "context_manifest_sha256": manifest.digest_sha256,
        },
        exact_scope="one executive-authored noncanonical Context assignment",
        rigor="exact_authored_context_identity",
        limitations=("records exposure Context, not mathematical correctness",),
        non_inferences=(
            "does not establish RH, create a Session or Attempt, or authorize canonical effects",
        ),
        security_classification="internal",
        retention="retain_mission_context",
        blob_roles=(
            ("context_selection", blobs[0].sha256),
            ("context_manifest", blobs[1].sha256),
        ),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(evidence.to_payload())
    suffix = f"{assignment.document['assignment_id']}:{manifest.digest_sha256}"
    provenance_id = f"provenance:authored-context:{_sha256(suffix)[:32]}"
    disclosure_id = f"independence:authored-context:{_sha256('i:' + suffix)[:32]}"
    dependency = {
        "kind": "authored_context_owners",
        "project_id": assignment.document["project_id"],
        "mission_id": assignment.document["mission_id"],
        "assignment_kind": assignment.document["assignment_kind"],
        "assignment_id": assignment.document["assignment_id"],
        "assignment_revision": assignment.document["assignment_revision"],
        "assignment_sha256": assignment.digest_sha256,
        "executive_epoch_id": selection.authority.executive_epoch_id,
        "context_selection_sha256": selection.digest_sha256,
        "context_manifest_sha256": manifest.digest_sha256,
        "executive_epoch_authority_sha256": selection.authority.authority_sha256,
    }
    dependency_digest = _sha256(dependency)
    dependency_id = f"dependency:authored-context:{dependency_digest}"
    provenance = {
        "provenance_id": provenance_id,
        "evidence_id": evidence_id,
        "evidence_revision": 1,
        "origin": {"source": "coordinating_codex_executive"},
        "activity": {"kind": "author_context_selection"},
        "agent": {"id": _require_text(actor, "actor")},
        "tool": {"id": "context-catalog"},
        "input": {
            "assignment_sha256": assignment.digest_sha256,
            "catalog_sha256": composed.catalog.digest_sha256,
        },
        "transformation": {"kind": "canonical_json_bytes"},
        "custody": {"state": "store_cas_verified"},
    }
    independence = {
        "disclosure_id": disclosure_id,
        "evidence_id": evidence_id,
        "evidence_revision": 1,
        "model": {"role": "coordinating_codex"},
        "exposure": {"executive_epoch_id": selection.authority.executive_epoch_id},
        "method": {"kind": "executive_authored_context"},
        "sources": [],
        "implementation": {"shared_context_and_mission_ledger": True},
        "environment": {"host": "workstation"},
        "correlation": {"independent_review": False},
    }
    members = (
        ClosureMember(
            "evidence",
            evidence_id,
            1,
            evidence_digest,
            references=(
                ClosureReference("blob", "blob", blobs[0].sha256),
                ClosureReference("blob", "blob", blobs[1].sha256),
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
        ClosureMember("blob", blobs[0].sha256, None, blobs[0].sha256),
        ClosureMember("blob", blobs[1].sha256, None, blobs[1].sha256),
        ClosureMember("provenance", provenance_id, 1, _sha256(provenance)),
        ClosureMember(
            "independence_disclosure",
            disclosure_id,
            1,
            _sha256(independence),
        ),
        ClosureMember("dependency", dependency_id, 1, dependency_digest),
    )
    closure = build_closure_manifest(
        closure_id=f"closure:authored-context:{_sha256(suffix)[:32]}",
        root=ClosureReference("evidence", "evidence", evidence_id, 1),
        members=members,
        blobs={record.sha256: record for record in blobs},
        cas=cas,
        canonical_pre_state=selection.authority.entry.record.document[
            "store_preconditions"
        ]["canonical_authority"],
    )
    return evidence, blobs, provenance, independence, closure


def commit_authored_context_evidence(
    store: Any,
    composed: ComposedContext,
    *,
    cas: EvidenceCAS,
    lease: Any,
    command_id: str,
    actor: str,
    recorded_at: str,
) -> tuple[Any, PersistedAuthoredContext]:
    """Persist exact authored Context bytes through the existing Evidence owner."""

    if type(composed) is not ComposedContext:
        raise TypeError("Context persistence requires exact ComposedContext")
    composed.verify_issued()
    _assert_current_executive_binding(
        store,
        cas,
        composed.selection.authority,
        composed.assignment,
    )
    metadata = store.read_metadata()
    evidence, blobs, provenance, independence, closure = (
        _authored_context_evidence_bundle(
            composed,
            cas=cas,
            actor=actor,
            recorded_at=recorded_at,
        )
    )
    outcome = store.commit_authored_context_evidence_revision(
        closure=closure,
        record=composed,
        evidence=evidence,
        blobs=blobs,
        provenance=provenance,
        independence=independence,
        expected_head_revision=None,
        expected_head_payload_digest=None,
        lease=lease,
        command_id=command_id,
        actor=actor,
        expected_project_commit=int(metadata["current_project_commit"]),
        expected_root_digest=str(metadata["current_root_digest"]),
        expected_canonical_authority_digest=str(
            metadata["canonical_authority_digest"]
        ),
    )
    verified = store.read_verified_evidence_revision(
        cas=cas,
        evidence_id=evidence.evidence_id,
        revision=evidence.revision,
    )
    persisted = _persisted_context_from_verified(
        composed.assignment,
        composed.selection,
        verified,
        repo_root=None,
    )
    # Independently exercise the restart-safe read path now, while the
    # original issuer-owned objects are still available for exact comparison.
    reference = read_authored_context_evidence(
        store,
        cas=cas,
        evidence_id=evidence.evidence_id,
    )
    if (
        reference.assignment_sha256 != composed.assignment.digest_sha256
        or reference.context_selection_sha256 != composed.selection.digest_sha256
        or reference.context_manifest_sha256 != composed.manifest.digest_sha256
        or reference.selection_bytes != persisted.selection_bytes
        or reference.manifest_bytes != persisted.manifest_bytes
    ):
        raise ValueError("fresh-process authored Context reference differs after commit")
    return outcome, persisted


def _persisted_context_from_verified(
    assignment: ContextAssignment,
    selection: ContextSelection,
    verified: Any,
    *,
    repo_root: Any = None,
) -> PersistedAuthoredContext:
    verified.verify_issued()
    evidence = verified.evidence
    if evidence.subtype != AUTHORED_CONTEXT_EVIDENCE_SUBTYPE:
        raise ValueError("verified Evidence is not authored Context")
    role_bytes = {role: raw for role, _digest_value, raw in verified.blob_bytes}
    if set(role_bytes) != {"context_selection", "context_manifest"}:
        raise ValueError("authored Context Evidence has the wrong exact Blob roles")
    if role_bytes["context_selection"] != canonical_json_bytes(selection.document):
        raise ValueError("persisted Context selection differs from the issued selection")
    reopened = validate_context_manifest_document(
        loads_strict_json_object(role_bytes["context_manifest"]),
        repo_root=repo_root,
    )
    if not reopened.ok or reopened.value is None:
        raise ValueError("persisted Context manifest cannot be revalidated")
    material = deep_thaw(reopened.value)
    manifest = ContextManifest(
        document=material,
        digest_sha256=_sha256(material),
    )
    subject = evidence.subject
    expected_subject = {
        "project_id": str(assignment.document["project_id"]),
        "mission_id": str(assignment.document["mission_id"]),
        "assignment_kind": str(assignment.document["assignment_kind"]),
        "assignment_id": str(assignment.document["assignment_id"]),
        "assignment_revision": str(assignment.document["assignment_revision"]),
        "executive_epoch_id": selection.authority.executive_epoch_id,
        "executive_epoch_authority_sha256": selection.authority.authority_sha256,
        "context_selection_sha256": selection.digest_sha256,
        "context_manifest_sha256": manifest.digest_sha256,
    }
    if deep_thaw(subject) != expected_subject:
        raise ValueError("authored Context Evidence subject binding is stale")
    return _issue_persisted_context(
        assignment,
        selection,
        manifest,
        evidence_id=evidence.evidence_id,
        evidence_revision=evidence.revision,
        evidence_payload_digest=verified.payload_digest,
        selection_bytes=role_bytes["context_selection"],
        manifest_bytes=role_bytes["context_manifest"],
        is_current_head=verified.is_current_head,
    )


def read_authored_context_evidence(
    store: Any,
    *,
    cas: EvidenceCAS,
    evidence_id: str | None = None,
    assignment_id: str | None = None,
) -> PersistedAuthoredContextReference:
    """Fresh-process readback requiring no recreated semantic decision.

    Exact persisted selection and manifest JSON are treated as historical
    bytes, not reissued as live ``ContextSelection`` or ``ContextAssignment``
    authority.
    """

    if (evidence_id is None) == (assignment_id is None):
        raise ValueError("supply exactly one authored Context Evidence or assignment ID")
    selected_evidence_id = (
        _require_text(evidence_id, "evidence_id")
        if evidence_id is not None
        else f"context-evidence:{_require_text(assignment_id, 'assignment_id')}"
    )
    verified = store.read_verified_evidence_revision(
        cas=cas,
        evidence_id=selected_evidence_id,
    )
    verified.verify_issued()
    evidence = verified.evidence
    if evidence.subtype != AUTHORED_CONTEXT_EVIDENCE_SUBTYPE:
        raise ValueError("verified Evidence is not authored Context")
    role_bytes = {role: raw for role, _digest_value, raw in verified.blob_bytes}
    if set(role_bytes) != {"context_selection", "context_manifest"}:
        raise ValueError("authored Context Evidence has the wrong exact Blob roles")
    selection_document = loads_strict_json_object(role_bytes["context_selection"])
    expected_selection_keys = {
        "schema_version",
        "kind",
        "catalog_sha256",
        "assignment_sha256",
        "executive_epoch_id",
        "executive_epoch_authority_sha256",
        "inclusions",
        "omissions",
        "authored_at",
        "canonical_effect",
        "mathematical_effect",
    }
    if (
        set(selection_document) != expected_selection_keys
        or selection_document["schema_version"] != CONTEXT_SELECTION_SCHEMA_VERSION
        or selection_document["kind"] != "research_context_selection"
        or selection_document["canonical_effect"] != "none"
        or selection_document["mathematical_effect"] != "none"
    ):
        raise ValueError("persisted Context selection has the wrong closed shape")
    _selection_rows(selection_document["inclusions"], location="inclusions")
    _selection_rows(selection_document["omissions"], location="omissions")
    selection_sha256 = _sha256(selection_document)
    manifest_result = validate_context_manifest_document(
        loads_strict_json_object(role_bytes["context_manifest"]),
        repo_root=None,
    )
    if not manifest_result.ok or manifest_result.value is None:
        raise ValueError("persisted Context manifest cannot be revalidated")
    manifest = manifest_result.value
    manifest_sha256 = _sha256(manifest)
    if (
        manifest["assignment_sha256"] != selection_document["assignment_sha256"]
        or manifest["authored_selection_sha256"] != selection_sha256
        or manifest["executive_epoch_id"]
        != selection_document["executive_epoch_id"]
        or manifest["executive_epoch_authority_sha256"]
        != selection_document["executive_epoch_authority_sha256"]
    ):
        raise ValueError("persisted Context selection and manifest bindings differ")
    subject = deep_thaw(evidence.subject)
    expected_subject = {
        "project_id": str(manifest["project_id"]),
        "mission_id": str(manifest["mission_id"]),
        "assignment_kind": str(manifest["assignment_kind"]),
        "assignment_id": str(manifest["assignment_id"]),
        "assignment_revision": str(manifest["assignment_revision"]),
        "executive_epoch_id": str(manifest["executive_epoch_id"]),
        "executive_epoch_authority_sha256": str(
            manifest["executive_epoch_authority_sha256"]
        ),
        "context_selection_sha256": selection_sha256,
        "context_manifest_sha256": manifest_sha256,
    }
    if subject != expected_subject:
        raise ValueError("authored Context Evidence subject binding is stale")
    if assignment_id is not None and subject["assignment_id"] != assignment_id:
        raise ValueError("authored Context Evidence belongs to another assignment")
    if len(verified.provenance) != 1:
        raise ValueError("authored Context requires exactly one provenance event")
    provenance = verified.provenance[0]
    if (
        provenance["origin"] != {"source": "coordinating_codex_executive"}
        or provenance["activity"] != {"kind": "author_context_selection"}
        or provenance["input"].get("assignment_sha256")
        != manifest["assignment_sha256"]
    ):
        raise ValueError("authored Context provenance binding is stale")
    dependency_members = [
        member
        for member in verified.closure.manifest.members
        if member.kind == "dependency"
    ]
    if len(dependency_members) != 1:
        raise ValueError("authored Context closure requires one owner dependency")
    dependency = {
        "kind": "authored_context_owners",
        "project_id": manifest["project_id"],
        "mission_id": manifest["mission_id"],
        "assignment_kind": manifest["assignment_kind"],
        "assignment_id": manifest["assignment_id"],
        "assignment_revision": manifest["assignment_revision"],
        "assignment_sha256": manifest["assignment_sha256"],
        "executive_epoch_id": manifest["executive_epoch_id"],
        "context_selection_sha256": selection_sha256,
        "context_manifest_sha256": manifest_sha256,
        "executive_epoch_authority_sha256": manifest[
            "executive_epoch_authority_sha256"
        ],
    }
    if dependency_members[0].payload_sha256 != _sha256(dependency):
        raise ValueError("authored Context dependency binding is stale")
    return _issue_persisted_context_reference(
        {
            "project_id": manifest["project_id"],
            "mission_id": manifest["mission_id"],
            "assignment_kind": manifest["assignment_kind"],
            "assignment_id": manifest["assignment_id"],
            "assignment_revision": manifest["assignment_revision"],
            "assignment_sha256": manifest["assignment_sha256"],
            "executive_epoch_id": manifest["executive_epoch_id"],
            "executive_epoch_authority_sha256": manifest[
                "executive_epoch_authority_sha256"
            ],
            "context_selection_sha256": selection_sha256,
            "context_manifest_sha256": manifest_sha256,
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "evidence_payload_digest": verified.payload_digest,
            "is_current_head": verified.is_current_head,
        },
        selection_bytes=role_bytes["context_selection"],
        manifest_bytes=role_bytes["context_manifest"],
    )


__all__ = [
    "AUTHORED_CONTEXT_EVIDENCE_SUBTYPE",
    "NATIVE_CONTEXT_JUDGMENT_EVIDENCE_SUBTYPE",
    "CONTEXT_ASSIGNMENT_CONTRACT_VERSION",
    "CONTEXT_CATALOG_CONTRACT_VERSION",
    "CONTEXT_REVISION_SCHEMA_VERSION",
    "CONTEXT_SELECTION_POLICY_VERSION",
    "CONTEXT_SELECTION_SCHEMA_VERSION",
    "EXECUTIVE_AUTHORED_PARTITION_POLICY_NAME",
    "ComposedContext",
    "ContextAssignment",
    "ContextCatalog",
    "ContextEvidenceMaterial",
    "ContextExecutionPolicy",
    "ContextRevisionRecord",
    "PersistedContextRevision",
    "NativeContextJudgment",
    "NativeContextPanorama",
    "NativeContextRetrieval",
    "NativeContextStaleness",
    "PersistedNativeContextJudgment",
    "ContextSelection",
    "ContextSelectionValidationPolicy",
    "ContextSourceSnapshot",
    "PersistedAuthoredContext",
    "PersistedAuthoredContextReference",
    "commit_authored_context_evidence",
    "commit_context_revision",
    "commit_native_context_judgment",
    "assess_native_context_staleness",
    "compose_authored_context",
    "context_attachment_logical_name",
    "context_reference_key",
    "issue_context_assignment",
    "issue_context_catalog",
    "issue_context_revision",
    "issue_native_context_judgment",
    "issue_native_context_panorama",
    "issue_native_delegation_context_assignment",
    "issue_context_selection",
    "issue_executive_context_source",
    "parse_native_context_handle",
    "read_authored_context_evidence",
    "read_context_revision",
    "read_native_context_judgment",
    "resolve_native_context_handle_for_checkpoint",
    "render_native_context_handle",
    "retrieve_native_context",
    "search_native_context",
    "rebind_composed_context",
]
