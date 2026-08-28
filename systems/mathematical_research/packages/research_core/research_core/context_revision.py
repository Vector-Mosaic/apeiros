"""Direct first-class Context revision owner.

Context meaning is an exact closed semantic document.  The current direct
Executive Epoch authorizes issue and commit; immutable content, digest, and
dependency heads make the value self-validating without a private issuer seal.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes
from .mission_executive import DirectExecutiveEpochAuthority
from .research_model import deep_freeze, deep_thaw


CONTEXT_REVISION_SCHEMA_VERSION = 1
CONTEXT_REVISION_SCHEMA_VERSION_V2 = 2

HISTORICAL_ADVISORY_ASSIGNMENT_MODES = (
    "historical_opportunity_scout",
    "lifecycle_historian",
)
HISTORICAL_ADVISORY_SOURCE_FAMILIES = (
    "branches",
    "candidates",
    "strategies",
    "contexts",
    "evidence",
    "capture_annotations",
    "captures",
    "capture_artifacts",
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_REFERENCE_KEYS = {"kind", "identity", "revision", "payload_sha256"}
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
_CONTEXT_REVISION_V2_KEYS = _CONTEXT_REVISION_KEYS | {
    "immutable_historical_references",
    "untrusted_material_locators",
    "historical_advisory_scope",
}
_CONTEXT_GROUND_KEYS = {"reference", "why"}
_CONTEXT_SOURCE_KEYS = {"reference", "retrieval", "provenance"}
_CONTEXT_INVALIDATION_KEYS = {"reference", "condition"}
_CONTEXT_HISTORICAL_REFERENCE_KEYS = {"reference", "why"}
_CONTEXT_UNTRUSTED_LOCATOR_KEYS = {"id", "why", "treatment"}
_CONTEXT_HISTORICAL_SCOPE_KEYS = {
    "assignment_mode",
    "search_lens",
    "source_families",
    "known_omissions",
    "coverage_limits",
}


def _sha256(value: Any) -> str:
    raw = value if isinstance(value, bytes) else canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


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


def _require_sha256(value: Any, location: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{location} must be a lowercase SHA-256")
    return value


def _require_mapping_sequence(
    value: Any,
    location: str,
) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(
        value,
        (str, bytes, bytearray),
    ):
        raise ValueError(f"{location} must be an array")
    result: list[Mapping[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise ValueError(f"{location}[{index}] must be an object")
        result.append(item)
    return tuple(result)


def _require_text_sequence(value: Any, location: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(
        value,
        (str, bytes, bytearray),
    ):
        raise ValueError(f"{location} must be an array")
    result = tuple(
        _require_text(item, f"{location}[{index}]") for index, item in enumerate(value)
    )
    if result != tuple(sorted(result)) or len(result) != len(set(result)):
        raise ValueError(f"{location} must be unique and sorted")
    return result


def context_reference_key(
    reference: Mapping[str, Any],
) -> tuple[str, str, int, str]:
    """Return the complete immutable Context-reference identity."""

    if not isinstance(reference, Mapping) or set(reference) != _REFERENCE_KEYS:
        raise ValueError(
            "Context reference must have kind, identity, revision, and digest"
        )
    return (
        _require_text(reference["kind"], "reference.kind"),
        _require_text(reference["identity"], "reference.identity"),
        _require_positive_int(reference["revision"], "reference.revision"),
        _require_sha256(reference["payload_sha256"], "reference.payload_sha256"),
    )


def _validate_first_class_context_document(document: Mapping[str, Any]) -> None:
    if not isinstance(document, Mapping):
        raise ValueError("first-class Context has the wrong closed shape")
    schema_version = document.get("schema_version")
    expected_keys = (
        _CONTEXT_REVISION_KEYS
        if schema_version == CONTEXT_REVISION_SCHEMA_VERSION
        else _CONTEXT_REVISION_V2_KEYS
        if schema_version == CONTEXT_REVISION_SCHEMA_VERSION_V2
        else None
    )
    if expected_keys is None:
        raise ValueError("first-class Context schema version is unsupported")
    if set(document) != expected_keys:
        raise ValueError("first-class Context has the wrong closed shape")
    if document["kind"] != "first_class_context":
        raise ValueError("first-class Context kind is invalid")
    for key in ("project_id", "mission_id", "context_id", "purpose", "question"):
        _require_text(document[key], key)

    sources = _require_mapping_sequence(
        document["owner_source_references"],
        "owner_source_references",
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
        _require_text(
            item["retrieval"],
            f"owner_source_references[{index}].retrieval",
        )
        _require_text(
            item["provenance"],
            f"owner_source_references[{index}].provenance",
        )

    ground = _require_mapping_sequence(
        document["indispensable_ground"],
        "indispensable_ground",
    )
    if not ground:
        raise ValueError("indispensable_ground must not be empty")
    ground_keys: set[tuple[str, str, int, str]] = set()
    for index, item in enumerate(ground):
        if set(item) != _CONTEXT_GROUND_KEYS:
            raise ValueError(
                f"indispensable_ground[{index}] has the wrong closed shape"
            )
        reference_key = context_reference_key(item["reference"])
        if reference_key not in source_keys:
            raise ValueError(
                "indispensable ground must name an exact owner/source reference"
            )
        if reference_key in ground_keys:
            raise ValueError("indispensable_ground must not repeat a reference")
        ground_keys.add(reference_key)
        _require_text(item["why"], f"indispensable_ground[{index}].why")

    for key in ("known_omissions", "restricted_uses", "restrictions"):
        _require_text_sequence(document[key], key)
    independence = _require_object(
        document["independence_treatment"],
        "independence_treatment",
    )
    canonical_json_bytes(independence)

    invalidations = _require_mapping_sequence(
        document["invalidation_conditions"],
        "invalidation_conditions",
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
        _require_text(
            item["condition"],
            f"invalidation_conditions[{index}].condition",
        )

    if schema_version == CONTEXT_REVISION_SCHEMA_VERSION_V2:
        historical = _require_mapping_sequence(
            document["immutable_historical_references"],
            "immutable_historical_references",
        )
        historical_keys: set[tuple[str, str, int, str]] = set()
        for index, item in enumerate(historical):
            if set(item) != _CONTEXT_HISTORICAL_REFERENCE_KEYS:
                raise ValueError(
                    f"immutable_historical_references[{index}] has the wrong closed shape"
                )
            reference_key = context_reference_key(item["reference"])
            if reference_key in historical_keys:
                raise ValueError(
                    "immutable_historical_references must not repeat a reference"
                )
            historical_keys.add(reference_key)
            _require_text(
                item["why"],
                f"immutable_historical_references[{index}].why",
            )

        locators = _require_mapping_sequence(
            document["untrusted_material_locators"],
            "untrusted_material_locators",
        )
        locator_ids: set[str] = set()
        for index, item in enumerate(locators):
            if set(item) != _CONTEXT_UNTRUSTED_LOCATOR_KEYS:
                raise ValueError(
                    f"untrusted_material_locators[{index}] has the wrong closed shape"
                )
            locator_id = _require_text(
                item["id"], f"untrusted_material_locators[{index}].id"
            )
            if locator_id in locator_ids:
                raise ValueError("untrusted_material_locators must not repeat an id")
            locator_ids.add(locator_id)
            _require_text(
                item["why"], f"untrusted_material_locators[{index}].why"
            )
            if item["treatment"] != "untrusted_mathematical_material":
                raise ValueError(
                    "untrusted material locator treatment must be "
                    "untrusted_mathematical_material"
                )

        scope = document["historical_advisory_scope"]
        if not isinstance(scope, Mapping) or set(scope) != _CONTEXT_HISTORICAL_SCOPE_KEYS:
            raise ValueError("historical_advisory_scope has the wrong closed shape")
        if scope["assignment_mode"] not in HISTORICAL_ADVISORY_ASSIGNMENT_MODES:
            raise ValueError("historical_advisory_scope assignment_mode is unsupported")
        _require_text(scope["search_lens"], "historical_advisory_scope.search_lens")
        families = _require_text_sequence(
            scope["source_families"],
            "historical_advisory_scope.source_families",
        )
        if not families:
            raise ValueError("historical_advisory_scope.source_families must not be empty")
        if any(item not in HISTORICAL_ADVISORY_SOURCE_FAMILIES for item in families):
            raise ValueError("historical_advisory_scope source family is unsupported")
        _require_text_sequence(
            scope["known_omissions"],
            "historical_advisory_scope.known_omissions",
        )
        _require_text_sequence(
            scope["coverage_limits"],
            "historical_advisory_scope.coverage_limits",
        )


def _context_dependency_heads(
    document: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    references = {
        context_reference_key(item["reference"]): deep_freeze(item["reference"])
        for item in document["owner_source_references"]
    }
    return tuple(references[key] for key in sorted(references))


@dataclass(frozen=True, slots=True)
class ContextRevisionRecord:
    """Self-validating semantic Context independent of rendering state."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(item) for item in self.dependency_heads),
        )
        _validate_first_class_context_document(self.document)
        if self.digest_sha256 != _sha256(self.document):
            raise ValueError("Context revision digest is stale")
        if self.dependency_heads != _context_dependency_heads(self.document):
            raise ValueError("Context revision dependency heads are stale")

    def verify_issued(self) -> None:
        """Validate the exact record value retained by the public contract."""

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


