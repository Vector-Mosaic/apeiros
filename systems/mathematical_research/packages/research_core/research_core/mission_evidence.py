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
    EvidenceCAS,
    EvidenceItemRevision,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_executive import (
    ExecutiveEpochAuthority,
    assert_executive_epoch_authority_current,
    read_current_executive_epoch_authority,
)
from .research_model import deep_freeze, deep_thaw
from .workspace_store import (
    CommandOutcome,
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
    WriterLease,
)


NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION = 2
NATIVE_MATERIAL_EVIDENCE_SUBTYPE = "native_material"

_TOKEN = object()
_SECRET = os.urandom(32)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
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
_BLOB_DESCRIPTOR_KEYS = {
    "sha256",
    "byte_length",
    "media_type",
    "encoding",
}
_CAPTURE_DOCUMENT_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "mission_id",
    "executive_epoch_id",
    "evidence_id",
    "evidence_revision",
    "observation_id",
    "observed_material_kind",
    "root_thread_id",
    "child_thread_id",
    "content",
    "observed_at",
    "canonical_effect",
    "mathematical_effect",
    "strategy_effect",
}
_CAPTURE_OBSERVATION_KEYS = {
    "observation_id",
    "material_kind",
    "root_thread_id",
    "child_thread_id",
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
    document: Mapping[str, Any], *, content_bytes: bytes,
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
    raise ValueError("native material record kind is unsupported")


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


def _validate_capture_document(
    document: Mapping[str, Any], *, content_bytes: bytes
) -> None:
    if set(document) != _CAPTURE_DOCUMENT_KEYS or document["kind"] != "captured_native_material":
        raise ValueError("captured native material has the wrong closed shape")
    if (
        document["schema_version"] != NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
        or document["strategy_effect"] != "none"
    ):
        raise ValueError("captured native material effect boundary is invalid")
    for key in (
        "project_id",
        "mission_id",
        "executive_epoch_id",
        "evidence_id",
        "observation_id",
        "root_thread_id",
        "child_thread_id",
        "observed_at",
    ):
        _require_text(document[key], key)
    if document["evidence_revision"] != 1:
        raise ValueError("captured native material must be lineage revision one")
    if document["observed_material_kind"] not in {"assignment", "output"}:
        raise ValueError("observed_material_kind must be assignment or output")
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
        "captured_at",
        "observed_material_kind",
        "content_sha256",
    }:
        raise ValueError("native material capture binding has the wrong closed shape")
    if capture["evidence_revision"] != 1:
        raise ValueError("interpretation must bind lineage revision-one capture")
    for key in (
        "evidence_payload_digest",
        "content_sha256",
    ):
        _require_digest(capture[key], f"capture.{key}")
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
    """Process-issued capture or append-only interpretation record."""

    document: Mapping[str, Any]
    digest_sha256: str
    content_bytes: bytes = field(repr=False)
    _issuer_token: object | None = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _TOKEN:
            raise ValueError("Native material Evidence requires executive issuance")
        if type(self.content_bytes) is not bytes:
            raise TypeError("Native material Evidence requires exact bytes")
        if not self.content_bytes:
            raise ValueError("native material lineage requires one exact observed content")
        _validate_document(
            self.document,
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


def _issue_native_material_record(
    document: Mapping[str, Any], *, content_bytes: bytes
) -> NativeMaterialEvidence:
    digest = _sha256(document)
    draft = object.__new__(NativeMaterialEvidence)
    object.__setattr__(draft, "document", deep_freeze(deep_thaw(document)))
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
    observation: Mapping[str, Any],
    content_bytes: bytes,
) -> CapturedNativeMaterial:
    """Preserve one readable assignment or output under the active Goal."""

    snapshot = assert_executive_epoch_authority_current(store, cas=cas, authority=authority)
    if type(content_bytes) is not bytes or not content_bytes:
        raise TypeError("native capture requires one exact nonempty content byte string")
    content_bytes.decode("utf-8")
    if not isinstance(observation, Mapping):
        raise TypeError("observation must be an exact mapping")
    observed = deep_thaw(observation)
    if set(observed) != _CAPTURE_OBSERVATION_KEYS:
        raise ValueError("observation has the wrong closed shape")
    observation_id = _require_text(observed["observation_id"], "observation_id")
    observed_material_kind = observed["material_kind"]
    root_thread_id = _require_text(observed["root_thread_id"], "root_thread_id")
    child_thread_id = _require_text(observed["child_thread_id"], "child_thread_id")
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if observed_material_kind not in {"assignment", "output"}:
        raise ValueError("observed_material_kind must be assignment or output")
    if root_thread_id != authority.entry.record.document["goal_thread_id"]:
        raise ValueError("native capture root differs from the active Executive Epoch")
    identity = {
        "kind": "native_material_observation",
        "project_id": snapshot.project_id,
        "mission_id": authority.mission_id,
        "executive_epoch_id": authority.executive_epoch_id,
        "observation_id": observation_id,
    }
    evidence_id = f"native-material:{_sha256(identity)[:48]}"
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
            and existing_document.get("observation_id") == observation_id
            and existing_document.get("observed_material_kind") == observed_material_kind
            and existing_document.get("root_thread_id") == root_thread_id
            and existing_document.get("child_thread_id") == child_thread_id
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
        "executive_epoch_id": authority.executive_epoch_id,
        "evidence_id": evidence_id,
        "evidence_revision": 1,
        "observation_id": observation_id,
        "observed_material_kind": observed_material_kind,
        "root_thread_id": root_thread_id,
        "child_thread_id": child_thread_id,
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


