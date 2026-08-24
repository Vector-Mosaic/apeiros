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
    DirectExecutiveEpochAuthority,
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
    canonical_raw_capture_id,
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


# Successor capture and Evidence-meaning domain.  This is intentionally
# separate from the historical schema-8 native-material lineage above: raw
# custody is factual, while each independently correctable interpretation owns
# an ordinary Evidence identity and head.
EVIDENCE_MEANING_SUBTYPE = "evidence_meaning"


def _require_nonnegative_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def _require_json_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be a mapping")
    # Canonical encoding is both the supported-value check and the exact
    # normalization boundary.  Deep freezing prevents later caller mutation.
    canonical_json_bytes(value)
    return deep_freeze(deep_thaw(value))


@dataclass(frozen=True, slots=True)
class RawCaptureArtifactInput:
    """One exact artifact handed into immutable raw-capture custody."""

    role: str
    logical_name: str
    content_bytes: bytes = field(repr=False)
    media_type: str = "application/octet-stream"
    encoding: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.role, "artifact.role")
        _require_text(self.logical_name, "artifact.logical_name")
        if type(self.content_bytes) is not bytes:
            raise TypeError("artifact.content_bytes must be exact bytes")
        _require_text(self.media_type, "artifact.media_type")
        if self.encoding is not None:
            _require_text(self.encoding, "artifact.encoding")

    def descriptor(self, ordinal: int) -> "RawCaptureArtifactDescriptor":
        return RawCaptureArtifactDescriptor(
            ordinal=_require_nonnegative_int(ordinal, "artifact.ordinal"),
            role=self.role,
            logical_name=self.logical_name,
            blob_sha256=_sha256(self.content_bytes),
        )


@dataclass(frozen=True, slots=True)
class RawCaptureArtifactDescriptor:
    """Stable raw-capture locator; bytes remain in the one Workspace CAS."""

    ordinal: int
    role: str
    logical_name: str
    blob_sha256: str

    def __post_init__(self) -> None:
        _require_nonnegative_int(self.ordinal, "artifact.ordinal")
        _require_text(self.role, "artifact.role")
        _require_text(self.logical_name, "artifact.logical_name")
        _require_digest(self.blob_sha256, "artifact.blob_sha256")

    def to_payload(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "role": self.role,
            "logical_name": self.logical_name,
            "blob_sha256": self.blob_sha256,
        }


@dataclass(frozen=True, slots=True)
class RawCaptureArtifactContent:
    """One lossless raw artifact read from committed factual custody."""

    capture_id: str
    mission_id: str
    artifact: RawCaptureArtifactDescriptor
    media_type: str
    encoding: str | None
    content_bytes: bytes = field(repr=False)

    def __post_init__(self) -> None:
        _require_text(self.capture_id, "capture_id")
        _require_text(self.mission_id, "mission_id")
        if type(self.artifact) is not RawCaptureArtifactDescriptor:
            raise TypeError("raw artifact content requires its exact descriptor")
        _require_text(self.media_type, "media_type")
        if self.encoding is not None:
            _require_text(self.encoding, "encoding")
        if type(self.content_bytes) is not bytes:
            raise TypeError("raw artifact content must be exact bytes")
        if _sha256(self.content_bytes) != self.artifact.blob_sha256:
            raise WorkspaceIntegrityError(
                "raw artifact bytes differ from their committed descriptor"
            )


