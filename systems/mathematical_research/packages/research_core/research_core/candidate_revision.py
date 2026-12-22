"""Direct, proof-neutral Candidate revisions for the successor RH workspace.

Candidate values preserve mathematical proposals, their exact standing, their
genealogy, and the owner revisions on which they depend.  They never change
canonical mathematics. Preparation carries authenticated participant or legacy
Executive Epoch authority, revalidated at the actual Store commit; the value itself is protected by deterministic
validation and content identity rather than a process-local token or HMAC.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_executive import (
    DirectExecutiveEpochAuthority,
    OwnerRevisionRef, ResolvedOwnerRevision, owner_revision_ref_from_mapping,
    reissue_direct_executive_epoch_authority,
)
from .participant_authority import ParticipantAuthority, authority_provenance, authority_store_kwargs
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations
from .scientific_target import for_project, for_selector


CANDIDATE_REVISION_SCHEMA_VERSION = 2
CANDIDATE_REVISION_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/candidate_revision.v2.schema.json"
)
CANDIDATE_REVISION_V3_SCHEMA_VERSION = 3
CANDIDATE_REVISION_V3_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/candidate_revision.v3.schema.json"
)
CANDIDATE_REVISION_V4_SCHEMA_VERSION = 4
CANDIDATE_REVISION_V4_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/candidate_revision.v4.schema.json"
)
CANDIDATE_REVISION_V5_SCHEMA_VERSION = 5
CANDIDATE_REVISION_V5_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/candidate_revision.v5.schema.json"
)

CANDIDATE_IDENTITY_FIELDS = (
    "proposal_kind",
    "exact_statement",
    "mechanism",
    "scope_and_reach",
    "hypotheses",
    "domain",
    "normalization",
)
_UNORDERED_TEXT_FIELDS = (
    "objects",
    "hypotheses",
    "quantifiers",
    "normalization",
    "obligations",
    "gaps",
    "objections",
    "circularity_risks",
    "falsifiers",
    "discriminators",
    "limitations",
    "non_inferences",
)
_A1_REQUIREMENT = {
    "kind": "candidate_a1_requirement",
    "required_atomic_effect": "open_preservation_first_a1_hold",
}
_RH_DIRECT_ASSERTION_RE = re.compile(
    r"(?:\b(?:prove[sd]?|disprove[sd]?|refute[sd]?|resolve[sd]?|"
    r"establish(?:es|ed)?)\b.{0,80}\b(?:rh|riemann hypothesis)\b)"
    r"|(?:\b(?:rh|riemann hypothesis)\b.{0,80}\b(?:holds|is (?:true|false|"
    r"valid)|has been (?:proved|disproved|refuted|resolved|established))\b)"
)
_RH_COMPLETE_SCOPE_RE = re.compile(
    r"\b(?:complete|full|global|unconditional)\b.{0,80}"
    r"\b(?:proof|disproof|resolution|theorem|rh|riemann hypothesis)\b"
    r"|\b(?:proof|disproof|resolution|theorem|rh|riemann hypothesis)\b"
    r".{0,80}\b(?:complete|full|global|unconditional)\b"
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


# Every retained Candidate payload binds the exact schema bytes it used.
_HISTORICAL_SCHEMAS = {
    (4, "b3cea2e3cf36c66e555b4a800317ffd8f1a1106891a47292e2186be0132e8943"): "candidate_revision.v4.rh-bsd.schema.json",
    (5, "679d553afa50934f376cce5e04bf4aea7ae38410828c3f5bd82926facf24a1f8"): "candidate_revision.v5.rh-bsd.schema.json",
    (4, "039e44afc684cbe76122372a5b6bd1523fc2847b9671e60603a88574ac8c8ffd"): "candidate_revision.v4.three-target.schema.json",
    (4, "2d72d6a71d2a61d60f2423fac6788f413d4b05e04eb199760a9f9d1dc82f6126"): "candidate_revision.v4.rh-only.schema.json",
    (4, "9dd71a036efb00ebe7919d79943364304af67fed773be69f7cdba941dbb90309"): "candidate_revision.v4.letter-initial-candidate.schema.json",
    (5, "908388a36f818c458fc1a7d6f74629da8e5abf21ec16e2edf7c50eed9bdb22df"): "candidate_revision.v5.rh-only.schema.json",
    (5, "3c5f4d3bd9081d0c1a20a62c71399d6e76368185aa420912f55184f7c77a0493"): "candidate_revision.v5.three-target.schema.json",
    (5, "86c739fbd83815220a1cfff1519ee8417a4aa5d0a82bafc7a7d2dfbcdb17b44f"): "candidate_revision.v5.stable-evidence-ids.schema.json",
    (5, "ebe102f1fdeb6ad8c9eb0300e6e385efddc1ef719892228a975b1d1a1e95391d"): "candidate_revision.v5.letter-initial-candidate.schema.json",
}


def _schema_for_version(
    schema_version: int,
    repo_root: Path | str | None,
    declared_digest: str | None = None,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    root = _default_repo_root() if repo_root is None else Path(repo_root).resolve()
    schema_paths = {
        CANDIDATE_REVISION_SCHEMA_VERSION: CANDIDATE_REVISION_SCHEMA_REPO_PATH,
        CANDIDATE_REVISION_V3_SCHEMA_VERSION: CANDIDATE_REVISION_V3_SCHEMA_REPO_PATH,
        CANDIDATE_REVISION_V4_SCHEMA_VERSION: CANDIDATE_REVISION_V4_SCHEMA_REPO_PATH,
        CANDIDATE_REVISION_V5_SCHEMA_VERSION: CANDIDATE_REVISION_V5_SCHEMA_REPO_PATH,
    }
    schema_path = schema_paths.get(schema_version)
    if schema_path is None:
        return (
            None,
            None,
            _failure(
                "candidate_contract_schema_invalid",
                "candidate_revision.schema_version",
                f"unsupported Candidate schema version {schema_version!r}",
            ),
        )
    path = (root / schema_path).resolve()
    historical = _HISTORICAL_SCHEMAS.get((schema_version, declared_digest)) if isinstance(declared_digest, str) else None
    if historical is not None:
        path = path.with_name(historical)
    try:
        path.relative_to(root)
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return (
            None,
            None,
            _failure(
                "candidate_contract_schema_invalid",
                str(path),
                str(exc),
            ),
        )
    return schema, _sha256(raw), None


def _schema(
    repo_root: Path | str | None,
) -> tuple[Mapping[str, Any] | None, str | None, OperationResult[Any] | None]:
    """Load immutable Candidate-v2 schema bytes for compatibility callers."""

    return _schema_for_version(CANDIDATE_REVISION_SCHEMA_VERSION, repo_root)


def candidate_schema_digest(repo_root: Path | str | None = None) -> str:
    """Return the digest of the exact successor Candidate schema bytes."""

    _, digest, failed = _schema(repo_root)
    if failed is not None or digest is None:
        assert failed is not None and failed.failure is not None
        raise ValueError(failed.failure.message)
    return digest


def candidate_schema_digest_v3(repo_root: Path | str | None = None) -> str:
    """Return the digest of the exact Candidate-v3 schema bytes."""

    _, digest, failed = _schema_for_version(
        CANDIDATE_REVISION_V3_SCHEMA_VERSION, repo_root
    )
    if failed is not None or digest is None:
        assert failed is not None and failed.failure is not None
        raise ValueError(failed.failure.message)
    return digest


def candidate_schema_digest_v4(repo_root: Path | str | None = None) -> str:
    """Return the digest of the exact Candidate-v4 schema bytes."""

    _, digest, failed = _schema_for_version(
        CANDIDATE_REVISION_V4_SCHEMA_VERSION, repo_root
    )
    if failed is not None or digest is None:
        assert failed is not None and failed.failure is not None
        raise ValueError(failed.failure.message)
    return digest


def candidate_schema_digest_v5(repo_root: Path | str | None = None) -> str:
    """Return the digest of the exact Candidate-v5 schema bytes."""

    _, digest, failed = _schema_for_version(
        CANDIDATE_REVISION_V5_SCHEMA_VERSION, repo_root
    )
    if failed is not None or digest is None:
        assert failed is not None and failed.failure is not None
        raise ValueError(failed.failure.message)
    return digest


def _require_text(value: object, location: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{location} must be a nonempty string")
    return value


def _require_positive_int(value: object, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{location} must be a positive integer")
    return value


def _require_sha256(value: object, location: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{location} must be lowercase SHA-256")
    return value


def _normalize_texts(
    values: Sequence[str] | None,
    location: str,
) -> list[str]:
    if values is None:
        return []
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    normalized = [_require_text(value, location) for value in values]
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{location} must not contain duplicates")
    return sorted(normalized)


def _normalize_mappings(
    values: Sequence[Mapping[str, Any]] | None,
    location: str,
) -> list[Mapping[str, Any]]:
    if values is None:
        return []
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError(f"{location} must be an array")
    normalized: list[Mapping[str, Any]] = []
    for value in values:
        if not isinstance(value, Mapping):
            raise ValueError(f"{location} entries must be objects")
        item = deep_thaw(value)
        selection = item.get("selection")
        if isinstance(selection, Mapping) and "treatment_ids" in selection:
            selection["treatment_ids"] = _normalize_texts(
                selection["treatment_ids"], f"{location}.selection.treatment_ids"
            )
        normalized.append(item)
    keys = [canonical_json_bytes(value) for value in normalized]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{location} must not contain duplicates")
    return sorted(normalized, key=canonical_json_bytes)


def _normalize_argument_edges(
    values: Sequence[Mapping[str, Any]] | None,
) -> list[Mapping[str, Any]]:
    result: list[Mapping[str, Any]] = []
    for index, value in enumerate(_normalize_mappings(values, "argument_edges")):
        edge = deep_thaw(value)
        if "premises" in edge:
            edge["premises"] = _normalize_texts(
                edge["premises"],
                f"argument_edges[{index}].premises",
            )
        authority = edge.get("authority")
        if isinstance(authority, Mapping) and "refs" in authority:
            normalized_authority = deep_thaw(authority)
            normalized_authority["refs"] = _normalize_mappings(
                normalized_authority["refs"],
                f"argument_edges[{index}].authority.refs",
            )
            edge["authority"] = normalized_authority
        result.append(edge)
    keys = [canonical_json_bytes(value) for value in result]
    if len(keys) != len(set(keys)):
        raise ValueError("argument_edges must not contain duplicates")
    return sorted(result, key=canonical_json_bytes)


def _reference_rows(
    document: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    rows: list[Mapping[str, Any]] = [
        deep_thaw(value) for value in document.get("supporting_refs", ())
    ]
    for edge in document.get("argument_edges", ()):
        rows.extend(deep_thaw(value) for value in edge["authority"].get("refs", ()))
    for edge in document.get("genealogy", ()):
        reference = edge["candidate_ref"]
        rows.append(
            {
                "kind": "candidate",
                "id": reference["candidate_id"],
                "revision": reference["revision"],
                "digest_sha256": reference["digest_sha256"],
            }
        )
    # Treatment selection qualifies mathematical use, not the exact owner head
    # used by retention/concurrency. Do not make two selections two heads.
    exact_rows = [
        {key: value[key] for key in ("kind", "id", "revision", "digest_sha256")}
        for value in rows
    ]
    unique = {canonical_json_bytes(value): value for value in exact_rows}
    return tuple(deep_freeze(unique[key]) for key in sorted(unique))


def candidate_mathematical_source_closure(
    root_reference: OwnerRevisionRef,
    resolve_owner: Callable[[OwnerRevisionRef], ResolvedOwnerRevision],
    branch_sources: Callable[[Any], Sequence[OwnerRevisionRef]],
) -> tuple[OwnerRevisionRef, ...]:
    """Resolve the exact premises authored by a Candidate under the caller's read or write transaction."""
    from .context_revision import context_reference_projection
    from .intermediate_admission import INTERMEDIATE_PUBLICATION_SUBTYPE
    from .workspace_store import WorkspaceIntegrityError

    allowed_kinds = {"evidence", "context", "branch", "candidate"}
    Use = tuple[OwnerRevisionRef, Mapping[str, Any] | None]

    def use(
        reference: OwnerRevisionRef,
        selection: Mapping[str, Any] | None = None,
    ) -> Use:
        # An independently authored, unscoped Context reference is whole
        # Context use, not permission to silently narrow that author's basis.
        if reference.kind == "context" and selection is None:
            selection = {"mode": "whole_context"}
        return reference, selection

    def mathematical_outgoing(
        reference: OwnerRevisionRef,
        resolved: ResolvedOwnerRevision,
        selection: Mapping[str, Any] | None = None,
    ) -> tuple[Use, ...]:
        document = resolved.validated_document
        if reference.kind == "evidence" and document.get("subtype") == INTERMEDIATE_PUBLICATION_SUBTYPE:
            # Freeze this exact proposition as a premise. The canonical
            # publication reader resolves its mathematical dependencies.
            return ()
        if reference.kind == "candidate":
            rows = list(document.get("supporting_refs", ()))
            for edge in document.get("argument_edges", ()):
                rows.extend(edge["authority"].get("refs", ()))
            return tuple(
                use(
                    OwnerRevisionRef(
                        kind=str(item["kind"]),
                        identity=str(item["id"]),
                        revision=int(item["revision"]),
                        payload_sha256=str(item["digest_sha256"]),
                    ),
                    item.get("selection"),
                )
                for item in rows
                if item["kind"] in allowed_kinds
            )
        if reference.kind == "context" and document.get("schema_version") == 3:
            if selection is None:
                raise WorkspaceIntegrityError(
                    "Candidate Context use lacks its authored selection"
                )
            projected = context_reference_projection(
                document,
                purpose="mathematical_basis",
                treatment_ids=(
                    selection["treatment_ids"]
                    if selection["mode"] == "treatments"
                    else None
                ),
                whole_context=selection["mode"] == "whole_context",
            )
            return tuple(
                use(
                    owner_revision_ref_from_mapping(item["reference"]),
                    item["selection"],
                )
                for item in projected
                if item["reference"]["kind"] in allowed_kinds
            )
        if reference.kind == "branch":
            return tuple(use(item) for item in branch_sources(document.get("owner_refs", ()))
                         if item.kind in allowed_kinds)
        return tuple(
            use(item) for item in resolved.outgoing_refs if item.kind in allowed_kinds
        )


    persisted_root = resolve_owner(root_reference)
    if persisted_root.reference != root_reference:
        raise WorkspaceIntegrityError(
            "Candidate A1 differs from its exact retained owner"
        )

    def use_key(selected: Use) -> bytes:
        reference, selection = selected
        return canonical_json_bytes(
            {"reference": reference.to_mapping(), "selection": selection}
        )

    pending = {
        use_key(selected): selected
        for selected in mathematical_outgoing(root_reference, persisted_root)
        if selected[0] != root_reference
    }
    closure: dict[bytes, OwnerRevisionRef] = {}
    resolved_owners: dict[bytes, ResolvedOwnerRevision] = {}
    visited: set[bytes] = set()
    while pending:
        selected_key, (reference, selection) = pending.popitem()
        if selected_key in visited or reference == root_reference:
            continue
        visited.add(selected_key)
        key = canonical_json_bytes(reference.to_mapping())
        resolved = resolved_owners.get(key)
        if resolved is None:
            resolved = resolve_owner(reference)
            if resolved.reference != reference:
                raise WorkspaceIntegrityError(
                    "Candidate A1 mathematical basis differs from its exact owner"
                )
            resolved_owners[key] = resolved
        # The exact Context container remains frozen for authentication
        # and reconstruction. Its unrelated treatments and non-reliance
        # source roles do not thereby enter the mathematical premises.
        closure[key] = reference
        for nested in mathematical_outgoing(reference, resolved, selection):
            nested_key = use_key(nested)
            if nested_key not in visited and nested[0] != root_reference:
                pending[nested_key] = nested
    return tuple(
        closure[key] for key in sorted(closure)
    )