def _native_material_revision(
    *,
    cas: EvidenceCAS,
    record: NativeMaterialEvidence,
) -> tuple[EvidenceItemRevision, tuple[BlobRecord, ...]]:
    """Install exact record/content bytes and describe one lean Evidence revision."""

    record.verify_issued()
    document = record.document
    is_capture = document["kind"] == "captured_native_material"
    if not is_capture and document["kind"] != "native_material_interpretation":
        raise ValueError("native material lineage record kind is unsupported")
    record_role = (
        "native_capture_record" if is_capture else "native_interpretation_record"
    )
    timestamp = document["observed_at"] if is_capture else document["interpreted_at"]
    installed = (
        (
            record_role,
            cas.ingest_bytes(
                canonical_json_bytes(document),
                original_name=(
                    f"{document['evidence_id']}.r{document['evidence_revision']}.json"
                ),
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
            "root_thread_id": str(document["root_thread_id"]),
            "child_thread_id": str(document["child_thread_id"]),
        }
        exact_scope = (
            f"readable native {document['observed_material_kind']} preservation"
        )
        rigor = "verbatim_material_capture"
        limitations = ("not_yet_semantically_interpreted",)
        non_inferences = (
            "capture does not establish mathematical correctness, relevance, or completeness",
        )
    else:
        subject = {
            "mission_id": str(document["mission_id"]),
            "subject": str(document["subject"]),
        }
        exact_scope = str(document["scope"])
        rigor = str(document["strength"])
        limitations = tuple(document["limitations"])
        non_inferences = tuple(document["non_inferences"])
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
    return evidence, tuple(
        unique_records[digest] for digest in sorted(unique_records)
    )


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
    capture_binding_invalid = is_capture and (
        document["project_id"] != authority.entry.project_id
        or document["mission_id"] != authority.mission_id
        or document["executive_epoch_id"] != authority.executive_epoch_id
    )
    interpretation_binding_invalid = not is_capture and (
        document["project_id"] != authority.entry.project_id
        or document["mission_id"] != authority.mission_id
        or document["mission_bundle_sha256"] != authority.mission_bundle_sha256
        or document["executive_epoch_id"] != authority.executive_epoch_id
        or document["executive_epoch_authority_sha256"] != authority.authority_sha256
        or document["continuity_evidence_id"] != authority.entry.evidence_id
        or document["continuity_revision"] != authority.entry.evidence_revision
        or document["continuity_payload_digest"]
        != authority.entry.evidence_payload_digest
    )
    if capture_binding_invalid or interpretation_binding_invalid:
        raise ValueError("Native material Evidence authority binding is stale")
    try:
        assert_executive_epoch_authority_current(
            store, cas=cas, authority=authority
        )
    except StaleCommandError as stale:
        current_authority = read_current_executive_epoch_authority(
            store,
            cas=cas,
            mission_id=authority.mission_id,
        )
        if current_authority.executive_epoch_id != authority.executive_epoch_id:
            raise stale
        try:
            existing = store.read_verified_evidence_revision(
                cas=cas,
                evidence_id=str(document["evidence_id"]),
                revision=int(document["evidence_revision"]),
            )
        except WorkspaceIntegrityError:
            raise stale
        record_role = (
            "native_capture_record"
            if is_capture
            else "native_interpretation_record"
        )
        roles = {role: raw for role, _digest, raw in existing.blob_bytes}
        if (
            roles.get(record_role) != canonical_json_bytes(document)
            or roles.get("observed_material") != record.content_bytes
        ):
            raise stale
    evidence, blobs = _native_material_revision(cas=cas, record=record)
    outcome = store.commit_native_material_evidence_revision(
        evidence=evidence,
        blobs=blobs,
        record=record,
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        lease=lease,
        command_id=command_id,
        actor=actor,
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
    "prepare_native_material_interpretation",
    "read_native_material_lineage",
]