@dataclass(frozen=True, slots=True)
class RawCaptureRecord:
    """One observation-derived capture with zero semantic interpretation."""

    capture_id: str
    project_id: str
    mission_id: str
    executive_epoch_id: str | None
    capture_kind: str
    observation_id: str
    assignment_id: str
    provenance: Mapping[str, Any]
    completion: Mapping[str, Any] | None
    artifacts: tuple[RawCaptureArtifactDescriptor, ...]
    digest_sha256: str
    created_at: str | None = None
    _artifact_inputs: tuple[RawCaptureArtifactInput, ...] = field(
        default=(), repr=False, compare=False
    )

    def __post_init__(self) -> None:
        _require_text(self.project_id, "project_id")
        _require_text(self.mission_id, "mission_id")
        if self.executive_epoch_id is not None:
            _require_text(self.executive_epoch_id, "executive_epoch_id")
        if self.capture_kind not in {"assignment", "output"}:
            raise ValueError("capture_kind must be assignment or output")
        _require_text(self.observation_id, "observation_id")
        _require_text(self.assignment_id, "assignment_id")
        object.__setattr__(
            self, "provenance", _require_json_mapping(self.provenance, "provenance")
        )
        if self.completion is not None:
            object.__setattr__(
                self,
                "completion",
                _require_json_mapping(self.completion, "completion"),
            )
        if self.capture_kind == "assignment" and self.completion is not None:
            raise ValueError("assignment capture cannot carry output completion facts")
        if not self.artifacts:
            raise ValueError("raw capture requires at least one artifact")
        if any(
            artifact.ordinal != ordinal
            for ordinal, artifact in enumerate(self.artifacts)
        ):
            raise ValueError("raw capture artifact ordinals must be contiguous")
        expected_id = canonical_raw_capture_id(
            project_id=self.project_id,
            capture_kind=self.capture_kind,
            observation_id=self.observation_id,
        )
        if self.capture_id != expected_id:
            raise ValueError("raw capture identity is not observation-derived")
        if self.digest_sha256 != _sha256(self.to_payload()):
            raise ValueError("raw capture digest is stale")
        if self.created_at is not None:
            _require_text(self.created_at, "created_at")
        if self._artifact_inputs:
            if len(self._artifact_inputs) != len(self.artifacts):
                raise ValueError("raw capture artifact input inventory is stale")
            for ordinal, (artifact_input, descriptor) in enumerate(
                zip(self._artifact_inputs, self.artifacts, strict=True)
            ):
                if artifact_input.descriptor(ordinal) != descriptor:
                    raise ValueError("raw capture artifact bytes are stale")

    def to_payload(self) -> dict[str, Any]:
        return {
            "capture_id": self.capture_id,
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "executive_epoch_id": self.executive_epoch_id,
            "capture_kind": self.capture_kind,
            "observation_id": self.observation_id,
            "assignment_id": self.assignment_id,
            "provenance": deep_thaw(self.provenance),
            "completion": (
                None if self.completion is None else deep_thaw(self.completion)
            ),
            "artifacts": [artifact.to_payload() for artifact in self.artifacts],
        }

    def store_record(self) -> dict[str, Any]:
        payload = self.to_payload()
        payload.pop("project_id")
        payload.pop("artifacts")
        return payload

    def verify_prepared(self) -> None:
        if type(self) is not RawCaptureRecord:
            raise ValueError("RawCaptureRecord subclasses have no commit authority")
        if not self._artifact_inputs:
            raise ValueError("raw capture commit requires prepared custody")
        self.__post_init__()


def prepare_raw_capture(
    store: WorkspaceStore,
    *,
    mission_id: str,
    executive_epoch_id: str | None,
    capture_kind: str,
    observation_id: str,
    assignment_id: str,
    provenance: Mapping[str, Any],
    artifacts: Sequence[RawCaptureArtifactInput],
    completion: Mapping[str, Any] | None = None,
) -> RawCaptureRecord:
    """Prepare factual custody without requiring the producing epoch to be current."""

    if type(store) is not WorkspaceStore:
        raise TypeError("prepare_raw_capture requires the owning WorkspaceStore")
    artifact_inputs = tuple(artifacts)
    if any(type(item) is not RawCaptureArtifactInput for item in artifact_inputs):
        raise TypeError("artifacts require exact RawCaptureArtifactInput values")
    descriptors = tuple(
        item.descriptor(ordinal) for ordinal, item in enumerate(artifact_inputs)
    )
    capture_id = canonical_raw_capture_id(
        project_id=store.project_id,
        capture_kind=capture_kind,
        observation_id=observation_id,
    )
    provisional = {
        "capture_id": capture_id,
        "project_id": store.project_id,
        "mission_id": mission_id,
        "executive_epoch_id": executive_epoch_id,
        "capture_kind": capture_kind,
        "observation_id": observation_id,
        "assignment_id": assignment_id,
        "provenance": deep_thaw(
            _require_json_mapping(provenance, "provenance")
        ),
        "completion": (
            None
            if completion is None
            else deep_thaw(_require_json_mapping(completion, "completion"))
        ),
        "artifacts": [item.to_payload() for item in descriptors],
    }
    digest = _sha256(provisional)
    return RawCaptureRecord(
        capture_id=capture_id,
        project_id=store.project_id,
        mission_id=mission_id,
        executive_epoch_id=executive_epoch_id,
        capture_kind=capture_kind,
        observation_id=observation_id,
        assignment_id=assignment_id,
        provenance=provenance,
        completion=completion,
        artifacts=descriptors,
        digest_sha256=digest,
        _artifact_inputs=artifact_inputs,
    )