def _candidate_v2_dependency_heads(
    document: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    """Return the exact owner revision references bound by a Candidate."""

    return _reference_rows(document)


def _validate_candidate_revision(
    document: Mapping[str, Any],
    *,
    schema_version: int,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate one versioned sparse executive-authored Candidate meaning."""

    if not isinstance(document, Mapping):
        return _failure(
            "candidate_contract_invalid",
            "candidate_revision",
            "must be an object",
        )
    schema, schema_digest, failed = _schema_for_version(schema_version, repo_root, document.get("contract_schema_sha256"))
    if failed is not None or schema is None or schema_digest is None:
        return failed or _failure(
            "candidate_contract_schema_invalid",
            "candidate_revision",
            "schema could not be loaded",
        )
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "candidate_contract_invalid",
            f"candidate_revision.{location}",
            message,
        )
    if document["contract_schema_sha256"] != schema_digest:
        return _failure(
            "candidate_contract_schema_stale",
            "candidate_revision.contract_schema_sha256",
            "does not bind the current Candidate schema bytes",
        )

    for field_name in _UNORDERED_TEXT_FIELDS:
        if field_name in document and list(document[field_name]) != sorted(
            document[field_name]
        ):
            return _failure(
                "candidate_noncanonical_order",
                f"candidate_revision.{field_name}",
                "unordered semantic values must use canonical order",
            )
    for field_name in ("supporting_refs", "genealogy", "argument_edges"):
        if field_name not in document:
            continue
        values = [deep_thaw(value) for value in document[field_name]]
        if values != sorted(values, key=canonical_json_bytes):
            return _failure(
                "candidate_noncanonical_order",
                f"candidate_revision.{field_name}",
                "unordered semantic references must use canonical order",
            )

    edge_ids: set[str] = set()
    for index, edge in enumerate(document.get("argument_edges", ())):
        if list(edge["premises"]) != sorted(edge["premises"]):
            return _failure(
                "candidate_noncanonical_order",
                f"candidate_revision.argument_edges[{index}].premises",
                "premises must use canonical order",
            )
        edge_id = str(edge["edge_id"])
        if edge_id in edge_ids:
            return _failure(
                "candidate_edge_collision",
                f"candidate_revision.argument_edges[{index}].edge_id",
                "duplicates an existing Candidate edge identity",
            )
        edge_ids.add(edge_id)
        authority_refs = list(edge["authority"].get("refs", ()))
        if authority_refs != sorted(authority_refs, key=canonical_json_bytes):
            return _failure(
                "candidate_noncanonical_order",
                f"candidate_revision.argument_edges[{index}].authority.refs",
                "edge authority references must use canonical order",
            )

    references_by_owner: dict[tuple[str, str], tuple[int, str]] = {}
    authored_references = list(document.get("supporting_refs", ()))
    for edge in document.get("argument_edges", ()):
        authored_references.extend(edge["authority"].get("refs", ()))
    for index, reference in enumerate(authored_references):
        selection = reference.get("selection")
        if isinstance(selection, Mapping) and selection.get("mode") == "treatments":
            if list(selection["treatment_ids"]) != sorted(selection["treatment_ids"]):
                return _failure(
                    "candidate_noncanonical_order",
                    f"candidate_revision.references[{index}].selection.treatment_ids",
                    "selected treatment identities must use canonical order",
                )
    for index, reference in enumerate(_reference_rows(document)):
        if (
            reference["kind"] == "candidate"
            and reference["id"] == document["candidate_id"]
        ):
            return _failure(
                "candidate_self_reference",
                f"candidate_revision.references[{index}]",
                "a Candidate revision must not depend on its own prior payload",
            )
        owner = (str(reference["kind"]), str(reference["id"]))
        version = (int(reference["revision"]), str(reference["digest_sha256"]))
        existing = references_by_owner.get(owner)
        if existing is not None and existing != version:
            return _failure(
                "candidate_reference_collision",
                f"candidate_revision.references[{index}]",
                "one owner identity is bound to multiple revisions or digests",
            )
        references_by_owner[owner] = version

    if (
        document["proposal_kind"]
        in {
            "mechanism",
            "construction",
            "proof_architecture",
        }
        and "mechanism" not in document
    ):
        return _failure(
            "candidate_mechanism_missing",
            "candidate_revision.mechanism",
            "this Candidate kind requires its exact mechanism or architecture",
        )
    return OperationResult(value=deep_freeze(deep_thaw(document)))


def validate_candidate_revision_v2(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate immutable Candidate-v2 meaning and its legacy contract."""

    return _validate_candidate_revision(
        document,
        schema_version=CANDIDATE_REVISION_SCHEMA_VERSION,
        repo_root=repo_root,
    )


def validate_candidate_revision_v3(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate Candidate-v3 meaning and its structured complete-target claim."""

    return _validate_candidate_revision(
        document,
        schema_version=CANDIDATE_REVISION_V3_SCHEMA_VERSION,
        repo_root=repo_root,
    )


def validate_candidate_revision_v4(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate Candidate-v4 exact selected Context use and complete-target reach."""

    return _validate_candidate_revision(
        document,
        schema_version=CANDIDATE_REVISION_V4_SCHEMA_VERSION,
        repo_root=repo_root,
    )


def validate_candidate_revision_v5(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate Candidate-v5 exact selected Context use and complete-target reach."""

    return _validate_candidate_revision(
        document,
        schema_version=CANDIDATE_REVISION_V5_SCHEMA_VERSION,
        repo_root=repo_root,
    )


def validate_candidate_revision(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> OperationResult[Mapping[str, Any]]:
    """Validate one supported Candidate revision by its immutable schema version."""

    if not isinstance(document, Mapping):
        return _failure(
            "candidate_contract_invalid",
            "candidate_revision",
            "must be an object",
        )
    schema_version = document.get("schema_version")
    if schema_version == CANDIDATE_REVISION_SCHEMA_VERSION:
        return validate_candidate_revision_v2(document, repo_root=repo_root)
    if schema_version == CANDIDATE_REVISION_V3_SCHEMA_VERSION:
        return validate_candidate_revision_v3(document, repo_root=repo_root)
    if schema_version == CANDIDATE_REVISION_V4_SCHEMA_VERSION:
        return validate_candidate_revision_v4(document, repo_root=repo_root)
    if schema_version == CANDIDATE_REVISION_V5_SCHEMA_VERSION:
        return validate_candidate_revision_v5(document, repo_root=repo_root)
    return _failure(
        "candidate_contract_invalid",
        "candidate_revision.schema_version",
        f"unsupported Candidate schema version {schema_version!r}",
    )


@dataclass(frozen=True, slots=True)
class CandidateRevisionV2:
    """One sparse, deterministic, executive-authored Candidate meaning."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(value) for value in self.dependency_heads),
        )
        validated = validate_candidate_revision_v2(self.document)
        if not validated.ok:
            assert validated.failure is not None
            raise ValueError(validated.failure.message)
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Candidate revision digest is stale")
        if self.dependency_heads != _candidate_v2_dependency_heads(self.document):
            raise ValueError("Candidate dependency heads are stale")

    def verify_integrity(self) -> None:
        if type(self) is not CandidateRevisionV2:
            raise ValueError("Candidate subclasses have no authority")
        self.__post_init__()

    def verify_issued(self) -> None:
        """Compatibility spelling for callers while the old owner is deleted."""

        self.verify_integrity()


@dataclass(frozen=True, slots=True)
class PersistedCandidateRevisionV2:
    """One Store-owned Candidate revision and its head metadata."""

    record: CandidateRevisionV2
    revision: int
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.record) is not CandidateRevisionV2:
            raise TypeError("persisted Candidate requires its exact value type")
        self.record.verify_integrity()
        _require_positive_int(self.revision, "Candidate revision")
        if self.predecessor_revision is None:
            if self.revision != 1:
                raise ValueError(
                    "only the first Candidate revision lacks a predecessor"
                )
        else:
            _require_positive_int(
                self.predecessor_revision,
                "Candidate predecessor revision",
            )
            if self.predecessor_revision != self.revision - 1:
                raise ValueError("Candidate predecessor revision is not contiguous")
        if (
            _require_sha256(self.payload_digest, "Candidate payload digest")
            != self.record.digest_sha256
        ):
            raise ValueError("persisted Candidate payload digest is stale")
        _require_text(self.created_actor, "Candidate created actor")
        _require_text(self.created_at, "Candidate created at")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("Candidate current-head state must be boolean")


@dataclass(frozen=True, slots=True)
class CandidateRevisionV3:
    """One sparse Candidate with optional structured complete-target reach."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(value) for value in self.dependency_heads),
        )
        validated = validate_candidate_revision_v3(self.document)
        if not validated.ok:
            assert validated.failure is not None
            raise ValueError(validated.failure.message)
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Candidate revision digest is stale")
        if self.dependency_heads != _candidate_v2_dependency_heads(self.document):
            raise ValueError("Candidate dependency heads are stale")

    def verify_integrity(self) -> None:
        if type(self) is not CandidateRevisionV3:
            raise ValueError("Candidate subclasses have no authority")
        self.__post_init__()

    def verify_issued(self) -> None:
        self.verify_integrity()


@dataclass(frozen=True, slots=True)
class PersistedCandidateRevisionV3:
    """One Store-owned Candidate-v3 revision and its head metadata."""

    record: CandidateRevisionV3
    revision: int
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.record) is not CandidateRevisionV3:
            raise TypeError("persisted Candidate requires its exact value type")
        self.record.verify_integrity()
        _require_positive_int(self.revision, "Candidate revision")
        if self.predecessor_revision is None:
            if self.revision != 1:
                raise ValueError(
                    "only the first Candidate revision lacks a predecessor"
                )
        else:
            _require_positive_int(
                self.predecessor_revision,
                "Candidate predecessor revision",
            )
            if self.predecessor_revision != self.revision - 1:
                raise ValueError("Candidate predecessor revision is not contiguous")
        if (
            _require_sha256(self.payload_digest, "Candidate payload digest")
            != self.record.digest_sha256
        ):
            raise ValueError("persisted Candidate payload digest is stale")
        _require_text(self.created_actor, "Candidate created actor")
        _require_text(self.created_at, "Candidate created at")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("Candidate current-head state must be boolean")


@dataclass(frozen=True, slots=True)
class CandidateRevisionV4:
    """One sparse Candidate with exact Context treatment reliance and complete-target reach."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(value) for value in self.dependency_heads),
        )
        validated = validate_candidate_revision_v4(self.document)
        if not validated.ok:
            assert validated.failure is not None
            raise ValueError(validated.failure.message)
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Candidate revision digest is stale")
        if self.dependency_heads != _candidate_v2_dependency_heads(self.document):
            raise ValueError("Candidate dependency heads are stale")

    def verify_integrity(self) -> None:
        if type(self) is not CandidateRevisionV4:
            raise ValueError("Candidate subclasses have no authority")
        self.__post_init__()

    def verify_issued(self) -> None:
        self.verify_integrity()


@dataclass(frozen=True, slots=True)
class PersistedCandidateRevisionV4:
    """One Store-owned Candidate-v4 revision and its head metadata."""

    record: CandidateRevisionV4
    revision: int
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.record) is not CandidateRevisionV4:
            raise TypeError("persisted Candidate requires its exact value type")
        self.record.verify_integrity()
        _require_positive_int(self.revision, "Candidate revision")
        if self.predecessor_revision is None:
            if self.revision != 1:
                raise ValueError(
                    "only the first Candidate revision lacks a predecessor"
                )
        else:
            _require_positive_int(
                self.predecessor_revision,
                "Candidate predecessor revision",
            )
            if self.predecessor_revision != self.revision - 1:
                raise ValueError("Candidate predecessor revision is not contiguous")
        if (
            _require_sha256(self.payload_digest, "Candidate payload digest")
            != self.record.digest_sha256
        ):
            raise ValueError("persisted Candidate payload digest is stale")
        _require_text(self.created_actor, "Candidate created actor")
        _require_text(self.created_at, "Candidate created at")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("Candidate current-head state must be boolean")