def _record_from_document(document: Mapping[str, Any]) -> ContextRevisionRecord:
    frozen_document = deep_freeze(deep_thaw(document))
    return ContextRevisionRecord(
        document=frozen_document,
        digest_sha256=_sha256(frozen_document),
        dependency_heads=_context_dependency_heads(frozen_document),
    )


def _require_direct_authority(
    authority: DirectExecutiveEpochAuthority,
    *,
    action: str,
) -> DirectExecutiveEpochAuthority:
    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError(f"{action} requires direct Executive Epoch authority")
    authority.verify_integrity()
    return authority


def issue_context_revision(
    *,
    authority: DirectExecutiveEpochAuthority,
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
    """Issue one first-class Context meaning under the current direct Epoch."""

    authority = _require_direct_authority(
        authority,
        action="first-class Context",
    )

    def ordered_mapping_sequence(
        values: Sequence[Mapping[str, Any]],
        label: str,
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
        "project_id": authority.project_id,
        "mission_id": authority.mission_id,
        "context_id": _require_text(context_id, "context_id"),
        "purpose": _require_text(purpose, "purpose"),
        "question": _require_text(question, "question"),
        "indispensable_ground": ordered_mapping_sequence(
            indispensable_ground,
            "indispensable_ground",
        ),
        "owner_source_references": ordered_mapping_sequence(
            owner_source_references,
            "owner_source_references",
        ),
        "known_omissions": ordered_text_sequence(
            known_omissions,
            "known_omissions",
        ),
        "restricted_uses": ordered_text_sequence(
            restricted_uses,
            "restricted_uses",
        ),
        "independence_treatment": deep_thaw(
            _require_object(
                independence_treatment,
                "independence_treatment",
            )
        ),
        "restrictions": ordered_text_sequence(restrictions, "restrictions"),
        "invalidation_conditions": ordered_mapping_sequence(
            invalidation_conditions,
            "invalidation_conditions",
        ),
    }
    return _record_from_document(document)


def issue_context_revision_v2(
    *,
    authority: DirectExecutiveEpochAuthority,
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
    immutable_historical_references: Sequence[Mapping[str, Any]],
    untrusted_material_locators: Sequence[Mapping[str, Any]],
    historical_advisory_scope: Mapping[str, Any],
) -> ContextRevisionRecord:
    """Issue one v2 Context with advisory-history scope and immutable references."""

    authority = _require_direct_authority(
        authority,
        action="first-class Context",
    )

    def ordered_mapping_sequence(
        values: Sequence[Mapping[str, Any]],
        label: str,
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

    scope = _require_object(historical_advisory_scope, "historical_advisory_scope")
    if set(scope) != _CONTEXT_HISTORICAL_SCOPE_KEYS:
        raise ValueError("historical_advisory_scope has the wrong closed shape")
    normalized_scope = {
        "assignment_mode": scope["assignment_mode"],
        "search_lens": scope["search_lens"],
        "source_families": ordered_text_sequence(
            scope["source_families"],
            "historical_advisory_scope.source_families",
        ),
        "known_omissions": ordered_text_sequence(
            scope["known_omissions"],
            "historical_advisory_scope.known_omissions",
        ),
        "coverage_limits": ordered_text_sequence(
            scope["coverage_limits"],
            "historical_advisory_scope.coverage_limits",
        ),
    }
    document = {
        "schema_version": CONTEXT_REVISION_SCHEMA_VERSION_V2,
        "kind": "first_class_context",
        "project_id": authority.project_id,
        "mission_id": authority.mission_id,
        "context_id": _require_text(context_id, "context_id"),
        "purpose": _require_text(purpose, "purpose"),
        "question": _require_text(question, "question"),
        "indispensable_ground": ordered_mapping_sequence(
            indispensable_ground,
            "indispensable_ground",
        ),
        "owner_source_references": ordered_mapping_sequence(
            owner_source_references,
            "owner_source_references",
        ),
        "known_omissions": ordered_text_sequence(
            known_omissions,
            "known_omissions",
        ),
        "restricted_uses": ordered_text_sequence(
            restricted_uses,
            "restricted_uses",
        ),
        "independence_treatment": deep_thaw(
            _require_object(independence_treatment, "independence_treatment")
        ),
        "restrictions": ordered_text_sequence(restrictions, "restrictions"),
        "invalidation_conditions": ordered_mapping_sequence(
            invalidation_conditions,
            "invalidation_conditions",
        ),
        "immutable_historical_references": ordered_mapping_sequence(
            immutable_historical_references,
            "immutable_historical_references",
        ),
        "untrusted_material_locators": ordered_mapping_sequence(
            untrusted_material_locators,
            "untrusted_material_locators",
        ),
        "historical_advisory_scope": normalized_scope,
    }
    return _record_from_document(document)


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
    authority: DirectExecutiveEpochAuthority,
    record: ContextRevisionRecord,
    lease: Any,
    actor: str,
    expected_head_revision: int | None = None,
    expected_head_payload_digest: str | None = None,
    command_id: str | None = None,
) -> Any:
    """Commit one first-class Context through its target-local Store owner."""

    if type(record) is not ContextRevisionRecord:
        raise TypeError("commit_context_revision requires ContextRevisionRecord")
    record.verify_issued()
    authority = _require_direct_authority(
        authority,
        action="Context commit",
    )
    if (
        record.document["project_id"] != authority.project_id
        or record.document["mission_id"] != authority.mission_id
    ):
        raise ValueError("Context revision belongs to another current Mission")
    if (expected_head_revision is None) != (expected_head_payload_digest is None):
        raise ValueError("expected Context head revision and digest travel together")
    if expected_head_revision is not None:
        _require_positive_int(
            expected_head_revision,
            "expected Context head revision",
        )
        _require_sha256(
            expected_head_payload_digest,
            "expected Context head payload digest",
        )
    dependency_heads = {
        key: (int(value[0]), str(value[1]))
        for key, value in _context_store_dependency_heads(record).items()
    }
    return store.commit_context_revision(
        executive_epoch_id=authority.executive_epoch_id,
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
        expected_canonical_authority_digest=authority.canonical_authority_digest,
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
    record = _record_from_document(stored["payload"])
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