def commit_raw_capture(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    record: RawCaptureRecord,
    lease: WriterLease,
    actor: str,
    command_id: str | None = None,
) -> CommandOutcome:
    """Install exact artifacts and commit one immutable factual capture."""

    if type(record) is not RawCaptureRecord:
        raise TypeError("commit_raw_capture requires an exact RawCaptureRecord")
    record.verify_prepared()
    if store.project_id != record.project_id:
        raise ValueError("raw capture targets another project")
    installed_by_digest: dict[str, BlobRecord] = {}
    for artifact_input, descriptor in zip(
        record._artifact_inputs, record.artifacts, strict=True
    ):
        installed = cas.ingest_bytes(
            artifact_input.content_bytes,
            original_name=artifact_input.logical_name,
            media_type=artifact_input.media_type,
            encoding=artifact_input.encoding,
        )
        if installed.record.sha256 != descriptor.blob_sha256:
            raise WorkspaceIntegrityError("raw capture CAS installation changed digest")
        available = replace(
            installed.record,
            availability_state="verified_available",
        )
        previous = installed_by_digest.get(available.sha256)
        if previous is not None and (
            previous.media_type != available.media_type
            or previous.encoding != available.encoding
        ):
            raise ValueError(
                "same raw bytes cannot carry conflicting physical Blob metadata"
            )
        installed_by_digest.setdefault(available.sha256, available)
    return store.commit_raw_capture(
        record=record.store_record(),
        artifacts=tuple(item.to_payload() for item in record.artifacts),
        blobs=tuple(installed_by_digest[key] for key in sorted(installed_by_digest)),
        lease=lease,
        command_id=(
            command_id or f"raw-capture:{record.capture_id}:{record.digest_sha256}"
        ),
        actor=_require_text(actor, "actor"),
    )


def read_raw_capture(
    store: WorkspaceStore, *, capture_id: str
) -> RawCaptureRecord:
    """Read one capture and its ordered immutable CAS descriptors."""

    stored = store.read_raw_capture(_require_text(capture_id, "capture_id"))
    raw_record = stored["record"]
    raw_artifacts = tuple(stored["artifacts"])
    descriptors = tuple(
        RawCaptureArtifactDescriptor(
            ordinal=int(item["ordinal"]),
            role=str(item["role"]),
            logical_name=str(item["logical_name"]),
            blob_sha256=str(item["blob_sha256"]),
        )
        for item in raw_artifacts
    )
    payload = {
        "capture_id": raw_record["capture_id"],
        "project_id": raw_record["project_id"],
        "mission_id": raw_record["mission_id"],
        "executive_epoch_id": raw_record["executive_epoch_id"],
        "capture_kind": raw_record["capture_kind"],
        "observation_id": raw_record["observation_id"],
        "assignment_id": raw_record["assignment_id"],
        "provenance": deep_thaw(raw_record["provenance"]),
        "completion": (
            None
            if raw_record["completion"] is None
            else deep_thaw(raw_record["completion"])
        ),
        "artifacts": [item.to_payload() for item in descriptors],
    }
    return RawCaptureRecord(
        capture_id=str(raw_record["capture_id"]),
        project_id=str(raw_record["project_id"]),
        mission_id=str(raw_record["mission_id"]),
        executive_epoch_id=(
            None
            if raw_record["executive_epoch_id"] is None
            else str(raw_record["executive_epoch_id"])
        ),
        capture_kind=str(raw_record["capture_kind"]),
        observation_id=str(raw_record["observation_id"]),
        assignment_id=str(raw_record["assignment_id"]),
        provenance=raw_record["provenance"],
        completion=raw_record["completion"],
        artifacts=descriptors,
        digest_sha256=_sha256(payload),
        created_at=str(raw_record["created_at"]),
    )


def read_raw_capture_artifact(
    store: WorkspaceStore,
    *,
    cas: EvidenceCAS,
    mission_id: str,
    capture_id: str,
    artifact_ordinal: int,
) -> RawCaptureArtifactContent:
    """Read exact raw bytes without requiring or creating Evidence meaning."""

    if type(store) is not WorkspaceStore:
        raise TypeError("read_raw_capture_artifact requires the owning WorkspaceStore")
    if type(cas) is not EvidenceCAS:
        raise TypeError("read_raw_capture_artifact requires the owning EvidenceCAS")
    descriptor, content_bytes = store.read_raw_capture_artifact_bytes(
        cas=cas,
        mission_id=_require_text(mission_id, "mission_id"),
        capture_id=_require_text(capture_id, "capture_id"),
        artifact_ordinal=_require_nonnegative_int(
            artifact_ordinal, "artifact_ordinal"
        ),
    )
    if set(descriptor) != {
        "capture_id",
        "mission_id",
        "artifact_ordinal",
        "role",
        "logical_name",
        "blob_sha256",
        "media_type",
        "encoding",
    }:
        raise WorkspaceIntegrityError(
            "raw artifact read returned a noncanonical custody descriptor"
        )
    artifact = RawCaptureArtifactDescriptor(
        ordinal=int(descriptor["artifact_ordinal"]),
        role=str(descriptor["role"]),
        logical_name=str(descriptor["logical_name"]),
        blob_sha256=str(descriptor["blob_sha256"]),
    )
    return RawCaptureArtifactContent(
        capture_id=str(descriptor["capture_id"]),
        mission_id=str(descriptor["mission_id"]),
        artifact=artifact,
        media_type=str(descriptor["media_type"]),
        encoding=(
            str(descriptor["encoding"])
            if descriptor["encoding"] is not None
            else None
        ),
        content_bytes=content_bytes,
    )