@dataclass(frozen=True, slots=True)
class CandidateRevisionV5:
    """One sparse Candidate with participant provenance and unchanged mathematical authority."""

    document: Mapping[str, Any]
    digest_sha256: str
    dependency_heads: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        object.__setattr__(
            self,
            "dependency_heads",
            tuple(deep_freeze(value) for value in self.dependency_heads),
        )
        validated = validate_candidate_revision_v5(self.document)
        if not validated.ok:
            assert validated.failure is not None
            raise ValueError(validated.failure.message)
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Candidate revision digest is stale")
        if self.dependency_heads != _candidate_v2_dependency_heads(self.document):
            raise ValueError("Candidate dependency heads are stale")

    def verify_integrity(self) -> None:
        if type(self) is not CandidateRevisionV5:
            raise ValueError("Candidate subclasses have no authority")
        self.__post_init__()

    def verify_issued(self) -> None:
        self.verify_integrity()


@dataclass(frozen=True, slots=True)
class PersistedCandidateRevisionV5:
    """One Store-owned Candidate-v5 revision and its head metadata."""

    record: CandidateRevisionV5
    revision: int
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str
    is_current_head: bool

    def __post_init__(self) -> None:
        if type(self.record) is not CandidateRevisionV5:
            raise TypeError("persisted Candidate requires its exact value type")
        self.record.verify_integrity()
        _require_positive_int(self.revision, "Candidate revision")
        if self.predecessor_revision is None:
            if self.revision != 1:
                raise ValueError(
                    "only the first Candidate revision lacks a predecessor"
                )
        else:
            _require_positive_int(
                self.predecessor_revision,
                "Candidate predecessor revision",
            )
            if self.predecessor_revision != self.revision - 1:
                raise ValueError("Candidate predecessor revision is not contiguous")
        if (
            _require_sha256(self.payload_digest, "Candidate payload digest")
            != self.record.digest_sha256
        ):
            raise ValueError("persisted Candidate payload digest is stale")
        _require_text(self.created_actor, "Candidate created actor")
        _require_text(self.created_at, "Candidate created at")
        if not isinstance(self.is_current_head, bool):
            raise TypeError("Candidate current-head state must be boolean")


