"""Pure, non-authoritative research-workbench qualification model.

The workbench can represent candidate mathematics, including a purported full
proof, but it has no write path into canonical mathematical state.  All
operations in this module are deterministic and proof-neutral.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .json_support import (
    canonical_json_bytes,
    DuplicateKeyError,
    NonFiniteJSONError,
    loads_strict_json_object,
)
from .canonical_snapshot import same_canonical_base, verify_snapshot_current
from .research_model import (
    AuthorityVector,
    CanonicalStateSnapshot,
    CONTEXT_RENDERER_CONTRACT_VERSION,
    OperationFailure,
    OperationResult,
    SourceClass,
    deep_freeze,
    deep_thaw,
)
from .validator import _schema_violations


WORKBENCH_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/research_workbench.schema.json"
)
WORKBENCH_RENDERER_CONTRACT_VERSION = CONTEXT_RENDERER_CONTRACT_VERSION

_TOP_LEVEL_FAMILIES = {
    "branch": "branches",
    "strategy": "strategies",
    "context": "contexts",
    "session": "sessions",
    "candidate": "candidates",
}
_CANONICAL_FAMILIES = {
    "canonical_project": ("project", None),
    "canonical_object": ("canonical_objects", None),
    "canonical_obligation": ("obligations", None),
    "canonical_dag_node": ("dag", "nodes"),
    "canonical_dag_edge": ("dag", "edges"),
    "canonical_claim": ("claims", None),
    "canonical_counterexample": ("counterexamples", None),
    "canonical_source": ("sources", None),
    "canonical_receipt": ("audit_receipts", None),
}
_CANDIDATE_COLLECTIONS = {
    "candidate_domain": "candidate_local_domains",
    "candidate_object": "candidate_local_objects",
    "candidate_hypothesis": "candidate_local_hypotheses",
    "candidate_statement": "candidate_local_statements",
    "candidate_obligation": "candidate_local_obligations",
    "candidate_edge": "proposed_edges",
}
_REFERENCE_KINDS = set(_CANONICAL_FAMILIES) | set(_TOP_LEVEL_FAMILIES) | {
    *set(_CANDIDATE_COLLECTIONS),
    "candidate_conclusion",
}
_REVISION_BOUND_KINDS = {"branch", "strategy", "session"}
_WORKBENCH_STATUS_FIELDS = {
    "maturation_state",
    "allocation",
    "cursor_status",
    "attention_lifecycle",
    "decision",
    "approval_state",
    "phase",
    "lifecycle",
    "outcome",
    "disposition",
    "admission_state",
}
_GATE_A_ALLOWED_ACTIONS = {
    "create_candidate_local_material",
    "revise_non_authoritative_workbench",
    "render_authored_context",
    "record_proof_neutral_evidence",
    "perform_independent_review",
    "compare_historical_fixture",
}
_GATE_A_REQUIRED_PROHIBITIONS = {
    "write_canonical_state",
    "claim_mathematical_admission",
    "dispatch_campaign",
    "mutate_provider_infrastructure",
    "make_public_proof_claim",
}


@dataclass(frozen=True, slots=True)
class ResearchWorkbenchSnapshot:
    """Validated, deeply immutable synthetic workbench state."""

    document: Mapping[str, Any]
    raw_sha256: str
    normalized_workbench_sha256: str
    schema_sha256: str
    source_class: SourceClass
    canonical_snapshot: CanonicalStateSnapshot
    parent: ResearchWorkbenchSnapshot | None = None
    transition_kind: str | None = None
    transition_arguments: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.source_class is not SourceClass.SYNTHETIC_FIXTURE:
            raise ValueError("qualification workbenches must be synthetic fixtures")
        if self.raw_sha256 != _sha256(serialize_workbench(self.document)):
            raise ValueError("workbench raw digest does not match its document")
        if self.normalized_workbench_sha256 != workbench_document_digest(self.document):
            raise ValueError("workbench normalized digest does not match its document")
        if self.parent is None:
            if self.transition_kind is not None or self.transition_arguments is not None:
                raise ValueError("initial workbench snapshots cannot claim a transition")
        elif self.transition_kind not in {"record_transition", "literal_duplicate_merge"}:
            raise ValueError("derived workbench snapshots require a known transition kind")
        elif not isinstance(self.transition_arguments, Mapping):
            raise ValueError("derived workbench snapshots require transition arguments")
        if self.transition_arguments is not None:
            object.__setattr__(
                self, "transition_arguments", deep_freeze(self.transition_arguments)
            )


def _current_workbench_schema(
    snapshot: CanonicalStateSnapshot,
) -> tuple[Mapping[str, Any] | None, str | None, OperationFailure | None]:
    root = snapshot.repo_root
    if root is None:
        return None, None, OperationFailure(
            "workbench_authority_violation",
            "canonical_snapshot.repo_root",
            "workbench validation requires a live repository-bound canonical snapshot",
        )
    path = (root / WORKBENCH_SCHEMA_REPO_PATH).resolve()
    expected_path = snapshot.authority_vector.workbench_schema_path
    expected_digest = snapshot.authority_vector.workbench_schema_sha256
    if expected_path != WORKBENCH_SCHEMA_REPO_PATH or not expected_digest:
        return None, None, OperationFailure(
            "workbench_authority_violation",
            "authority_vector.workbench_schema_path",
            "canonical authority does not bind the sole workbench schema",
        )
    try:
        raw = path.read_bytes()
        schema = loads_strict_json_object(raw)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, None, OperationFailure(
            "workbench_authority_violation", str(path), str(exc)
        )
    digest = _sha256(raw)
    if digest != expected_digest:
        return None, None, OperationFailure(
            "workbench_authority_violation",
            str(path),
            "workbench schema bytes differ from the canonical authority vector",
        )
    return schema, digest, None


def workbench_snapshot_failure(
    workbench: ResearchWorkbenchSnapshot,
    snapshot: CanonicalStateSnapshot,
) -> OperationFailure | None:
    """Reject unvalidated, stale, forged, or cross-authority workbench inputs."""

    if not isinstance(workbench, ResearchWorkbenchSnapshot):
        return OperationFailure(
            "workbench_authority_violation",
            "workbench",
            "operation requires a validated ResearchWorkbenchSnapshot",
        )
    if not same_canonical_base(workbench.canonical_snapshot, snapshot):
        return OperationFailure(
            "canonical_baseline_mismatch",
            "workbench.canonical_snapshot",
            "workbench and operation do not share the same canonical baseline",
        )
    if workbench.source_class is not SourceClass.SYNTHETIC_FIXTURE:
        return OperationFailure(
            "workbench_authority_violation",
            "workbench.source_class",
            "qualification workbench must remain synthetic_fixture",
        )
    if workbench.raw_sha256 != _sha256(serialize_workbench(workbench.document)):
        return OperationFailure(
            "workbench_authority_violation",
            "workbench.raw_sha256",
            "workbench bytes do not match the validated snapshot",
        )
    if workbench.normalized_workbench_sha256 != workbench_document_digest(
        workbench.document
    ):
        return OperationFailure(
            "workbench_authority_violation",
            "workbench.normalized_workbench_sha256",
            "workbench meaning does not match the validated snapshot",
        )
    if (
        snapshot.authority_vector.workbench_schema_sha256 is not None
        and workbench.schema_sha256
        != snapshot.authority_vector.workbench_schema_sha256
    ):
        return OperationFailure(
            "workbench_authority_violation",
            "workbench.schema_sha256",
            "workbench validation schema differs from canonical authority",
        )
    current_failure = verify_snapshot_current(snapshot)
    if current_failure is not None:
        return current_failure
    schema, _, schema_failure = _current_workbench_schema(snapshot)
    if schema_failure is not None or schema is None:
        return schema_failure
    violations = _schema_violations(workbench.document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return OperationFailure(
            "workbench_authority_violation", location, f"workbench schema: {message}"
        )
    semantic_failure = _validate_semantics(workbench.document, snapshot)
    if semantic_failure is not None:
        return semantic_failure
    if workbench.parent is None:
        return _initial_document_failure(workbench.document)
    if not same_canonical_base(workbench.parent.canonical_snapshot, snapshot):
        return OperationFailure(
            "canonical_baseline_mismatch",
            "workbench.parent",
            "transition parent does not share the current canonical baseline",
        )
    parent_failure = workbench_snapshot_failure(workbench.parent, snapshot)
    if parent_failure is not None:
        return parent_failure
    arguments = deep_thaw(workbench.transition_arguments or {})
    if workbench.transition_kind == "record_transition":
        expected = transition_workbench_record(workbench.parent, **arguments)
    elif workbench.transition_kind == "literal_duplicate_merge":
        expected = merge_literal_workbench_duplicate(workbench.parent, **arguments)
    else:
        return OperationFailure(
            "workbench_revision_conflict",
            "workbench.transition_kind",
            "derived workbench snapshot has no replayable transition",
        )
    if not expected.ok or expected.value is None:
        failure = expected.failure
        return failure or OperationFailure(
            "workbench_revision_conflict",
            "workbench.transition_arguments",
            "recorded transition cannot be replayed from its validated parent",
        )
    if serialize_workbench(expected.value) != serialize_workbench(workbench):
        return OperationFailure(
            "workbench_revision_conflict",
            "workbench.revision_history",
            "workbench document does not equal replay of its complete validated transition chain",
        )
    return None


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def serialize_workbench(document: Mapping[str, Any] | ResearchWorkbenchSnapshot) -> bytes:
    """Return stable UTF-8 JSON bytes; this is not a persistence operation."""

    value = document.document if isinstance(document, ResearchWorkbenchSnapshot) else document
    return canonical_json_bytes(deep_thaw(value))


def _normalize_embedded_workbench_hashes(value: Any) -> Any:
    if isinstance(value, Mapping):
        normalized = {
            str(key): _normalize_embedded_workbench_hashes(item)
            for key, item in value.items()
        }
        if "workbench_sha256" in normalized:
            normalized["workbench_sha256"] = None
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_embedded_workbench_hashes(item) for item in value]
    return value


def workbench_document_digest(document: Mapping[str, Any]) -> str:
    """Hash a workbench after nulling every recursively embedded self-hash."""

    return _sha256(canonical_json_bytes(_normalize_embedded_workbench_hashes(document)))


def _record_revision_sha256(record: Mapping[str, Any]) -> str:
    return _sha256(
        canonical_json_bytes(_normalize_embedded_workbench_hashes(record))
    )


def _failure(
    snapshot: CanonicalStateSnapshot,
    code: str,
    location: str,
    message: str,
    *,
    metrics: Mapping[str, Any] | None = None,
) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        authority_vector=snapshot.authority_vector,
        metrics=metrics or {},
        failure=OperationFailure(code=code, location=location, message=message),
    )


def _base_authority_mapping(snapshot: CanonicalStateSnapshot) -> dict[str, Any]:
    mapping = snapshot.authority_vector.to_mapping()
    mapping["workbench_sha256"] = None
    mapping["workbench_record_revisions"] = []
    mapping["renderer_contract_version"] = None
    return mapping


def _initial_document_failure(document: Mapping[str, Any]) -> OperationFailure | None:
    """Require public fixture validation to start from an unversioned history root."""

    if document.get("document_revision") != 1:
        return OperationFailure(
            "workbench_revision_conflict",
            "$.document_revision",
            "public workbench validation accepts only an initial revision-1 fixture",
        )
    if document.get("revision_history"):
        return OperationFailure(
            "workbench_revision_conflict",
            "$.revision_history",
            "initial workbench fixtures cannot manufacture revision history",
        )
    if document.get("aliases"):
        return OperationFailure(
            "workbench_revision_conflict",
            "$.aliases",
            "initial workbench fixtures cannot manufacture transition aliases",
        )
    for kind, family in _TOP_LEVEL_FAMILIES.items():
        for record in document.get(family, ()):
            if record.get("revision") != 1 or record.get("previous_revision") is not None:
                return OperationFailure(
                    "workbench_revision_conflict",
                    f"$.{family}.@id={record.get('id')}",
                    f"initial {kind} records must begin at revision 1 with no predecessor",
                )
    return None


def _top_index(document: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    index: dict[tuple[str, str], Mapping[str, Any]] = {}
    for kind, family in _TOP_LEVEL_FAMILIES.items():
        for record in document.get(family, ()):
            if isinstance(record, Mapping):
                index[(kind, str(record.get("id", "")))] = record
    for alias in document.get("aliases", ()):
        if not isinstance(alias, Mapping):
            continue
        alias_key = _typed_ref_key(alias.get("alias_ref"))
        survivor_key = _typed_ref_key(alias.get("survivor_ref"))
        if alias_key is not None and survivor_key in index:
            index[alias_key] = index[survivor_key]
    return index


def resolve_workbench_reference(
    document: Mapping[str, Any], reference: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """Resolve one live or literal-alias workbench reference without inference."""

    key = _typed_ref_key(reference)
    if key is None or key[0] not in _TOP_LEVEL_FAMILIES:
        return None
    return _top_index(document).get(key)


def _bound_record_revisions(
    document: Mapping[str, Any], manifest: Mapping[str, Any]
) -> list[dict[str, Any]]:
    index = _top_index(document)
    values: list[dict[str, Any]] = []
    for field in ("branch_ref", "strategy_ref", "session_ref"):
        reference = manifest.get(field)
        if not isinstance(reference, Mapping):
            continue
        key = (str(reference.get("kind", "")), str(reference.get("id", "")))
        record = index.get(key)
        if record is None:
            continue
        values.append({"ref": f"{key[0]}:{key[1]}", "revision": int(record["revision"])})
    return sorted(values, key=lambda item: item["ref"])


def expected_context_authority_vector(
    document: Mapping[str, Any],
    snapshot: CanonicalStateSnapshot,
    manifest: Mapping[str, Any],
    *,
    workbench_sha256: str | None = None,
    renderer_contract_version: str = WORKBENCH_RENDERER_CONTRACT_VERSION,
) -> dict[str, Any]:
    """Build the exact augmented authority vector required by one manifest."""

    vector = _base_authority_mapping(snapshot)
    vector["workbench_sha256"] = workbench_sha256 or workbench_document_digest(document)
    vector["workbench_record_revisions"] = _bound_record_revisions(document, manifest)
    vector["renderer_contract_version"] = renderer_contract_version
    return vector


def bind_synthetic_workbench(
    document: Mapping[str, Any],
    snapshot: CanonicalStateSnapshot,
    *,
    renderer_contract_version: str = WORKBENCH_RENDERER_CONTRACT_VERSION,
) -> Mapping[str, Any]:
    """Purely bind one initial synthetic fixture to current canonical authority."""

    initial_failure = _initial_document_failure(document)
    if initial_failure is not None:
        raise ValueError(initial_failure.message)

    return _bind_workbench_contexts(
        document,
        snapshot,
        context_ids=None,
        renderer_contract_version=renderer_contract_version,
    )


def _bind_workbench_contexts(
    document: Mapping[str, Any],
    snapshot: CanonicalStateSnapshot,
    *,
    context_ids: set[str] | None,
    renderer_contract_version: str = WORKBENCH_RENDERER_CONTRACT_VERSION,
    refresh_context_history: bool = False,
) -> Mapping[str, Any]:
    """Bind all or selected contexts without rewriting unrelated stale history."""

    if not isinstance(snapshot, CanonicalStateSnapshot):
        raise TypeError("synthetic binding requires CanonicalStateSnapshot")
    bound = deep_thaw(document)
    bound["canonical_baseline"] = _base_authority_mapping(snapshot)
    for manifest in bound.get("contexts", ()):
        if context_ids is not None and str(manifest.get("id")) not in context_ids:
            continue
        vector = expected_context_authority_vector(
            bound,
            snapshot,
            manifest,
            workbench_sha256=None,
            renderer_contract_version=renderer_contract_version,
        )
        vector["workbench_sha256"] = None
        manifest["authority_vector"] = vector
    if refresh_context_history and context_ids:
        contexts = {
            str(item.get("id")): item for item in bound.get("contexts", ())
        }
        for event in bound.get("revision_history", ()):
            reference = event.get("record_ref")
            if not isinstance(reference, Mapping) or reference.get("kind") != "context":
                continue
            context_id = str(reference.get("id", ""))
            context = contexts.get(context_id)
            if context_id in context_ids and context is not None and event.get(
                "to_revision"
            ) == context.get("revision"):
                event["new_record_sha256"] = _record_revision_sha256(context)
    digest = workbench_document_digest(bound)
    for manifest in bound.get("contexts", ()):
        if context_ids is not None and str(manifest.get("id")) not in context_ids:
            continue
        manifest["authority_vector"]["workbench_sha256"] = digest
    if workbench_document_digest(bound) != digest:
        raise ValueError("normalized workbench self-hash is not stable")
    return deep_freeze(bound)


def _canonical_identity_index(snapshot: CanonicalStateSnapshot) -> dict[tuple[str, str], Any]:
    state = snapshot.state
    index: dict[tuple[str, str], Any] = {}
    for kind, (family, nested) in _CANONICAL_FAMILIES.items():
        if family == "project":
            record = state["project"]
            index[(kind, str(record["id"]))] = record
            continue
        records = state[family]
        if nested is not None:
            records = records[nested]
        for record in records:
            index[(kind, str(record["id"]))] = record
    return index


def _workbench_identity_index(document: Mapping[str, Any]) -> tuple[dict[tuple[str, str], Any], list[str]]:
    index: dict[tuple[str, str], Any] = {}
    raw_ids: dict[str, str] = {}
    errors: list[str] = []

    def add(kind: str, record: Mapping[str, Any], location: str) -> None:
        record_id = str(record.get("id", ""))
        key = (kind, record_id)
        if key in index:
            errors.append(f"duplicate typed identity {kind}:{record_id} at {location}")
        if record_id in raw_ids:
            errors.append(
                f"raw identity collision {record_id} between {raw_ids[record_id]} and {location}"
            )
        index[key] = record
        raw_ids[record_id] = location

    for kind, family in _TOP_LEVEL_FAMILIES.items():
        for position, record in enumerate(document.get(family, ())):
            if not isinstance(record, Mapping):
                continue
            add(kind, record, f"{family}[{position}]")
            if kind != "candidate":
                continue
            for child_kind, collection in _CANDIDATE_COLLECTIONS.items():
                for child_position, child in enumerate(record.get(collection, ())):
                    if isinstance(child, Mapping):
                        add(child_kind, child, f"{family}[{position}].{collection}[{child_position}]")
            conclusion = record.get("conclusion")
            if isinstance(conclusion, Mapping):
                add("candidate_conclusion", conclusion, f"{family}[{position}].conclusion")
    return index, errors


def _walk_mappings(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk_mappings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_mappings(item)


def _candidate_cycle(candidate: Mapping[str, Any]) -> str | None:
    graph: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for edge in candidate.get("proposed_edges", ()):
        source = edge.get("from_ref")
        target = edge.get("to_ref")
        if not isinstance(source, Mapping) or not isinstance(target, Mapping):
            continue
        left = (str(source.get("kind", "")), str(source.get("id", "")))
        right = (str(target.get("kind", "")), str(target.get("id", "")))
        if left == right:
            return f"self edge {left[0]}:{left[1]}"
        graph.setdefault(left, set()).add(right)
        graph.setdefault(right, set())
    visiting: set[tuple[str, str]] = set()
    visited: set[tuple[str, str]] = set()

    def visit(node: tuple[str, str]) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        if any(visit(child) for child in graph.get(node, ())):
            return True
        visiting.remove(node)
        visited.add(node)
        return False

    for node in graph:
        if visit(node):
            return f"dependency cycle reaches {node[0]}:{node[1]}"
    return None


def _typed_ref_key(reference: Any) -> tuple[str, str] | None:
    if not isinstance(reference, Mapping):
        return None
    kind = reference.get("kind")
    record_id = reference.get("id")
    if not isinstance(kind, str) or not isinstance(record_id, str):
        return None
    return kind, record_id


def _ref_matches(reference: Any, kind: str, record_id: str) -> bool:
    return _typed_ref_key(reference) == (kind, record_id)


def _validate_semantics(
    document: Mapping[str, Any], snapshot: CanonicalStateSnapshot
) -> OperationFailure | None:
    if document.get("authority_class") != "non_authoritative" or document.get(
        "source_class"
    ) != SourceClass.SYNTHETIC_FIXTURE.value:
        return OperationFailure(
            "workbench_authority_violation", "$", "workbench must remain a synthetic non-authoritative fixture"
        )
    if deep_thaw(document.get("canonical_baseline")) != _base_authority_mapping(snapshot):
        return OperationFailure(
            "canonical_baseline_mismatch",
            "$.canonical_baseline",
            "workbench baseline does not equal the current canonical authority vector",
        )

    canonical_index = _canonical_identity_index(snapshot)
    workbench_index, identity_errors = _workbench_identity_index(document)
    if identity_errors:
        return OperationFailure("workbench_identity_collision", "$", identity_errors[0])
    canonical_raw_ids = {record_id for _, record_id in canonical_index}
    for _, record_id in workbench_index:
        if record_id in canonical_raw_ids:
            return OperationFailure(
                "workbench_identity_collision",
                "$",
                f"workbench identity shadows canonical identity {record_id}",
            )

    aliases: dict[tuple[str, str], Mapping[str, Any]] = {}
    for position, alias in enumerate(document.get("aliases", ())):
        alias_key = _typed_ref_key(alias.get("alias_ref"))
        survivor_key = _typed_ref_key(alias.get("survivor_ref"))
        if (
            alias_key is None
            or survivor_key is None
            or alias_key[0] != survivor_key[0]
            or alias_key == survivor_key
            or survivor_key not in workbench_index
            or alias_key in workbench_index
            or alias_key in canonical_index
            or alias_key in aliases
        ):
            return OperationFailure(
                "workbench_identity_collision",
                f"$.aliases[{position}]",
                "literal-duplicate alias must be unique, same-kind, non-shadowing, and point to a live survivor",
            )
        aliases[alias_key] = workbench_index[survivor_key]

    combined = {**canonical_index, **workbench_index, **aliases}
    for mapping in _walk_mappings(document):
        kind = mapping.get("kind")
        record_id = mapping.get("id")
        if kind in _REFERENCE_KINDS and isinstance(record_id, str):
            if (str(kind), record_id) not in combined:
                return OperationFailure(
                    "unresolved_reference",
                    "$",
                    f"unresolved typed reference {kind}:{record_id}",
                )

    top = _top_index(document)
    for kind, family in _TOP_LEVEL_FAMILIES.items():
        for record in document.get(family, ()):
            revision = int(record.get("revision", 0))
            previous = record.get("previous_revision")
            if (revision == 1 and previous is not None) or (
                revision > 1 and previous != revision - 1
            ):
                return OperationFailure(
                    "workbench_revision_conflict",
                    f"$.{family}.@id={record.get('id')}",
                    "record revision ancestry must be initial null or the immediately prior revision",
                )

    for strategy in document.get("strategies", ()):
        branch_key = _typed_ref_key(strategy.get("branch_ref"))
        if branch_key not in top:
            return OperationFailure(
                "unresolved_reference", "$.strategies", "strategy branch is unresolved"
            )

    for context in document.get("contexts", ()):
        context_id = str(context.get("id"))
        branch_key = _typed_ref_key(context.get("branch_ref"))
        strategy_key = _typed_ref_key(context.get("strategy_ref"))
        session_key = _typed_ref_key(context.get("session_ref"))
        strategy = top.get(strategy_key or ("", ""))
        session = top.get(session_key or ("", ""))
        if not isinstance(strategy, Mapping) or not isinstance(session, Mapping):
            return OperationFailure(
                "unresolved_reference", f"$.contexts.@id={context_id}", "context graph is unresolved"
            )
        if _typed_ref_key(strategy.get("branch_ref")) != branch_key:
            return OperationFailure(
                "workbench_authority_violation",
                f"$.contexts.@id={context_id}.branch_ref",
                "context branch must equal its strategy branch",
            )
        if _typed_ref_key(session.get("strategy_ref")) != strategy_key or not _ref_matches(
            session.get("context_ref"), "context", context_id
        ):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.contexts.@id={context_id}.session_ref",
                "context, strategy, and session references must be reciprocal",
            )
        if session.get("role") != context.get("role") or session.get(
            "exact_question"
        ) != context.get("exact_question"):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.contexts.@id={context_id}",
                "context and session role/question must agree",
            )

        included = {
            _typed_ref_key(item.get("ref")) for item in context.get("inclusions", ())
        }
        omitted = {
            _typed_ref_key(item.get("ref")) for item in context.get("omissions", ())
        }
        restricted_for_context = {
            _typed_ref_key(item.get("ref"))
            for item in context.get("target_strength_restrictions", ())
        }
        universe_items = tuple(context.get("complete_applicable_universe", ()))
        universe_keys = [_typed_ref_key(item.get("ref")) for item in universe_items]
        if (
            None in included | omitted | restricted_for_context
            or any(key is None for key in universe_keys)
        ):
            return OperationFailure(
                "unresolved_reference",
                f"$.contexts.@id={context_id}",
                "context classification contains an invalid typed reference",
            )
        if included & omitted:
            return OperationFailure(
                "unadmitted_applicability_assertion",
                f"$.contexts.@id={context_id}",
                "a material reference cannot be both included and intentionally omitted",
            )
        if len(universe_keys) != len(set(universe_keys)) or set(universe_keys) != (
            included | omitted
        ):
            return OperationFailure(
                "unadmitted_applicability_assertion",
                f"$.contexts.@id={context_id}.complete_applicable_universe",
                "the authored bounded universe must classify every reference exactly once",
            )
        if not restricted_for_context <= set(universe_keys):
            return OperationFailure(
                "unadmitted_applicability_assertion",
                f"$.contexts.@id={context_id}.target_strength_restrictions",
                "every target-strength guard must also be classified in the authored bounded universe",
            )

    valid_session_states = {
        "planned": {"pending"},
        "running": {"pending"},
        "completed": {"candidate_produced", "no_result", "invalid"},
        "aborted": {"aborted"},
    }
    for session in document.get("sessions", ()):
        session_id = str(session.get("id"))
        lifecycle = str(session.get("lifecycle"))
        outcome = str(session.get("outcome"))
        if outcome not in valid_session_states.get(lifecycle, set()):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.sessions.@id={session_id}",
                "session lifecycle and outcome are incoherent",
            )
        authorization = session.get("authorization")
        if not isinstance(authorization, Mapping):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.sessions.@id={session_id}.authorization",
                "session authorization is missing",
            )
        allowed = set(authorization.get("allowed_actions", ()))
        forbidden = set(authorization.get("forbidden_actions", ()))
        if (
            authorization.get("authority_class") != "non_authoritative"
            or authorization.get("write_authority") != "none"
            or not allowed
            or not allowed <= _GATE_A_ALLOWED_ACTIONS
            or not _GATE_A_REQUIRED_PROHIBITIONS <= forbidden
        ):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.sessions.@id={session_id}.authorization",
                "Gate A sessions require closed non-authoritative actions, no write authority, and every mandatory prohibition",
            )
        for output in session.get("output_refs", ()):
            candidate = top.get(_typed_ref_key(output) or ("", ""))
            if not isinstance(candidate, Mapping) or not _ref_matches(
                candidate.get("producing_session_ref"), "session", session_id
            ):
                return OperationFailure(
                    "workbench_authority_violation",
                    f"$.sessions.@id={session_id}.output_refs",
                    "session output and candidate producer references must be reciprocal",
                )

    for candidate in document.get("candidates", ()):
        candidate_id = str(candidate.get("id"))
        producer_key = _typed_ref_key(candidate.get("producing_session_ref"))
        producer = top.get(producer_key or ("", ""))
        if not isinstance(producer, Mapping):
            return OperationFailure(
                "unresolved_reference",
                f"$.candidates.@id={candidate_id}.producing_session_ref",
                "candidate producer is unresolved",
            )
        strategy = top.get(_typed_ref_key(producer.get("strategy_ref")) or ("", ""))
        if not isinstance(strategy, Mapping) or _typed_ref_key(
            strategy.get("branch_ref")
        ) != _typed_ref_key(candidate.get("branch_ref")):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.candidates.@id={candidate_id}.branch_ref",
                "candidate branch must equal its producing session strategy branch",
            )
        if not any(
            _ref_matches(item, "candidate", candidate_id)
            for item in producer.get("output_refs", ())
        ):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.candidates.@id={candidate_id}.producing_session_ref",
                "candidate producer must reciprocally list the candidate output",
            )
        eligibility = candidate.get("construction_eligibility")
        if not isinstance(eligibility, Mapping):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.candidates.@id={candidate_id}.construction_eligibility",
                "candidate construction eligibility is missing",
            )
        eligibility_status = eligibility.get("status")
        if eligibility_status == "eligible" and (
            not eligibility.get("reviewer")
            or not eligibility.get("evidence_refs")
            or not eligibility.get("non_inferences")
        ):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.candidates.@id={candidate_id}.construction_eligibility",
                "eligible construction status requires an independent reviewer, evidence, and explicit non-inferences",
            )
        if eligibility_status == "eligible" and str(
            eligibility.get("reviewer", "")
        ) == str(producer.get("id", "")):
            return OperationFailure(
                "workbench_authority_violation",
                f"$.candidates.@id={candidate_id}.construction_eligibility.reviewer",
                "candidate-producing session cannot serve as its own independent construction reviewer",
            )
        owned_candidate_refs = {
            (child_kind, str(child.get("id", "")))
            for child_kind, collection in _CANDIDATE_COLLECTIONS.items()
            for child in candidate.get(collection, ())
            if isinstance(child, Mapping)
        }
        conclusion = candidate.get("conclusion")
        if isinstance(conclusion, Mapping):
            owned_candidate_refs.add(
                ("candidate_conclusion", str(conclusion.get("id", "")))
            )
        for mapping in _walk_mappings(candidate):
            kind = mapping.get("kind")
            record_id = mapping.get("id")
            if (
                kind in {*_CANDIDATE_COLLECTIONS, "candidate_conclusion"}
                and isinstance(record_id, str)
                and (str(kind), record_id) not in owned_candidate_refs
            ):
                return OperationFailure(
                    "candidate_dependency_cycle",
                    f"$.candidates.@id={candidate_id}",
                    "candidate-local references cannot cross candidate ownership boundaries",
                )

    verdicts = set(snapshot.state["status_model"]["audit_verdicts"])
    for mapping in _walk_mappings(document):
        for field in _WORKBENCH_STATUS_FIELDS:
            if mapping.get(field) in verdicts:
                return OperationFailure(
                    "workbench_authority_violation",
                    "$",
                    f"canonical audit verdict used as workbench status in {field}",
                )

    digest = workbench_document_digest(document)
    top = _top_index(document)
    for manifest in document.get("contexts", ()):
        vector = deep_thaw(manifest.get("authority_vector"))
        expected = expected_context_authority_vector(
            document,
            snapshot,
            manifest,
            workbench_sha256=digest,
        )
        approved = manifest.get("approval_state") == "approved"
        if approved:
            if vector != expected:
                return OperationFailure(
                    "canonical_baseline_mismatch",
                    f"$.contexts.@id={manifest.get('id')}.authority_vector",
                    "approved context authority vector is stale or incompletely bound",
                )
        else:
            stale_base = deep_thaw(vector)
            stale_base["workbench_sha256"] = None
            stale_base["workbench_record_revisions"] = []
            stale_base["renderer_contract_version"] = None
            if stale_base != _base_authority_mapping(snapshot):
                return OperationFailure(
                    "canonical_baseline_mismatch",
                    f"$.contexts.@id={manifest.get('id')}.authority_vector",
                    "revoked context must retain a binding to the same canonical authority base",
                )
            current_revisions = {
                str(item["ref"]): int(item["revision"])
                for item in expected["workbench_record_revisions"]
            }
            stale_revisions = {
                str(item["ref"]): int(item["revision"])
                for item in vector.get("workbench_record_revisions", ())
            }
            if set(stale_revisions) != set(current_revisions) or any(
                revision < 1 or revision > current_revisions[reference]
                for reference, revision in stale_revisions.items()
            ):
                return OperationFailure(
                    "workbench_revision_conflict",
                    f"$.contexts.@id={manifest.get('id')}.authority_vector.workbench_record_revisions",
                    "revoked context may retain only prior revisions of its exact bound records",
                )
        for condition in manifest.get("invalidation_conditions", ()):
            if condition.get("kind") != "record_revision_changed":
                continue
            reference = condition.get("ref")
            if not isinstance(reference, Mapping):
                return OperationFailure(
                    "workbench_revision_conflict", "$", "record revision condition lacks a typed reference"
                )
            key = (str(reference.get("kind", "")), str(reference.get("id", "")))
            record = top.get(key)
            if approved and (
                record is None
                or record.get("revision") != condition.get("expected_revision")
            ):
                return OperationFailure(
                    "workbench_revision_conflict",
                    f"$.contexts.@id={manifest.get('id')}.invalidation_conditions",
                    f"stale expected revision for {key[0]}:{key[1]}",
                )

    restricted = {
        (str(item["ref"]["kind"]), str(item["ref"]["id"]))
        for manifest in document.get("contexts", ())
        for item in manifest.get("target_strength_restrictions", ())
        if isinstance(item, Mapping) and isinstance(item.get("ref"), Mapping)
    }
    for candidate in document.get("candidates", ()):
        conclusion = candidate.get("conclusion", {})
        conclusion_target = (
            conclusion.get("target_ref") if isinstance(conclusion, Mapping) else None
        )
        intrinsic_targets = {
            (str(conclusion_target.get("kind")), str(conclusion_target.get("id")))
            for _ in (0,)
            if isinstance(conclusion_target, Mapping)
        }
        candidate_branch = top.get(
            _typed_ref_key(candidate.get("branch_ref")) or ("", "")
        )
        if isinstance(candidate_branch, Mapping):
            branch_target = _typed_ref_key(candidate_branch.get("target_hook"))
            if branch_target is not None:
                intrinsic_targets.add(branch_target)
        intrinsic_targets.update(
            (str(item["ref"]["kind"]), str(item["ref"]["id"]))
            for item in candidate.get("canonical_inputs", ())
            if item.get("use") == "target" and isinstance(item.get("ref"), Mapping)
        )
        for item in candidate.get("canonical_inputs", ()):
            reference = item.get("ref")
            if (
                item.get("use") == "premise"
                and isinstance(reference, Mapping)
                and (
                    (str(reference.get("kind", "")), str(reference.get("id", "")))
                    in restricted | intrinsic_targets
                )
            ):
                return OperationFailure(
                    "candidate_target_strength_input",
                    f"$.candidates.@id={candidate.get('id')}.canonical_inputs",
                    f"target-strength input {reference.get('id')} cannot be used as a premise",
                )
        cycle = _candidate_cycle(candidate)
        if cycle is not None:
            return OperationFailure(
                "candidate_dependency_cycle",
                f"$.candidates.@id={candidate.get('id')}.proposed_edges",
                cycle,
            )

    aggregate_cycle = _candidate_cycle(
        {
            "proposed_edges": tuple(
                edge
                for candidate in document.get("candidates", ())
                for edge in candidate.get("proposed_edges", ())
            )
        }
    )
    if aggregate_cycle is not None:
        return OperationFailure(
            "candidate_dependency_cycle",
            "$.candidates",
            f"aggregate candidate graph is cyclic: {aggregate_cycle}",
        )

    history = list(document.get("revision_history", ()))
    if history:
        revisions = [int(item["document_revision"]) for item in history]
        if revisions != sorted(set(revisions)) or revisions[-1] != document.get("document_revision"):
            return OperationFailure(
                "workbench_revision_conflict", "$.revision_history", "revision history is not monotone/current"
            )
    history_by_ref = {
        _typed_ref_key(item.get("record_ref")): item for item in history
    }
    for kind, family in _TOP_LEVEL_FAMILIES.items():
        for record in document.get(family, ()):
            if int(record.get("revision", 0)) <= 1:
                continue
            event = history_by_ref.get((kind, str(record.get("id"))))
            if (
                event is None
                or event.get("to_revision") != record.get("revision")
                or event.get("new_record_sha256") != _record_revision_sha256(record)
            ):
                return OperationFailure(
                    "workbench_revision_conflict",
                    f"$.{family}.@id={record.get('id')}",
                    "revised record has no matching latest revision-history event",
                )
    return None


def _construct_workbench_snapshot(
    document: Mapping[str, Any],
    snapshot: CanonicalStateSnapshot,
    *,
    parent: ResearchWorkbenchSnapshot | None = None,
    transition_kind: str | None = None,
    transition_arguments: Mapping[str, Any] | None = None,
) -> OperationResult[ResearchWorkbenchSnapshot]:
    """Validate one document and construct an immutable snapshot."""

    current_failure = verify_snapshot_current(snapshot)
    if current_failure is not None:
        return _failure(
            snapshot,
            current_failure.code,
            current_failure.location,
            current_failure.message,
        )
    schema, schema_sha256, schema_failure = _current_workbench_schema(snapshot)
    if schema_failure is not None or schema is None or schema_sha256 is None:
        failure = schema_failure or OperationFailure(
            "workbench_authority_violation", "workbench_schema", "schema unavailable"
        )
        return _failure(snapshot, failure.code, failure.location, failure.message)
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(snapshot, "workbench_authority_violation", location, f"workbench schema: {message}")
    semantic_failure = _validate_semantics(document, snapshot)
    if semantic_failure is not None:
        return _failure(
            snapshot,
            semantic_failure.code,
            semantic_failure.location,
            semantic_failure.message,
        )
    raw = serialize_workbench(document)
    value = ResearchWorkbenchSnapshot(
        document=document,
        raw_sha256=_sha256(raw),
        normalized_workbench_sha256=workbench_document_digest(document),
        schema_sha256=schema_sha256,
        source_class=SourceClass.SYNTHETIC_FIXTURE,
        canonical_snapshot=snapshot,
        parent=parent,
        transition_kind=transition_kind,
        transition_arguments=transition_arguments,
    )
    return OperationResult(
        value=value,
        authority_vector=snapshot.authority_vector,
        metrics={
            "document_revision": int(document["document_revision"]),
            "branch_count": len(document["branches"]),
            "strategy_count": len(document["strategies"]),
            "context_count": len(document["contexts"]),
            "session_count": len(document["sessions"]),
            "candidate_count": len(document["candidates"]),
            "workbench_sha256": value.normalized_workbench_sha256,
        },
    )


def validate_workbench_document(
    document: Mapping[str, Any],
    snapshot: CanonicalStateSnapshot,
) -> OperationResult[ResearchWorkbenchSnapshot]:
    """Validate one initial fixture; later revisions require transition APIs."""

    initial_failure = _initial_document_failure(document)
    if initial_failure is not None:
        return _failure(
            snapshot,
            initial_failure.code,
            initial_failure.location,
            initial_failure.message,
        )
    result = _construct_workbench_snapshot(document, snapshot)
    if not result.ok or result.value is None:
        return result
    current_failure = workbench_snapshot_failure(result.value, snapshot)
    if current_failure is not None:
        return _failure(
            snapshot,
            current_failure.code,
            current_failure.location,
            current_failure.message,
        )
    return result


def load_synthetic_workbench_fixture(
    repo_root: Path | str,
    fixture_path: Path | str,
    snapshot: CanonicalStateSnapshot,
) -> OperationResult[ResearchWorkbenchSnapshot]:
    """Strictly parse, schema-check, bind, and validate one synthetic fixture."""

    root = Path(repo_root).resolve()
    path = Path(fixture_path)
    if not path.is_absolute():
        path = (root / path).resolve()
    schema_path = (root / WORKBENCH_SCHEMA_REPO_PATH).resolve()
    try:
        fixture_raw = path.read_bytes()
        schema_raw = schema_path.read_bytes()
        document = loads_strict_json_object(fixture_raw)
        schema = loads_strict_json_object(schema_raw)
    except DuplicateKeyError as exc:
        return _failure(snapshot, "duplicate_json_key", str(path), str(exc))
    except NonFiniteJSONError as exc:
        return _failure(snapshot, "workbench_authority_violation", str(path), str(exc))
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return _failure(snapshot, "workbench_authority_violation", str(path), str(exc))
    structural = _schema_violations(document, schema, schema, "$")
    if structural:
        location, message = structural[0]
        return _failure(snapshot, "workbench_authority_violation", location, f"workbench schema: {message}")
    bound = bind_synthetic_workbench(document, snapshot)
    result = validate_workbench_document(
        bound,
        snapshot,
    )
    if result.ok:
        metrics = dict(result.metrics)
        metrics["fixture_byte_sha256"] = _sha256(fixture_raw)
        return OperationResult(
            value=result.value,
            findings=result.findings,
            authority_vector=result.authority_vector,
            metrics=metrics,
        )
    return result


def _invalidate_approved_contexts(
    document: dict[str, Any],
    document_revision: int,
    *,
    exclude_context_ids: set[str] | None = None,
) -> int:
    excluded = exclude_context_ids or set()
    for context_position, context in enumerate(document.get("contexts", ())):
        if context.get("approval_state") != "approved" or str(
            context.get("id")
        ) in excluded:
            continue
        stale = deep_thaw(context)
        prior_revision = int(context["revision"])
        stale["revision"] = prior_revision + 1
        stale["previous_revision"] = prior_revision
        stale["approval_state"] = "revoked"
        document["contexts"][context_position] = stale
        document_revision += 1
        document["revision_history"].append(
            {
                "document_revision": document_revision,
                "record_ref": {"kind": "context", "id": stale["id"]},
                "from_revision": prior_revision,
                "to_revision": prior_revision + 1,
                "prior_record_sha256": _record_revision_sha256(context),
                "new_record_sha256": _record_revision_sha256(stale),
            }
        )
    return document_revision


def transition_workbench_record(
    workbench: ResearchWorkbenchSnapshot,
    *,
    record_ref: Mapping[str, str],
    expected_document_revision: int,
    expected_record_revision: int,
    replacement: Mapping[str, Any],
) -> OperationResult[ResearchWorkbenchSnapshot]:
    """Apply one revision-checked in-memory transition with no persistence."""

    if not isinstance(workbench, ResearchWorkbenchSnapshot):
        raise TypeError("transition requires a validated ResearchWorkbenchSnapshot")
    snapshot = workbench.canonical_snapshot
    current_failure = workbench_snapshot_failure(workbench, snapshot)
    if current_failure is not None:
        return _failure(
            snapshot,
            current_failure.code,
            current_failure.location,
            current_failure.message,
        )
    document = deep_thaw(workbench.document)
    if document.get("document_revision") != expected_document_revision:
        return _failure(
            snapshot,
            "workbench_revision_conflict",
            "$.document_revision",
            "document revision does not match the caller's expectation",
        )
    kind = str(record_ref.get("kind", ""))
    record_id = str(record_ref.get("id", ""))
    family = _TOP_LEVEL_FAMILIES.get(kind)
    if family is None:
        return _failure(snapshot, "unresolved_reference", "record_ref", f"unsupported record kind {kind}")
    position = next(
        (index for index, item in enumerate(document[family]) if item.get("id") == record_id),
        None,
    )
    if position is None:
        return _failure(snapshot, "unresolved_reference", "record_ref", f"unresolved {kind}:{record_id}")
    prior = document[family][position]
    if prior.get("revision") != expected_record_revision:
        return _failure(
            snapshot,
            "workbench_revision_conflict",
            f"$.{family}.@id={record_id}.revision",
            "record revision does not match the caller's expectation",
        )
    updated = deep_thaw(replacement)
    if updated.get("kind") != kind or updated.get("id") != record_id:
        return _failure(
            snapshot,
            "workbench_identity_collision",
            f"$.{family}.@id={record_id}",
            "a transition cannot change record kind or identity",
        )
    if updated.get("revision") != expected_record_revision + 1 or updated.get(
        "previous_revision"
    ) != expected_record_revision:
        return _failure(
            snapshot,
            "workbench_revision_conflict",
            f"$.{family}.@id={record_id}",
            "replacement must advance revision exactly once and bind previous_revision",
        )
    document[family][position] = updated
    new_document_revision = expected_document_revision + 1
    document["revision_history"].append(
        {
            "document_revision": new_document_revision,
            "record_ref": {"kind": kind, "id": record_id},
            "from_revision": expected_record_revision,
            "to_revision": expected_record_revision + 1,
            "prior_record_sha256": _record_revision_sha256(prior),
            "new_record_sha256": _record_revision_sha256(updated),
        }
    )
    if kind != "context":
        new_document_revision = _invalidate_approved_contexts(
            document, new_document_revision
        )
    else:
        new_document_revision = _invalidate_approved_contexts(
            document,
            new_document_revision,
            exclude_context_ids={record_id},
        )
    document["document_revision"] = new_document_revision
    rebound = _bind_workbench_contexts(
        document,
        snapshot,
        context_ids={record_id} if kind == "context" else set(),
        refresh_context_history=kind == "context",
    )
    return _construct_workbench_snapshot(
        rebound,
        snapshot,
        parent=workbench,
        transition_kind="record_transition",
        transition_arguments={
            "record_ref": dict(record_ref),
            "expected_document_revision": expected_document_revision,
            "expected_record_revision": expected_record_revision,
            "replacement": deep_thaw(replacement),
        },
    )


def _normalize_literal_duplicate(value: Any, alias_id: str, survivor_id: str) -> Any:
    if isinstance(value, Mapping):
        normalized = {}
        for key, item in value.items():
            if key in {"revision", "previous_revision"}:
                continue
            if key == "id" and item == alias_id:
                normalized[str(key)] = survivor_id
            else:
                normalized[str(key)] = _normalize_literal_duplicate(
                    item, alias_id, survivor_id
                )
        return normalized
    if isinstance(value, (list, tuple)):
        return [
            _normalize_literal_duplicate(item, alias_id, survivor_id) for item in value
        ]
    return value


def merge_literal_workbench_duplicate(
    workbench: ResearchWorkbenchSnapshot,
    *,
    duplicate_ref: Mapping[str, str],
    survivor_ref: Mapping[str, str],
    expected_document_revision: int,
    reason: str,
) -> OperationResult[ResearchWorkbenchSnapshot]:
    """Purely merge an exact workbench duplicate into a non-authoritative alias."""

    if not isinstance(workbench, ResearchWorkbenchSnapshot):
        raise TypeError("duplicate merge requires a validated ResearchWorkbenchSnapshot")
    snapshot = workbench.canonical_snapshot
    current_failure = workbench_snapshot_failure(workbench, snapshot)
    if current_failure is not None:
        return _failure(
            snapshot,
            current_failure.code,
            current_failure.location,
            current_failure.message,
        )
    if not isinstance(reason, str) or not reason.strip():
        return _failure(
            snapshot, "workbench_identity_collision", "reason", "merge reason is required"
        )
    document = deep_thaw(workbench.document)
    if document.get("document_revision") != expected_document_revision:
        return _failure(
            snapshot,
            "workbench_revision_conflict",
            "$.document_revision",
            "document revision does not match the caller's expectation",
        )
    duplicate_key = _typed_ref_key(duplicate_ref)
    survivor_key = _typed_ref_key(survivor_ref)
    if (
        duplicate_key is None
        or survivor_key is None
        or duplicate_key == survivor_key
        or duplicate_key[0] != survivor_key[0]
        or duplicate_key[0] not in {"branch", "strategy", "candidate"}
    ):
        return _failure(
            snapshot,
            "workbench_identity_collision",
            "duplicate_ref",
            "duplicate and survivor must be distinct same-kind workbench identities",
        )
    family = _TOP_LEVEL_FAMILIES[duplicate_key[0]]
    duplicate_position = next(
        (
            index
            for index, item in enumerate(document[family])
            if item.get("id") == duplicate_key[1]
        ),
        None,
    )
    survivor = next(
        (item for item in document[family] if item.get("id") == survivor_key[1]),
        None,
    )
    if duplicate_position is None or survivor is None:
        return _failure(
            snapshot,
            "unresolved_reference",
            "duplicate_ref",
            "duplicate and survivor must both be live workbench records",
        )
    duplicate = document[family][duplicate_position]
    if _normalize_literal_duplicate(
        duplicate, duplicate_key[1], survivor_key[1]
    ) != _normalize_literal_duplicate(survivor, survivor_key[1], survivor_key[1]):
        return _failure(
            snapshot,
            "workbench_identity_collision",
            "duplicate_ref",
            "records are not literal duplicates after identity normalization",
        )
    if any(
        _typed_ref_key(item.get("alias_ref")) == duplicate_key
        for item in document.get("aliases", ())
    ):
        return _failure(
            snapshot,
            "workbench_identity_collision",
            "duplicate_ref",
            "duplicate identity is already an alias",
        )
    provenance_sessions = []
    for session in document.get("sessions", ()):
        if duplicate_key[1] in canonical_json_bytes(session).decode("utf-8"):
            provenance_sessions.append({"kind": "session", "id": session["id"]})
    document[family].pop(duplicate_position)
    document["aliases"].append(
        {
            "kind": "workbench_alias",
            "alias_ref": dict(duplicate_ref),
            "survivor_ref": dict(survivor_ref),
            "relation": "literal_duplicate",
            "reason": reason.strip(),
            "provenance_session_refs": provenance_sessions,
        }
    )
    new_document_revision = expected_document_revision + 1
    document["revision_history"].append(
        {
            "document_revision": new_document_revision,
            "record_ref": dict(duplicate_ref),
            "from_revision": int(duplicate["revision"]),
            "to_revision": int(duplicate["revision"]) + 1,
            "prior_record_sha256": _record_revision_sha256(duplicate),
            "new_record_sha256": _record_revision_sha256(survivor),
        }
    )
    new_document_revision = _invalidate_approved_contexts(
        document, new_document_revision
    )
    document["document_revision"] = new_document_revision
    rebound = _bind_workbench_contexts(
        document,
        snapshot,
        context_ids=set(),
    )
    return _construct_workbench_snapshot(
        rebound,
        snapshot,
        parent=workbench,
        transition_kind="literal_duplicate_merge",
        transition_arguments={
            "duplicate_ref": dict(duplicate_ref),
            "survivor_ref": dict(survivor_ref),
            "expected_document_revision": expected_document_revision,
            "reason": reason,
        },
    )