@dataclass(frozen=True, slots=True)
class CaptureScope:
    """One ordered exact locator into a captured artifact."""

    capture_id: str
    artifact_ordinal: int
    exact_scope: str | Mapping[str, Any]

    def __post_init__(self) -> None:
        _require_text(self.capture_id, "capture_scope.capture_id")
        _require_nonnegative_int(
            self.artifact_ordinal, "capture_scope.artifact_ordinal"
        )
        if isinstance(self.exact_scope, str):
            object.__setattr__(
                self,
                "exact_scope",
                deep_freeze(
                    {
                        "description": _require_text(
                            self.exact_scope, "capture_scope.exact_scope"
                        )
                    }
                ),
            )
        elif isinstance(self.exact_scope, Mapping):
            object.__setattr__(
                self,
                "exact_scope",
                _require_json_mapping(
                    self.exact_scope, "capture_scope.exact_scope"
                ),
            )
        else:
            raise TypeError("capture_scope.exact_scope must be text or a mapping")

    def to_payload(self, source_ordinal: int) -> dict[str, Any]:
        return {
            "source_ordinal": _require_nonnegative_int(
                source_ordinal, "source_ordinal"
            ),
            "capture_id": self.capture_id,
            "artifact_ordinal": self.artifact_ordinal,
            "exact_scope": deep_thaw(self.exact_scope),
        }


@dataclass(frozen=True, slots=True)
class InterpretedOwnerReference:
    """One exact Evidence or Candidate revision used as a synthesis premise."""

    kind: str
    identity: str
    revision: int
    payload_sha256: str

    def __post_init__(self) -> None:
        if self.kind not in {"evidence", "candidate"}:
            raise ValueError(
                "interpreted synthesis inputs must be Evidence or Candidate revisions"
            )
        _require_text(self.identity, "interpreted_owner_reference.identity")
        _require_positive_int(
            self.revision, "interpreted_owner_reference.revision"
        )
        _require_digest(
            self.payload_sha256, "interpreted_owner_reference.payload_sha256"
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "identity": self.identity,
            "revision": self.revision,
            "payload_sha256": self.payload_sha256,
        }


@dataclass(frozen=True, slots=True)
class EvidenceMeaningRecord:
    """One independently correctable Evidence revision and exact sources."""

    evidence: EvidenceItemRevision
    sources: tuple[CaptureScope, ...]
    interpreted_inputs: tuple[InterpretedOwnerReference, ...]
    payload_digest: str
    expected_head_revision: int | None
    expected_head_payload_digest: str | None
    expected_dependency_heads: Mapping[str, tuple[int, str]]
    _authority: DirectExecutiveEpochAuthority | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if type(self.evidence) is not EvidenceItemRevision:
            raise TypeError("Evidence meaning requires EvidenceItemRevision")
        if self.evidence.subtype != EVIDENCE_MEANING_SUBTYPE:
            raise ValueError("Evidence meaning has the wrong subtype")
        if self.evidence.blob_roles:
            raise ValueError("Evidence meaning must reference capture scopes, not copy blobs")
        if self.evidence.availability_state != "verified_available":
            raise ValueError("Evidence meaning revision must be readable")
        if bool(self.sources) == bool(self.interpreted_inputs):
            raise ValueError(
                "Evidence meaning requires exactly one source route: capture scopes "
                "or interpreted synthesis inputs"
            )
        source_payloads = tuple(
            source.to_payload(ordinal) for ordinal, source in enumerate(self.sources)
        )
        source_keys = tuple(canonical_json_bytes(item) for item in source_payloads)
        if len(source_keys) != len(set(source_keys)):
            raise ValueError("Evidence capture sources must be exact and unique")
        if any(
            type(item) is not InterpretedOwnerReference
            for item in self.interpreted_inputs
        ):
            raise TypeError(
                "derived Evidence inputs require exact InterpretedOwnerReference values"
            )
        input_payloads = tuple(item.to_payload() for item in self.interpreted_inputs)
        input_keys = tuple(canonical_json_bytes(item) for item in input_payloads)
        if self.interpreted_inputs and (
            len(self.interpreted_inputs) < 2 or len(input_keys) != len(set(input_keys))
        ):
            raise ValueError(
                "derived Evidence requires at least two distinct interpreted owner inputs"
            )
        if (self.expected_head_revision is None) != (
            self.expected_head_payload_digest is None
        ):
            raise ValueError("expected Evidence head revision and digest travel together")
        if self.expected_head_revision is not None:
            _require_positive_int(self.expected_head_revision, "expected_head_revision")
            _require_digest(
                self.expected_head_payload_digest,
                "expected_head_payload_digest",
            )
        if self._authority is not None:
            target_revision = (
                1
                if self.expected_head_revision is None
                else self.expected_head_revision + 1
            )
            if self.evidence.revision != target_revision:
                raise ValueError("Evidence meaning revision is not contiguous")
        normalized_dependencies = _normalize_dependency_heads(
            self.expected_dependency_heads
        )
        object.__setattr__(self, "expected_dependency_heads", normalized_dependencies)
        if self.payload_digest != _sha256(self.evidence.to_payload()):
            raise ValueError("Evidence meaning payload digest is stale")
        if self._authority is not None:
            if type(self._authority) is not DirectExecutiveEpochAuthority:
                raise TypeError(
                    "Evidence meaning requires direct Executive Epoch authority"
                )
            self._authority.verify_integrity()

    @property
    def evidence_id(self) -> str:
        return self.evidence.evidence_id

    @property
    def revision(self) -> int:
        return self.evidence.revision

    def verify_prepared(self) -> None:
        if type(self) is not EvidenceMeaningRecord:
            raise ValueError("EvidenceMeaningRecord subclasses have no authority")
        if self._authority is None:
            raise ValueError("Evidence meaning commit requires prepared interpretation")
        self.__post_init__()