CandidateRevision = CandidateRevisionV2 | CandidateRevisionV3 | CandidateRevisionV4 | CandidateRevisionV5
PersistedCandidateRevision = (
    PersistedCandidateRevisionV2 | PersistedCandidateRevisionV3 | PersistedCandidateRevisionV4 | PersistedCandidateRevisionV5
)


def _candidate_revision_from_document(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str | None = None,
) -> CandidateRevision:
    validated = validate_candidate_revision(document, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        assert validated.failure is not None
        raise ValueError(validated.failure.message)
    material = deep_thaw(validated.value)
    values = {
        "document": material,
        "digest_sha256": _sha256(canonical_json_bytes(material)),
        "dependency_heads": _candidate_v2_dependency_heads(material),
    }
    if material["schema_version"] == CANDIDATE_REVISION_SCHEMA_VERSION:
        return CandidateRevisionV2(**values)
    if material["schema_version"] == CANDIDATE_REVISION_V3_SCHEMA_VERSION:
        return CandidateRevisionV3(**values)
    if material["schema_version"] == CANDIDATE_REVISION_V4_SCHEMA_VERSION:
        return CandidateRevisionV4(**values)
    return CandidateRevisionV5(**values)


class CandidateIdentityChange(ValueError):
    """A same-ID submission differs on specific fields of the normalized proposal."""

    def __init__(self, changed_fields: tuple[str, ...], predecessor: PersistedCandidateRevision) -> None:
        self.changed_fields = changed_fields
        selector = {"id": f"candidate:{predecessor.record.document['candidate_id']}", "revision": predecessor.revision}
        repair_link = canonical_json_bytes({
            "predecessor": selector, "genealogy": [{"relation": "repair_of", "candidate": selector}],
        }).decode("utf-8")
        super().__init__(
            "An identity-defining Candidate change requires a linked new identity. "
            "Fields differing from the current revision: " + ", ".join(changed_fields) + ". "
            "For a support or standing update on this ID, copy its current defining fields exactly. "
            "Keep applicable content, append a qualification or erratum to limitations and cite exact Evidence "
            "in supporting_refs. If you lack maintenance scope, pass the revision, note and reference to "
            "your parent or its maintainer. For a correction that changes the proposal itself, use a fresh "
            f"candidate_id and include these fields: {repair_link}. Reading the original revision then shows "
            "linked_repair_candidates. For a different proposal, choose the genealogy relation it actually bears."
        )


def _persisted_reference(
    value: PersistedCandidateRevision,
) -> Mapping[str, Any]:
    return deep_freeze(
        {
            "candidate_id": value.record.document["candidate_id"],
            "revision": value.revision,
            "digest_sha256": value.payload_digest,
        }
    )


def _validate_candidate_lineage(
    candidate: CandidateRevision, predecessor: PersistedCandidateRevision | None,
) -> None:
    if predecessor is None:
        return
    previous = predecessor.record.document
    if previous["candidate_id"] == candidate.document["candidate_id"]:
        changed = tuple(
            field for field in CANDIDATE_IDENTITY_FIELDS
            if previous.get(field) != candidate.document.get(field)
        )
        if changed:
            raise CandidateIdentityChange(changed, predecessor)
        return

    expected_link = _persisted_reference(predecessor)
    if not any(edge["candidate_ref"] == expected_link for edge in candidate.document.get("genealogy", ())):
        raise ValueError(
            "A new Candidate identity requires an exact genealogy link to its predecessor. "
            "Use the same Candidate id and revision in predecessor and genealogy[].candidate."
        )


def _prepare_candidate_revision_v2_legacy_document(
    *,
    authority: DirectExecutiveEpochAuthority,
    candidate_id: str,
    proposal_kind: str,
    exact_statement: str,
    standing: Mapping[str, Any],
    predecessor: PersistedCandidateRevisionV2 | None = None,
    mechanism: str | None = None,
    scope_and_reach: str | None = None,
    objects: Sequence[str] | None = None,
    hypotheses: Sequence[str] | None = None,
    domain: str | None = None,
    quantifiers: Sequence[str] | None = None,
    normalization: Sequence[str] | None = None,
    argument_edges: Sequence[Mapping[str, Any]] | None = None,
    supporting_refs: Sequence[Mapping[str, Any]] | None = None,
    obligations: Sequence[str] | None = None,
    gaps: Sequence[str] | None = None,
    objections: Sequence[str] | None = None,
    circularity_risks: Sequence[str] | None = None,
    falsifiers: Sequence[str] | None = None,
    discriminators: Sequence[str] | None = None,
    limitations: Sequence[str] | None = None,
    non_inferences: Sequence[str] | None = None,
    genealogy: Sequence[Mapping[str, Any]] | None = None,
    provenance: Mapping[str, Any] | None = None,
    repo_root: Path | str | None = None,
) -> CandidateRevisionV2:
    """Prepare immutable v2 material for historical compatibility fixtures."""

    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError("Candidate requires direct Executive Epoch authority")
    authority.verify_integrity()
    candidate_id = _require_text(candidate_id, "candidate_id")
    proposal_kind = _require_text(proposal_kind, "proposal_kind")
    exact_statement = _require_text(exact_statement, "exact_statement")
    if not isinstance(standing, Mapping):
        raise ValueError("standing must be an object")
    if predecessor is not None:
        if type(predecessor) is not PersistedCandidateRevisionV2:
            raise TypeError("predecessor must be a persisted Candidate revision")
        predecessor.__post_init__()
        if not predecessor.is_current_head:
            raise ValueError("Candidate predecessor must be the current head")
        if predecessor.record.document["mission_id"] != authority.mission_id:
            raise ValueError("Candidate predecessor belongs to another Mission")

    if provenance is None:
        if (
            predecessor is not None
            and predecessor.record.document["candidate_id"] == candidate_id
        ):
            selected_provenance = deep_thaw(predecessor.record.document["provenance"])
        else:
            selected_provenance = {
                "kind": "native_executive_epoch",
                "executive_epoch_id": authority.executive_epoch_id,
                "executive_epoch_authority_sha256": authority.authority_sha256,
            }
    else:
        if not isinstance(provenance, Mapping):
            raise ValueError("provenance must be an object")
        selected_provenance = deep_thaw(provenance)

    document: dict[str, Any] = {
        "schema_version": CANDIDATE_REVISION_SCHEMA_VERSION,
        "kind": "candidate_revision",
        "contract_schema_sha256": candidate_schema_digest(repo_root),
        "candidate_id": candidate_id,
        "mission_id": _require_text(authority.mission_id, "mission_id"),
        "proposal_kind": proposal_kind,
        "exact_statement": exact_statement,
        "standing": deep_thaw(standing),
        "provenance": selected_provenance,
        "authority_class": "candidate_only",
        "canonical_effect": "none",
    }
    for field_name, value in (
        ("mechanism", mechanism),
        ("scope_and_reach", scope_and_reach),
        ("domain", domain),
    ):
        if value is not None:
            document[field_name] = _require_text(value, field_name)
    for field_name, values in (
        ("objects", objects),
        ("hypotheses", hypotheses),
        ("quantifiers", quantifiers),
        ("normalization", normalization),
        ("obligations", obligations),
        ("gaps", gaps),
        ("objections", objections),
        ("circularity_risks", circularity_risks),
        ("falsifiers", falsifiers),
        ("discriminators", discriminators),
        ("limitations", limitations),
        ("non_inferences", non_inferences),
    ):
        normalized = _normalize_texts(values, field_name)
        if normalized:
            document[field_name] = normalized
    normalized_edges = _normalize_argument_edges(argument_edges)
    if normalized_edges:
        document["argument_edges"] = normalized_edges
    normalized_refs = _normalize_mappings(supporting_refs, "supporting_refs")
    if normalized_refs:
        document["supporting_refs"] = normalized_refs
    normalized_genealogy = _normalize_mappings(genealogy, "genealogy")
    if normalized_genealogy:
        document["genealogy"] = normalized_genealogy

    candidate = _candidate_revision_from_document(document, repo_root=repo_root)
    if type(candidate) is not CandidateRevisionV2:
        raise ValueError("Candidate-v2 preparation produced the wrong schema version")
    _validate_candidate_lineage(candidate, predecessor)
    return candidate


def prepare_candidate_revision_v3(
    *,
    authority: DirectExecutiveEpochAuthority,
    candidate_id: str,
    proposal_kind: str,
    exact_statement: str,
    standing: Mapping[str, Any],
    predecessor: PersistedCandidateRevision | None = None,
    complete_target_claim: Mapping[str, Any] | None = None,
    mechanism: str | None = None,
    scope_and_reach: str | None = None,
    objects: Sequence[str] | None = None,
    hypotheses: Sequence[str] | None = None,
    domain: str | None = None,
    quantifiers: Sequence[str] | None = None,
    normalization: Sequence[str] | None = None,
    argument_edges: Sequence[Mapping[str, Any]] | None = None,
    supporting_refs: Sequence[Mapping[str, Any]] | None = None,
    obligations: Sequence[str] | None = None,
    gaps: Sequence[str] | None = None,
    objections: Sequence[str] | None = None,
    circularity_risks: Sequence[str] | None = None,
    falsifiers: Sequence[str] | None = None,
    discriminators: Sequence[str] | None = None,
    limitations: Sequence[str] | None = None,
    non_inferences: Sequence[str] | None = None,
    genealogy: Sequence[Mapping[str, Any]] | None = None,
    provenance: Mapping[str, Any] | None = None,
    repo_root: Path | str | None = None,
) -> CandidateRevisionV3:
    """Prepare one Candidate-v3 revision without fabricating formal ancestry."""

    if type(authority) is not DirectExecutiveEpochAuthority:
        raise TypeError("Candidate requires direct Executive Epoch authority")
    authority.verify_integrity()
    candidate_id = _require_text(candidate_id, "candidate_id")
    proposal_kind = _require_text(proposal_kind, "proposal_kind")
    exact_statement = _require_text(exact_statement, "exact_statement")
    if not isinstance(standing, Mapping):
        raise ValueError("standing must be an object")
    if predecessor is not None:
        if type(predecessor) not in (
            PersistedCandidateRevisionV2,
            PersistedCandidateRevisionV3,
        ):
            raise TypeError("predecessor must be a persisted Candidate revision")
        predecessor.__post_init__()
        if not predecessor.is_current_head:
            raise ValueError("Candidate predecessor must be the current head")
        if predecessor.record.document["mission_id"] != authority.mission_id:
            raise ValueError("Candidate predecessor belongs to another Mission")

    if provenance is None:
        if (
            predecessor is not None
            and predecessor.record.document["candidate_id"] == candidate_id
        ):
            selected_provenance = deep_thaw(predecessor.record.document["provenance"])
        else:
            selected_provenance = {
                "kind": "native_executive_epoch",
                "executive_epoch_id": authority.executive_epoch_id,
                "executive_epoch_authority_sha256": authority.authority_sha256,
            }
    else:
        if not isinstance(provenance, Mapping):
            raise ValueError("provenance must be an object")
        selected_provenance = deep_thaw(provenance)

    document: dict[str, Any] = {
        "schema_version": CANDIDATE_REVISION_V3_SCHEMA_VERSION,
        "kind": "candidate_revision",
        "contract_schema_sha256": candidate_schema_digest_v3(repo_root),
        "candidate_id": candidate_id,
        "mission_id": _require_text(authority.mission_id, "mission_id"),
        "proposal_kind": proposal_kind,
        "exact_statement": exact_statement,
        "standing": deep_thaw(standing),
        "provenance": selected_provenance,
        "authority_class": "candidate_only",
        "canonical_effect": "none",
    }
    if complete_target_claim is not None:
        if not isinstance(complete_target_claim, Mapping):
            raise ValueError("complete_target_claim must be an object")
        document["complete_target_claim"] = deep_thaw(complete_target_claim)
    for field_name, value in (
        ("mechanism", mechanism),
        ("scope_and_reach", scope_and_reach),
        ("domain", domain),
    ):
        if value is not None:
            document[field_name] = _require_text(value, field_name)
    for field_name, values in (
        ("objects", objects),
        ("hypotheses", hypotheses),
        ("quantifiers", quantifiers),
        ("normalization", normalization),
        ("obligations", obligations),
        ("gaps", gaps),
        ("objections", objections),
        ("circularity_risks", circularity_risks),
        ("falsifiers", falsifiers),
        ("discriminators", discriminators),
        ("limitations", limitations),
        ("non_inferences", non_inferences),
    ):
        normalized = _normalize_texts(values, field_name)
        if normalized:
            document[field_name] = normalized
    normalized_edges = _normalize_argument_edges(argument_edges)
    if normalized_edges:
        document["argument_edges"] = normalized_edges
    normalized_refs = _normalize_mappings(supporting_refs, "supporting_refs")
    if normalized_refs:
        document["supporting_refs"] = normalized_refs
    normalized_genealogy = _normalize_mappings(genealogy, "genealogy")
    if normalized_genealogy:
        document["genealogy"] = normalized_genealogy

    candidate = _candidate_revision_from_document(document, repo_root=repo_root)
    if type(candidate) is not CandidateRevisionV3:
        raise ValueError("Candidate-v3 preparation produced the wrong schema version")
    _validate_candidate_lineage(candidate, predecessor)
    return candidate


def prepare_candidate_revision(
    *,
    authority: DirectExecutiveEpochAuthority | ParticipantAuthority,
    candidate_id: str,
    proposal_kind: str,
    exact_statement: str,
    standing: Mapping[str, Any],
    predecessor: PersistedCandidateRevision | None = None,
    complete_target_claim: Mapping[str, Any] | None = None,
    mechanism: str | None = None,
    scope_and_reach: str | None = None,
    objects: Sequence[str] | None = None,
    hypotheses: Sequence[str] | None = None,
    domain: str | None = None,
    quantifiers: Sequence[str] | None = None,
    normalization: Sequence[str] | None = None,
    argument_edges: Sequence[Mapping[str, Any]] | None = None,
    supporting_refs: Sequence[Mapping[str, Any]] | None = None,
    obligations: Sequence[str] | None = None,
    gaps: Sequence[str] | None = None,
    objections: Sequence[str] | None = None,
    circularity_risks: Sequence[str] | None = None,
    falsifiers: Sequence[str] | None = None,
    discriminators: Sequence[str] | None = None,
    limitations: Sequence[str] | None = None,
    non_inferences: Sequence[str] | None = None,
    genealogy: Sequence[Mapping[str, Any]] | None = None,
    provenance: Mapping[str, Any] | None = None,
    repo_root: Path | str | None = None,
) -> CandidateRevisionV4 | CandidateRevisionV5:
    """Prepare current participant-v5 or legacy-v4 without fabricating ancestry."""

    if type(authority) not in (DirectExecutiveEpochAuthority, ParticipantAuthority):
        raise TypeError("Candidate requires authenticated Mission scientific authority")
    authority.verify_integrity()
    candidate_id = _require_text(candidate_id, "candidate_id")
    proposal_kind = _require_text(proposal_kind, "proposal_kind")
    exact_statement = _require_text(exact_statement, "exact_statement")
    if not isinstance(standing, Mapping):
        raise ValueError("standing must be an object")
    if predecessor is not None:
        if type(predecessor) not in (
            PersistedCandidateRevisionV2,
            PersistedCandidateRevisionV3,
            PersistedCandidateRevisionV4,
            PersistedCandidateRevisionV5,
        ):
            raise TypeError("predecessor must be a persisted Candidate revision")
        predecessor.__post_init__()
        if not predecessor.is_current_head:
            raise ValueError("Candidate predecessor must be the current head")
        if predecessor.record.document["mission_id"] != authority.mission_id:
            raise ValueError("Candidate predecessor belongs to another Mission")

    if provenance is None:
        if (
            predecessor is not None
            and predecessor.record.document["candidate_id"] == candidate_id
        ):
            selected_provenance = deep_thaw(predecessor.record.document["provenance"])
        else:
            selected_provenance = authority_provenance(authority)
    else:
        if not isinstance(provenance, Mapping):
            raise ValueError("provenance must be an object")
        selected_provenance = deep_thaw(provenance)

    if complete_target_claim is not None and (
        not isinstance(complete_target_claim, Mapping)
        or complete_target_claim.get("target") != for_project(authority.project_id).selector
    ):
        raise ValueError("complete_target_claim must select the Mission project's conjecture")
    participant = type(authority) is ParticipantAuthority
    if participant and selected_provenance.get("kind") in {
        "mission_participant", "native_executive_epoch"
    }:
        inherited = (
            predecessor is not None
            and selected_provenance == deep_thaw(predecessor.record.document["provenance"])
        )
        if selected_provenance != authority_provenance(authority) and not inherited:
            raise ValueError("Candidate native provenance requires its actual author or exact predecessor")
    document: dict[str, Any] = {
        "schema_version": (
            CANDIDATE_REVISION_V5_SCHEMA_VERSION if participant
            else CANDIDATE_REVISION_V4_SCHEMA_VERSION
        ),
        "kind": "candidate_revision",
        "contract_schema_sha256": (
            candidate_schema_digest_v5(repo_root) if participant
            else candidate_schema_digest_v4(repo_root)
        ),
        "candidate_id": candidate_id,
        "mission_id": _require_text(authority.mission_id, "mission_id"),
        "proposal_kind": proposal_kind,
        "exact_statement": exact_statement,
        "standing": deep_thaw(standing),
        "provenance": selected_provenance,
        "authority_class": "candidate_only",
        "canonical_effect": "none",
    }
    if complete_target_claim is not None:
        if not isinstance(complete_target_claim, Mapping):
            raise ValueError("complete_target_claim must be an object")
        document["complete_target_claim"] = deep_thaw(complete_target_claim)
    for field_name, value in (
        ("mechanism", mechanism),
        ("scope_and_reach", scope_and_reach),
        ("domain", domain),
    ):
        if value is not None:
            document[field_name] = _require_text(value, field_name)
    for field_name, values in (
        ("objects", objects),
        ("hypotheses", hypotheses),
        ("quantifiers", quantifiers),
        ("normalization", normalization),
        ("obligations", obligations),
        ("gaps", gaps),
        ("objections", objections),
        ("circularity_risks", circularity_risks),
        ("falsifiers", falsifiers),
        ("discriminators", discriminators),
        ("limitations", limitations),
        ("non_inferences", non_inferences),
    ):
        normalized = _normalize_texts(values, field_name)
        if normalized:
            document[field_name] = normalized
    normalized_edges = _normalize_argument_edges(argument_edges)
    if normalized_edges:
        document["argument_edges"] = normalized_edges
    normalized_refs = _normalize_mappings(supporting_refs, "supporting_refs")
    if normalized_refs:
        document["supporting_refs"] = normalized_refs
    normalized_genealogy = _normalize_mappings(genealogy, "genealogy")
    if normalized_genealogy:
        document["genealogy"] = normalized_genealogy

    candidate = _candidate_revision_from_document(document, repo_root=repo_root)
    expected_type = CandidateRevisionV5 if participant else CandidateRevisionV4
    if type(candidate) is not expected_type:
        raise ValueError("Candidate preparation produced the wrong schema version")
    _validate_candidate_lineage(candidate, predecessor)
    return candidate


def prepare_candidate_revision_v4(**kwargs: Any) -> CandidateRevisionV4:
    """Retain the legacy version-owned constructor and exact schema bytes."""
    if type(kwargs.get("authority")) is not DirectExecutiveEpochAuthority:
        raise TypeError("Candidate-v4 requires legacy Executive Epoch authority")
    record = prepare_candidate_revision(**kwargs)
    assert type(record) is CandidateRevisionV4
    return record


def prepare_candidate_revision_v5(**kwargs: Any) -> CandidateRevisionV5:
    """Prepare a participant-authored Candidate without inventing an Epoch."""
    if type(kwargs.get("authority")) is not ParticipantAuthority:
        raise TypeError("Candidate-v5 requires participant authority")
    record = prepare_candidate_revision(**kwargs)
    assert type(record) is CandidateRevisionV5
    return record


def _candidate_v2_requires_a1(document: Mapping[str, Any]) -> bool:
    """Preserve the immutable Candidate-v2 wording-based A1 classification."""

    statement_parts = [document.get("exact_statement"), document.get("mechanism")]
    statement = " ".join(
        value for value in statement_parts if isinstance(value, str) and value
    )
    scope = document.get("scope_and_reach")
    text = " ".join(statement.casefold().split())
    claimed_scope = " ".join(scope.casefold().split()) if isinstance(scope, str) else ""
    return bool(
        _RH_DIRECT_ASSERTION_RE.search(text)
        or _RH_COMPLETE_SCOPE_RE.search(text)
        or _RH_COMPLETE_SCOPE_RE.search(claimed_scope)
    )


def candidate_requires_a1(document: Mapping[str, Any]) -> bool:
    """Identify A1 by the exact version-owned Candidate contract."""

    if document.get("schema_version") == CANDIDATE_REVISION_SCHEMA_VERSION:
        return _candidate_v2_requires_a1(document)
    if document.get("schema_version") in {
        CANDIDATE_REVISION_V3_SCHEMA_VERSION, CANDIDATE_REVISION_V4_SCHEMA_VERSION,
        CANDIDATE_REVISION_V5_SCHEMA_VERSION,
    }:
        return "complete_target_claim" in document
    return False


def candidate_complete_target_claim(
    document: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Project exact v3 reach or the explicitly unspecified v2 legacy direction."""

    if document.get("schema_version") in {
        CANDIDATE_REVISION_V3_SCHEMA_VERSION, CANDIDATE_REVISION_V4_SCHEMA_VERSION,
        CANDIDATE_REVISION_V5_SCHEMA_VERSION,
    }:
        claim = document.get("complete_target_claim")
        return None if claim is None else deep_freeze(deep_thaw(claim))
    if (
        document.get("schema_version") == CANDIDATE_REVISION_SCHEMA_VERSION
        and _candidate_v2_requires_a1(document)
    ):
        return deep_freeze(
            {
                "target": "riemann_hypothesis",
                "disposition": "legacy_unspecified",
            }
        )
    return None


def candidate_a1_requirement(
    document: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Return the inseparable preservation requirement for the exact complete claim."""

    claim = candidate_complete_target_claim(document)
    if claim is None:
        return None
    target = for_selector(claim["target"])
    return deep_freeze({**_A1_REQUIREMENT, "classification": target.a1_classification})


def _candidate_store_dependency_heads(
    record: CandidateRevision,
) -> Mapping[str, tuple[int, str]]:
    prefixes = {
        "evidence": "evidence",
        "context": "context",
        "branch": "branch",
        "candidate": "candidate",
    }
    dependencies: dict[str, tuple[int, str]] = {}
    for reference in record.dependency_heads:
        prefix = prefixes[str(reference["kind"])]
        dependencies[f"{prefix}:{reference['id']}"] = (
            int(reference["revision"]),
            str(reference["digest_sha256"]),
        )
    return deep_freeze(dict(sorted(dependencies.items())))


def commit_candidate_revision(
    store: Any,
    *,
    authority: DirectExecutiveEpochAuthority | ParticipantAuthority,
    record: CandidateRevision,
    lease: Any,
    actor: str,
    expected_head_revision: int | None = None,
    expected_head_payload_digest: str | None = None,
    expected_dependency_heads: Mapping[str, tuple[int, str]] | None = None,
    command_id: str | None = None,
) -> Any:
    """Commit one Candidate and any required A1 hold atomically."""

    if type(record) not in (CandidateRevisionV4, CandidateRevisionV5):
        raise TypeError(
            "current Candidate commits require an exact Candidate-v4 or v5 value"
        )
    record.verify_integrity()
    if type(authority) not in (DirectExecutiveEpochAuthority, ParticipantAuthority):
        raise TypeError("Candidate commit requires authenticated Mission scientific authority")
    authority.verify_integrity()
    if record.document["mission_id"] != authority.mission_id:
        raise ValueError("Candidate revision belongs to another Mission")
    if type(authority) is ParticipantAuthority:
        if type(record) is not CandidateRevisionV5:
            raise TypeError("participant Candidate commits require Candidate-v5")
        # Preparation is not a lasting permission. The Store checks current
        # responsibility and maintenance scope in the same committing transaction.
        # Candidate provenance remains the original scientific ancestry, including
        # when a successor revises a predecessor's still-useful Candidate.
        active_authority = authority
    else:
        if type(record) is not CandidateRevisionV4:
            raise TypeError("legacy Candidate commits require Candidate-v4")
        event_readbacks = store.read_active_executive_epoch(authority.mission_id)
        if event_readbacks is None:
            raise ValueError("Candidate commit requires one active Executive Epoch")
        metadata = store.read_metadata()
        active_authority = reissue_direct_executive_epoch_authority(
            event_readbacks=event_readbacks,
            project_id=_require_text(metadata["project_id"], "project_id"),
            root_identity=_require_text(metadata["root_identity"], "root_identity"),
            canonical_authority_digest=_require_sha256(
                metadata["canonical_authority_digest"],
                "canonical_authority_digest",
            ),
        )
        if authority.authority_sha256 != active_authority.authority_sha256:
            raise ValueError("Candidate authority differs from the active Store epoch")
        provenance = record.document["provenance"]
        if provenance["kind"] == "native_executive_epoch" and (
            provenance["executive_epoch_id"] != active_authority.executive_epoch_id
            or provenance["executive_epoch_authority_sha256"]
            != active_authority.authority_sha256
        ):
            raise ValueError(
                "Candidate native provenance differs from the active Store epoch binding"
            )
    if (expected_head_revision is None) != (expected_head_payload_digest is None):
        raise ValueError("expected Candidate head revision and digest travel together")
    if expected_head_revision is not None:
        _require_positive_int(
            expected_head_revision, "expected Candidate head revision"
        )
        _require_sha256(
            expected_head_payload_digest,
            "expected Candidate head payload digest",
        )
    selected_dependencies = (
        _candidate_store_dependency_heads(record)
        if expected_dependency_heads is None
        else expected_dependency_heads
    )
    dependency_heads = {
        str(key): (int(value[0]), str(value[1]))
        for key, value in selected_dependencies.items()
    }
    return store.commit_candidate_revision(
        executive_epoch_id=active_authority.executive_epoch_id,
        mission_id=str(record.document["mission_id"]),
        candidate_id=str(record.document["candidate_id"]),
        payload=record.document,
        expected_head_revision=expected_head_revision,
        expected_head_payload_digest=expected_head_payload_digest,
        dependency_heads=dependency_heads,
        lease=lease,
        command_id=(
            command_id
            or f"candidate:{record.document['candidate_id']}:{record.digest_sha256}"
        ),
        actor=_require_text(actor, "Candidate actor"),
        expected_canonical_authority_digest=active_authority.canonical_authority_digest,
        a1_requirement=candidate_a1_requirement(record.document),
        **authority_store_kwargs(active_authority),
    )


def read_candidate_revision(
    store: Any,
    *,
    mission_id: str,
    candidate_id: str,
    revision: int | None = None,
) -> PersistedCandidateRevision:
    """Read one current or historical Candidate owner revision."""

    mission_id = _require_text(mission_id, "mission_id")
    candidate_id = _require_text(candidate_id, "candidate_id")
    if revision is not None:
        _require_positive_int(revision, "Candidate revision")
    stored = store.read_candidate_revision(
        candidate_id=candidate_id,
        mission_id=mission_id,
        revision=revision,
    )
    record = _candidate_revision_from_document(stored["payload"])
    if (
        record.document["candidate_id"] != candidate_id
        or record.document["mission_id"] != mission_id
    ):
        raise ValueError("stored Candidate payload identity differs from its owner key")
    current = (
        stored
        if revision is None
        else store.read_candidate_revision(
            candidate_id=candidate_id,
            mission_id=mission_id,
        )
    )
    values = {
        "record": record,
        "revision": int(stored["revision"]),
        "payload_digest": str(stored["payload_digest"]),
        "predecessor_revision": (
            None
            if stored["predecessor_revision"] is None
            else int(stored["predecessor_revision"])
        ),
        "created_actor": str(stored["created_actor"]),
        "created_at": str(stored["created_at"]),
        "is_current_head": (
            int(current["revision"]) == int(stored["revision"])
            and str(current["payload_digest"]) == str(stored["payload_digest"])
        ),
    }
    if type(record) is CandidateRevisionV2:
        return PersistedCandidateRevisionV2(**values)
    if type(record) is CandidateRevisionV3:
        return PersistedCandidateRevisionV3(**values)
    if type(record) is CandidateRevisionV4:
        return PersistedCandidateRevisionV4(**values)
    return PersistedCandidateRevisionV5(**values)


__all__ = [
    "CANDIDATE_IDENTITY_FIELDS",
    "CANDIDATE_REVISION_SCHEMA_REPO_PATH",
    "CANDIDATE_REVISION_SCHEMA_VERSION",
    "CANDIDATE_REVISION_V3_SCHEMA_REPO_PATH",
    "CANDIDATE_REVISION_V4_SCHEMA_REPO_PATH",
    "CANDIDATE_REVISION_V5_SCHEMA_REPO_PATH",
    "CANDIDATE_REVISION_V3_SCHEMA_VERSION",
    "CANDIDATE_REVISION_V4_SCHEMA_VERSION",
    "CANDIDATE_REVISION_V5_SCHEMA_VERSION",
    "CandidateIdentityChange",
    "CandidateRevision",
    "CandidateRevisionV2",
    "CandidateRevisionV3",
    "CandidateRevisionV4",
    "CandidateRevisionV5",
    "PersistedCandidateRevision",
    "PersistedCandidateRevisionV2",
    "PersistedCandidateRevisionV3",
    "PersistedCandidateRevisionV4",
    "PersistedCandidateRevisionV5",
    "candidate_a1_requirement",
    "candidate_complete_target_claim",
    "candidate_requires_a1",
    "candidate_schema_digest",
    "candidate_schema_digest_v3",
    "candidate_schema_digest_v4",
    "candidate_schema_digest_v5",
    "commit_candidate_revision",
    "prepare_candidate_revision",
    "prepare_candidate_revision_v3",
    "prepare_candidate_revision_v4",
    "prepare_candidate_revision_v5",
    "read_candidate_revision",
    "validate_candidate_revision",
    "validate_candidate_revision_v2",
    "validate_candidate_revision_v3",
    "validate_candidate_revision_v4",
    "validate_candidate_revision_v5",
]
