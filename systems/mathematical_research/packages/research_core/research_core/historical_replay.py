"""Byte-bound historical replay for the read-only research reference model.

Historical fixtures are qualification evidence, never present mathematical
authority.  This module verifies their exact source bindings, replays the six
declared compatibility cases, and compares the complete Campaign 015 state
transition without exposing a writer or an admission shortcut.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
import re
import subprocess
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .campaign_contract import extract_campaign_control
from .canonical_snapshot import (
    CANONICAL_CAMPAIGN_REPO_PATH,
    CANONICAL_STATE_REPO_PATH,
    load_canonical_snapshot,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import (
    AuthorityVector,
    OperationFailure,
    OperationResult,
    SourceClass,
    deep_freeze,
    deep_thaw,
)
from .validator import Finding, validate_state


DEFAULT_REPLAY_MANIFEST_REPO_PATH = (
    "systems/mathematical_research/packages/research_core/tests/fixtures/"
    "reference_model/historical_replay_manifest.json"
)
_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_OBJECT_ID = re.compile(r"^[0-9a-f]{40}$")
_LINE_RANGE = re.compile(r"^line-range:([1-9][0-9]*)-([1-9][0-9]*)$")
_CAMPAIGN_015_BEFORE_COMMIT = "0000000000000000000000000000000000000000"
_CAMPAIGN_015_AFTER_COMMIT = "0000000000000000000000000000000000000000"
_SCHEMA_V1_SOURCE_COMMIT = "0000000000000000000000000000000000000000"
_CASE_KEYS = {
    "fixture_schema_version",
    "kind",
    "case_id",
    "authority_class",
    "mathematical_effect",
    "source_bindings",
    "slices",
    "expected_projection",
    "missing_metadata_disclosures",
    "no_historical_backfill",
}
_SOURCE_BINDING_KEYS = {
    "source_class",
    "source_path",
    "fixture_path",
    "original_source_path",
    "source_commit",
    "source_schema_version",
    "campaign_schema_version",
    "whole_source_sha256",
    "fixture_byte_sha256",
    "canonical_document_sha256",
}
_SLICE_KEYS = {
    "slice_id",
    "source_binding_id",
    "selector",
    "digest_kind",
    "slice_sha256",
    "value",
}
_MANIFEST_KEYS = {
    "fixture_schema_version",
    "kind",
    "authority_class",
    "mathematical_effect",
    "case_files",
    "required_case_ids",
    "shadow_admission",
    "schema_v1_source",
    "acceptance",
}
_SHADOW_KEYS = {
    "case_id",
    "source_class",
    "original_source_path",
    "before",
    "after",
    "delta_identity_mode",
    "allowlisted_changed_pointers",
    "expected_added_identities",
    "expected_modified_identities",
    "required_unchanged_pointers",
    "unallowlisted_change_policy",
    "selected_field_only_reconstruction_allowed",
    "missing_metadata_disclosures",
}
_SHADOW_SOURCE_KEYS = {
    "fixture_path",
    "source_commit",
    "source_schema_version",
    "whole_source_sha256",
    "fixture_byte_sha256",
    "canonical_document_sha256",
}
_SCHEMA_SOURCE_KEYS = _SHADOW_SOURCE_KEYS - {"canonical_document_sha256"}
_REQUIRED_CASE_IDS = (
    "claim_c05_supporting_lemma",
    "scoped_counterexample_gates",
    "dormant_superseded_archived_paused_non_gates",
    "polson_ggc_invalid_derivation",
    "campaign_020_no_result_pause",
    "schema_v1_missing_metadata",
)


class _ReplayContractError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


@dataclass(frozen=True, slots=True)
class ReplaySliceResult:
    slice_id: str
    source_binding_id: str
    selector: str
    digest_sha256: str

    def to_mapping(self) -> dict[str, str]:
        return {
            "slice_id": self.slice_id,
            "source_binding_id": self.source_binding_id,
            "selector": self.selector,
            "digest_sha256": self.digest_sha256,
        }


@dataclass(frozen=True, slots=True)
class HistoricalReplayCaseResult:
    case_id: str
    source_class: SourceClass
    projection: Mapping[str, Any]
    missing_metadata_disclosures: tuple[str, ...]
    source_digests: Mapping[str, str]
    slices: tuple[ReplaySliceResult, ...]
    case_fixture_sha256: str
    digest_sha256: str
    git_objects_checked: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "projection", deep_freeze(self.projection))
        object.__setattr__(
            self, "source_digests", MappingProxyType(dict(self.source_digests))
        )


@dataclass(frozen=True, slots=True)
class JsonPointerDelta:
    pointer: str
    change: str
    identity: str | None
    before_present: bool
    after_present: bool
    before: Any = None
    after: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "before", deep_freeze(self.before))
        object.__setattr__(self, "after", deep_freeze(self.after))

    def to_mapping(self) -> dict[str, Any]:
        return {
            "pointer": self.pointer,
            "change": self.change,
            "identity": self.identity,
            "before_present": self.before_present,
            "after_present": self.after_present,
            "before": deep_thaw(self.before),
            "after": deep_thaw(self.after),
        }


@dataclass(frozen=True, slots=True)
class ShadowAdmissionResult:
    case_id: str
    source_class: SourceClass
    changed_pointers: tuple[str, ...]
    deltas: tuple[JsonPointerDelta, ...]
    added_identities: tuple[str, ...]
    modified_identities: tuple[str, ...]
    required_unchanged_pointers: tuple[str, ...]
    missing_metadata_disclosures: tuple[str, ...]
    before_sha256: str
    after_sha256: str
    digest_sha256: str
    git_objects_checked: int


@dataclass(frozen=True, slots=True)
class HistoricalReplaySuiteResult:
    source_class: SourceClass
    manifest_sha256: str
    cases: Mapping[str, HistoricalReplayCaseResult]
    shadow_admission: ShadowAdmissionResult
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "cases", MappingProxyType(dict(self.cases)))


@dataclass(frozen=True, slots=True)
class _BoundSource:
    binding_id: str
    path: Path
    raw: bytes
    raw_sha256: str
    json_document: Mapping[str, Any] | None
    campaign_control: Mapping[str, Any] | None
    git_object_checked: bool


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _error(code: str, location: str, message: str) -> _ReplayContractError:
    return _ReplayContractError(code, location, message)


def _failure(exc: _ReplayContractError) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        findings=(Finding("ERROR", exc.location, exc.message),),
        failure=OperationFailure(exc.code, exc.location, exc.message),
    )


def _require_mapping(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error("historical_fixture_invalid", location, "must be an object")
    return value


def _require_sequence(value: Any, location: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error("historical_fixture_invalid", location, "must be an array")
    return value


def _require_string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value:
        raise _error(
            "historical_fixture_invalid", location, "must be a non-empty string"
        )
    return value


def _require_sha256(value: Any, location: str) -> str:
    text = _require_string(value, location)
    if _HEX_SHA256.fullmatch(text) is None:
        raise _error(
            "historical_fixture_invalid", location, "must be a lowercase SHA-256"
        )
    return text


def _require_exact_keys(
    value: Mapping[str, Any], expected: set[str], location: str
) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise _error(
            "historical_fixture_invalid",
            location,
            f"field mismatch; missing={missing}, unexpected={extra}",
        )


def _resolve_within_repo(root: Path, token: str, location: str) -> Path:
    candidate = Path(token)
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise _error(
            "historical_source_not_authorized",
            location,
            "source path must resolve inside the repository",
        ) from exc
    return resolved


def _read_strict_object(path: Path, location: str) -> tuple[bytes, Mapping[str, Any]]:
    try:
        raw = path.read_bytes()
        value = loads_strict_json_object(raw)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        raise _error("historical_fixture_invalid", location, str(exc)) from exc
    return raw, value


def _git_blob(
    root: Path, commit: str, repo_path: str, location: str
) -> bytes | None:
    """Read an exact historical blob, or return None only outside a git worktree."""

    try:
        worktree = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if worktree.returncode != 0 or worktree.stdout.strip() != b"true":
        return None
    try:
        exists = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", f"{commit}^{{commit}}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _error(
            "historical_git_object_invalid", location, f"git commit check failed: {exc}"
        ) from exc
    if exists.returncode != 0:
        raise _error(
            "historical_git_object_invalid",
            location,
            "declared historical commit does not exist",
        )
    try:
        loaded = subprocess.run(
            ["git", "-C", str(root), "show", f"{commit}:{repo_path}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _error(
            "historical_git_object_invalid", location, f"git object read failed: {exc}"
        ) from exc
    if loaded.returncode != 0:
        message = loaded.stderr.decode("utf-8", errors="replace").strip()
        raise _error(
            "historical_git_object_invalid",
            location,
            f"commit exists but source blob is unavailable: {message}",
        )
    return loaded.stdout


def _load_bound_source(
    root: Path,
    binding_id: str,
    binding: Mapping[str, Any],
    *,
    verify_git: bool,
    fixture_base: Path | None = None,
) -> _BoundSource:
    location = f"source_bindings.{binding_id}"
    unexpected = set(binding) - _SOURCE_BINDING_KEYS
    if unexpected:
        raise _error(
            "historical_fixture_invalid",
            location,
            f"unexpected fields: {sorted(unexpected)}",
        )
    source_class_text = _require_string(binding.get("source_class"), f"{location}.source_class")
    try:
        source_class = SourceClass(source_class_text)
    except ValueError as exc:
        raise _error(
            "historical_fixture_invalid", f"{location}.source_class", str(exc)
        ) from exc
    if source_class is SourceClass.SYNTHETIC_FIXTURE:
        raise _error(
            "historical_source_not_authorized",
            f"{location}.source_class",
            "historical replay cannot consume synthetic sources",
        )
    path_field = "fixture_path" if "fixture_path" in binding else "source_path"
    source_token = _require_string(binding.get(path_field), f"{location}.{path_field}")
    source_path = Path(source_token)
    if (
        path_field == "fixture_path"
        and fixture_base is not None
        and not source_path.is_absolute()
        and source_path.parent == Path(".")
    ):
        path = _resolve_within_repo(
            root,
            str((fixture_base / source_path).resolve()),
            f"{location}.{path_field}",
        )
    else:
        path = _resolve_within_repo(root, source_token, f"{location}.{path_field}")
    if source_class is SourceClass.LIVE_CANONICAL:
        allowed = {
            (root / CANONICAL_STATE_REPO_PATH).resolve(),
            (root / CANONICAL_CAMPAIGN_REPO_PATH).resolve(),
        }
        if path not in allowed or path_field != "source_path":
            raise _error(
                "historical_source_not_authorized",
                f"{location}.{path_field}",
                "live_canonical replay binding is not an authorized live source",
            )
    expected_digest = _require_sha256(
        binding.get("whole_source_sha256"), f"{location}.whole_source_sha256"
    )
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise _error("historical_source_unavailable", str(path), str(exc)) from exc
    actual_digest = _sha256(raw)
    if actual_digest != expected_digest:
        raise _error(
            "historical_source_digest_mismatch",
            str(path),
            f"expected {expected_digest}, observed {actual_digest}",
        )
    if "fixture_byte_sha256" in binding:
        expected_fixture_digest = _require_sha256(
            binding.get("fixture_byte_sha256"), f"{location}.fixture_byte_sha256"
        )
        if actual_digest != expected_fixture_digest:
            raise _error(
                "historical_source_digest_mismatch",
                str(path),
                "fixture byte digest does not match the exact source bytes",
            )

    json_document: Mapping[str, Any] | None = None
    campaign_control: Mapping[str, Any] | None = None
    source_schema = binding.get("source_schema_version")
    campaign_schema = binding.get("campaign_schema_version")
    if "source_schema_version" not in binding and "campaign_schema_version" not in binding:
        raise _error(
            "historical_fixture_invalid",
            location,
            "source_schema_version or campaign_schema_version must be disclosed",
        )
    if source_schema is not None:
        if isinstance(source_schema, bool) or not isinstance(source_schema, int):
            raise _error(
                "historical_fixture_invalid",
                f"{location}.source_schema_version",
                "must be an integer or null",
            )
        try:
            json_document = loads_strict_json_object(raw)
        except (UnicodeDecodeError, TypeError, ValueError) as exc:
            raise _error(
                "historical_source_schema_mismatch", str(path), str(exc)
            ) from exc
        if json_document.get("schema_version") != source_schema:
            raise _error(
                "historical_source_schema_mismatch",
                str(path),
                f"declared schema {source_schema} does not match source",
            )
    if campaign_schema is not None:
        if isinstance(campaign_schema, bool) or not isinstance(campaign_schema, int):
            raise _error(
                "historical_fixture_invalid",
                f"{location}.campaign_schema_version",
                "must be an integer",
            )
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise _error(
                "historical_source_schema_mismatch", str(path), str(exc)
            ) from exc
        control, findings = extract_campaign_control(text)
        if control is None or any(item.severity == "ERROR" for item in findings):
            raise _error(
                "historical_source_schema_mismatch",
                str(path),
                "campaign control could not be extracted",
            )
        if control.get("campaign_schema_version") != campaign_schema:
            raise _error(
                "historical_source_schema_mismatch",
                str(path),
                f"declared Campaign schema {campaign_schema} does not match source",
            )
        campaign_control = control

    git_checked = False
    source_commit = _require_string(binding.get("source_commit"), f"{location}.source_commit")
    if not _GIT_OBJECT_ID.fullmatch(source_commit):
        raise _error(
            "historical_fixture_invalid",
            f"{location}.source_commit",
            "source_commit must be an exact lowercase 40-character Git object ID",
        )
    historical_repo_path = binding.get("original_source_path", binding.get("source_path"))
    if verify_git and historical_repo_path is not None:
        repo_path = _require_string(historical_repo_path, f"{location}.original_source_path")
        blob = _git_blob(root, source_commit, repo_path, location)
        if blob is not None:
            git_checked = True
            if _sha256(blob) != expected_digest or blob != raw:
                raise _error(
                    "historical_git_object_mismatch",
                    location,
                    "fixture/source bytes do not match the declared commit blob",
                )

    return _BoundSource(
        binding_id=binding_id,
        path=path,
        raw=raw,
        raw_sha256=actual_digest,
        json_document=json_document,
        campaign_control=campaign_control,
        git_object_checked=git_checked,
    )


def _decode_pointer_segment(segment: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(segment):
        if segment[index] != "~":
            result.append(segment[index])
            index += 1
            continue
        if index + 1 >= len(segment) or segment[index + 1] not in {"0", "1"}:
            raise _error(
                "historical_pointer_invalid", segment, "invalid JSON Pointer escape"
            )
        result.append("~" if segment[index + 1] == "0" else "/")
        index += 2
    return "".join(result)


def _encode_pointer_segment(segment: str) -> str:
    return segment.replace("~", "~0").replace("/", "~1")


def resolve_json_pointer(document: Any, pointer: str) -> Any:
    """Resolve a deterministic JSON Pointer extended with ``@id=...`` segments."""

    if pointer == "":
        return document
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise _error(
            "historical_pointer_invalid", str(pointer), "pointer must be empty or start with /"
        )
    current = document
    for raw_segment in pointer[1:].split("/"):
        segment = _decode_pointer_segment(raw_segment)
        if segment.startswith("@id="):
            if isinstance(current, (str, bytes, bytearray)) or not isinstance(
                current, Sequence
            ):
                raise _error(
                    "historical_pointer_invalid", pointer, "ID selector requires an array"
                )
            wanted = segment[4:]
            matches = [
                item
                for item in current
                if isinstance(item, Mapping) and item.get("id") == wanted
            ]
            if len(matches) != 1:
                raise _error(
                    "historical_pointer_invalid",
                    pointer,
                    f"ID selector {wanted!r} matched {len(matches)} records",
                )
            current = matches[0]
        elif isinstance(current, Mapping):
            if segment not in current:
                raise _error(
                    "historical_pointer_invalid", pointer, f"missing object key {segment!r}"
                )
            current = current[segment]
        elif not isinstance(current, (str, bytes, bytearray)) and isinstance(
            current, Sequence
        ):
            if not segment.isdigit():
                raise _error(
                    "historical_pointer_invalid", pointer, "array segment must be an index"
                )
            index = int(segment)
            if index >= len(current):
                raise _error(
                    "historical_pointer_invalid", pointer, "array index is out of range"
                )
            current = current[index]
        else:
            raise _error(
                "historical_pointer_invalid", pointer, "pointer traverses a scalar"
            )
    return current


def _id_index(value: Sequence[Any]) -> dict[str, Mapping[str, Any]] | None:
    result: dict[str, Mapping[str, Any]] = {}
    for item in value:
        if not isinstance(item, Mapping):
            return None
        identity = item.get("id")
        if not isinstance(identity, str) or not identity or identity in result:
            return None
        result[identity] = item
    return result


def compare_json_pointer_delta(before: Any, after: Any) -> tuple[JsonPointerDelta, ...]:
    """Compare whole JSON trees, keying record arrays by their exact ``id``."""

    deltas: list[JsonPointerDelta] = []

    def walk(left: Any, right: Any, pointer: str, identity: str | None) -> None:
        if isinstance(left, Mapping) and isinstance(right, Mapping):
            inherited = right.get("id", left.get("id", identity))
            if not isinstance(inherited, str):
                inherited = identity
            keys = sorted(set(left) | set(right))
            for key in keys:
                child = f"{pointer}/{_encode_pointer_segment(str(key))}"
                if key not in left:
                    value = right[key]
                    added_identity = (
                        value.get("id")
                        if isinstance(value, Mapping) and isinstance(value.get("id"), str)
                        else inherited
                    )
                    deltas.append(
                        JsonPointerDelta(
                            child, "added", added_identity, False, True, None, value
                        )
                    )
                elif key not in right:
                    value = left[key]
                    removed_identity = (
                        value.get("id")
                        if isinstance(value, Mapping) and isinstance(value.get("id"), str)
                        else inherited
                    )
                    deltas.append(
                        JsonPointerDelta(
                            child, "removed", removed_identity, True, False, value, None
                        )
                    )
                else:
                    walk(left[key], right[key], child, inherited)
            return
        if (
            not isinstance(left, (str, bytes, bytearray))
            and not isinstance(right, (str, bytes, bytearray))
            and isinstance(left, Sequence)
            and isinstance(right, Sequence)
        ):
            left_index = _id_index(left)
            right_index = _id_index(right)
            if (left_index is not None and right_index is not None) and (
                left_index or right_index
            ):
                for record_id in sorted(set(left_index) | set(right_index)):
                    child = f"{pointer}/@id={_encode_pointer_segment(record_id)}"
                    if record_id not in left_index:
                        deltas.append(
                            JsonPointerDelta(
                                child,
                                "added",
                                record_id,
                                False,
                                True,
                                None,
                                right_index[record_id],
                            )
                        )
                    elif record_id not in right_index:
                        deltas.append(
                            JsonPointerDelta(
                                child,
                                "removed",
                                record_id,
                                True,
                                False,
                                left_index[record_id],
                                None,
                            )
                        )
                    else:
                        walk(
                            left_index[record_id],
                            right_index[record_id],
                            child,
                            record_id,
                        )
                return
            if list(left) != list(right):
                deltas.append(
                    JsonPointerDelta(
                        pointer, "modified", identity, True, True, left, right
                    )
                )
            return
        if left != right:
            deltas.append(
                JsonPointerDelta(pointer, "modified", identity, True, True, left, right)
            )

    walk(before, after, "", None)
    return tuple(sorted(deltas, key=lambda item: item.pointer))


def _select_slice(source: _BoundSource, selector: str) -> Any:
    if selector.startswith("/") or selector == "":
        if source.json_document is None:
            raise _error(
                "historical_slice_invalid",
                selector,
                "JSON Pointer selector requires a JSON source",
            )
        return resolve_json_pointer(source.json_document, selector)
    if selector == "markdown:campaign-control":
        if source.campaign_control is None:
            raise _error(
                "historical_slice_invalid",
                selector,
                "campaign selector requires a Campaign source",
            )
        return source.campaign_control
    matched = _LINE_RANGE.fullmatch(selector)
    if matched is not None:
        start, end = (int(item) for item in matched.groups())
        if end < start:
            raise _error(
                "historical_slice_invalid", selector, "line range is reversed"
            )
        try:
            lines = source.raw.decode("utf-8", errors="strict").splitlines(keepends=True)
        except UnicodeDecodeError as exc:
            raise _error("historical_slice_invalid", selector, str(exc)) from exc
        if end > len(lines):
            raise _error(
                "historical_slice_invalid", selector, "line range exceeds source"
            )
        return "".join(lines[start - 1 : end])
    raise _error(
        "historical_slice_invalid", selector, "unsupported replay selector"
    )


def _slice_digest(value: Any, digest_kind: str, location: str) -> str:
    if digest_kind == "canonical_json_utf8_sha256":
        return _sha256(canonical_json_bytes(value))
    if digest_kind == "raw_utf8_line_slice_sha256":
        if not isinstance(value, str):
            raise _error(
                "historical_slice_invalid", location, "raw line slice must be text"
            )
        return _sha256(value.encode("utf-8"))
    raise _error(
        "historical_slice_invalid", location, f"unsupported digest kind {digest_kind!r}"
    )


def _slice_map(slices: Mapping[str, Any]) -> Mapping[str, Any]:
    return slices


def _derive_c05(slices: Mapping[str, Any]) -> dict[str, Any]:
    claim = _require_mapping(slices.get("claim.C-05"), "claim.C-05")
    restrictions = _require_sequence(claim.get("proof_restrictions"), "claim.C-05.proof_restrictions")
    return {
        "classification": "admitted_supporting_coefficientwise_Gram_lemma",
        "audit_verdict": claim.get("audit_verdict"),
        "required_hypotheses": list(
            _require_sequence(claim.get("hypotheses"), "claim.C-05.hypotheses")
        ),
        "conditional_composition_refs": list(
            _require_sequence(claim.get("implies"), "claim.C-05.implies")
        ),
        "proof_role": claim.get("dag_role"),
        "missing_theta_feature_construction": (
            "does_not_construct_required_feature_map" in restrictions
        ),
        "canonical_effect": "none",
    }


def _derive_gates(slices: Mapping[str, Any]) -> dict[str, Any]:
    classifications: dict[str, Any] = {}
    for record_id in (
        "counterexample.CE-001",
        "counterexample.CE-003",
        "counterexample.CE-006",
    ):
        record = _require_mapping(slices.get(record_id), record_id)
        classifications[record_id] = {
            "record_kind": record.get("record_kind"),
            "exact_scope": record.get("exact_scope"),
            "route_effect": record.get("route_effect"),
            "does_not_exclude": list(
                _require_sequence(
                    record.get("does_not_exclude"), f"{record_id}.does_not_exclude"
                )
            ),
        }
    return {
        "classifications": classifications,
        "finite_evidence_neutrality": {
            "counterexample.CE-003": (
                "Finite agreement is neutral beyond its exact prefix and cannot "
                "establish an all-order theorem."
            )
        },
        "mechanism_only_scope": {
            "counterexample.CE-006": (
                "Only invertible scalar-multiplier conjugation of the exact swap "
                "is excluded."
            )
        },
        "canonical_effect": "none",
    }


def _derive_lifecycle(slices: Mapping[str, Any]) -> dict[str, Any]:
    claim = _require_mapping(slices.get("claim.C-13"), "claim.C-13")
    result: dict[str, Any] = {
        "claim.C-13": {
            "lifecycle": claim.get("status"),
            "truth_status": claim.get("audit_verdict"),
            "revival_trigger": claim.get("revival_trigger"),
            "gate": False,
        }
    }
    for record_id in (
        "counterexample.CE-004",
        "counterexample.CE-007",
        "counterexample.CE-008",
    ):
        record = _require_mapping(slices.get(record_id), record_id)
        projection: dict[str, Any] = {
            "lifecycle": record.get("status"),
            "route_effect": record.get("route_effect"),
            "gate": record.get("route_effect") == "exclude_within_scope",
        }
        if record.get("revival_trigger") is not None:
            projection["revival_trigger"] = record.get("revival_trigger")
        result[record_id] = projection
    result["canonical_effect"] = "none"
    return result


def _find_route_disposition(
    receipt: Mapping[str, Any], decision: str, scope_prefix: str
) -> Mapping[str, Any]:
    dispositions = _require_sequence(
        receipt.get("route_dispositions"), f"{receipt.get('id')}.route_dispositions"
    )
    matches = [
        item
        for item in dispositions
        if isinstance(item, Mapping)
        and item.get("decision") == decision
        and isinstance(item.get("scope"), str)
        and item["scope"].startswith(scope_prefix)
    ]
    if len(matches) != 1:
        raise _error(
            "historical_projection_mismatch",
            str(receipt.get("id")),
            f"expected one {decision!r} disposition for {scope_prefix!r}",
        )
    return matches[0]


def _derive_polson(slices: Mapping[str, Any]) -> dict[str, Any]:
    receipt = _require_mapping(
        slices.get("receipt.post_c109_orthogonal_target_formation_2026_07_21"),
        "receipt.post_c109_orthogonal_target_formation_2026_07_21",
    )
    ce104 = _require_mapping(slices.get("counterexample.CE-104"), "counterexample.CE-104")
    invalid_lines = _require_string(
        slices.get("polson_invalid_derivation_lines_291_321"),
        "polson_invalid_derivation_lines_291_321",
    )
    disposition_lines = _require_string(
        slices.get("polson_disposition_lines_502_504"),
        "polson_disposition_lines_502_504",
    )
    paused = _find_route_disposition(
        receipt, "pause", "Open-ended reciprocal-GGC and transformed-total-positivity"
    )
    non_inferences = _require_sequence(
        paused.get("non_inferences"), "Polson pause non_inferences"
    )
    invalid_only = (
        "This is an invalid derivation, not a refutation of every GGC route."
        in invalid_lines
        and "Invalid derivation; no route-wide inference" in disposition_lines
        and "Polson's invalid derivation creates no route-wide exclusion."
        in non_inferences
    )
    return {
        "polson_derivation": "invalid_derivation_only" if invalid_only else "unknown",
        "canonical_refutation_of_broad_GGC_route": False,
        "route_lifecycle": "dormant" if paused.get("decision") == "pause" else "unknown",
        "route_truth_effect": paused.get("truth_effect"),
        "revival_trigger": paused.get("revival_trigger"),
        "route_wide_inference": "none" if invalid_only else "unknown",
        "ce104_scope_remains_separate": ce104.get("exact_scope"),
        "canonical_effect": "none",
    }


def _derive_campaign020(slices: Mapping[str, Any]) -> dict[str, Any]:
    receipt = _require_mapping(
        slices.get("receipt.native_campaign_020_2026_07_30"),
        "receipt.native_campaign_020_2026_07_30",
    )
    paused = _find_route_disposition(receipt, "pause", "Campaign 020 Wave 2")
    b0 = _require_mapping(slices.get("obligation.B0"), "obligation.B0")
    b1 = _require_mapping(slices.get("obligation.B1"), "obligation.B1")
    _require_mapping(slices.get("dag"), "dag")
    campaign = _require_mapping(slices.get("campaign.v4.slot"), "campaign.v4.slot")
    conclusion = _require_string(receipt.get("conclusion"), "Campaign 020 conclusion")
    return {
        "campaign_id": receipt.get("campaign_id"),
        "truth_effect": paused.get("truth_effect"),
        "subtree_decision": paused.get("decision"),
        "subtree_scope": paused.get("scope"),
        "revival_trigger": paused.get("revival_trigger"),
        "obligation_effect": {
            "obligation.B0": f"unchanged_{b0.get('proof_status')}",
            "obligation.B1": f"unchanged_{b1.get('proof_status')}",
        },
        "dag_effect": (
            "unchanged" if "the theorem DAG remain unchanged" in conclusion else "unknown"
        ),
        "campaign_slot_status": campaign.get("campaign_status"),
        "canonical_effect": "none",
    }


def _missing_fields(record: Mapping[str, Any], fields: Sequence[str]) -> list[str]:
    return [field for field in fields if field not in record]


def _derive_schema_v1(
    slices: Mapping[str, Any], source_bindings: Mapping[str, Any]
) -> dict[str, Any]:
    status_model = _require_mapping(slices.get("status_model"), "status_model")
    c13 = _require_mapping(slices.get("claim.C-13"), "claim.C-13")
    ce001 = _require_mapping(slices.get("counterexample.CE-001"), "counterexample.CE-001")
    ce007 = _require_mapping(slices.get("counterexample.CE-007"), "counterexample.CE-007")
    common_ce_fields = (
        "record_kind",
        "exact_scope",
        "basis",
        "route_effect",
        "does_not_exclude",
        "revival_trigger",
    )
    missing_vocabularies = (
        "counterexample_record_kinds",
        "route_effects",
        "route_decisions",
        "receipt_kinds",
    )
    schema_binding = _require_mapping(
        source_bindings.get("schema_v1_state"), "schema_v1_state"
    )
    claim_types = _require_sequence(status_model.get("claim_types"), "status_model.claim_types")
    return {
        "source_schema_version": schema_binding.get("source_schema_version"),
        "unsupported_current_fields_are_unavailable": True,
        "must_not_backfill": True,
        "claim.C-13_missing_fields": _missing_fields(c13, ("revival_trigger",)),
        "counterexample.CE-001_missing_fields": _missing_fields(ce001, common_ce_fields),
        "counterexample.CE-007_missing_fields": _missing_fields(ce007, common_ce_fields),
        "status_model_missing_vocabularies": _missing_fields(
            status_model, missing_vocabularies
        ),
        "legacy_claim_type_present": (
            "counterexample_failed_route"
            if "counterexample_failed_route" in claim_types
            else None
        ),
        "current_claim_type_not_historical": (
            "scoped_method_counterexample"
            if "scoped_method_counterexample" not in claim_types
            else None
        ),
        "canonical_effect": "none",
    }


_PROJECTORS = {
    "claim_c05_supporting_lemma": _derive_c05,
    "scoped_counterexample_gates": _derive_gates,
    "dormant_superseded_archived_paused_non_gates": _derive_lifecycle,
    "polson_ggc_invalid_derivation": _derive_polson,
    "campaign_020_no_result_pause": _derive_campaign020,
}


def _validate_case_document(value: Mapping[str, Any], location: str) -> None:
    _require_exact_keys(value, _CASE_KEYS, location)
    if value.get("fixture_schema_version") != 1:
        raise _error(
            "historical_fixture_invalid", location, "fixture_schema_version must be 1"
        )
    if value.get("kind") != "research_reference_model_historical_replay_case":
        raise _error("historical_fixture_invalid", location, "unexpected fixture kind")
    _require_string(value.get("case_id"), f"{location}.case_id")
    if value.get("authority_class") != "qualification_evidence_only":
        raise _error("historical_fixture_invalid", location, "authority class is invalid")
    if value.get("mathematical_effect") != "none":
        raise _error("historical_fixture_invalid", location, "mathematical effect must be none")
    if value.get("no_historical_backfill") is not True:
        raise _error(
            "historical_fixture_invalid", location, "historical backfill must be forbidden"
        )
    bindings = _require_mapping(value.get("source_bindings"), f"{location}.source_bindings")
    if not bindings:
        raise _error("historical_fixture_invalid", location, "source bindings are empty")
    slices = _require_sequence(value.get("slices"), f"{location}.slices")
    if not slices:
        raise _error("historical_fixture_invalid", location, "slices are empty")
    seen: set[str] = set()
    for index, item in enumerate(slices):
        slice_value = _require_mapping(item, f"{location}.slices[{index}]")
        _require_exact_keys(slice_value, _SLICE_KEYS, f"{location}.slices[{index}]")
        slice_id = _require_string(
            slice_value.get("slice_id"), f"{location}.slices[{index}].slice_id"
        )
        if slice_id in seen:
            raise _error("historical_fixture_invalid", location, "duplicate slice_id")
        seen.add(slice_id)
        binding_id = _require_string(
            slice_value.get("source_binding_id"),
            f"{location}.slices[{index}].source_binding_id",
        )
        if binding_id not in bindings:
            raise _error(
                "historical_fixture_invalid", location, "slice references missing binding"
            )
        _require_string(slice_value.get("selector"), f"{location}.slices[{index}].selector")
        _require_string(
            slice_value.get("digest_kind"), f"{location}.slices[{index}].digest_kind"
        )
        _require_sha256(
            slice_value.get("slice_sha256"), f"{location}.slices[{index}].slice_sha256"
        )
    _require_mapping(value.get("expected_projection"), f"{location}.expected_projection")
    disclosures = _require_sequence(
        value.get("missing_metadata_disclosures"),
        f"{location}.missing_metadata_disclosures",
    )
    if not disclosures or any(not isinstance(item, str) or not item for item in disclosures):
        raise _error(
            "historical_fixture_invalid", location, "missing-metadata disclosures are invalid"
        )


def _derive_projection(
    case_id: str, slices: Mapping[str, Any], source_bindings: Mapping[str, Any]
) -> Mapping[str, Any]:
    if case_id == "schema_v1_missing_metadata":
        return _derive_schema_v1(slices, source_bindings)
    projector = _PROJECTORS.get(case_id)
    if projector is None:
        raise _error(
            "historical_fixture_invalid", case_id, "unknown historical replay case"
        )
    return projector(slices)


def _verify_case(
    root: Path,
    case_path: Path,
    case_raw: bytes,
    case: Mapping[str, Any],
    authority_vector: AuthorityVector,
    *,
    verify_git: bool,
) -> HistoricalReplayCaseResult:
    _validate_case_document(case, str(case_path))
    case_id = str(case["case_id"])
    bindings_document = _require_mapping(case["source_bindings"], f"{case_id}.source_bindings")
    sources: dict[str, _BoundSource] = {}
    for binding_id in sorted(bindings_document):
        binding = _require_mapping(bindings_document[binding_id], f"{case_id}.{binding_id}")
        sources[binding_id] = _load_bound_source(
            root, binding_id, binding, verify_git=verify_git
        )

    slice_values: dict[str, Any] = {}
    slice_results: list[ReplaySliceResult] = []
    for index, item in enumerate(_require_sequence(case["slices"], f"{case_id}.slices")):
        declared = _require_mapping(item, f"{case_id}.slices[{index}]")
        slice_id = str(declared["slice_id"])
        source_binding_id = str(declared["source_binding_id"])
        selector = str(declared["selector"])
        digest_kind = str(declared["digest_kind"])
        expected_digest = str(declared["slice_sha256"])
        declared_value = declared["value"]
        declared_digest = _slice_digest(declared_value, digest_kind, slice_id)
        if declared_digest != expected_digest:
            raise _error(
                "historical_slice_digest_mismatch",
                slice_id,
                "declared slice value does not match its digest",
            )
        observed_value = _select_slice(sources[source_binding_id], selector)
        observed_digest = _slice_digest(observed_value, digest_kind, slice_id)
        if observed_digest != expected_digest or observed_value != declared_value:
            raise _error(
                "historical_slice_source_mismatch",
                slice_id,
                "declared slice does not match the bound source",
            )
        slice_values[slice_id] = declared_value
        slice_results.append(
            ReplaySliceResult(
                slice_id=slice_id,
                source_binding_id=source_binding_id,
                selector=selector,
                digest_sha256=observed_digest,
            )
        )

    projection = _derive_projection(case_id, _slice_map(slice_values), bindings_document)
    expected_projection = _require_mapping(
        case["expected_projection"], f"{case_id}.expected_projection"
    )
    if canonical_json_bytes(projection) != canonical_json_bytes(expected_projection):
        raise _error(
            "historical_projection_mismatch",
            case_id,
            "derived projection does not equal the declared compatibility result",
        )
    disclosures = tuple(
        str(item)
        for item in _require_sequence(
            case["missing_metadata_disclosures"],
            f"{case_id}.missing_metadata_disclosures",
        )
    )
    source_digests = {
        binding_id: source.raw_sha256 for binding_id, source in sorted(sources.items())
    }
    case_fixture_sha256 = _sha256(case_raw)
    material = {
        "case_id": case_id,
        "source_class": SourceClass.HISTORICAL_FIXTURE.value,
        "projection": projection,
        "missing_metadata_disclosures": list(disclosures),
        "source_digests": source_digests,
        "slices": [item.to_mapping() for item in slice_results],
        "case_fixture_sha256": case_fixture_sha256,
        "authority_vector": authority_vector.to_mapping(),
        "mathematical_effect": "none",
    }
    return HistoricalReplayCaseResult(
        case_id=case_id,
        source_class=SourceClass.HISTORICAL_FIXTURE,
        projection=projection,
        missing_metadata_disclosures=disclosures,
        source_digests=source_digests,
        slices=tuple(slice_results),
        case_fixture_sha256=case_fixture_sha256,
        digest_sha256=_sha256(canonical_json_bytes(material)),
        git_objects_checked=sum(source.git_object_checked for source in sources.values()),
    )


def _historical_authority(repo_root: Path) -> OperationResult[AuthorityVector]:
    baseline = load_canonical_snapshot(repo_root)
    if not baseline.ok or baseline.value is None:
        return OperationResult(
            value=None,
            findings=baseline.findings,
            failure=baseline.failure,
            metrics=baseline.metrics,
        )
    return OperationResult(
        value=replace(
            baseline.value.authority_vector,
            source_class=SourceClass.HISTORICAL_FIXTURE,
        ),
        authority_vector=replace(
            baseline.value.authority_vector,
            source_class=SourceClass.HISTORICAL_FIXTURE,
        ),
        metrics={"canonical_state_sha256": baseline.value.raw_sha256},
    )


def replay_historical_case(
    repo_root: Path | str,
    case_path: Path | str,
    *,
    verify_git: bool = True,
) -> OperationResult[HistoricalReplayCaseResult]:
    """Verify and replay one declared historical compatibility case."""

    root = Path(repo_root).resolve()
    authority = _historical_authority(root)
    if not authority.ok or authority.value is None:
        return OperationResult(
            value=None,
            findings=authority.findings,
            failure=authority.failure,
            metrics=authority.metrics,
        )
    path = Path(case_path)
    path = path.resolve() if path.is_absolute() else (root / path).resolve()
    try:
        raw, case = _read_strict_object(path, str(path))
        result = _verify_case(
            root,
            path,
            raw,
            case,
            authority.value,
            verify_git=verify_git,
        )
    except _ReplayContractError as exc:
        return _failure(exc)
    final_authority = _historical_authority(root)
    if (
        not final_authority.ok
        or final_authority.value is None
        or final_authority.value != authority.value
    ):
        return _failure(
            _error(
                "authority_surface_changed",
                str(root),
                "authority vector changed or became unreadable during historical replay",
            )
        )
    return OperationResult(
        value=result,
        authority_vector=authority.value,
        metrics={
            "case_id": result.case_id,
            "source_count": len(result.source_digests),
            "slice_count": len(result.slices),
            "git_objects_checked": result.git_objects_checked,
            "source_class": SourceClass.HISTORICAL_FIXTURE.value,
        },
    )


def _validate_shadow_specification(specification: Mapping[str, Any]) -> None:
    _require_exact_keys(specification, _SHADOW_KEYS, "shadow_admission")
    if specification.get("source_class") != SourceClass.HISTORICAL_FIXTURE.value:
        raise _error(
            "shadow_admission_invalid", "shadow_admission.source_class", "must be historical_fixture"
        )
    if specification.get("delta_identity_mode") != "json_pointer_with_id_selectors":
        raise _error(
            "shadow_admission_invalid", "shadow_admission", "unsupported delta identity mode"
        )
    if specification.get("unallowlisted_change_policy") != "fail":
        raise _error(
            "shadow_admission_invalid", "shadow_admission", "unallowlisted changes must fail"
        )
    if specification.get("selected_field_only_reconstruction_allowed") is not False:
        raise _error(
            "shadow_admission_invalid",
            "shadow_admission",
            "selected-field-only reconstruction must be forbidden",
        )
    for side in ("before", "after"):
        value = _require_mapping(specification.get(side), f"shadow_admission.{side}")
        _require_exact_keys(value, _SHADOW_SOURCE_KEYS, f"shadow_admission.{side}")
    expected_commits = {
        "before": _CAMPAIGN_015_BEFORE_COMMIT,
        "after": _CAMPAIGN_015_AFTER_COMMIT,
    }
    for side, expected_commit in expected_commits.items():
        value = _require_mapping(specification.get(side), f"shadow_admission.{side}")
        if value.get("source_commit") != expected_commit:
            raise _error(
                "shadow_admission_invalid",
                f"shadow_admission.{side}.source_commit",
                f"Campaign 015 shadow replay requires exact commit {expected_commit}",
            )
    for key in (
        "allowlisted_changed_pointers",
        "expected_added_identities",
        "expected_modified_identities",
        "required_unchanged_pointers",
        "missing_metadata_disclosures",
    ):
        values = _require_sequence(specification.get(key), f"shadow_admission.{key}")
        if any(not isinstance(item, str) or not item for item in values):
            raise _error(
                "shadow_admission_invalid", f"shadow_admission.{key}", "must contain strings"
            )
        if len(set(values)) != len(values):
            raise _error(
                "shadow_admission_invalid", f"shadow_admission.{key}", "contains duplicates"
            )


def _check_shadow_documents(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    specification: Mapping[str, Any],
    *,
    before_sha256: str,
    after_sha256: str,
    git_objects_checked: int,
) -> ShadowAdmissionResult:
    for side, document in (("before", before), ("after", after)):
        validation = validate_state(document)
        if not validation.ok:
            first = validation.errors[0]
            raise _error(
                "shadow_admission_incomplete_state",
                f"shadow_admission.{side}.{first.location}",
                "shadow admission requires a complete valid Research State; "
                f"{first.message}",
            )
        expected_document_digest = _require_sha256(
            _require_mapping(specification[side], f"shadow_admission.{side}").get(
                "canonical_document_sha256"
            ),
            f"shadow_admission.{side}.canonical_document_sha256",
        )
        actual_document_digest = _sha256(canonical_json_bytes(document))
        if actual_document_digest != expected_document_digest:
            raise _error(
                "shadow_admission_source_mismatch",
                f"shadow_admission.{side}",
                "complete canonical document digest does not match the frozen source",
            )
    deltas = compare_json_pointer_delta(before, after)
    changed_pointers = tuple(item.pointer for item in deltas)
    expected_pointers = tuple(
        str(item)
        for item in _require_sequence(
            specification["allowlisted_changed_pointers"],
            "shadow_admission.allowlisted_changed_pointers",
        )
    )
    if changed_pointers != expected_pointers:
        raise _error(
            "shadow_admission_delta_mismatch",
            "shadow_admission",
            f"expected changed pointers {expected_pointers}, observed {changed_pointers}",
        )
    added_identities = tuple(
        sorted(
            {
                item.identity
                for item in deltas
                if item.change == "added" and item.identity is not None
            }
        )
    )
    modified_identities = tuple(
        sorted(
            {
                item.identity
                for item in deltas
                if item.change == "modified" and item.identity is not None
            }
        )
    )
    expected_added = tuple(
        sorted(
            str(item)
            for item in _require_sequence(
                specification["expected_added_identities"],
                "shadow_admission.expected_added_identities",
            )
        )
    )
    expected_modified = tuple(
        sorted(
            str(item)
            for item in _require_sequence(
                specification["expected_modified_identities"],
                "shadow_admission.expected_modified_identities",
            )
        )
    )
    if added_identities != expected_added or modified_identities != expected_modified:
        raise _error(
            "shadow_admission_identity_mismatch",
            "shadow_admission",
            "changed identity sets do not match the complete transaction",
        )
    required_unchanged = tuple(
        str(item)
        for item in _require_sequence(
            specification["required_unchanged_pointers"],
            "shadow_admission.required_unchanged_pointers",
        )
    )
    for pointer in required_unchanged:
        if resolve_json_pointer(before, pointer) != resolve_json_pointer(after, pointer):
            raise _error(
                "shadow_admission_unchanged_mismatch",
                pointer,
                "required-unchanged source changed",
            )
    disclosures = tuple(
        str(item)
        for item in _require_sequence(
            specification["missing_metadata_disclosures"],
            "shadow_admission.missing_metadata_disclosures",
        )
    )
    case_id = _require_string(specification.get("case_id"), "shadow_admission.case_id")
    material = {
        "case_id": case_id,
        "source_class": SourceClass.HISTORICAL_FIXTURE.value,
        "changed_pointers": list(changed_pointers),
        "deltas": [item.to_mapping() for item in deltas],
        "added_identities": list(added_identities),
        "modified_identities": list(modified_identities),
        "required_unchanged_pointers": list(required_unchanged),
        "missing_metadata_disclosures": list(disclosures),
        "before_sha256": before_sha256,
        "after_sha256": after_sha256,
        "mathematical_effect": "none",
    }
    return ShadowAdmissionResult(
        case_id=case_id,
        source_class=SourceClass.HISTORICAL_FIXTURE,
        changed_pointers=changed_pointers,
        deltas=deltas,
        added_identities=added_identities,
        modified_identities=modified_identities,
        required_unchanged_pointers=required_unchanged,
        missing_metadata_disclosures=disclosures,
        before_sha256=before_sha256,
        after_sha256=after_sha256,
        digest_sha256=_sha256(canonical_json_bytes(material)),
        git_objects_checked=git_objects_checked,
    )


def check_shadow_transition(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    specification: Mapping[str, Any],
    *,
    before_sha256: str = "0" * 64,
    after_sha256: str = "0" * 64,
) -> OperationResult[ShadowAdmissionResult]:
    """Purely check a whole-document transition against a shadow specification."""

    try:
        _validate_shadow_specification(specification)
        result = _check_shadow_documents(
            before,
            after,
            specification,
            before_sha256=before_sha256,
            after_sha256=after_sha256,
            git_objects_checked=0,
        )
    except _ReplayContractError as exc:
        return _failure(exc)
    return OperationResult(
        value=result,
        metrics={"changed_pointer_count": len(result.changed_pointers)},
    )


def _replay_shadow_admission_with_authority(
    repo_root: Path | str,
    specification: Mapping[str, Any],
    *,
    authority_vector: AuthorityVector,
    verify_git: bool = True,
    fixture_base: Path | str | None = None,
) -> OperationResult[ShadowAdmissionResult]:
    """Internal same-capture shadow replay; callers cannot inject this vector."""

    root = Path(repo_root).resolve()
    resolved_fixture_base = (
        (root / DEFAULT_REPLAY_MANIFEST_REPO_PATH).resolve().parent
        if fixture_base is None
        else Path(fixture_base).resolve()
    )
    try:
        _validate_shadow_specification(specification)
        original_path = _require_string(
            specification.get("original_source_path"),
            "shadow_admission.original_source_path",
        )
        sources: dict[str, _BoundSource] = {}
        for side in ("before", "after"):
            declared = dict(
                _require_mapping(specification.get(side), f"shadow_admission.{side}")
            )
            declared.update(
                {
                    "source_class": SourceClass.HISTORICAL_FIXTURE.value,
                    "original_source_path": original_path,
                }
            )
            sources[side] = _load_bound_source(
                root,
                f"shadow_{side}",
                declared,
                verify_git=verify_git,
                fixture_base=resolved_fixture_base,
            )
            if sources[side].json_document is None:
                raise _error(
                    "shadow_admission_invalid",
                    f"shadow_admission.{side}",
                    "state fixture must be JSON",
                )
        result = _check_shadow_documents(
            sources["before"].json_document,
            sources["after"].json_document,
            specification,
            before_sha256=sources["before"].raw_sha256,
            after_sha256=sources["after"].raw_sha256,
            git_objects_checked=sum(
                source.git_object_checked for source in sources.values()
            ),
        )
    except _ReplayContractError as exc:
        return _failure(exc)
    return OperationResult(
        value=result,
        authority_vector=authority_vector,
        metrics={
            "changed_pointer_count": len(result.changed_pointers),
            "git_objects_checked": result.git_objects_checked,
            "source_class": SourceClass.HISTORICAL_FIXTURE.value,
        },
    )


def replay_shadow_admission(
    repo_root: Path | str,
    specification: Mapping[str, Any],
    *,
    verify_git: bool = True,
    fixture_base: Path | str | None = None,
) -> OperationResult[ShadowAdmissionResult]:
    """Verify exact Campaign 015 fixture bytes and its complete allowlisted delta."""

    root = Path(repo_root).resolve()
    authority = _historical_authority(root)
    if not authority.ok or authority.value is None:
        return OperationResult(
            value=None,
            findings=authority.findings,
            failure=authority.failure,
            metrics=authority.metrics,
        )
    result = _replay_shadow_admission_with_authority(
        root,
        specification,
        authority_vector=authority.value,
        verify_git=verify_git,
        fixture_base=fixture_base,
    )
    if not result.ok:
        return result
    final_authority = _historical_authority(root)
    if (
        not final_authority.ok
        or final_authority.value is None
        or final_authority.value != authority.value
    ):
        return _failure(
            _error(
                "authority_surface_changed",
                str(root),
                "authority vector changed or became unreadable during shadow replay",
            )
        )
    return result


def _validate_manifest(value: Mapping[str, Any], location: str) -> None:
    _require_exact_keys(value, _MANIFEST_KEYS, location)
    if value.get("fixture_schema_version") != 1:
        raise _error("historical_fixture_invalid", location, "fixture schema must be 1")
    if value.get("kind") != "research_reference_model_historical_replay_manifest":
        raise _error("historical_fixture_invalid", location, "unexpected manifest kind")
    if value.get("authority_class") != "qualification_evidence_only":
        raise _error("historical_fixture_invalid", location, "authority class is invalid")
    if value.get("mathematical_effect") != "none":
        raise _error("historical_fixture_invalid", location, "mathematical effect must be none")
    case_files = _require_sequence(value.get("case_files"), f"{location}.case_files")
    required_ids = _require_sequence(
        value.get("required_case_ids"), f"{location}.required_case_ids"
    )
    if tuple(required_ids) != _REQUIRED_CASE_IDS:
        raise _error(
            "historical_fixture_invalid", location, "required case IDs are incomplete or reordered"
        )
    if len(case_files) != len(required_ids) or len(set(case_files)) != len(case_files):
        raise _error("historical_fixture_invalid", location, "case file list is invalid")
    for item in case_files:
        name = _require_string(item, f"{location}.case_files")
        if Path(name).name != name:
            raise _error(
                "historical_fixture_invalid", location, "case files must be local filenames"
            )
    schema_v1 = _require_mapping(value.get("schema_v1_source"), f"{location}.schema_v1_source")
    if set(schema_v1) != _SCHEMA_SOURCE_KEYS | {"original_source_path"}:
        raise _error(
            "historical_fixture_invalid", location, "schema-v1 source binding is malformed"
        )
    if schema_v1.get("source_commit") != _SCHEMA_V1_SOURCE_COMMIT:
        raise _error(
            "historical_fixture_invalid",
            f"{location}.schema_v1_source.source_commit",
            f"schema-v1 replay requires exact commit {_SCHEMA_V1_SOURCE_COMMIT}",
        )
    acceptance = _require_mapping(value.get("acceptance"), f"{location}.acceptance")
    expected_acceptance = {
        "fixture_digests_recomputed": True,
        "git_objects_checked_when_available": True,
        "committed_fixture_bytes_are_self_sufficient": True,
        "missing_historical_metadata_stays_unavailable": True,
        "whole_state_delta_required": True,
        "mathematical_effect": "none",
    }
    if dict(acceptance) != expected_acceptance:
        raise _error(
            "historical_fixture_invalid", location, "acceptance contract is incomplete"
        )
    _validate_shadow_specification(
        _require_mapping(value.get("shadow_admission"), f"{location}.shadow_admission")
    )


def replay_historical_fixtures(
    repo_root: Path | str,
    *,
    manifest_path: Path | str = DEFAULT_REPLAY_MANIFEST_REPO_PATH,
    verify_git: bool = True,
) -> OperationResult[HistoricalReplaySuiteResult]:
    """Replay all six fixtures and the exact Campaign 015 shadow admission."""

    root = Path(repo_root).resolve()
    authority = _historical_authority(root)
    if not authority.ok or authority.value is None:
        return OperationResult(
            value=None,
            findings=authority.findings,
            failure=authority.failure,
            metrics=authority.metrics,
        )
    path = Path(manifest_path)
    path = path.resolve() if path.is_absolute() else (root / path).resolve()
    try:
        manifest_raw, manifest = _read_strict_object(path, str(path))
        _validate_manifest(manifest, str(path))
        cases: dict[str, HistoricalReplayCaseResult] = {}
        for filename in _require_sequence(manifest["case_files"], "manifest.case_files"):
            case_path = path.parent / str(filename)
            case_raw, case = _read_strict_object(case_path, str(case_path))
            result = _verify_case(
                root,
                case_path,
                case_raw,
                case,
                authority.value,
                verify_git=verify_git,
            )
            if result.case_id in cases:
                raise _error(
                    "historical_fixture_invalid", str(case_path), "duplicate case ID"
                )
            cases[result.case_id] = result
        if tuple(cases) != _REQUIRED_CASE_IDS:
            raise _error(
                "historical_fixture_invalid",
                str(path),
                "case files do not realize the exact required case order",
            )

        schema_binding = dict(
            _require_mapping(manifest["schema_v1_source"], "manifest.schema_v1_source")
        )
        schema_binding["source_class"] = SourceClass.HISTORICAL_FIXTURE.value
        schema_source = _load_bound_source(
            root,
            "manifest_schema_v1",
            schema_binding,
            verify_git=verify_git,
            fixture_base=path.parent,
        )
        schema_case_binding = _require_mapping(
            _require_mapping(
                loads_strict_json_object(
                    (path.parent / "replay_case_schema_v1.json").read_bytes()
                ).get("source_bindings"),
                "schema case bindings",
            ).get("schema_v1_state"),
            "schema_v1_state",
        )
        manifest_schema_path = _resolve_within_repo(
            root,
            str((path.parent / str(schema_binding["fixture_path"])).resolve()),
            "manifest.schema_v1_source.fixture_path",
        )
        case_schema_path = _resolve_within_repo(
            root,
            str(schema_case_binding["fixture_path"]),
            "schema_v1_state.fixture_path",
        )
        comparable_fields = (
            "source_class",
            "original_source_path",
            "source_commit",
            "source_schema_version",
            "whole_source_sha256",
            "fixture_byte_sha256",
        )
        if manifest_schema_path != case_schema_path or any(
            schema_binding.get(field) != schema_case_binding.get(field)
            for field in comparable_fields
        ):
            raise _error(
                "historical_fixture_invalid",
                "manifest.schema_v1_source",
                "manifest and case schema-v1 bindings diverge",
            )

        shadow_operation = _replay_shadow_admission_with_authority(
            root,
            _require_mapping(manifest["shadow_admission"], "manifest.shadow_admission"),
            authority_vector=authority.value,
            verify_git=verify_git,
            fixture_base=path.parent,
        )
        if not shadow_operation.ok or shadow_operation.value is None:
            if shadow_operation.failure is None:
                raise _error(
                    "shadow_admission_invalid", "shadow_admission", "shadow replay failed"
                )
            raise _error(
                shadow_operation.failure.code,
                shadow_operation.failure.location,
                shadow_operation.failure.message,
            )
        final_authority = _historical_authority(root)
        if not final_authority.ok or final_authority.value is None:
            raise _error(
                "authority_surface_changed",
                str(root),
                "authority surfaces could not be re-read after historical replay",
            )
        if final_authority.value != authority.value:
            raise _error(
                "authority_surface_changed",
                str(root),
                "authority vector changed during historical replay",
            )
        manifest_sha256 = _sha256(manifest_raw)
        material = {
            "source_class": SourceClass.HISTORICAL_FIXTURE.value,
            "manifest_sha256": manifest_sha256,
            "case_digests": {
                case_id: result.digest_sha256 for case_id, result in cases.items()
            },
            "shadow_admission_sha256": shadow_operation.value.digest_sha256,
            "schema_v1_sha256": schema_source.raw_sha256,
            "authority_vector": authority.value.to_mapping(),
            "mathematical_effect": "none",
        }
        suite = HistoricalReplaySuiteResult(
            source_class=SourceClass.HISTORICAL_FIXTURE,
            manifest_sha256=manifest_sha256,
            cases=cases,
            shadow_admission=shadow_operation.value,
            digest_sha256=_sha256(canonical_json_bytes(material)),
        )
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        if isinstance(exc, _ReplayContractError):
            return _failure(exc)
        return _failure(
            _error("historical_fixture_invalid", str(path), str(exc))
        )
    return OperationResult(
        value=suite,
        authority_vector=authority.value,
        metrics={
            "case_count": len(suite.cases),
            "slice_count": sum(len(case.slices) for case in suite.cases.values()),
            "git_objects_checked": (
                sum(case.git_objects_checked for case in suite.cases.values())
                + schema_source.git_object_checked
                + suite.shadow_admission.git_objects_checked
            ),
            "changed_pointer_count": len(suite.shadow_admission.changed_pointers),
            "source_class": SourceClass.HISTORICAL_FIXTURE.value,
        },
    )