def _normalize_dependency_heads(
    heads: Mapping[str, tuple[int, str]] | None,
) -> Mapping[str, tuple[int, str]]:
    if heads is None:
        return deep_freeze({})
    if not isinstance(heads, Mapping):
        raise TypeError("expected_dependency_heads must be a mapping")
    normalized: dict[str, tuple[int, str]] = {}
    for key, value in heads.items():
        name = _require_text(key, "dependency owner key")
        if (
            not isinstance(value, Sequence)
            or isinstance(value, (str, bytes))
            or len(value) != 2
        ):
            raise ValueError("dependency head must be (revision, payload_digest)")
        revision = _require_positive_int(value[0], f"{name}.revision")
        digest = _require_digest(value[1], f"{name}.payload_digest")
        normalized[name] = (revision, digest)
    return deep_freeze(dict(sorted(normalized.items())))


def _optional_strings(values: Sequence[str], label: str) -> tuple[str, ...]:
    return _require_strings(values, label, nonempty=False)


def prepare_evidence_meaning(
    *,
    authority: DirectExecutiveEpochAuthority,
    evidence_id: str,
    statement: str,
    exact_scope: str,
    strength: str,
    semantic_role: str,
    authority_basis: str,
    sources: Sequence[CaptureScope],
    non_inferences: Sequence[str],
    interpreted_inputs: Sequence[InterpretedOwnerReference] = (),
    objects: Sequence[str] = (),
    hypotheses: Sequence[str] = (),
    domain: str | None = None,
    normalization: str | None = None,
    quantifiers: str | None = None,
    dependencies: Sequence[Mapping[str, Any]] = (),
    limitations: Sequence[str] = (),
    parent_bet_outcome: str | None = None,
    decision_consequence: str | None = None,
    standing: str | None = None,
    expected_head_revision: int | None = None,
    expected_head_payload_digest: str | None = None,
    expected_dependency_heads: Mapping[str, tuple[int, str]] | None = None,
    security_classification: str = "workspace_internal",
    retention: str = "mission_evidence_meaning",
) -> EvidenceMeaningRecord:
    """Prepare one sparse Evidence meaning under current executive authority."""

    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError("Evidence meaning requires direct Executive Epoch authority")
    authority.verify_integrity()
    if (expected_head_revision is None) != (expected_head_payload_digest is None):
        raise ValueError("expected Evidence head revision and digest travel together")
    revision = 1 if expected_head_revision is None else expected_head_revision + 1
    subject: dict[str, Any] = {
        "mission_id": authority.mission_id,
        "statement": _require_text(statement, "statement"),
        "semantic_role": _require_text(semantic_role, "semantic_role"),
        "authority_basis": _require_text(authority_basis, "authority_basis"),
    }
    optional_sequences = (
        ("objects", objects),
        ("hypotheses", hypotheses),
    )
    for key, values in optional_sequences:
        normalized = _optional_strings(values, key)
        if normalized:
            subject[key] = list(normalized)
    for key, value in (
        ("domain", domain),
        ("normalization", normalization),
        ("quantifiers", quantifiers),
        ("parent_bet_outcome", parent_bet_outcome),
        ("decision_consequence", decision_consequence),
        ("standing", standing),
    ):
        if value is not None:
            subject[key] = _require_text(value, key)
    dependency_payloads = tuple(
        deep_thaw(_require_json_mapping(item, f"dependencies[{index}]"))
        for index, item in enumerate(dependencies)
    )
    if dependency_payloads:
        subject["dependencies"] = list(dependency_payloads)
    source_records = tuple(sources)
    if any(type(item) is not CaptureScope for item in source_records):
        raise TypeError("sources require exact CaptureScope values")
    supplied_interpreted_inputs = tuple(interpreted_inputs)
    if any(
        type(item) is not InterpretedOwnerReference
        for item in supplied_interpreted_inputs
    ):
        raise TypeError(
            "interpreted_inputs require exact InterpretedOwnerReference values"
        )
    interpreted_records = tuple(
        sorted(
            supplied_interpreted_inputs,
            key=lambda item: (
                item.kind,
                item.identity,
                item.revision,
                item.payload_sha256,
            ),
        )
    )
    if interpreted_records:
        subject["interpreted_owner_inputs"] = [
            item.to_payload()
            for item in interpreted_records
        ]
    evidence = EvidenceItemRevision(
        evidence_id=_require_text(evidence_id, "evidence_id"),
        revision=revision,
        subtype=EVIDENCE_MEANING_SUBTYPE,
        subject=subject,
        exact_scope=_require_text(exact_scope, "exact_scope"),
        rigor=_require_text(strength, "strength"),
        limitations=_optional_strings(limitations, "limitations"),
        non_inferences=_require_strings(non_inferences, "non_inferences"),
        security_classification=_require_text(
            security_classification, "security_classification"
        ),
        retention=_require_text(retention, "retention"),
        blob_roles=(),
        availability_state="verified_available",
    )
    payload_digest = _sha256(evidence.to_payload())
    normalized_heads = _normalize_dependency_heads(expected_dependency_heads)
    return EvidenceMeaningRecord(
        evidence=evidence,
        sources=source_records,
        interpreted_inputs=interpreted_records,
        payload_digest=payload_digest,
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        expected_dependency_heads=normalized_heads,
        _authority=authority,
    )


