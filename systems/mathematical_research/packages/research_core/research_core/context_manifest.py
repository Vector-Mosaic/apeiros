"""Durable executive-authored Context manifest document contract.

Schema validation and ``ContextManifest`` reissuance prove durable document
meaning only.  Live authority belongs to the process-sealed ``ComposedContext``
that binds an exact source catalog, Session assignment, selection policy, and
semantic-output contract; persisted JSON can therefore reopen after restart
without becoming live selection authority.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations


CONTEXT_MANIFEST_SCHEMA_VERSION = 1
CONTEXT_MANIFEST_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_context_manifest.v1.schema.json"
)
CONTEXT_PROFILES = frozenset({"executive_authored_complete_partition"})
NATIVE_CONTEXT_JUDGMENT_SCHEMA_VERSION = 1

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_REFERENCE_KEYS = {"kind", "identity", "revision", "payload_sha256"}
_INPUT_KEYS = {"kind", "identity", "revision"}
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
_RESOLUTION_REQUIREMENT_KEYS = {
    "relation_id",
    "requirement_evidence_id",
    "requirement_revision",
    "requirement_kind",
}
_REQUIRED_INVALIDATIONS = {
    "canonical_baseline_changed",
    "projection_bundle_changed",
    "mission_bundle_changed",
    "catalog_changed",
    "assignment_changed",
    "selection_policy_changed",
    "authored_selection_changed",
    "executive_epoch_authority_changed",
    "execution_policy_changed",
    "semantic_contract_changed",
}


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code=code, location=location, message=message),
    )


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _schema(
    repo_root: Path | str | None,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    root = _default_repo_root() if repo_root is None else Path(repo_root).resolve()
    path = (root / CONTEXT_MANIFEST_SCHEMA_REPO_PATH).resolve()
    try:
        path.relative_to(root)
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeError, TypeError, ValueError) as exc:
        return None, None, _failure(
            "context_manifest_schema_invalid", str(path), str(exc)
        )
    return schema, _sha256(raw), None


def context_manifest_schema_digest(repo_root: Path | str | None = None) -> str:
    _, digest, failed = _schema(repo_root)
    if failed is not None or digest is None:
        assert failed is not None and failed.failure is not None
        raise ValueError(failed.failure.message)
    return digest


@dataclass(frozen=True, slots=True)
class ContextManifest:
    """One deeply immutable, structurally valid durable manifest document."""

    document: Mapping[str, Any]
    digest_sha256: str
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.mathematical_effect != "none":
            raise ValueError("Context manifests cannot change mathematical state")
        expected = _sha256(canonical_json_bytes(self.document))
        if self.digest_sha256 != expected:
            raise ValueError("Context manifest digest does not match its document")


@dataclass(frozen=True, slots=True)
class NativeContextJudgment:
    """One material, role-optimal native Context judgment.

    Unlike the frozen formal manifest, this record is deliberately not a
    partition of an enumerated universe.  It names the material made active
    for one assignment, the dependencies whose change can stale that
    judgment, and any omission the Executive considers worth preserving.
    """

    document: Mapping[str, Any]
    digest_sha256: str
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        _validate_native_context_judgment(self.document)
        if self.mathematical_effect != "none":
            raise ValueError("native Context judgment has no mathematical effect")
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("native Context judgment digest is stale")

    def verify_issued(self) -> None:
        if type(self) is not NativeContextJudgment:
            raise ValueError("native Context judgment subclasses have no authority")
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class NativeContextStaleness:
    """Dependency-local freshness result for one native Context judgment."""

    stale_dependencies: tuple[Mapping[str, Any], ...]
    current: bool

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "stale_dependencies",
            tuple(deep_freeze(item) for item in self.stale_dependencies),
        )
        if self.current != (not self.stale_dependencies):
            raise ValueError("native Context staleness result is inconsistent")


_NATIVE_CONTEXT_KEYS = {
    "schema_version",
    "kind",
    "context_id",
    "project_id",
    "mission_id",
    "mission_revision",
    "mission_bundle_sha256",
    "assignment_kind",
    "assignment_id",
    "assignment_revision",
    "assignment_sha256",
    "executive_epoch_id",
    "executive_epoch_authority_sha256",
    "source_sha256",
    "subject",
    "active_material_references",
    "invalidation_dependencies",
    "known_omissions",
    "independence_treatment",
    "authored_at",
    "canonical_effect",
    "mathematical_effect",
}


def _validate_native_context_judgment(document: Mapping[str, Any]) -> None:
    if not isinstance(document, Mapping) or set(document) != _NATIVE_CONTEXT_KEYS:
        raise ValueError("native Context judgment has the wrong closed shape")
    if (
        document["schema_version"] != NATIVE_CONTEXT_JUDGMENT_SCHEMA_VERSION
        or document["kind"] != "native_context_judgment"
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
    ):
        raise ValueError("native Context judgment identity/effect is invalid")
    for name in (
        "context_id",
        "project_id",
        "mission_id",
        "mission_bundle_sha256",
        "assignment_kind",
        "assignment_id",
        "assignment_sha256",
        "executive_epoch_id",
        "executive_epoch_authority_sha256",
        "source_sha256",
        "authored_at",
    ):
        value = document[name]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be nonempty")
    for name in (
        "mission_bundle_sha256",
        "assignment_sha256",
        "executive_epoch_authority_sha256",
        "source_sha256",
    ):
        if _SHA256_RE.fullmatch(str(document[name])) is None:
            raise ValueError(f"{name} must be a lowercase SHA-256")
    for name in ("mission_revision", "assignment_revision"):
        value = document[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be positive")
    subject = document["subject"]
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("native Context subject must be nonempty text")
    active_items = document["active_material_references"]
    if isinstance(active_items, (str, bytes)) or not isinstance(active_items, Sequence):
        raise TypeError("active_material_references must be a sequence")
    active = []
    for index, item in enumerate(active_items):
        if not isinstance(item, Mapping) or set(item) != {"reference", "why"}:
            raise ValueError(
                f"active_material_references[{index}] has the wrong closed shape"
            )
        active.append(_reference_key(item["reference"]))
        if not isinstance(item["why"], str) or not item["why"].strip():
            raise ValueError(f"active_material_references[{index}].why must be nonempty")
    if not active:
        raise ValueError("native Context must make at least one material reference active")
    if len(active) != len(set(active)) or active != sorted(active):
        raise ValueError("active material references must be unique and sorted")
    dependencies = document["invalidation_dependencies"]
    if isinstance(dependencies, (str, bytes)) or not isinstance(dependencies, Sequence):
        raise TypeError("invalidation_dependencies must be a sequence")
    dependency_keys: list[tuple[str, str, int, str]] = []
    for index, item in enumerate(dependencies):
        if not isinstance(item, Mapping) or set(item) != {
            "reference",
            "change_that_matters",
            "dependent_judgment",
        }:
            raise ValueError(
                f"invalidation_dependencies[{index}] has the wrong closed shape"
            )
        dependency_keys.append(_reference_key(item["reference"]))
        for name in ("change_that_matters", "dependent_judgment"):
            if not isinstance(item[name], str) or not item[name].strip():
                raise ValueError(
                    f"invalidation_dependencies[{index}].{name} must be nonempty"
                )
    if len(dependency_keys) != len(set(dependency_keys)):
        raise ValueError("invalidation_dependencies contains duplicates")
    if dependency_keys != sorted(dependency_keys):
        raise ValueError("invalidation_dependencies must be deterministically sorted")
    omissions = document["known_omissions"]
    if isinstance(omissions, (str, bytes)) or not isinstance(omissions, Sequence):
        raise TypeError("known_omissions must be a sequence")
    normalized = []
    for index, item in enumerate(omissions):
        if not isinstance(item, Mapping) or set(item) != {
            "description",
            "possible_consequence",
        }:
            raise ValueError(f"known_omissions[{index}] has the wrong closed shape")
        for name in ("description", "possible_consequence"):
            if not isinstance(item[name], str) or not item[name].strip():
                raise ValueError(f"known_omissions[{index}].{name} must be nonempty")
        normalized.append(canonical_json_bytes(item))
    if len(normalized) != len(set(normalized)):
        raise ValueError("known_omissions contains duplicates")
    independence = document["independence_treatment"]
    if independence is not None:
        if not isinstance(independence, Mapping) or set(independence) != {
            "purpose",
            "temporarily_withheld",
            "collision_condition",
        }:
            raise ValueError("independence_treatment has the wrong closed shape")
        withheld = independence["temporarily_withheld"]
        if isinstance(withheld, (str, bytes)) or not isinstance(withheld, Sequence):
            raise ValueError(
                "independence_treatment.temporarily_withheld must be a string sequence"
            )
        normalized_withheld = []
        for index, item in enumerate(withheld):
            if not isinstance(item, str) or not item.strip():
                raise ValueError(
                    f"independence_treatment.temporarily_withheld[{index}] must be nonempty"
                )
            normalized_withheld.append(item)
        if len(normalized_withheld) != len(set(normalized_withheld)):
            raise ValueError(
                "independence_treatment.temporarily_withheld contains duplicates"
            )
        for name in ("purpose", "collision_condition"):
            if not isinstance(independence[name], str) or not independence[name].strip():
                raise ValueError(f"independence_treatment.{name} must be nonempty")


def issue_native_context_judgment_document(
    document: Mapping[str, Any],
) -> NativeContextJudgment:
    """Issue the code-native judgment without invoking the formal schema lane."""

    material = deep_thaw(document)
    _validate_native_context_judgment(material)
    return NativeContextJudgment(
        document=material,
        digest_sha256=_sha256(canonical_json_bytes(material)),
    )


def assess_native_context_judgment_staleness(
    judgment: NativeContextJudgment,
    *,
    current_references: Sequence[Mapping[str, Any]],
) -> NativeContextStaleness:
    """Compare only explicitly declared invalidation dependencies.

    Changes to panorama material that the judgment does not depend upon do not
    invalidate the judgment.  This is intentional epistemic locality, not a
    claim that unrelated material was inspected or irrelevant.
    """

    if type(judgment) is not NativeContextJudgment:
        raise TypeError("staleness assessment requires NativeContextJudgment")
    judgment.verify_issued()
    current: dict[tuple[str, str], Mapping[str, Any]] = {}
    for reference in current_references:
        kind, identity, _revision, _digest = _reference_key(reference)
        key = (kind, identity)
        if key in current:
            raise ValueError("current references contain an identity collision")
        current[key] = reference
    stale: list[Mapping[str, Any]] = []
    for dependency in judgment.document["invalidation_dependencies"]:
        expected = dependency["reference"]
        kind, identity, _revision, _digest = _reference_key(expected)
        observed = current.get((kind, identity))
        if observed is None or _reference_key(observed) != _reference_key(expected):
            stale.append(
                {
                    "reference": deep_thaw(expected),
                    "change_that_matters": str(dependency["change_that_matters"]),
                    "dependent_judgment": str(dependency["dependent_judgment"]),
                    "observed_reference": (
                        None if observed is None else deep_thaw(observed)
                    ),
                }
            )
    return NativeContextStaleness(
        stale_dependencies=tuple(stale),
        current=not stale,
    )


def _reference_key(reference: Mapping[str, Any]) -> tuple[str, str, int, str]:
    if not isinstance(reference, Mapping) or set(reference) != _REFERENCE_KEYS:
        raise ValueError("reference has the wrong closed shape")
    kind = reference["kind"]
    identity = reference["identity"]
    revision = reference["revision"]
    digest = reference["payload_sha256"]
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("reference kind must be nonempty")
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("reference identity must be nonempty")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("reference revision must be positive")
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise ValueError("reference digest must be a lowercase SHA-256")
    return kind, identity, revision, digest


def context_reference_key(reference: Mapping[str, Any]) -> str:
    """Return a stable string containing the complete reference identity."""

    kind, identity, revision, digest = _reference_key(reference)
    return f"{kind}:{identity}@{revision}:{digest}"


def _selection_references(
    items: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, int, str]]:
    result: list[tuple[str, str, int, str]] = []
    for item in items:
        if not isinstance(item, Mapping) or set(item) != {"reference", "reason"}:
            raise ValueError("selection has the wrong closed shape")
        if not isinstance(item["reason"], str) or not item["reason"].strip():
            raise ValueError("selection reason must be nonempty")
        result.append(_reference_key(item["reference"]))
    if len(result) != len(set(result)):
        raise ValueError("selection contains duplicate references")
    if result != sorted(result):
        raise ValueError("selection references must be deterministically sorted")
    return result


def _reference_sequence(
    items: Sequence[Mapping[str, Any]], *, location: str
) -> list[tuple[str, str, int, str]]:
    result = [_reference_key(item) for item in items]
    if len(result) != len(set(result)):
        raise ValueError(f"{location} contains duplicate references")
    if result != sorted(result):
        raise ValueError(f"{location} must be deterministically sorted")
    return result


def _validate_semantics(document: Mapping[str, Any]) -> None:
    if document["profile"] != "executive_authored_complete_partition":
        raise ValueError("live Context profile must be executive-authored")
    for field_name in (
        "contract_schema_sha256",
        "source_sha256",
        "catalog_sha256",
        "assignment_sha256",
        "selection_policy_sha256",
        "authored_selection_sha256",
        "executive_epoch_authority_sha256",
        "execution_policy_sha256",
        "semantic_contract_sha256",
        "canonical_baseline_sha256",
        "projection_bundle_sha256",
        "mission_bundle_sha256",
        "catalog_partition_attestation",
    ):
        value = document[field_name]
        if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
            raise ValueError(f"{field_name} must be a lowercase SHA-256")
    for field_name in (
        "selection_authored_at",
        "executive_epoch_id",
        "assignment_id",
        "assignment_function",
    ):
        if not isinstance(document[field_name], str) or not document[field_name].strip():
            raise ValueError(f"{field_name} must be nonempty")
    if (
        isinstance(document["assignment_revision"], bool)
        or not isinstance(document["assignment_revision"], int)
        or document["assignment_revision"] < 1
    ):
        raise ValueError("assignment_revision must be positive")

    included = _selection_references(document["inclusions"])
    omitted = _selection_references(document["omissions"])
    universe = _reference_sequence(
        document["catalog_universe"], location="catalog universe"
    )
    identity_keys = [item[:3] for item in universe]
    if len(identity_keys) != len(set(identity_keys)):
        raise ValueError("one versioned reference identity has conflicting digests")
    if set(included) & set(omitted) or set(universe) != set(included) | set(omitted):
        raise ValueError("every catalog member must be authored exactly once")
    required = _reference_sequence(
        document["required_control_references"],
        location="required control references",
    )
    if not required or not set(required).issubset(set(included)):
        raise ValueError("every required control must be included exactly once")
    expected_attestation = _sha256(
        canonical_json_bytes(
            {
                "catalog_sha256": document["catalog_sha256"],
                "catalog_universe": document["catalog_universe"],
                "authored_selection_sha256": document["authored_selection_sha256"],
                "inclusions": document["inclusions"],
                "omissions": document["omissions"],
            }
        )
    )
    if document["catalog_partition_attestation"] != expected_attestation:
        raise ValueError("catalog partition attestation is stale")

    input_references = document["input_references"]
    input_keys: list[tuple[str, str, int]] = []
    for item in input_references:
        if not isinstance(item, Mapping):
            raise ValueError("input reference must be an object")
        expected = _EVIDENCE_INPUT_KEYS if item.get("kind") == "evidence" else _INPUT_KEYS
        if set(item) != expected:
            raise ValueError("input reference has the wrong closed shape")
        key = (item["kind"], item["identity"], item["revision"])
        if (
            not all(isinstance(value, str) and value for value in key[:2])
            or isinstance(key[2], bool)
            or not isinstance(key[2], int)
            or key[2] < 1
        ):
            raise ValueError("input reference identity is invalid")
        if item["kind"] == "evidence":
            for field_name in ("digest_sha256", "closure_digest", "blob_sha256"):
                value = item[field_name]
                if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
                    raise ValueError("Evidence input digest is invalid")
            if not isinstance(item["closure_id"], str) or not item["closure_id"]:
                raise ValueError("Evidence input closure is invalid")
            length = item["blob_byte_length"]
            if isinstance(length, bool) or not isinstance(length, int) or length < 0:
                raise ValueError("Evidence input length is invalid")
        input_keys.append(key)
    if input_keys != sorted(input_keys) or len(input_keys) != len(set(input_keys)):
        raise ValueError("input references must be unique and sorted")
    if document["assignment_kind"] == "formal_session":
        if (
            not isinstance(document["session_id"], str)
            or not document["session_id"].strip()
            or isinstance(document["session_revision"], bool)
            or not isinstance(document["session_revision"], int)
            or document["session_revision"] < 1
            or document["topology"] not in {"branch_work", "mission_support"}
            or not isinstance(document["session_function"], str)
            or not document["session_function"].strip()
            or document["assignment_id"] != document["session_id"]
            or document["assignment_revision"] != document["session_revision"]
            or document["assignment_function"] != document["session_function"]
        ):
            raise ValueError("formal Context assignment and Session identity differ")
        if document["topology"] == "branch_work" and input_keys:
            raise ValueError("branch_work input references must be empty")
        if document["topology"] == "mission_support" and not input_keys:
            raise ValueError("mission_support input references must be nonempty")
    elif document["assignment_kind"] == "native_delegation":
        if any(
            document[field_name] is not None
            for field_name in (
                "session_id",
                "session_revision",
                "topology",
                "session_function",
            )
        ):
            raise ValueError("native delegation cannot fabricate Session identity")
    else:
        raise ValueError("unsupported Context assignment kind")
    requirement = document["resolution_requirement_ref"]
    if requirement is not None:
        if not isinstance(requirement, Mapping) or set(requirement) != (
            _RESOLUTION_REQUIREMENT_KEYS
        ):
            raise ValueError("resolution requirement has the wrong closed shape")
        for field_name in (
            "relation_id",
            "requirement_evidence_id",
            "requirement_kind",
        ):
            if not isinstance(requirement[field_name], str) or not requirement[
                field_name
            ]:
                raise ValueError("resolution requirement identity is invalid")
        revision = requirement["requirement_revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("resolution requirement revision is invalid")
    if not isinstance(document["policy_exclusions_present"], bool):
        raise ValueError("policy exclusion aggregate must be boolean")
    universe_identity = {item[:3] for item in universe}
    if any(item not in universe_identity for item in input_keys):
        raise ValueError("every Session input must be a catalog/universe member")

    invalidations = document["invalidation_conditions"]
    kinds = [item["kind"] for item in invalidations]
    if set(kinds) != _REQUIRED_INVALIDATIONS or len(kinds) != len(set(kinds)):
        raise ValueError("manifest must bind every exact source invalidation once")
    for item in invalidations:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"kind", "expected_sha256", "reason"}
            or not isinstance(item["expected_sha256"], str)
            or _SHA256_RE.fullmatch(item["expected_sha256"]) is None
            or not isinstance(item["reason"], str)
            or not item["reason"].strip()
        ):
            raise ValueError("manifest invalidation is malformed")
    expected_by_kind = {
        "canonical_baseline_changed": document["canonical_baseline_sha256"],
        "projection_bundle_changed": document["projection_bundle_sha256"],
        "mission_bundle_changed": document["mission_bundle_sha256"],
        "catalog_changed": document["catalog_sha256"],
        "assignment_changed": document["assignment_sha256"],
        "selection_policy_changed": document["selection_policy_sha256"],
        "authored_selection_changed": document["authored_selection_sha256"],
        "executive_epoch_authority_changed": document[
            "executive_epoch_authority_sha256"
        ],
        "execution_policy_changed": document["execution_policy_sha256"],
        "semantic_contract_changed": document["semantic_contract_sha256"],
    }
    if any(item["expected_sha256"] != expected_by_kind[item["kind"]] for item in invalidations):
        raise ValueError("manifest invalidation digest does not match its owner")
    if len(included) > int(document["budgets"]["max_selected_references"]):
        raise ValueError("authored inclusions exceed budget; no trimming is allowed")
    for field_name in ("max_utf8_bytes", "max_selected_references"):
        value = document["budgets"][field_name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("Context budget values must be positive integers")
    for field_name in ("max_attachment_count", "max_attachment_bytes"):
        value = document["budgets"][field_name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(
                "Context attachment budget values must be nonnegative integers"
            )
    if (
        document["write_authority"] != "none"
        or document["canonical_effect"] != "none"
        or document["mathematical_effect"] != "none"
    ):
        raise ValueError("Context has no write, canonical, or mathematical authority")
    if document["trust_authority"] != {
        "canonical_references": "canonical_only",
        "workspace_references": "non_authoritative",
        "heuristics": "explicit_only",
    }:
        raise ValueError("Context trust contract is not exact")


def validate_context_manifest_document(
    document: Mapping[str, Any], *, repo_root: Path | str | None = None
) -> OperationResult[Mapping[str, Any]]:
    """Validate bytes without issuing a live manifest or selection authority."""

    if not isinstance(document, Mapping):
        return _failure("context_manifest_invalid", "context_manifest", "must be an object")
    schema, schema_digest, failed = _schema(repo_root)
    if failed is not None or schema is None or schema_digest is None:
        return failed or _failure(
            "context_manifest_schema_invalid", "context_manifest", "schema unavailable"
        )
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "context_manifest_invalid", f"context_manifest.{location}", message
        )
    if document["contract_schema_sha256"] != schema_digest:
        return _failure(
            "context_manifest_schema_stale",
            "context_manifest.contract_schema_sha256",
            "does not bind the current schema bytes",
        )
    try:
        _validate_semantics(document)
    except (KeyError, TypeError, ValueError) as exc:
        return _failure("context_manifest_invalid", "context_manifest", str(exc))
    return OperationResult(value=deep_freeze(deep_thaw(document)))


def issue_context_manifest(
    document: Mapping[str, Any], *, repo_root: Path | str | None = None
) -> OperationResult[ContextManifest]:
    """Build one structurally valid durable manifest document."""

    if not isinstance(document, Mapping):
        return _failure("context_manifest_invalid", "context_manifest", "must be an object")
    candidate = deep_thaw(document)
    try:
        candidate["contract_schema_sha256"] = context_manifest_schema_digest(repo_root)
    except (TypeError, ValueError) as exc:
        return _failure("context_manifest_schema_invalid", "context_manifest", str(exc))
    validated = validate_context_manifest_document(candidate, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        return OperationResult(value=None, failure=validated.failure)
    digest = _sha256(canonical_json_bytes(candidate))
    return OperationResult(
        value=ContextManifest(document=candidate, digest_sha256=digest)
    )


def validate_context_manifest(
    document: Mapping[str, Any], *, repo_root: Path | str | None = None
) -> OperationResult[ContextManifest]:
    """Structurally reopen persisted manifest JSON without live authority."""

    validated = validate_context_manifest_document(document, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        return OperationResult(value=None, failure=validated.failure)
    material = deep_thaw(validated.value)
    return OperationResult(
        value=ContextManifest(
            document=material,
            digest_sha256=_sha256(canonical_json_bytes(material)),
        )
    )


def context_manifest_document(value: ContextManifest) -> dict[str, Any]:
    if type(value) is not ContextManifest:
        raise TypeError("requires an exact ContextManifest")
    return deep_thaw(value.document)


__all__ = [
    "CONTEXT_MANIFEST_SCHEMA_REPO_PATH",
    "CONTEXT_MANIFEST_SCHEMA_VERSION",
    "CONTEXT_PROFILES",
    "NATIVE_CONTEXT_JUDGMENT_SCHEMA_VERSION",
    "ContextManifest",
    "NativeContextJudgment",
    "NativeContextStaleness",
    "assess_native_context_judgment_staleness",
    "context_manifest_document",
    "context_manifest_schema_digest",
    "context_reference_key",
    "issue_context_manifest",
    "issue_native_context_judgment_document",
    "validate_context_manifest",
    "validate_context_manifest_document",
]
