"""Executive-authorized ingestion of material native-subagent Evidence.

Ordinary native Codex delegation is cognition inside an Executive Epoch, not a
fabricated Research Session or Workstation Attempt.  This boundary preserves
the exact assignment and returned material, records the coordinating Codex's
honest scope/rigor/limitations, and commits an ordinary Evidence revision.  It
does not infer truth, revise Strategy, create a Candidate, or mutate canonical
mathematics.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .evidence_store import (
    BlobRecord,
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from .context_catalog import PersistedAuthoredContextReference
from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_executive import (
    ExecutiveEpochAuthority,
    assert_executive_epoch_authority_current,
)
from .research_model import deep_freeze, deep_thaw
from .workspace_store import (
    CommandOutcome,
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
    WriterLease,
)


NATIVE_MATERIAL_EVIDENCE_SCHEMA_VERSION = 1
NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION = 2
NATIVE_MATERIAL_EVIDENCE_SUBTYPE = "native_material"

_TOKEN = object()
_SECRET = os.urandom(32)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MATERIAL_KINDS = frozenset(
    {
        "derivation",
        "objection",
        "source_note",
        "computation",
        "counterexample_search",
        "critique",
        "no_result",
        "research_conclusion",
    }
)
_INTERPRETATION_STRENGTHS = frozenset(
    {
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
    }
)
_REFERENCE_KEYS = {"kind", "identity", "revision", "payload_sha256"}
_DOCUMENT_KEYS = {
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
    "evidence_id",
    "evidence_revision",
    "material_kind",
    "subject",
    "exact_scope",
    "rigor",
    "limitations",
    "non_inferences",
    "security_classification",
    "retention",
    "delegate",
    "authored_context",
    "assignment",
    "material_output",
    "independence",
    "observed_at",
    "canonical_effect",
    "mathematical_effect",
    "strategy_effect",
}
_AUTHORED_CONTEXT_KEYS = {
    "assignment_kind",
    "assignment_id",
    "assignment_revision",
    "assignment_sha256",
    "executive_epoch_id",
    "executive_epoch_authority_sha256",
    "context_evidence_id",
    "context_evidence_revision",
    "context_evidence_payload_digest",
    "context_selection_sha256",
    "context_manifest_sha256",
}
_DELEGATE_KEYS = {
    "kind",
    "agent_id",
    "task_id",
    "model",
    "context_exposure",
}
_BLOB_DESCRIPTOR_KEYS = {
    "sha256",
    "byte_length",
    "media_type",
    "encoding",
}
_INDEPENDENCE_KEYS = {
    "method",
    "sources",
    "implementation",
    "environment",
    "correlation",
}
_CAPTURE_DOCUMENT_KEYS = {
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
    "evidence_id",
    "evidence_revision",
    "observation_id",
    "observed_material_kind",
    "capture_identity_sha256",
    "capture_store_preconditions",
    "observation_provenance",
    "content",
    "observed_at",
    "canonical_effect",
    "mathematical_effect",
    "strategy_effect",
}
_OBSERVATION_PROVENANCE_KEYS = {
    "observation_id",
    "material_kind",
    "root_thread_id",
    "parent_thread_id",
    "child_thread_id",
    "delegation_depth",
    "root_turn_id",
    "source_thread_id",
    "source_turn_id",
    "source_call_id",
    "source_tool",
    "observed_at_event_ordinal",
    "completed_at",
    "provider",
    "model",
    "reasoning_effort",
}
_INTERPRETATION_DOCUMENT_KEYS = {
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
    "evidence_id",
    "evidence_revision",
    "capture",
    "predecessor",
    "strength",
    "subject",
    "scope",
    "limitations",
    "non_inferences",
    "invalidation_dependencies",
    "mission_significance",
    "resulting_decision",
    "interpreted_at",
    "canonical_effect",
    "mathematical_effect",
    "strategy_effect",
}


def _sha256(value: bytes | Mapping[str, Any]) -> str:
    raw = value if isinstance(value, bytes) else canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_digest(value: Any, label: str) -> str:
    text = _require_text(value, label)
    if _SHA256_RE.fullmatch(text) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return text


def _require_positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _validate_native_reference(value: Any, label: str) -> None:
    if not isinstance(value, Mapping) or set(value) != _REFERENCE_KEYS:
        raise ValueError(f"{label} has the wrong closed reference shape")
    _require_text(value["kind"], f"{label}.kind")
    _require_text(value["identity"], f"{label}.identity")
    _require_positive_int(value["revision"], f"{label}.revision")
    _require_digest(value["payload_sha256"], f"{label}.payload_sha256")


def _require_strings(
    values: Sequence[str], label: str, *, nonempty: bool = True
) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{label} must be a sequence of strings")
    result = tuple(_require_text(value, f"{label}[{index}]") for index, value in enumerate(values))
    if nonempty and not result:
        raise ValueError(f"{label} must not be empty")
    if len(result) != len(set(result)):
        raise ValueError(f"{label} must not contain duplicates")
    return result


def _validate_blob_descriptor(
    value: Mapping[str, Any], *, raw: bytes, label: str
) -> None:
    if set(value) != _BLOB_DESCRIPTOR_KEYS:
        raise ValueError(f"{label} has the wrong closed shape")
    if value["sha256"] != _sha256(raw) or value["byte_length"] != len(raw):
        raise ValueError(f"{label} does not bind its exact bytes")
    _require_text(value["media_type"], f"{label}.media_type")
    if value["encoding"] is not None:
        _require_text(value["encoding"], f"{label}.encoding")


def _validate_document(
    document: Mapping[str, Any], *, assignment_bytes: bytes, output_bytes: bytes,
    content_bytes: bytes = b"",
) -> None:
    if document.get("kind") == "captured_native_material":
        _validate_capture_document(
            document,
            content_bytes=content_bytes,
        )
        return
    if document.get("kind") == "native_material_interpretation":
        _validate_interpretation_document(
            document,
            content_bytes=content_bytes,
        )
        return
    if set(document) != _DOCUMENT_KEYS:
        raise ValueError("Native material Evidence has the wrong closed shape")
    if (
        document["schema_version"] != NATIVE_MATERIAL_EVIDENCE_SCHEMA_VERSION
        or document["kind"] != "native_material_evidence"
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
        or document["strategy_effect"] != "none"
    ):
        raise ValueError("Native material Evidence identity/effect boundary is invalid")
    for key in (
        "project_id",
        "mission_id",
        "executive_epoch_id",
        "continuity_evidence_id",
        "evidence_id",
        "exact_scope",
        "rigor",
        "security_classification",
        "retention",
        "observed_at",
    ):
        _require_text(document[key], key)
    for key in ("mission_revision", "continuity_revision", "evidence_revision"):
        _require_positive_int(document[key], key)
    for key in (
        "mission_bundle_sha256",
        "executive_epoch_authority_sha256",
        "continuity_payload_digest",
    ):
        _require_digest(document[key], key)
    if document["material_kind"] not in _MATERIAL_KINDS:
        raise ValueError("Native material kind is unsupported")
    subject = document["subject"]
    if (
        not isinstance(subject, Mapping)
        or not subject
        or any(
            not isinstance(key, str)
            or not key
            or not isinstance(value, str)
            or not value
            for key, value in subject.items()
        )
    ):
        raise ValueError("Native material subject must be a non-empty string map")
    _require_strings(document["limitations"], "limitations", nonempty=False)
    _require_strings(document["non_inferences"], "non_inferences")
    delegate = document["delegate"]
    if not isinstance(delegate, Mapping) or set(delegate) != _DELEGATE_KEYS:
        raise ValueError("Native material delegate has the wrong closed shape")
    if delegate["kind"] != "native_codex_subagent":
        raise ValueError("Native material delegate kind is invalid")
    _require_text(delegate["agent_id"], "delegate.agent_id")
    _require_text(delegate["task_id"], "delegate.task_id")
    if delegate["model"] is not None:
        _require_text(delegate["model"], "delegate.model")
    _require_strings(
        delegate["context_exposure"],
        "delegate.context_exposure",
        nonempty=False,
    )
    authored_context = document["authored_context"]
    if (
        not isinstance(authored_context, Mapping)
        or set(authored_context) != _AUTHORED_CONTEXT_KEYS
        or authored_context["assignment_kind"] != "native_delegation"
    ):
        raise ValueError("Native material authored Context has the wrong closed shape")
    for key in (
        "assignment_id",
        "executive_epoch_id",
        "context_evidence_id",
    ):
        _require_text(authored_context[key], f"authored_context.{key}")
    for key in ("assignment_revision", "context_evidence_revision"):
        _require_positive_int(authored_context[key], f"authored_context.{key}")
    for key in (
        "assignment_sha256",
        "executive_epoch_authority_sha256",
        "context_evidence_payload_digest",
        "context_selection_sha256",
        "context_manifest_sha256",
    ):
        _require_digest(authored_context[key], f"authored_context.{key}")
    _validate_blob_descriptor(
        document["assignment"], raw=assignment_bytes, label="assignment"
    )
    _validate_blob_descriptor(
        document["material_output"], raw=output_bytes, label="material_output"
    )
    independence = document["independence"]
    if not isinstance(independence, Mapping) or set(independence) != _INDEPENDENCE_KEYS:
        raise ValueError("Native material independence has the wrong closed shape")
    for key in _INDEPENDENCE_KEYS:
        if key == "sources":
            _require_strings(independence[key], f"independence.{key}", nonempty=False)
        elif not isinstance(independence[key], Mapping):
            raise ValueError(f"independence.{key} must be an object")


def _validate_common_lineage_document(document: Mapping[str, Any]) -> None:
    if (
        document["schema_version"] != NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
        or document["strategy_effect"] != "none"
    ):
        raise ValueError("native material lineage identity/effect boundary is invalid")
    for key in (
        "project_id",
        "mission_id",
        "executive_epoch_id",
        "continuity_evidence_id",
        "evidence_id",
    ):
        _require_text(document[key], key)
    for key in ("mission_revision", "continuity_revision", "evidence_revision"):
        _require_positive_int(document[key], key)
    for key in (
        "mission_bundle_sha256",
        "executive_epoch_authority_sha256",
        "continuity_payload_digest",
    ):
        _require_digest(document[key], key)


def _validate_delegate(value: Any) -> None:
    if not isinstance(value, Mapping) or set(value) != _DELEGATE_KEYS:
        raise ValueError("native material delegate has the wrong closed shape")
    if value["kind"] != "native_codex_subagent":
        raise ValueError("native material delegate kind is invalid")
    _require_text(value["agent_id"], "delegate.agent_id")
    _require_text(value["task_id"], "delegate.task_id")
    if value["model"] is not None:
        _require_text(value["model"], "delegate.model")
    _require_strings(value["context_exposure"], "delegate.context_exposure", nonempty=False)


def _validate_capture_document(
    document: Mapping[str, Any], *, content_bytes: bytes
) -> None:
    if set(document) != _CAPTURE_DOCUMENT_KEYS or document["kind"] != "captured_native_material":
        raise ValueError("captured native material has the wrong closed shape")
    _validate_common_lineage_document(document)
    if document["evidence_revision"] != 1:
        raise ValueError("captured native material must be lineage revision one")
    _require_text(document["observation_id"], "observation_id")
    if document["observed_material_kind"] not in {"assignment", "output"}:
        raise ValueError("observed_material_kind must be assignment or output")
    _require_digest(document["capture_identity_sha256"], "capture_identity_sha256")
    preconditions = document["capture_store_preconditions"]
    if not isinstance(preconditions, Mapping) or set(preconditions) != {
        "project_commit",
        "root_digest",
        "canonical_authority_digest",
    }:
        raise ValueError("capture_store_preconditions has the wrong closed shape")
    _require_positive_int(preconditions["project_commit"], "project_commit")
    _require_digest(preconditions["root_digest"], "root_digest")
    _require_digest(
        preconditions["canonical_authority_digest"],
        "canonical_authority_digest",
    )
    _require_text(document["observed_at"], "observed_at")
    provenance = document["observation_provenance"]
    if not isinstance(provenance, Mapping) or set(provenance) != _OBSERVATION_PROVENANCE_KEYS:
        raise ValueError("observation_provenance has the wrong closed shape")
    for key in _OBSERVATION_PROVENANCE_KEYS - {
        "delegation_depth",
        "observed_at_event_ordinal",
        "completed_at",
    }:
        _require_text(provenance[key], f"observation_provenance.{key}")
    if provenance["completed_at"] is not None:
        _require_text(
            provenance["completed_at"], "observation_provenance.completed_at"
        )
    if provenance["source_tool"] not in {"spawnAgent", "sendInput", "wait"}:
        raise ValueError("observation_provenance.source_tool is unsupported")
    if (
        provenance["provider"] != "openai"
        or provenance["model"] != "gpt-5.6-sol"
        or provenance["reasoning_effort"] != "ultra"
    ):
        raise ValueError(
            "observation provenance must bind OpenAI gpt-5.6-sol at ultra"
        )
    for key in ("delegation_depth", "observed_at_event_ordinal"):
        value = provenance[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"observation_provenance.{key} must be nonnegative")
    if (
        provenance["observation_id"] != document["observation_id"]
        or provenance["material_kind"] != document["observed_material_kind"]
    ):
        raise ValueError("observation_provenance identity binding is stale")
    _validate_blob_descriptor(document["content"], raw=content_bytes, label="content")
    content_bytes.decode("utf-8")


def _validate_interpretation_document(
    document: Mapping[str, Any], *, content_bytes: bytes
) -> None:
    if (
        set(document) != _INTERPRETATION_DOCUMENT_KEYS
        or document["kind"] != "native_material_interpretation"
    ):
        raise ValueError("native material interpretation has the wrong closed shape")
    _validate_common_lineage_document(document)
    if document["evidence_revision"] < 2:
        raise ValueError("native material interpretation must follow capture")
    capture = document["capture"]
    if not isinstance(capture, Mapping) or set(capture) != {
        "evidence_revision",
        "evidence_payload_digest",
        "record_sha256",
        "capture_identity_sha256",
        "captured_executive_epoch_id",
        "captured_at",
        "observed_material_kind",
        "content_sha256",
    }:
        raise ValueError("native material capture binding has the wrong closed shape")
    if capture["evidence_revision"] != 1:
        raise ValueError("interpretation must bind lineage revision-one capture")
    for key in (
        "evidence_payload_digest",
        "record_sha256",
        "capture_identity_sha256",
        "content_sha256",
    ):
        _require_digest(capture[key], f"capture.{key}")
    _require_text(capture["captured_executive_epoch_id"], "capture.captured_executive_epoch_id")
    _require_text(capture["captured_at"], "capture.captured_at")
    if capture["observed_material_kind"] not in {"assignment", "output"}:
        raise ValueError("capture observed material kind is unsupported")
    predecessor = document["predecessor"]
    if not isinstance(predecessor, Mapping) or set(predecessor) != {
        "evidence_revision",
        "evidence_payload_digest",
    }:
        raise ValueError("interpretation predecessor has the wrong closed shape")
    if predecessor["evidence_revision"] != document["evidence_revision"] - 1:
        raise ValueError("interpretation predecessor is not contiguous")
    _require_digest(predecessor["evidence_payload_digest"], "predecessor.evidence_payload_digest")
    if document["strength"] not in _INTERPRETATION_STRENGTHS:
        raise ValueError("native material interpretation strength is unsupported")
    for key in (
        "subject",
        "scope",
        "mission_significance",
        "interpreted_at",
    ):
        _require_text(document[key], key)
    _require_strings(document["limitations"], "limitations", nonempty=False)
    _require_strings(document["non_inferences"], "non_inferences")
    dependencies = document["invalidation_dependencies"]
    if isinstance(dependencies, (str, bytes)) or not isinstance(dependencies, Sequence):
        raise TypeError("invalidation_dependencies must be a sequence")
    dependency_keys: list[bytes] = []
    for index, item in enumerate(dependencies):
        if not isinstance(item, Mapping) or set(item) != {"reference", "why"}:
            raise ValueError(
                f"invalidation_dependencies[{index}] has the wrong closed shape"
            )
        _validate_native_reference(
            item["reference"], f"invalidation_dependencies[{index}].reference"
        )
        _require_text(item["why"], f"invalidation_dependencies[{index}].why")
        dependency_keys.append(canonical_json_bytes(item))
    if dependency_keys != sorted(dependency_keys) or len(dependency_keys) != len(
        set(dependency_keys)
    ):
        raise ValueError("invalidation_dependencies must be unique and sorted")
    if document["resulting_decision"] is not None:
        _require_text(document["resulting_decision"], "resulting_decision")
    _validate_blob_descriptor(
        {
            "sha256": capture["content_sha256"],
            "byte_length": len(content_bytes),
            "media_type": "text/plain",
            "encoding": "utf-8",
        },
        raw=content_bytes,
        label="capture.content",
    )


def _seal_material(value: "NativeMaterialEvidence") -> Mapping[str, Any]:
    return {
        "document": value.document,
        "digest_sha256": value.digest_sha256,
        "assignment_sha256": _sha256(value.assignment_bytes),
        "material_output_sha256": _sha256(value.output_bytes),
        "content_sha256": _sha256(value.content_bytes),
    }


def _seal(value: "NativeMaterialEvidence") -> str:
    return hmac.new(
        _SECRET,
        canonical_json_bytes(_seal_material(value)),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class NativeMaterialEvidence:
    """Process-issued native-material capture or interpretation record.

    Schema-v1 values retain the original combined record for compatibility.
    Schema-v2 values use revision one for mechanical capture and later
    revisions for append-only interpretation in the same Evidence lineage.
    """

    document: Mapping[str, Any]
    assignment_bytes: bytes = field(repr=False)
    output_bytes: bytes = field(repr=False)
    digest_sha256: str
    content_bytes: bytes = field(default=b"", repr=False)
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _TOKEN:
            raise ValueError("Native material Evidence requires executive issuance")
        if (
            type(self.assignment_bytes) is not bytes
            or type(self.output_bytes) is not bytes
            or type(self.content_bytes) is not bytes
        ):
            raise TypeError("Native material Evidence requires exact bytes")
        if self.document.get("kind") == "native_material_evidence":
            if not self.assignment_bytes or not self.output_bytes or self.content_bytes:
                raise ValueError("legacy native material requires exact paired bytes")
        elif not self.content_bytes or self.assignment_bytes or self.output_bytes:
            raise ValueError("native material lineage requires one exact observed content")
        _validate_document(
            self.document,
            assignment_bytes=self.assignment_bytes,
            output_bytes=self.output_bytes,
            content_bytes=self.content_bytes,
        )
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Native material Evidence digest is stale")
        if not hmac.compare_digest(self._issuer_seal, _seal(self)):
            raise ValueError("Native material Evidence issuer seal is stale")

    def verify_issued(self) -> None:
        if type(self) is not NativeMaterialEvidence:
            raise ValueError("Native material Evidence subclasses have no authority")
        self.__post_init__()


# Public semantic names share the one reserved Store source type so the
# existing Evidence/CAS authority path remains the sole persistence mechanism.
CapturedNativeMaterial = NativeMaterialEvidence
NativeMaterialInterpretation = NativeMaterialEvidence


@dataclass(frozen=True, slots=True)
class NativeMaterialEvidenceCommit:
    outcome: CommandOutcome
    record: NativeMaterialEvidence
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    closure_id: str
    closure_digest: str


@dataclass(frozen=True, slots=True)
class NativeMaterialLineage:
    evidence_id: str
    capture: Mapping[str, Any]
    interpretations: tuple[Mapping[str, Any], ...]
    content_bytes: bytes = field(repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "capture", deep_freeze(self.capture))
        object.__setattr__(
            self,
            "interpretations",
            tuple(deep_freeze(item) for item in self.interpretations),
        )
        if type(self.content_bytes) is not bytes or not self.content_bytes:
            raise TypeError("native material lineage requires exact observed content")
        if self.capture["evidence_id"] != self.evidence_id:
            raise ValueError("native material lineage capture identity is stale")
        if self.capture["content"]["sha256"] != _sha256(self.content_bytes):
            raise ValueError("native material lineage content bytes are stale")


def prepare_native_material_evidence(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    evidence_id: str,
    evidence_revision: int,
    material_kind: str,
    subject: Mapping[str, str],
    exact_scope: str,
    rigor: str,
    limitations: Sequence[str],
    non_inferences: Sequence[str],
    security_classification: str,
    retention: str,
    delegate_agent_id: str,
    delegate_task_id: str,
    delegate_model: str | None,
    context_exposure: Sequence[str],
    authored_context: PersistedAuthoredContextReference,
    assignment_bytes: bytes,
    output_bytes: bytes,
    independence_method: Mapping[str, Any],
    independence_sources: Sequence[str],
    independence_implementation: Mapping[str, Any],
    independence_environment: Mapping[str, Any],
    independence_correlation: Mapping[str, Any],
    observed_at: str,
) -> NativeMaterialEvidence:
    """Issue an exact proposal/Evidence record under current epoch authority."""

    snapshot = assert_executive_epoch_authority_current(
        store, cas=cas, authority=authority
    )
    if type(authored_context) is not PersistedAuthoredContextReference:
        raise TypeError(
            "native Evidence requires one exact persisted authored Context reference"
        )
    authored_context.verify_issued()
    if (
        authored_context.project_id != snapshot.project_id
        or authored_context.mission_id != authority.mission_id
        or authored_context.assignment_kind != "native_delegation"
        or authored_context.executive_epoch_id != authority.executive_epoch_id
        or not authored_context.is_current_head
    ):
        raise ValueError(
            "native Evidence authored Context is stale, foreign, or not native delegation"
        )
    if type(assignment_bytes) is not bytes or type(output_bytes) is not bytes:
        raise TypeError("native assignment and output must be exact bytes")
    mission = [
        item
        for item in snapshot.mission_bundle.document["missions"]
        if item["mission_id"] == authority.mission_id
    ]
    if len(mission) != 1:
        raise ValueError("Executive Mission is absent or ambiguous")
    document = {
        "schema_version": NATIVE_MATERIAL_EVIDENCE_SCHEMA_VERSION,
        "kind": "native_material_evidence",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "mission_revision": int(mission[0]["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": authority.executive_epoch_id,
        "executive_epoch_authority_sha256": authority.authority_sha256,
        "continuity_evidence_id": authority.entry.evidence_id,
        "continuity_revision": authority.entry.evidence_revision,
        "continuity_payload_digest": authority.entry.evidence_payload_digest,
        "evidence_id": _require_text(evidence_id, "evidence_id"),
        "evidence_revision": _require_positive_int(
            evidence_revision, "evidence_revision"
        ),
        "material_kind": material_kind,
        "subject": dict(subject),
        "exact_scope": _require_text(exact_scope, "exact_scope"),
        "rigor": _require_text(rigor, "rigor"),
        "limitations": list(_require_strings(limitations, "limitations", nonempty=False)),
        "non_inferences": list(_require_strings(non_inferences, "non_inferences")),
        "security_classification": _require_text(
            security_classification, "security_classification"
        ),
        "retention": _require_text(retention, "retention"),
        "delegate": {
            "kind": "native_codex_subagent",
            "agent_id": _require_text(delegate_agent_id, "delegate_agent_id"),
            "task_id": _require_text(delegate_task_id, "delegate_task_id"),
            "model": delegate_model,
            "context_exposure": list(
                _require_strings(
                    context_exposure, "context_exposure", nonempty=False
                )
            ),
        },
        "authored_context": {
            "assignment_kind": authored_context.assignment_kind,
            "assignment_id": authored_context.assignment_id,
            "assignment_revision": authored_context.assignment_revision,
            "assignment_sha256": authored_context.assignment_sha256,
            "executive_epoch_id": authored_context.executive_epoch_id,
            "executive_epoch_authority_sha256": (
                authored_context.executive_epoch_authority_sha256
            ),
            "context_evidence_id": authored_context.evidence_id,
            "context_evidence_revision": authored_context.evidence_revision,
            "context_evidence_payload_digest": (
                authored_context.evidence_payload_digest
            ),
            "context_selection_sha256": authored_context.context_selection_sha256,
            "context_manifest_sha256": authored_context.context_manifest_sha256,
        },
        "assignment": {
            "sha256": _sha256(assignment_bytes),
            "byte_length": len(assignment_bytes),
            "media_type": "text/plain",
            "encoding": "utf-8",
        },
        "material_output": {
            "sha256": _sha256(output_bytes),
            "byte_length": len(output_bytes),
            "media_type": "text/plain",
            "encoding": "utf-8",
        },
        "independence": {
            "method": deep_thaw(independence_method),
            "sources": list(
                _require_strings(
                    independence_sources,
                    "independence_sources",
                    nonempty=False,
                )
            ),
            "implementation": deep_thaw(independence_implementation),
            "environment": deep_thaw(independence_environment),
            "correlation": deep_thaw(independence_correlation),
        },
        "observed_at": _require_text(observed_at, "observed_at"),
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    digest = _sha256(document)
    draft = object.__new__(NativeMaterialEvidence)
    object.__setattr__(draft, "document", deep_freeze(document))
    object.__setattr__(draft, "assignment_bytes", assignment_bytes)
    object.__setattr__(draft, "output_bytes", output_bytes)
    object.__setattr__(draft, "content_bytes", b"")
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    object.__setattr__(draft, "_issuer_seal", _seal(draft))
    draft.__post_init__()
    return draft


def _issue_native_material_record(
    document: Mapping[str, Any], *, content_bytes: bytes
) -> NativeMaterialEvidence:
    digest = _sha256(document)
    draft = object.__new__(NativeMaterialEvidence)
    object.__setattr__(draft, "document", deep_freeze(deep_thaw(document)))
    object.__setattr__(draft, "assignment_bytes", b"")
    object.__setattr__(draft, "output_bytes", b"")
    object.__setattr__(draft, "content_bytes", content_bytes)
    object.__setattr__(draft, "digest_sha256", digest)
    object.__setattr__(draft, "_issuer_token", _TOKEN)
    object.__setattr__(draft, "_issuer_seal", "")
    object.__setattr__(draft, "_issuer_seal", _seal(draft))
    draft.__post_init__()
    return draft


def prepare_captured_native_material(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    observation_provenance: Mapping[str, Any],
    content_bytes: bytes,
) -> CapturedNativeMaterial:
    """Mechanically capture one assignment or output observation immediately."""

    snapshot = assert_executive_epoch_authority_current(store, cas=cas, authority=authority)
    if type(content_bytes) is not bytes or not content_bytes:
        raise TypeError("native capture requires one exact nonempty content byte string")
    content_bytes.decode("utf-8")
    if not isinstance(observation_provenance, Mapping):
        raise TypeError("observation_provenance must be an exact mapping")
    provenance = deep_thaw(observation_provenance)
    if set(provenance) != _OBSERVATION_PROVENANCE_KEYS:
        raise ValueError("observation_provenance has the wrong closed shape")
    observation_id = _require_text(provenance["observation_id"], "observation_id")
    observed_material_kind = provenance["material_kind"]
    if provenance["completed_at"] is not None:
        _require_text(provenance["completed_at"], "completed_at")
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if observed_material_kind not in {"assignment", "output"}:
        raise ValueError("observed_material_kind must be assignment or output")
    missions = [
        item
        for item in snapshot.mission_bundle.document["missions"]
        if item["mission_id"] == authority.mission_id
    ]
    if len(missions) != 1:
        raise ValueError("Executive Mission is absent or ambiguous")
    identity = {
        "kind": "native_material_observation",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "executive_epoch_id": authority.executive_epoch_id,
        "observation_id": _require_text(observation_id, "observation_id"),
        "child_thread_id": _require_text(
            provenance["child_thread_id"], "child_thread_id"
        ),
        "source_call_id": _require_text(provenance["source_call_id"], "source_call_id"),
        "observed_at_event_ordinal": provenance["observed_at_event_ordinal"],
        "observed_material_kind": observed_material_kind,
    }
    capture_identity = _sha256(identity)
    evidence_id = f"native-material:{capture_identity[:48]}"
    try:
        existing = store.read_verified_evidence_revision(
            cas=cas,
            evidence_id=evidence_id,
            revision=1,
        )
    except WorkspaceIntegrityError as exc:
        if str(exc) not in {"Evidence head is absent", "Evidence revision is absent"}:
            raise
    else:
        roles = {role: raw for role, _digest, raw in existing.blob_bytes}
        if set(roles) != {"native_capture_record", "observed_material"}:
            raise StaleCommandError(
                "native material observation identity belongs to another record"
            )
        existing_document = loads_strict_json_object(roles["native_capture_record"])
        if (
            existing_document.get("kind") == "captured_native_material"
            and existing_document.get("capture_identity_sha256") == capture_identity
            and existing_document.get("observation_provenance") == provenance
            and roles["observed_material"] == content_bytes
        ):
            return _issue_native_material_record(
                existing_document,
                content_bytes=content_bytes,
            )
    document = {
        "schema_version": NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION,
        "kind": "captured_native_material",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "mission_revision": int(missions[0]["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": authority.executive_epoch_id,
        "executive_epoch_authority_sha256": authority.authority_sha256,
        "continuity_evidence_id": authority.entry.evidence_id,
        "continuity_revision": authority.entry.evidence_revision,
        "continuity_payload_digest": authority.entry.evidence_payload_digest,
        "evidence_id": evidence_id,
        "evidence_revision": 1,
        "observation_id": identity["observation_id"],
        "observed_material_kind": observed_material_kind,
        "capture_identity_sha256": capture_identity,
        "capture_store_preconditions": {
            "project_commit": authority.entry.observed_project_commit,
            "root_digest": authority.entry.observed_root_digest,
            "canonical_authority_digest": authority.entry.canonical_authority_digest,
        },
        "observation_provenance": provenance,
        "content": {
            "sha256": _sha256(content_bytes),
            "byte_length": len(content_bytes),
            "media_type": "text/plain",
            "encoding": "utf-8",
        },
        "observed_at": _require_text(observed_at, "observed_at"),
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    return _issue_native_material_record(
        document,
        content_bytes=content_bytes,
    )


def prepare_native_material_interpretation(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    evidence_id: str,
    subject: str,
    scope: str,
    strength: str,
    limitations: Sequence[str],
    non_inferences: Sequence[str],
    invalidation_dependencies: Sequence[Mapping[str, Any]],
    mission_significance: str,
    resulting_decision: str | None,
) -> NativeMaterialInterpretation:
    """Append semantic judgment to an already committed exact capture."""

    snapshot = assert_executive_epoch_authority_current(store, cas=cas, authority=authority)
    capture_verified = store.read_verified_evidence_revision(
        cas=cas,
        evidence_id=_require_text(evidence_id, "evidence_id"),
        revision=1,
    )
    head = store.read_verified_evidence_revision(cas=cas, evidence_id=evidence_id)
    if (
        capture_verified.evidence.subtype != NATIVE_MATERIAL_EVIDENCE_SUBTYPE
        or head.evidence.subtype != NATIVE_MATERIAL_EVIDENCE_SUBTYPE
    ):
        raise ValueError("native material interpretation requires one reserved lineage")
    capture_roles = {role: raw for role, _digest, raw in capture_verified.blob_bytes}
    if set(capture_roles) != {
        "native_capture_record",
        "observed_material",
    }:
        raise ValueError("native material capture Blob roles are incomplete")
    capture = loads_strict_json_object(capture_roles["native_capture_record"])
    if (
        capture.get("kind") != "captured_native_material"
        or capture.get("evidence_id") != evidence_id
        or capture.get("project_id") != snapshot.project_id
        or capture.get("mission_id") != authority.mission_id
    ):
        raise ValueError("native material capture is foreign or not mechanical capture")
    content_bytes = capture_roles["observed_material"]
    missions = [
        item
        for item in snapshot.mission_bundle.document["missions"]
        if item["mission_id"] == authority.mission_id
    ]
    if len(missions) != 1:
        raise ValueError("Executive Mission is absent or ambiguous")
    dependencies = sorted(
        (
            {
                "reference": deep_thaw(item["reference"]),
                "why": _require_text(item["why"], "invalidation dependency why"),
            }
            for item in invalidation_dependencies
        ),
        key=canonical_json_bytes,
    )
    for index, item in enumerate(dependencies):
        _validate_native_reference(
            item["reference"], f"invalidation_dependencies[{index}].reference"
        )
    document = {
        "schema_version": NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION,
        "kind": "native_material_interpretation",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "mission_revision": int(missions[0]["revision"]),
        "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
        "executive_epoch_id": authority.executive_epoch_id,
        "executive_epoch_authority_sha256": authority.authority_sha256,
        "continuity_evidence_id": authority.entry.evidence_id,
        "continuity_revision": authority.entry.evidence_revision,
        "continuity_payload_digest": authority.entry.evidence_payload_digest,
        "evidence_id": evidence_id,
        "evidence_revision": head.evidence.revision + 1,
        "capture": {
            "evidence_revision": 1,
            "evidence_payload_digest": capture_verified.payload_digest,
            "record_sha256": _sha256(capture),
            "capture_identity_sha256": capture["capture_identity_sha256"],
            "captured_executive_epoch_id": capture["executive_epoch_id"],
            "captured_at": capture["observed_at"],
            "observed_material_kind": capture["observed_material_kind"],
            "content_sha256": capture["content"]["sha256"],
        },
        "predecessor": {
            "evidence_revision": head.evidence.revision,
            "evidence_payload_digest": head.payload_digest,
        },
        "strength": strength,
        "subject": _require_text(subject, "subject"),
        "scope": _require_text(scope, "scope"),
        "limitations": list(_require_strings(limitations, "limitations", nonempty=False)),
        "non_inferences": list(_require_strings(non_inferences, "non_inferences")),
        "invalidation_dependencies": dependencies,
        "mission_significance": _require_text(
            mission_significance, "mission_significance"
        ),
        "resulting_decision": (
            None
            if resulting_decision is None
            else _require_text(resulting_decision, "resulting_decision")
        ),
        "interpreted_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    return _issue_native_material_record(
        document,
        content_bytes=content_bytes,
    )


def _evidence_bundle(
    *,
    cas: EvidenceCAS,
    record: NativeMaterialEvidence,
    canonical_authority: Mapping[str, Any],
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
    if document["kind"] in {
        "captured_native_material",
        "native_material_interpretation",
    }:
        return _lineage_evidence_bundle(
            cas=cas,
            record=record,
            canonical_authority=canonical_authority,
            actor=actor,
        )
    record_bytes = canonical_json_bytes(document)
    installed = (
        (
            "native_evidence_record",
            cas.ingest_bytes(
                record_bytes,
                original_name=f"{document['evidence_id']}.native-evidence.json",
                media_type="application/json",
                encoding="utf-8",
            ),
        ),
        (
            "delegation_assignment",
            cas.ingest_bytes(
                record.assignment_bytes,
                original_name=f"{document['delegate']['task_id']}.assignment.txt",
                media_type=str(document["assignment"]["media_type"]),
                encoding=document["assignment"]["encoding"],
            ),
        ),
        (
            "material_output",
            cas.ingest_bytes(
                record.output_bytes,
                original_name=f"{document['delegate']['task_id']}.output.txt",
                media_type=str(document["material_output"]["media_type"]),
                encoding=document["material_output"]["encoding"],
            ),
        ),
    )
    blob_roles = tuple((role, item.record.sha256) for role, item in installed)
    unique_records = {
        item.record.sha256: replace(
            item.record,
            availability_state="verified_available",
            first_verified_at=str(document["observed_at"]),
            last_verified_at=str(document["observed_at"]),
        )
        for _role, item in installed
    }
    evidence = EvidenceItemRevision(
        evidence_id=str(document["evidence_id"]),
        revision=int(document["evidence_revision"]),
        subtype=NATIVE_MATERIAL_EVIDENCE_SUBTYPE,
        subject=deep_thaw(document["subject"]),
        exact_scope=str(document["exact_scope"]),
        rigor=str(document["rigor"]),
        limitations=tuple(document["limitations"]),
        non_inferences=tuple(document["non_inferences"]),
        security_classification=str(document["security_classification"]),
        retention=str(document["retention"]),
        blob_roles=blob_roles,
        availability_state="verified_available",
    )
    evidence_digest = _sha256(evidence.to_payload())
    suffix = f"{document['evidence_id']}:{document['evidence_revision']}:{record.digest_sha256}"
    provenance_id = f"provenance:native-material:{_sha256(suffix.encode())[:32]}"
    disclosure_id = f"independence:native-material:{_sha256(('i:' + suffix).encode())[:32]}"
    dependency_id = f"dependency:native-material:{_sha256(('d:' + suffix).encode())}"
    provenance = {
        "provenance_id": provenance_id,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "origin": {"source": "native_codex_subagent"},
        "activity": {"kind": "material_evidence_ingestion"},
        "agent": {
            "id": document["delegate"]["agent_id"],
            "task_id": document["delegate"]["task_id"],
        },
        "tool": {"id": "codex-native-subagent"},
        "input": {
            "assignment_sha256": document["assignment"]["sha256"],
            "authored_context": deep_thaw(document["authored_context"]),
        },
        "transformation": {
            "kind": "verbatim_output_with_executive_scope_annotation"
        },
        "custody": {"state": "store_cas_verified", "ingested_by": actor},
    }
    independence = {
        "disclosure_id": disclosure_id,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "model": {"id": document["delegate"]["model"]},
        "exposure": {"items": list(document["delegate"]["context_exposure"])},
        "method": deep_thaw(document["independence"]["method"]),
        "sources": list(document["independence"]["sources"]),
        "implementation": deep_thaw(document["independence"]["implementation"]),
        "environment": deep_thaw(document["independence"]["environment"]),
        "correlation": deep_thaw(document["independence"]["correlation"]),
    }
    dependency = {
        "kind": "executive_epoch_native_delegation",
        "mission_id": document["mission_id"],
        "executive_epoch_id": document["executive_epoch_id"],
        "executive_epoch_authority_sha256": document[
            "executive_epoch_authority_sha256"
        ],
        "continuity_evidence_id": document["continuity_evidence_id"],
        "continuity_revision": document["continuity_revision"],
        "continuity_payload_digest": document["continuity_payload_digest"],
        "authored_context": deep_thaw(document["authored_context"]),
        "native_material_record_sha256": record.digest_sha256,
    }
    blob_references = tuple(
        ClosureReference("blob", "blob", digest)
        for digest in sorted(unique_records)
    )
    members = (
        ClosureMember(
            "evidence",
            evidence.evidence_id,
            evidence.revision,
            evidence_digest,
            references=(
                *blob_references,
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
        ClosureMember("dependency", dependency_id, 1, _sha256(dependency)),
        *tuple(
            ClosureMember("blob", digest, None, digest)
            for digest in sorted(unique_records)
        ),
    )
    closure = build_closure_manifest(
        closure_id=f"closure:native-material:{_sha256(suffix.encode())}",
        root=ClosureReference(
            "evidence", "evidence", evidence.evidence_id, evidence.revision
        ),
        members=members,
        blobs=unique_records,
        cas=cas,
        canonical_pre_state=deep_thaw(canonical_authority),
    )
    return evidence, tuple(unique_records.values()), provenance, independence, closure


def _lineage_evidence_bundle(
    *,
    cas: EvidenceCAS,
    record: NativeMaterialEvidence,
    canonical_authority: Mapping[str, Any],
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
    is_capture = document["kind"] == "captured_native_material"
    if not is_capture and document["kind"] != "native_material_interpretation":
        raise ValueError("native material lineage record kind is unsupported")
    record_role = "native_capture_record" if is_capture else "native_interpretation_record"
    timestamp = document["observed_at"] if is_capture else document["interpreted_at"]
    installed = (
        (
            record_role,
            cas.ingest_bytes(
                canonical_json_bytes(document),
                original_name=f"{document['evidence_id']}.r{document['evidence_revision']}.json",
                media_type="application/json",
                encoding="utf-8",
            ),
        ),
        (
            "observed_material",
            cas.ingest_bytes(
                record.content_bytes,
                original_name=(
                    f"{document['evidence_id']}."
                    f"{(document['observed_material_kind'] if is_capture else document['capture']['observed_material_kind'])}.txt"
                ),
                media_type="text/plain",
                encoding="utf-8",
            ),
        ),
    )
    capture_timestamp = timestamp if is_capture else document["capture"]["captured_at"]
    unique_records = {
        item.record.sha256: replace(
            item.record,
            availability_state="verified_available",
            first_verified_at=str(
                timestamp if role == record_role else capture_timestamp
            ),
            last_verified_at=str(
                timestamp if role == record_role else capture_timestamp
            ),
        )
        for role, item in installed
    }
    if is_capture:
        subject = {
            "project_id": str(document["project_id"]),
            "mission_id": str(document["mission_id"]),
            "observation_id": str(document["observation_id"]),
            "executive_epoch_id": str(document["executive_epoch_id"]),
            "capture_identity_sha256": str(document["capture_identity_sha256"]),
        }
        exact_scope = f"exact native {document['observed_material_kind']} observation capture"
        rigor = "mechanical_exact_bytes_capture"
        limitations = ("not_yet_semantically_interpreted",)
        non_inferences = (
            "capture does not establish mathematical correctness, relevance, or completeness",
        )
        observation = document["observation_provenance"]
        origin = {
            "source": "native_goal_boundary",
            "provider_id": observation["provider"],
            "root_thread_id": observation["root_thread_id"],
            "child_thread_id": observation["child_thread_id"],
        }
        activity = {"kind": "capture_native_material"}
        agent = {
            "id": observation["child_thread_id"],
            "task_id": observation["source_call_id"],
        }
        model = {
            "id": observation["model"],
            "provider_id": observation["provider"],
            "session_reasoning_effort": observation["reasoning_effort"],
        }
        exposure = {"items": []}
        method = {"kind": "mechanical_capture_only"}
        input_binding = {
            "observation_id": document["observation_id"],
            "observed_material_kind": document["observed_material_kind"],
            "content_sha256": document["content"]["sha256"],
            "observation_provenance": deep_thaw(observation),
        }
        transformation = {"kind": "verbatim_capture_without_interpretation"}
    else:
        subject = {
            "mission_id": str(document["mission_id"]),
            "subject": str(document["subject"]),
        }
        exact_scope = str(document["scope"])
        rigor = str(document["strength"])
        limitations = tuple(document["limitations"])
        non_inferences = tuple(document["non_inferences"])
        origin = {"source": "coordinating_codex_executive"}
        activity = {"kind": "interpret_captured_native_material"}
        agent = {"id": "coordinating_codex_executive", "task_id": "interpret_material"}
        model = {"id": None}
        exposure = {"items": [f"capture:{document['evidence_id']}@1"]}
        method = {"kind": "owner_derived_from_captured_observation_lineage"}
        input_binding = {
            "capture_evidence_id": document["evidence_id"],
            "capture_revision": 1,
            "capture_payload_digest": document["capture"]["evidence_payload_digest"],
            "predecessor_revision": document["predecessor"]["evidence_revision"],
            "predecessor_payload_digest": document["predecessor"]["evidence_payload_digest"],
            "invalidation_dependencies": deep_thaw(
                document["invalidation_dependencies"]
            ),
        }
        transformation = {
            "kind": "append_only_executive_interpretation",
            "mission_significance": document["mission_significance"],
            "resulting_decision": document["resulting_decision"],
        }
    evidence = EvidenceItemRevision(
        evidence_id=str(document["evidence_id"]),
        revision=int(document["evidence_revision"]),
        subtype=NATIVE_MATERIAL_EVIDENCE_SUBTYPE,
        subject=subject,
        exact_scope=exact_scope,
        rigor=rigor,
        limitations=limitations,
        non_inferences=non_inferences,
        security_classification="workspace_internal",
        retention="mission_evidence",
        blob_roles=tuple((role, item.record.sha256) for role, item in installed),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(evidence.to_payload())
    suffix = f"{document['evidence_id']}:{document['evidence_revision']}:{record.digest_sha256}"
    provenance_id = f"provenance:native-lineage:{_sha256(suffix.encode())[:32]}"
    disclosure_id = f"independence:native-lineage:{_sha256(('i:' + suffix).encode())[:32]}"
    dependency_id = f"dependency:native-lineage:{_sha256(('d:' + suffix).encode())}"
    provenance = {
        "provenance_id": provenance_id,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "origin": origin,
        "activity": activity,
        "agent": agent,
        "tool": {"id": "research-core-native-material"},
        "input": input_binding,
        "transformation": transformation,
        "custody": {"state": "store_cas_verified", "ingested_by": actor},
    }
    independence = {
        "disclosure_id": disclosure_id,
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "model": model,
        "exposure": exposure,
        "method": method,
        "sources": [],
        "implementation": {},
        "environment": {},
        "correlation": {},
    }
    dependency = {
        "kind": (
            "executive_epoch_native_capture"
            if is_capture
            else "captured_native_material_interpretation"
        ),
        "mission_id": document["mission_id"],
        "executive_epoch_id": document["executive_epoch_id"],
        "executive_epoch_authority_sha256": document["executive_epoch_authority_sha256"],
        "continuity_evidence_id": document["continuity_evidence_id"],
        "continuity_revision": document["continuity_revision"],
        "continuity_payload_digest": document["continuity_payload_digest"],
        "native_material_record_sha256": record.digest_sha256,
        "capture": None if is_capture else deep_thaw(document["capture"]),
        "invalidation_dependencies": (
            []
            if is_capture
            else deep_thaw(document["invalidation_dependencies"])
        ),
        "mission_significance": (
            None if is_capture else document["mission_significance"]
        ),
        "resulting_decision": (
            None if is_capture else document["resulting_decision"]
        ),
    }
    members = (
        ClosureMember(
            "evidence",
            evidence.evidence_id,
            evidence.revision,
            evidence_digest,
            references=(
                *tuple(
                    ClosureReference("blob", "blob", digest)
                    for digest in sorted(unique_records)
                ),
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
        ClosureMember("provenance", provenance_id, 1, _sha256(provenance)),
        ClosureMember("independence_disclosure", disclosure_id, 1, _sha256(independence)),
        ClosureMember("dependency", dependency_id, 1, _sha256(dependency)),
        *tuple(
            ClosureMember("blob", digest, None, digest)
            for digest in sorted(unique_records)
        ),
    )
    closure = build_closure_manifest(
        closure_id=f"closure:native-lineage:{_sha256(suffix.encode())}",
        root=ClosureReference(
            "evidence", "evidence", evidence.evidence_id, evidence.revision
        ),
        members=members,
        blobs=unique_records,
        cas=cas,
        canonical_pre_state=deep_thaw(canonical_authority),
    )
    return evidence, tuple(unique_records.values()), provenance, independence, closure


def commit_native_material_evidence(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    record: NativeMaterialEvidence,
    expected_head_revision: int | None,
    expected_head_payload_digest: str | None,
    lease: WriterLease,
    command_id: str,
    actor: str,
) -> NativeMaterialEvidenceCommit:
    """Persist one native result without creating Session or Attempt identity."""

    record.verify_issued()
    authority.verify_issued()
    document = record.document
    is_capture = document["kind"] == "captured_native_material"
    if (
        document["project_id"] != authority.entry.project_id
        or document["mission_id"] != authority.mission_id
        or document["mission_bundle_sha256"] != authority.mission_bundle_sha256
        or document["executive_epoch_id"] != authority.executive_epoch_id
        or (
            not is_capture
            and document["executive_epoch_authority_sha256"]
            != authority.authority_sha256
        )
        or document["continuity_evidence_id"] != authority.entry.evidence_id
        or document["continuity_revision"] != authority.entry.evidence_revision
        or document["continuity_payload_digest"]
        != authority.entry.evidence_payload_digest
    ):
        raise ValueError("Native material Evidence authority binding is stale")
    current = True
    try:
        assert_executive_epoch_authority_current(
            store, cas=cas, authority=authority
        )
    except StaleCommandError:
        # Exact command replay is intentionally allowed to reach the Store's
        # historical envelope.  A fresh stale command still fails its original
        # project-commit/root CAS inside the sole-writer transaction.
        current = False
    evidence, blobs, provenance, independence, closure = _evidence_bundle(
        cas=cas,
        record=record,
        canonical_authority=authority.entry.record.document[
            "store_preconditions"
        ]["canonical_authority"],
        actor=actor,
    )
    expected_store = (
        document["capture_store_preconditions"]
        if is_capture
        else {
            "project_commit": authority.entry.observed_project_commit,
            "root_digest": authority.entry.observed_root_digest,
            "canonical_authority_digest": authority.entry.canonical_authority_digest,
        }
    )
    outcome = store.commit_native_material_evidence_revision(
        closure=closure,
        evidence=evidence,
        blobs=blobs,
        provenance=provenance,
        independence=independence,
        record=record,
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        lease=lease,
        command_id=command_id,
        actor=actor,
        expected_project_commit=int(expected_store["project_commit"]),
        expected_root_digest=str(expected_store["root_digest"]),
        expected_canonical_authority_digest=str(
            expected_store["canonical_authority_digest"]
        ),
    )
    if not current and not outcome.replayed:
        raise StaleCommandError(
            "stale Executive Epoch authority cannot commit new native Evidence"
        )
    verified = store.read_verified_evidence_revision(
        evidence_id=evidence.evidence_id,
        revision=evidence.revision,
        cas=cas,
    )
    return NativeMaterialEvidenceCommit(
        outcome=outcome,
        record=record,
        evidence_id=evidence.evidence_id,
        evidence_revision=evidence.revision,
        evidence_payload_digest=verified.payload_digest,
        closure_id=closure.closure_id,
        closure_digest=closure.manifest_sha256,
    )


def commit_captured_native_material(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    record: CapturedNativeMaterial,
    lease: WriterLease,
    actor: str,
) -> NativeMaterialEvidenceCommit:
    """Idempotently commit revision-one capture using owner-derived identity."""

    record.verify_issued()
    if record.document["kind"] != "captured_native_material":
        raise TypeError("capture commit requires CapturedNativeMaterial")
    return commit_native_material_evidence(
        store,
        cas=cas,
        authority=authority,
        record=record,
        expected_head_revision=None,
        expected_head_payload_digest=None,
        lease=lease,
        command_id=f"capture-native-material:{record.digest_sha256}",
        actor=actor,
    )


def commit_native_material_interpretation(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    authority: ExecutiveEpochAuthority,
    record: NativeMaterialInterpretation,
    lease: WriterLease,
    actor: str,
) -> NativeMaterialEvidenceCommit:
    """Append one interpretation without rewriting revision-one capture."""

    record.verify_issued()
    if record.document["kind"] != "native_material_interpretation":
        raise TypeError("interpretation commit requires NativeMaterialInterpretation")
    predecessor = record.document["predecessor"]
    return commit_native_material_evidence(
        store,
        cas=cas,
        authority=authority,
        record=record,
        expected_head_revision=int(predecessor["evidence_revision"]),
        expected_head_payload_digest=str(predecessor["evidence_payload_digest"]),
        lease=lease,
        command_id=f"interpret-native-material:{record.digest_sha256}",
        actor=actor,
    )


def read_native_material_lineage(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    evidence_id: str,
) -> NativeMaterialLineage:
    """Read and physically verify capture plus every append-only interpretation."""

    head = store.read_verified_evidence_revision(
        cas=cas,
        evidence_id=_require_text(evidence_id, "evidence_id"),
    )
    capture_document: Mapping[str, Any] | None = None
    interpretations: list[Mapping[str, Any]] = []
    content_bytes: bytes | None = None
    for revision in range(1, head.evidence.revision + 1):
        verified = store.read_verified_evidence_revision(
            cas=cas,
            evidence_id=evidence_id,
            revision=revision,
        )
        if verified.evidence.subtype != NATIVE_MATERIAL_EVIDENCE_SUBTYPE:
            raise ValueError("Evidence lineage changed subtype")
        roles = {role: raw for role, _digest, raw in verified.blob_bytes}
        expected_record_role = (
            "native_capture_record" if revision == 1 else "native_interpretation_record"
        )
        if set(roles) != {
            expected_record_role,
            "observed_material",
        }:
            raise ValueError("native material lineage Blob roles are incomplete")
        document = loads_strict_json_object(roles[expected_record_role])
        if (
            document.get("evidence_id") != evidence_id
            or document.get("evidence_revision") != revision
        ):
            raise ValueError("native material lineage record binding is stale")
        if revision == 1:
            if document.get("kind") != "captured_native_material":
                raise ValueError("native material lineage does not begin with capture")
            capture_document = document
            content_bytes = roles["observed_material"]
        else:
            if document.get("kind") != "native_material_interpretation":
                raise ValueError("native material lineage contains a mutable record kind")
            if roles["observed_material"] != content_bytes:
                raise ValueError("native material interpretation changed captured bytes")
            interpretations.append(document)
    if capture_document is None or content_bytes is None:
        raise ValueError("native material capture is absent")
    return NativeMaterialLineage(
        evidence_id=evidence_id,
        capture=capture_document,
        interpretations=tuple(interpretations),
        content_bytes=content_bytes,
    )


__all__ = [
    "NATIVE_MATERIAL_EVIDENCE_SCHEMA_VERSION",
    "NATIVE_MATERIAL_EVIDENCE_SUBTYPE",
    "NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION",
    "CapturedNativeMaterial",
    "NativeMaterialEvidence",
    "NativeMaterialEvidenceCommit",
    "NativeMaterialInterpretation",
    "NativeMaterialLineage",
    "commit_captured_native_material",
    "commit_native_material_evidence",
    "commit_native_material_interpretation",
    "prepare_captured_native_material",
    "prepare_native_material_evidence",
    "prepare_native_material_interpretation",
    "read_native_material_lineage",
]