def commit_evidence_meaning(
    store: WorkspaceStore,
    *,
    record: EvidenceMeaningRecord,
    lease: WriterLease,
    actor: str,
    command_id: str | None = None,
) -> CommandOutcome:
    """Commit one Evidence head without copying its capture bytes."""

    if type(record) is not EvidenceMeaningRecord:
        raise TypeError("commit_evidence_meaning requires EvidenceMeaningRecord")
    record.verify_prepared()
    assert record._authority is not None
    return store.commit_evidence_meaning_revision(
        executive_epoch_id=record._authority.executive_epoch_id,
        record=record.evidence,
        sources=tuple(
            source.to_payload(ordinal)
            for ordinal, source in enumerate(record.sources)
        ),
        interpreted_inputs=tuple(
            item.to_payload() for item in record.interpreted_inputs
        ),
        expected_head_revision=record.expected_head_revision,
        expected_head_payload_digest=record.expected_head_payload_digest,
        expected_dependency_heads={
            key: (int(value[0]), str(value[1]))
            for key, value in record.expected_dependency_heads.items()
        },
        lease=lease,
        command_id=(
            command_id
            or f"evidence-meaning:{record.evidence_id}:r{record.revision}:{record.payload_digest}"
        ),
        actor=_require_text(actor, "actor"),
        expected_canonical_authority_digest=(
            record._authority.canonical_authority_digest
        ),
    )


def _evidence_from_payload(payload: Mapping[str, Any]) -> EvidenceItemRevision:
    return EvidenceItemRevision(
        evidence_id=str(payload["evidence_id"]),
        revision=int(payload["revision"]),
        subtype=str(payload["subtype"]),
        subject=payload["subject"],
        exact_scope=str(payload["exact_scope"]),
        rigor=str(payload["rigor"]),
        limitations=tuple(payload["limitations"]),
        non_inferences=tuple(payload["non_inferences"]),
        security_classification=str(payload["security_classification"]),
        retention=str(payload["retention"]),
        blob_roles=tuple(tuple(item) for item in payload["blob_roles"]),
        availability_state=str(payload["availability_state"]),
        canonical_effect=str(payload["canonical_effect"]),
    )


def read_evidence_meaning(
    store: WorkspaceStore,
    *,
    evidence_id: str,
    revision: int | None = None,
) -> EvidenceMeaningRecord:
    """Read one independent Evidence meaning and its ordered capture scopes."""

    stored = store.read_evidence_meaning_revision(
        _require_text(evidence_id, "evidence_id"), revision=revision
    )
    evidence = _evidence_from_payload(stored["record"])
    if evidence.subtype != EVIDENCE_MEANING_SUBTYPE:
        raise WorkspaceIntegrityError("requested Evidence is not an Evidence meaning")
    sources = tuple(
        CaptureScope(
            capture_id=str(item["capture_id"]),
            artifact_ordinal=int(item["artifact_ordinal"]),
            exact_scope=item["exact_scope"],
        )
        for item in stored["sources"]
    )
    if any(
        int(item["source_ordinal"]) != ordinal
        for ordinal, item in enumerate(stored["sources"])
    ):
        raise WorkspaceIntegrityError("Evidence capture sources are not contiguous")
    interpreted_inputs = tuple(
        InterpretedOwnerReference(
            kind=str(item["kind"]),
            identity=str(item["identity"]),
            revision=int(item["revision"]),
            payload_sha256=str(item["payload_sha256"]),
        )
        for item in stored.get("interpreted_inputs", ())
    )
    return EvidenceMeaningRecord(
        evidence=evidence,
        sources=sources,
        interpreted_inputs=interpreted_inputs,
        payload_digest=str(stored["payload_digest"]),
        expected_head_revision=None,
        expected_head_payload_digest=None,
        expected_dependency_heads={},
    )


@dataclass(frozen=True, slots=True)
class CaptureScopeAnnotationRecord:
    """Optional revisable neutral-material annotation; never Evidence meaning."""

    annotation_id: str
    revision: int
    capture_id: str
    exact_scope: Mapping[str, Any]
    lifecycle: str
    payload_digest: str
    expected_head_revision: int | None
    expected_head_payload_digest: str | None
    dependency_heads: Mapping[str, tuple[int, str]]
    created_actor: str | None = None
    created_epoch_id: str | None = None
    created_at: str | None = None
    _authority: DirectExecutiveEpochAuthority | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        _require_text(self.annotation_id, "annotation_id")
        _require_positive_int(self.revision, "annotation revision")
        _require_text(self.capture_id, "annotation capture_id")
        scope = _require_json_mapping(self.exact_scope, "annotation exact_scope")
        if not scope:
            raise ValueError("annotation exact_scope must not be empty")
        object.__setattr__(self, "exact_scope", scope)
        if self.lifecycle not in {"active", "removed"}:
            raise ValueError("annotation lifecycle must be active or removed")
        if (self.expected_head_revision is None) != (
            self.expected_head_payload_digest is None
        ):
            raise ValueError("annotation expected revision and digest travel together")
        if self.expected_head_revision is not None:
            _require_positive_int(
                self.expected_head_revision, "annotation expected revision"
            )
            _require_digest(
                self.expected_head_payload_digest,
                "annotation expected payload digest",
            )
        object.__setattr__(
            self,
            "dependency_heads",
            _normalize_dependency_heads(self.dependency_heads),
        )
        if self.payload_digest != _sha256(self.semantic_payload()):
            raise ValueError("capture annotation payload digest is stale")
        if self._authority is not None:
            expected_revision = (
                1
                if self.expected_head_revision is None
                else self.expected_head_revision + 1
            )
            if self.revision != expected_revision:
                raise ValueError("capture annotation revision authority is stale")
            if type(self._authority) is not DirectExecutiveEpochAuthority:
                raise TypeError(
                    "capture annotation requires direct Executive Epoch authority"
                )
            self._authority.verify_integrity()

    def semantic_payload(self) -> dict[str, Any]:
        return {
            "annotation_id": self.annotation_id,
            "capture_id": self.capture_id,
            "exact_scope": deep_thaw(self.exact_scope),
            "lifecycle": self.lifecycle,
        }

    @property
    def annotation_kind(self) -> str:
        return "reviewed-no-current-semantic-delta"

    def verify_prepared(self) -> None:
        if type(self) is not CaptureScopeAnnotationRecord:
            raise ValueError("capture annotation subclasses have no authority")
        if self._authority is None:
            raise ValueError("annotation commit requires prepared executive judgment")
        self.__post_init__()


def prepare_capture_scope_annotation(
    *,
    authority: DirectExecutiveEpochAuthority,
    annotation_id: str,
    capture_id: str,
    exact_scope: Mapping[str, Any],
    lifecycle: str,
    expected_head_revision: int | None = None,
    expected_head_payload_digest: str | None = None,
    dependency_heads: Mapping[str, tuple[int, str]] | None = None,
) -> CaptureScopeAnnotationRecord:
    """Prepare the optional exact-scope neutral-material annotation."""

    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError("capture annotation requires direct Executive Epoch authority")
    authority.verify_integrity()
    scope = _require_json_mapping(exact_scope, "annotation exact_scope")
    semantic_payload = {
        "annotation_id": _require_text(annotation_id, "annotation_id"),
        "capture_id": _require_text(capture_id, "capture_id"),
        "exact_scope": deep_thaw(scope),
        "lifecycle": lifecycle,
    }
    return CaptureScopeAnnotationRecord(
        annotation_id=annotation_id,
        revision=(
            1
            if expected_head_revision is None
            else expected_head_revision + 1
        ),
        capture_id=capture_id,
        exact_scope=scope,
        lifecycle=lifecycle,
        payload_digest=_sha256(semantic_payload),
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        dependency_heads=_normalize_dependency_heads(dependency_heads),
        _authority=authority,
    )


def commit_capture_scope_annotation(
    store: WorkspaceStore,
    *,
    record: CaptureScopeAnnotationRecord,
    lease: WriterLease,
    actor: str,
    command_id: str | None = None,
) -> CommandOutcome:
    """Commit or remove the annotation without creating Evidence or workflow state."""

    if type(record) is not CaptureScopeAnnotationRecord:
        raise TypeError("capture annotation commit requires its exact record")
    record.verify_prepared()
    assert record._authority is not None
    return store.commit_capture_scope_annotation_revision(
        executive_epoch_id=record._authority.executive_epoch_id,
        annotation_id=record.annotation_id,
        capture_id=record.capture_id,
        exact_scope=deep_thaw(record.exact_scope),
        lifecycle=record.lifecycle,
        created_epoch_id=record._authority.executive_epoch_id,
        expected_head_revision=record.expected_head_revision,
        expected_head_payload_digest=record.expected_head_payload_digest,
        dependency_heads=record.dependency_heads,
        lease=lease,
        command_id=(
            command_id
            or f"capture-annotation:{record.annotation_id}:r{record.revision}:{record.payload_digest}"
        ),
        actor=_require_text(actor, "actor"),
        expected_canonical_authority_digest=(
            record._authority.canonical_authority_digest
        ),
    )


def read_capture_scope_annotation(
    store: WorkspaceStore,
    *,
    annotation_id: str,
    revision: int | None = None,
) -> CaptureScopeAnnotationRecord:
    """Read the current or one historical annotation revision."""

    stored = store.read_capture_scope_annotation(
        _require_text(annotation_id, "annotation_id"), revision=revision
    )
    return CaptureScopeAnnotationRecord(
        annotation_id=str(stored["annotation_id"]),
        revision=int(stored["revision"]),
        capture_id=str(stored["capture_id"]),
        exact_scope=stored["exact_scope"],
        lifecycle=str(stored["lifecycle"]),
        payload_digest=str(stored["payload_digest"]),
        expected_head_revision=None,
        expected_head_payload_digest=None,
        dependency_heads={},
        created_actor=str(stored["created_actor"]),
        created_epoch_id=str(stored["created_epoch_id"]),
        created_at=str(stored["created_at"]),
    )


__all__ = [
    "EVIDENCE_MEANING_SUBTYPE",
    "NATIVE_MATERIAL_EVIDENCE_SUBTYPE",
    "NATIVE_MATERIAL_LINEAGE_SCHEMA_VERSION",
    "CaptureScope",
    "CaptureScopeAnnotationRecord",
    "CapturedNativeMaterial",
    "EvidenceMeaningRecord",
    "InterpretedOwnerReference",
    "NativeMaterialEvidence",
    "NativeMaterialEvidenceCommit",
    "NativeMaterialInterpretation",
    "NativeMaterialLineage",
    "RawCaptureArtifactContent",
    "RawCaptureArtifactDescriptor",
    "RawCaptureArtifactInput",
    "RawCaptureRecord",
    "commit_capture_scope_annotation",
    "commit_evidence_meaning",
    "commit_raw_capture",
    "commit_captured_native_material",
    "commit_native_material_evidence",
    "commit_native_material_interpretation",
    "prepare_evidence_meaning",
    "prepare_capture_scope_annotation",
    "prepare_raw_capture",
    "prepare_captured_native_material",
    "prepare_native_material_interpretation",
    "read_evidence_meaning",
    "read_capture_scope_annotation",
    "read_raw_capture",
    "read_raw_capture_artifact",
    "read_native_material_lineage",
]
