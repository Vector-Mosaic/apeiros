"""Closed, content-free public contract for retained workspace rebuilds.

The request binds a frozen input and implementation.  It does not authorize a
production capture, activation, or deletion.  Capabilities describe source
mechanisms, not tested readiness; staging admission owns qualification evidence.
The owning component database is its checkpoint authority. JSON files and the
target's summaries of separate extraction/verification work are reconstructible
readback and never authorize skipping work.
"""

from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object

REQUEST_SCHEMA = "research_core.retained_rebuild_request.v1"
CAPABILITY_SCHEMA = "research_core.retained_rebuild_capability.v1"
PROGRESS_SCHEMA = "research_core.retained_rebuild_progress.v1"
RESULT_SCHEMA = "research_core.retained_rebuild_result.v1"
COMPLETION_SCHEMA = "research_core.retained_rebuild_completion.v1"
EXECUTION_SCHEMA = "research_core.retained_rebuild_execution.v1"
MEASUREMENT_SCHEMA = "research_core.retained_rebuild_measurements.v1"
MEASUREMENT_OWNERS = ("target", "extraction", "verification")
CONTRACT_VERSION = 1
RECOVERY_VERSION = 1
MAX_REQUEST_BYTES = 32 * 1024
MAX_PROGRESS_BYTES = 64 * 1024
MAX_RESULT_BYTES = 64 * 1024
MAX_COMPLETION_BYTES = 64 * 1024
ACTIONS = ("build", "resume", "seal", "qualify")
PHASES = (
    "input_verification", "source_copy", "cas_copy", "authentication", "source_extraction", "preparation", "ordinary_build",
    "temporal_build", "closure", "built", "sealed", "qualification", "qualified",
)
# Construction and its source-bound reader share these closed physical labels.
# They are context, never a percentage or a public scientific identity.
CONSTRUCTION_PHASES = (
    "prepare", "fields", "json", "source_index", "selectors",
    "selection_lifetimes", "lifetimes", "facts", "endpoint",
    "temporal_collect", "temporal_union", "retained_union", "retained_events",
    "candidate_discovery", "dictionary_owner", "dictionary_target",
    "dictionary_term", "ordinary_pages", "dictionary_context",
    "candidate_resolution", "temporal_pages", "references", "register",
    "native_seal", "native_publish", "complete",
)
CONSTRUCTION_ORDINARY_ROLES = (
    "current", "events", "heads", "occurrences", "ordinary",
    "owner_by_digest", "owner_by_id", "owner_full",
    "target_by_digest", "target_by_id", "target_full",
    "term_by_canonical", "term_by_id",
)
# Diagnostic vocabulary only; the producer uses owner_content_projection's
# SEARCH_FIELDS for the real ordinal mapping. A guard keeps this enum aligned.
CONSTRUCTION_FIELDS = ("id", "title", "content", "relationships")
TEMPORAL_PHASES = ("Begin", "Events", "Repair", "Expand", "Close", "Pack", "SealLevel", "Directory", "Roots", "Done")
WORK_UNITS = ("bytes", "journal_rows", "source_rows", "field_bytes", "prepared_chunks", "authentication_units",
              "ordinary_pages", "temporal_records", "closure_rows", "verification_rows", "unknown",
              "consumed_source_projections", "authenticated_journal_rows", "derived_selection_spans",
              "compared_relation_rows", "compared_content_items", "observed_timeline_rows", "compared_intervals",
              "checked_graph_objects", "checked_temporal_edges", "checked_inventory_pages", "checked_inventory_blobs", "checked_inventory_blob_refs",
              "compared_scientific_cells", "hashed_cas_files", "compared_fence_bytes", "observed_cas_files",
              "qualified_artifacts", "authenticated_source_units", "replayed_capture_units",
              "rechecked_cas_objects", "consumed_cas_inventory_records", "consumed_fence_digests",
              "joined_lifetimes", "processed_memberships", "source_fields", "temporal_epochs", "checked_graph_rows",
              "derived_source_facts", "derived_selections", "derived_interval_rows", "normalized_interval_rows",
              "checked_endpoint_sources")
STAGES = PHASES + (
    "source_journal", "source_authentication", "capture_replay", "source_projection", "field_preparation",
    "preparation_receipts", "preparation_catalog", "preparation_gram_catalog", "preparation_outputs", "preparation_fields",
    "field_build", "json_build", "source_index", "selectors", "selection_lifetimes", "lifetimes",
    "facts", "endpoint", "temporal_union", "retained_union", "retained_events", "candidate_discovery",
    "dictionary_owner", "dictionary_target", "dictionary_term", "ordinary_pages", "candidate_resolution",
    "temporal_pages", "references", "native_manifest", "build_cleanup", "publication",
    "seal_checkpoint", "seal_protection", "verify_input", "verify_derive", "verify_relation",
    "verify_content", "verify_timeline", "verify_graph", "verify_preservation", "verify_cas",
    "field_text", "field_grams", "run_normalization", "run_merge", "run_feed",
    "temporal_leaves", "temporal_events", "temporal_directory", "temporal_roots",
    "verify_input_journals", "verify_input_authentication", "verify_input_captures", "verify_input_fields",
    "verify_timeline_terms", "verify_timeline_targets", "verify_timeline_fragments", "verify_timeline_compare",
    "verify_graph_walk", "verify_graph_coverage", "verify_graph_pages", "verify_graph_blobs", "verify_graph_blob_refs",
    "verify_cas_inventory", "verify_cas_hash", "verify_cas_fence",
    "verify_cas_closure", "verify_cas_expectations", "verify_cas_directives",
)
STATUSES = ("active", "stopping", "stopped", "failed", "complete")
NATIVE_LIBRARY_ENV = "RH_NATIVE_INDEX_LIBRARY"
NATIVE_SHA256_ENV = "RH_NATIVE_INDEX_SHA256"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HEX40 = re.compile(r"[0-9a-f]{40}\Z")
_ID = re.compile(r"[0-9a-f]{32}\Z")
_SYMBOL = re.compile(r"[a-z][a-z0-9_.-]{0,95}\Z")
_SQL_CAUSE = re.compile(
    r"native SQLite (prepare|reset|clear_bindings|bind|step): "
    r"code=([0-9]{1,10}) extended=([0-9]{1,10}) query=([0-9a-f]{64})"
)
_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}\Z")
_FRAME_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}\Z")
_FIXTURE_FRAME_MODULES = frozenset({"retained_rebuild_fixture", "retained_rebuild_fixture_qualify", "retained_rebuild_fixture_evaluate"})
FAILURE_REASONS = (
    "unknown", "invalid_format", "invalid_checksum", "binding_mismatch", "invalid_cursor",
    "unsupported_operation", "resource_budget", "invalid_source", "sqlite_error", "internal_error",
    "target_not_readonly",
)
FAILURE_OPERATIONS = (
    "unknown", "request_validate", "retained_checkpoint", "retained_input", "run_publish", "run_read",
    "frame_decode", "configure", "bulk_control", "bulk_prepare", "bulk_construct", "rebuild_reduce",
    "sha256_step", "read", "apply_delta", "finalize", "abort", "audit_graph", "temporal_guard",
    "import", "statistics", "save_content", "rebuild_manifest", "bulk_inspect_sorted", "bulk_packed",
    "cas_custody", "profile_adopt",
)
_NATIVE_CAUSE = re.compile(r"\Anative operation=([a-z_]+) reason=([a-z_]+)(?:;|\Z)")


def is_sqlite_interrupt(error: BaseException) -> bool:
    """Recognize the immediate SQLite/native cause, not diagnostic history.

    SQLite scalar extensions surface their inner error as outer SQLITE_ERROR.
    Only the closed native boundary encoding can recover that inner interrupt.
    Callers must separately establish their stop/deadline intent and successful
    rollback/recovery before translating it into a cooperative outcome.
    """
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, "sqlite_errorcode", None)
    if code == sqlite3.SQLITE_INTERRUPT:
        return True
    if code != sqlite3.SQLITE_ERROR:
        return False
    message = str(error)
    native = _NATIVE_CAUSE.match(message)
    if (native is None or native.group(1) not in FAILURE_OPERATIONS
            or native.group(2) not in FAILURE_REASONS):
        return False
    cause = _SQL_CAUSE.fullmatch(message[native.end():].removeprefix(" "))
    return cause is not None and int(cause.group(2)) == 9 and int(cause.group(3)) == 9


class RebuildContractError(ValueError):
    """An unrecognized or incompatible closed contract, never input contents."""

    def __init__(self, message: str, *, reason: str = "unknown", operation: str = "unknown") -> None:
        super().__init__(message)
        self.rebuild_reason = reason if reason in FAILURE_REASONS else "unknown"
        self.rebuild_operation = operation if operation in FAILURE_OPERATIONS else "unknown"


def _object(value: Any, keys: tuple[str, ...], label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(keys):
        raise RebuildContractError(f"invalid {label} fields")
    return value


def _text(value: Any, maximum: int, label: str) -> str:
    if (not isinstance(value, str) or not value or len(value) > maximum
            or any(ord(char) < 32 for char in value)):
        raise RebuildContractError(f"invalid {label}")
    return value


def _hex(value: Any, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise RebuildContractError(f"invalid {label}")
    return value


def _natural(value: Any, label: str, *, positive: bool = False) -> int:
    # Runtime counters/limits only. Scientific integers are not narrowed here.
    if type(value) is not int or value < int(positive) or value > (1 << 63) - 1:
        raise RebuildContractError(f"invalid {label}")
    return value


def validate_id(value: Any, label: str = "job identity") -> str:
    return _hex(value, _ID, label)


def validate_request(value: Any) -> dict[str, Any]:
    request = _object(value, ("schema", "job_id", "source", "software", "resources"), "request")
    if request["schema"] != REQUEST_SCHEMA:
        raise RebuildContractError("unsupported request schema")
    validate_id(request["job_id"])
    source = _object(request["source"], (
        "backup_root", "manifest_sha256", "database_sha256", "project_id",
        "project_commit", "root_digest", "transition_head_digest",
        "canonical_authority_digest", "captured_at",
    ), "source")
    _text(source["backup_root"], 4096, "backup root")
    _text(source["project_id"], 256, "project identity")
    _text(source["captured_at"], 64, "capture timestamp")
    if type(source["project_commit"]) is not int or source["project_commit"] < 0:
        raise RebuildContractError("invalid source commit")
    for name in ("manifest_sha256", "database_sha256", "root_digest", "canonical_authority_digest"):
        _hex(source[name], _HEX64, name)
    if source["transition_head_digest"] is not None:
        _hex(source["transition_head_digest"], _HEX64, "transition head")
    software = _object(request["software"], (
        "release_sha", "native_sha256", "format_id", "projection_digest", "algorithm_id", "filesystem_capability_sha256",
    ), "software")
    _hex(software["release_sha"], _HEX40, "release identity")
    for name in ("native_sha256", "projection_digest", "filesystem_capability_sha256"):
        _hex(software[name], _HEX64, name)
    for name in ("format_id", "algorithm_id"):
        _hex(software[name], _SYMBOL, name)
    resources = _object(request["resources"], (
        "workers", "memory_bytes", "disk_reserve_bytes", "unit_target_ms",
        "stop_timeout_seconds",
    ), "resources")
    for name in resources:
        _natural(resources[name], name, positive=name != "disk_reserve_bytes")
    # These are agreed execution-unit targets, not limits on scientific inputs.
    if resources["unit_target_ms"] > 30_000 or resources["stop_timeout_seconds"] > 60:
        raise RebuildContractError("rebuild recovery target exceeds selected design")
    encoded = canonical_json_bytes(request)
    if len(encoded) > MAX_REQUEST_BYTES:
        raise RebuildContractError("request envelope too large")
    return dict(loads_strict_json_object(encoded))


def request_digest(request: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(validate_request(request))).hexdigest()


def _owned_frame_module(owner: str) -> bool:
    return owner.startswith("research_core.") or owner in _FIXTURE_FRAME_MODULES


def _safe_cause(error: BaseException) -> dict[str, Any]:
    """Static repo code identity only: no filename, source line text or locals."""
    kind = type(error)
    module = kind.__module__
    name = f"{module}.{kind.__name__}"
    if (not (module in {"builtins", "sqlite3"} or module.startswith("research_core."))
            or _TYPE.fullmatch(name) is None):
        name = "unknown.Exception"
    reason = getattr(error, "rebuild_reason", "unknown")
    operation = getattr(error, "rebuild_operation", "unknown")
    number = getattr(error, "errno", None)
    frames = []
    trace = error.__traceback__
    for _ in range(64):
        if trace is None:
            break
        frame = trace.tb_frame
        owner = frame.f_globals.get("__name__", "")
        function = frame.f_code.co_name
        if isinstance(owner, str) and (owner == "__main__" or owner in _FIXTURE_FRAME_MODULES):
            # runpy uses __main__; only these exact repo-owned files may map it
            # to a public fixture identity. Never expose a filename or locals.
            # The sealed readback loader compiles this same file without __file__.
            fixture_root = Path(_safe_cause.__code__.co_filename).resolve().parents[1] / "tests"
            fixture_path = Path(frame.f_code.co_filename).resolve()
            fixture_owner = fixture_path.stem
            owner = (fixture_owner if fixture_owner in _FIXTURE_FRAME_MODULES
                and fixture_path == fixture_root / f"{fixture_owner}.py"
                and owner in {"__main__", fixture_owner} else "")
        if (isinstance(owner, str) and _owned_frame_module(owner)
                and _FRAME_NAME.fullmatch(owner) is not None
                and _FRAME_NAME.fullmatch(function) is not None):
            frames.append({"module": owner, "function": function, "line": trace.tb_lineno})
            frames = frames[-8:]
        trace = trace.tb_next
    return {"type": name, "errno": number if type(number) is int and 0 <= number < 2**31 else None,
            "reason": reason if reason in FAILURE_REASONS else "unknown",
            "operation": operation if operation in FAILURE_OPERATIONS else "unknown", "frames": frames}


def safe_failure(error: BaseException) -> dict[str, Any]:
    """Bounded typed causes/locations, never arbitrary messages or bindings."""
    result: dict[str, Any] = {
        "category": "operation_error", "sqlite_code": None,
        "sqlite_extended_code": None, "statement_sha256": None,
        "native_action": None, "causes": [],
    }
    current: BaseException | None = error
    seen: set[int] = set()
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        try:
            cause = _safe_cause(current)
        except Exception:
            cause = {"type": "unknown.Exception", "errno": None, "reason": "unknown", "operation": "unknown", "frames": []}
        try:
            rendered = str(current)
            match = _SQL_CAUSE.search(rendered)
            native = _NATIVE_CAUSE.match(rendered)
        except Exception:
            match = native = None
        if native is not None:
            if native[1] in FAILURE_OPERATIONS:
                cause["operation"] = native[1]
            if native[2] in FAILURE_REASONS:
                cause["reason"] = native[2]
        result["causes"].append(cause)
        if match is not None:
            result.update(category="native_sqlite_error", native_action=match[1],
                          sqlite_code=int(match[2]), sqlite_extended_code=int(match[3]),
                          statement_sha256=match[4])
            cause["reason"] = "sqlite_error"
        try:
            code = getattr(current, "sqlite_errorcode", None)
        except Exception:
            code = None
        if match is None and type(code) is int and code >= 0 and result["sqlite_code"] is None:
            result.update(category="sqlite_error", sqlite_code=code & 255,
                          sqlite_extended_code=code)
        elif isinstance(current, RebuildContractError) and result["category"] == "operation_error":
            result["category"] = "contract_error"
        elif isinstance(current, OSError) and result["category"] == "operation_error":
            result["category"] = "io_error"
        current = current.__cause__ or current.__context__
    return result


def validate_execution_binding(value: Any) -> dict[str, Any]:
    """Root-custodied admission for one compatible Python-only repair attempt.

    This is not a replacement request or a self-issued compatibility claim.
    Runtime custody, prepared source and exact saved work are checked by the
    execution owner before using this closed record.
    """
    row = _object(value, ("schema", "job_id", "request_sha256", "attempt_id", "action",
        "original_release_sha", "executor", "compatibility", "checkpoint", "target", "qualification"), "execution binding")
    if row["schema"] != EXECUTION_SCHEMA or row["action"] not in ("resume", "seal"):
        raise RebuildContractError("unsupported repair execution")
    validate_id(row["job_id"])
    validate_id(row["attempt_id"], "execution attempt")
    _hex(row["request_sha256"], _HEX64, "execution request")
    _hex(row["original_release_sha"], _HEX40, "original release")
    executor = _object(row["executor"], ("release_sha", "software_receipt_sha256", "contract_sha256"), "executor")
    _hex(executor["release_sha"], _HEX40, "executor release")
    for name in ("software_receipt_sha256", "contract_sha256"):
        _hex(executor[name], _HEX64, name)
    compatible = _object(row["compatibility"], ("native_sha256", "format_id", "algorithm_id", "projection_digest",
        "filesystem_capability_sha256", "contract_version", "recovery_version"), "execution compatibility")
    for name in ("native_sha256", "projection_digest", "filesystem_capability_sha256"):
        _hex(compatible[name], _HEX64, name)
    for name in ("format_id", "algorithm_id"):
        _hex(compatible[name], _SYMBOL, name)
    for name, expected in (("contract_version", CONTRACT_VERSION), ("recovery_version", RECOVERY_VERSION)):
        if type(compatible[name]) is not int or compatible[name] != expected:
            raise RebuildContractError("execution checkpoint contract differs")
    checkpoint = _object(row["checkpoint"], ("sequence", "state_sha256"), "execution checkpoint")
    _natural(checkpoint["sequence"], "execution checkpoint sequence")
    _hex(checkpoint["state_sha256"], _HEX64, "execution checkpoint digest")
    target = _object(row["target"], ("state_identity", "workspace_identity", "database_identity"), "execution target")
    for identity in target.values():
        if not isinstance(identity, list) or len(identity) != 2:
            raise RebuildContractError("invalid execution target identity")
        for number in identity:
            _natural(number, "execution target identity")
    qualification = _object(row["qualification"], ("release_sha", "evidence_sha256"), "execution qualification")
    if qualification["release_sha"] != executor["release_sha"]:
        raise RebuildContractError("execution qualification names another release")
    _hex(qualification["evidence_sha256"], _HEX64, "execution qualification evidence")
    if len(canonical_json_bytes(row)) > MAX_REQUEST_BYTES:
        raise RebuildContractError("execution envelope too large")
    return copy.deepcopy(dict(row))


def validate_completion_execution(value: Any) -> dict[str, Any]:
    row = _object(value, ("attempt_id", "release_sha", "binding_sha256"), "completion execution")
    validate_id(row["attempt_id"], "publishing attempt")
    _hex(row["release_sha"], _HEX40, "publishing release")
    _hex(row["binding_sha256"], _HEX64, "publishing execution binding")
    return dict(row)


def validate_completion(value: Any) -> dict[str, Any]:
    """A closed build identity, not an independent qualification certificate."""
    fields = (
        "schema", "job_id", "request_sha256", "source_manifest_sha256",
        "source_database_sha256", "source_commit", "target_commit",
        "release_sha", "native_sha256", "format_id", "projection_digest",
        "index_descriptor_sha256", "index_root_digest", "database_relative_path",
    )
    # Exact legacy records remain accepted. The one optional closed extension
    # records the actual publisher without relabelling the original request.
    if isinstance(value, Mapping) and "execution" in value:
        fields += ("execution",)
    row = _object(value, fields, "completion")
    if "execution" in row:
        validate_completion_execution(row["execution"])
    if row["schema"] != COMPLETION_SCHEMA or row["database_relative_path"] != "workspace/workspace.sqlite3":
        raise RebuildContractError("invalid completion schema or artifact path")
    validate_id(row["job_id"])
    for name in ("request_sha256", "source_manifest_sha256", "source_database_sha256",
                 "native_sha256", "projection_digest", "index_descriptor_sha256", "index_root_digest"):
        _hex(row[name], _HEX64, name)
    _hex(row["release_sha"], _HEX40, "completion release")
    _hex(row["format_id"], _SYMBOL, "completion format")
    for name in ("source_commit", "target_commit"):
        if type(row[name]) is not int or row[name] < 0:
            raise RebuildContractError("invalid completion cut")
    if row["target_commit"] != row["source_commit"] + 1:
        raise RebuildContractError("completion introduction cut differs")
    if len(canonical_json_bytes(row)) > MAX_COMPLETION_BYTES:
        raise RebuildContractError("completion envelope too large")
    return dict(row)


def _identity(value: Mapping[str, Any]) -> None:
    validate_id(value["job_id"])
    validate_id(value["attempt_id"], "attempt identity")
    _hex(value["request_sha256"], _HEX64, "request digest")
    if value["action"] not in ACTIONS:
        raise RebuildContractError("invalid rebuild action")


def _checkpoint(value: Any) -> None:
    row = _object(value, ("owner", "sequence", "phase", "completed_units", "completed_bytes", "verified"), "checkpoint")
    if row["owner"] not in ("target", "extraction", "verification"):
        raise RebuildContractError("invalid checkpoint owner")
    if type(row["verified"]) is not bool:
        raise RebuildContractError("invalid checkpoint certainty")
    if row["phase"] not in PHASES:
        raise RebuildContractError("invalid checkpoint phase")
    for name in ("sequence", "completed_units", "completed_bytes"):
        if name == "completed_bytes" and row[name] is None and row["owner"] != "target":
            continue
        _natural(row[name], name)


def _failure(value: Any) -> None:
    if value is None:
        return
    row = _object(value, ("category", "sqlite_code", "sqlite_extended_code",
                          "statement_sha256", "native_action", "causes"), "failure")
    if row["category"] not in ("operation_error", "native_sqlite_error", "sqlite_error",
                                "contract_error", "io_error"):
        raise RebuildContractError("invalid failure category")
    for name in ("sqlite_code", "sqlite_extended_code"):
        if row[name] is not None:
            _natural(row[name], name)
    if row["statement_sha256"] is not None:
        _hex(row["statement_sha256"], _HEX64, "statement identity")
    if row["native_action"] not in (None, "prepare", "reset", "clear_bindings", "bind", "step"):
        raise RebuildContractError("invalid native action")
    if not isinstance(row["causes"], list) or not 1 <= len(row["causes"]) <= 8:
        raise RebuildContractError("invalid failure cause count")
    for cause in row["causes"]:
        cause = _object(cause, ("type", "errno", "reason", "operation", "frames"), "failure cause")
        _hex(cause["type"], _TYPE, "failure type")
        if cause["errno"] is not None:
            _natural(cause["errno"], "failure errno")
        if cause["reason"] not in FAILURE_REASONS or cause["operation"] not in FAILURE_OPERATIONS:
            raise RebuildContractError("invalid typed failure reason")
        if not isinstance(cause["frames"], list) or len(cause["frames"]) > 8:
            raise RebuildContractError("invalid failure frame count")
        for frame in cause["frames"]:
            frame = _object(frame, ("module", "function", "line"), "failure frame")
            _hex(frame["module"], _FRAME_NAME, "frame module")
            _hex(frame["function"], _FRAME_NAME, "frame function")
            if not _owned_frame_module(frame["module"]):
                raise RebuildContractError("failure frame outside owned source")
            _natural(frame["line"], "frame line", positive=True)


def unavailable_measurements() -> dict[str, Any]:
    return {"schema": MEASUREMENT_SCHEMA, "complete": False, "elapsed_ns": None,
        "process_cpu_ns": None, "process_peak_rss_bytes": None, "transactions": {}, "stages": {}, "bulk": None,
        "storage": {"samples": 0, "known_files_bytes": None, "known_files_peak_bytes": None,
            "filesystem_free_bytes": None, "filesystem_min_free_bytes": None}}


BULK_RUN_COUNTERS = (
    "run_bytes_produced", "run_files_produced", "run_bytes_published_new", "run_files_published_new", "run_files_reused",
    "run_auth_bytes", "run_read_bytes", "run_cache_hit_bytes", "run_cache_misses", "run_strict_inspection_bytes",
    "run_resident_bytes", "run_resident_entries",
)
BULK_NATIVE_COUNTERS = (
    "memory_bytes", "cache_limit_bytes", "resident_bytes", "callback_limit_bytes", "packed_target_bytes", "max_batch_bytes",
    "authenticated_bytes", "decoded_bytes", "admitted_records", "emitted_records",
)


def validate_bulk_measurements(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    row = _object(value, ("runs", "native"), "bulk measurements")
    for name, keys in (("runs", BULK_RUN_COUNTERS), ("native", BULK_NATIVE_COUNTERS)):
        if row[name] is None:
            if name == "runs":
                raise RebuildContractError("bulk run measurement is absent")
            continue
        counters = _object(row[name], keys, "bulk " + name)
        for key in keys:
            _natural(counters[key], key)
    return dict(row)


def validate_measurements(value: Any) -> dict[str, Any]:
    """Content-free attempt diagnostics; never evidence of a durable cursor."""
    row = _object(value, ("schema", "complete", "elapsed_ns", "process_cpu_ns", "process_peak_rss_bytes",
        "transactions", "stages", "storage", "bulk"), "measurements")
    if row["schema"] != MEASUREMENT_SCHEMA or type(row["complete"]) is not bool:
        raise RebuildContractError("invalid measurement identity")
    validate_bulk_measurements(row["bulk"])
    for field in ("elapsed_ns", "process_cpu_ns", "process_peak_rss_bytes"):
        if row[field] is not None:
            _natural(row[field], field)
    owners = row["transactions"]
    if not isinstance(owners, dict) or not set(owners).issubset(MEASUREMENT_OWNERS):
        raise RebuildContractError("invalid measurement owners")
    if row["complete"] and (set(owners) != set(MEASUREMENT_OWNERS)
            or row["elapsed_ns"] is None or row["process_cpu_ns"] is None):
        raise RebuildContractError("complete measurement lacks observations")
    counters = ("calls", "committed", "rolled_back", "unknown", "timed_calls", "elapsed_ns", "max_ns",
        "commit_calls", "commit_timed_calls", "commit_elapsed_ns", "commit_max_ns")
    for owner, raw in owners.items():
        measured = _object(raw, (*counters, "first_observed_checkpoint", "last_observed_checkpoint"), "transaction measurement")
        for field in counters:
            _natural(measured[field], field)
        # An active call can lack an outcome; unknown is explicit, never rollback.
        if (sum(measured[field] for field in ("committed", "rolled_back", "unknown")) > measured["calls"]
                or measured["timed_calls"] > measured["calls"]
                or measured["commit_timed_calls"] > measured["commit_calls"]
                or measured["commit_calls"] > measured["calls"]
                or measured["max_ns"] > measured["elapsed_ns"]
                or measured["commit_max_ns"] > measured["commit_elapsed_ns"]):
            raise RebuildContractError("invalid transaction measurement counts")
        if row["complete"] and (measured["unknown"]
                or measured["timed_calls"] != measured["committed"] + measured["rolled_back"]
                or measured["commit_timed_calls"] != measured["committed"]):
            raise RebuildContractError("complete measurement lacks finished transaction timing")
        for field in ("first_observed_checkpoint", "last_observed_checkpoint"):
            if measured[field] is not None:
                endpoint = _object(measured[field], ("checkpoint", "unit"), "measurement checkpoint")
                _checkpoint(endpoint["checkpoint"])
                if endpoint["checkpoint"]["owner"] != owner or endpoint["unit"] not in WORK_UNITS:
                    raise RebuildContractError("measurement checkpoint owner differs")
    stages = row["stages"]
    if not isinstance(stages, dict) or not set(stages).issubset(STAGES):
        raise RebuildContractError("invalid measured stages")
    for measured in stages.values():
        measured = _object(measured, ("calls", "timed_calls", "elapsed_ns", "max_ns", "wall_ns", "entries", "first_work", "last_work"), "stage measurement")
        for field in ("calls", "timed_calls", "elapsed_ns", "max_ns", "wall_ns", "entries"):
            _natural(measured[field], field)
        if measured["timed_calls"] > measured["calls"] or measured["max_ns"] > measured["elapsed_ns"]:
            raise RebuildContractError("invalid stage measurement counts")
        for field in ("first_work", "last_work"):
            if measured[field] is not None:
                work = _object(measured[field], ("unit", "completed_units", "total_units"), "measured work")
                if work["unit"] not in WORK_UNITS:
                    raise RebuildContractError("invalid measured work unit")
                _natural(work["completed_units"], "completed units")
                if work["total_units"] is not None:
                    _natural(work["total_units"], "total units")
                    if work["completed_units"] > work["total_units"]:
                        raise RebuildContractError("measured work exceeds known total")
    storage = _object(row["storage"], ("samples", "known_files_bytes", "known_files_peak_bytes",
        "filesystem_free_bytes", "filesystem_min_free_bytes"), "measurement storage")
    _natural(storage["samples"], "storage samples")
    for field in storage:
        if field != "samples" and storage[field] is not None:
            _natural(storage[field], field)
    if row["complete"] and (not storage["samples"] or any(value is None for value in storage.values())):
        raise RebuildContractError("complete measurement lacks storage sample")
    if (storage["known_files_bytes"] is not None and (storage["known_files_peak_bytes"] is None
            or storage["known_files_peak_bytes"] < storage["known_files_bytes"])):
        raise RebuildContractError("invalid sampled file peak")
    if (storage["filesystem_free_bytes"] is not None and (storage["filesystem_min_free_bytes"] is None
            or storage["filesystem_min_free_bytes"] > storage["filesystem_free_bytes"])):
        raise RebuildContractError("invalid sampled filesystem minimum")
    return dict(row)


def construction_checkpoint_phase(phase: str) -> str:
    if phase not in CONSTRUCTION_PHASES:
        raise RebuildContractError("invalid construction phase")
    return "temporal_build" if phase in ("candidate_resolution", "temporal_pages") else "ordinary_build"


def validate_construction(value: Any) -> dict[str, Any] | None:
    """Closed committed assembly context; absent cursors stay unknown."""
    if value is None:
        return None
    optional = tuple(name for name in ("input_rows", "joined_lifetimes", "selection", "temporal")
                     if isinstance(value, Mapping) and name in value)
    row = _object(value, (
        "phase", "ordinary_role", "fields_completed", "fields_total", "current_field",
        "merge_pass", "completed_groups", "groups_total", "temporal_height",
        "history_cut", "history_horizon",
    ) + optional, "construction")
    if row["phase"] not in CONSTRUCTION_PHASES:
        raise RebuildContractError("invalid construction phase")
    if row["ordinary_role"] is not None and (
            row["ordinary_role"] not in CONSTRUCTION_ORDINARY_ROLES or row["phase"] != "ordinary_pages"):
        raise RebuildContractError("invalid construction ordinary role")
    if row["current_field"] is not None and (
            row["current_field"] not in CONSTRUCTION_FIELDS or row["phase"] != "fields"):
        raise RebuildContractError("invalid construction field")
    for name in ("fields_completed", "fields_total"):
        _natural(row[name], name)
    if row["fields_completed"] > row["fields_total"]:
        raise RebuildContractError("completed fields exceed owned total")
    merge = (row["merge_pass"], row["completed_groups"], row["groups_total"])
    if any(item is not None for item in merge):
        for name in ("merge_pass", "completed_groups", "groups_total"):
            _natural(row[name], name, positive=name == "groups_total")
        if row["completed_groups"] > row["groups_total"]:
            raise RebuildContractError("completed merge pairs exceed pass total")
    for name in ("temporal_height", "history_cut", "history_horizon"):
        if row[name] is not None:
            _natural(row[name], name)
    if row["temporal_height"] is not None and row["phase"] != "temporal_pages":
        raise RebuildContractError("temporal height outside temporal construction")
    if row["history_horizon"] is not None and row["phase"] not in (
            "selection_lifetimes", "temporal_union", "temporal_pages"):
        raise RebuildContractError("historical horizon outside history construction")
    if row["history_cut"] is not None and (row["history_horizon"] is None
            or row["history_cut"] > row["history_horizon"]):
        raise RebuildContractError("historical cursor exceeds known horizon")
    inputs = row.get("input_rows")
    if inputs is not None:
        inputs = _object(inputs, ("completed", "total"), "construction input rows")
        if row["phase"] not in ("facts", "selection_lifetimes"):
            raise RebuildContractError("input position outside joined construction")
        _natural(inputs["completed"], "completed input rows")
        if inputs["total"] is not None:
            _natural(inputs["total"], "total input rows")
            if inputs["completed"] > inputs["total"]:
                raise RebuildContractError("input position exceeds known stream")
    if row.get("joined_lifetimes") is not None:
        if row["phase"] != "facts":
            raise RebuildContractError("lifetime joins outside fact construction")
        _natural(row["joined_lifetimes"], "joined lifetimes")
    selection = row.get("selection")
    if selection is not None:
        selection = _object(selection, ("phase", "sources_resolved", "memberships_processed",
            "old_memberships_remaining", "new_memberships", "catalog_finished"), "selection context")
        if row["phase"] != "selection_lifetimes" or selection["phase"] not in ("Input", "Resolve", "Finalize", "Done"):
            raise RebuildContractError("selection context phase differs")
        for name in ("sources_resolved", "memberships_processed", "old_memberships_remaining", "new_memberships"):
            _natural(selection[name], name)
        if type(selection["catalog_finished"]) is not bool:
            raise RebuildContractError("selection catalog state differs")
    temporal = row.get("temporal")
    if temporal is not None:
        temporal = _object(temporal, ("phase", "rows_processed", "sealing", "event_input_exhausted",
            "closing", "window", "repair_epochs_checked", "expanded_epochs"), "temporal context")
        if row["phase"] != "temporal_pages" or temporal["phase"] not in TEMPORAL_PHASES:
            raise RebuildContractError("temporal context phase differs")
        _natural(temporal["rows_processed"], "processed physical rows")
        for name in ("repair_epochs_checked", "expanded_epochs"):
            if temporal[name] is not None:
                _natural(temporal[name], name)
        if any(type(temporal[name]) is not bool for name in ("sealing", "event_input_exhausted")):
            raise RebuildContractError("temporal context boundary differs")
        for name, keys in (("closing", ("physical_rows", "live_rows")), ("window", ("live_rows",))):
            if temporal[name] is not None:
                extent = _object(temporal[name], keys, "temporal " + name)
                for key in keys:
                    _natural(extent[key], key)
    return copy.deepcopy(dict(row))


def validate_cleanup(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    row = _object(value, ("completed_tables", "total_tables"), "cleanup")
    _natural(row["completed_tables"], "completed cleanup tables")
    _natural(row["total_tables"], "cleanup table total", positive=True)
    if row["completed_tables"] > row["total_tables"]:
        raise RebuildContractError("cleanup table position exceeds total")
    return dict(row)


# These are component-local extents, not an overall job denominator. Their
# names are also the only scalar fields projected from private verifier state.
QUALIFICATION_NUMBERS = {
    "derive": ("sources", "relation_sources_complete", "relation_fact_visits", "relation_fact_visits_upper_bound",
        "selections", "selections_complete", "spans", "spans_complete", "span_rows", "span_rows_total", "span_rows_upper_bound",
        "expected_normalized_rows", "expected_normalized_intervals"),
    "timeline": ("sources", "timeline_terms", "timeline_targets", "actual_raw_intervals", "actual_normalized_rows",
        "actual_normalized_intervals", "expected_normalized_intervals", "compared_intervals", "endpoint_sources_complete"),
    "graph": ("objects_discovered", "objects_checked", "discovered_pending", "map_rows_checked", "map_rows_total",
        "temporal_pages_checked", "temporal_pages_total", "domains_checked", "domains_total", "heads_checked", "heads_total",
        "events_checked", "events_total", "root_records_checked", "root_records_total", "targets_checked", "targets_total",
        "edges_checked", "incoming_edges", "coverage_epochs_checked"),
    "preservation": ("tables_complete", "tables_total", "source_rows", "target_rows", "cells", "bytes", "foreign_keys"),
    "cas": ("expected_files", "expected_bytes", "observed_files", "hashed_files", "hashed_bytes", "directories",
        "directories_done", "closure_checked", "closure_objects_total", "inventory_records_consumed", "inventory_records_total",
        "directives_consumed", "directives_total", "current_directive_digests_consumed", "current_directive_digests_total",
        "fence_offset", "fence_observed_bytes_total"),
}
POSTING_GRAPH_PHASES = ("posting_roots", "posting_history", "effective_current")


QUALIFICATION_PHASES = {
    "derive": ("derive_relation", "derive_selections", "derive_spans", "normalize_expected", "observe", "semantic_complete"),
    "timeline": ("terms", "targets", "fragments", "normalize", "compare", "endpoint", "done"),
    "graph": ("roots", "walk", *POSTING_GRAPH_PHASES, "domains", "heads", "events", "root_intervals", "coverage", "targets",
              "inventory:pages", "inventory:blobs", "inventory:blob_refs", "complete"),
    "preservation": ("source", "target", "done"),
    "cas": ("directives", "expectations", "fence", "inventory", "hash", "closure", "complete"),
}
_QUALIFICATION_ADVANCEMENT = {
    "derive": ("relation_sources_complete", "relation_fact_visits", "selections_complete", "spans_complete",
               "span_rows", "expected_normalized_rows", "expected_normalized_intervals"),
    "timeline": ("timeline_terms", "timeline_targets", "actual_raw_intervals", "actual_normalized_rows",
                 "actual_normalized_intervals", "compared_intervals", "endpoint_sources_complete"),
    "graph": ("objects_checked", "map_rows_checked", "temporal_pages_checked", "domains_checked", "heads_checked",
              "events_checked", "root_records_checked", "targets_checked", "edges_checked", "coverage_epochs_checked"),
    "preservation": ("tables_complete", "source_rows", "target_rows", "cells", "bytes", "foreign_keys"),
    "cas": ("observed_files", "hashed_files", "hashed_bytes", "directories_done", "closure_checked",
            "inventory_records_consumed", "directives_consumed", "current_directive_digests_consumed", "fence_offset"),
}


def validate_qualification(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    component = value.get("component") if isinstance(value, Mapping) else None
    if component not in QUALIFICATION_NUMBERS:
        raise RebuildContractError("invalid qualification component")
    extra = ("last_object", "coverage") if component == "graph" else ("cell",) if component == "preservation" else ()
    width = ("max_source_key_bytes",) if component == "derive" and "max_source_key_bytes" in value else ()
    posting = ("posting_rows_checked", "posting_rows_total") if component == "graph" and value.get("phase") in POSTING_GRAPH_PHASES else ()
    row = _object(value, ("component", "phase") + QUALIFICATION_NUMBERS[component] + extra + width + posting, "qualification context")
    if row["phase"] is not None and row["phase"] not in QUALIFICATION_PHASES[component]:
        raise RebuildContractError("invalid qualification component phase")
    for key in QUALIFICATION_NUMBERS[component] + width + posting:
        if row[key] is not None:
            _natural(row[key], key)
    pairs = {
        "derive": (("relation_sources_complete", "sources"), ("relation_fact_visits", "relation_fact_visits_upper_bound"),
            ("selections_complete", "selections"), ("spans_complete", "spans"), ("span_rows", "span_rows_upper_bound"),
            ("span_rows", "span_rows_total"), ("span_rows_total", "span_rows_upper_bound"),
            ("expected_normalized_rows", "span_rows"), ("expected_normalized_intervals", "expected_normalized_rows")),
        "timeline": (("actual_normalized_rows", "actual_raw_intervals"),
            ("actual_normalized_intervals", "actual_normalized_rows"), ("compared_intervals", "expected_normalized_intervals"),
            ("endpoint_sources_complete", "sources")),
        "graph": (("objects_checked", "objects_discovered"), ("map_rows_checked", "map_rows_total"),
            ("temporal_pages_checked", "temporal_pages_total"), ("domains_checked", "domains_total"),
            ("heads_checked", "heads_total"), ("events_checked", "events_total"),
            ("root_records_checked", "root_records_total"), ("targets_checked", "targets_total"),
            ("edges_checked", "incoming_edges")),
        "preservation": (("tables_complete", "tables_total"),),
        "cas": (("hashed_files", "expected_files"), ("hashed_bytes", "expected_bytes"),
            ("directories_done", "directories"), ("closure_checked", "closure_objects_total"),
            ("inventory_records_consumed", "inventory_records_total"), ("directives_consumed", "directives_total"),
            ("current_directive_digests_consumed", "current_directive_digests_total"), ("fence_offset", "fence_observed_bytes_total")),
    }[component]
    if posting:
        pairs += (posting,)
        if any(row[key] is None for key in posting):
            raise RebuildContractError("posting graph phase requires its authenticated local extent")
    if any(row[done] is not None and row[total] is not None and row[done] > row[total] for done, total in pairs):
        raise RebuildContractError("qualification work exceeds its local extent")
    if component == "graph" and row["objects_discovered"] is not None and row["objects_checked"] is not None:
        if row["discovered_pending"] != row["objects_discovered"] - row["objects_checked"]:
            raise RebuildContractError("discovered graph frontier differs")
    local = row.get("last_object") if component == "graph" else row.get("cell")
    if local is not None:
        fields = ("kind", "checked_rows", "total_rows", "body_bytes") if component == "graph" else (
            "column_index", "byte_offset", "cell_bytes", "fk_index")
        local = _object(local, fields, "qualification local extent")
        for key in fields:
            if key == "kind":
                if local[key] not in ("map_page", "temporal_page", "blob"):
                    raise RebuildContractError("invalid graph object kind")
            elif local[key] is not None:
                _natural(local[key], key)
        position, extent = ("checked_rows", "total_rows") if component == "graph" else ("byte_offset", "cell_bytes")
        if local[position] is not None and local[extent] is not None and local[position] > local[extent]:
            raise RebuildContractError("qualification local position exceeds extent")
        if component == "graph" and row["phase"] != "walk":
            raise RebuildContractError("graph object extent outside traversal")
    coverage = row.get("coverage")
    if coverage is not None:
        coverage = _object(coverage, ("start_cut", "checked_until_cut", "end_cut"), "coverage local extent")
        for key in coverage:
            _natural(coverage[key], key)
        if row["phase"] != "coverage" or not coverage["start_cut"] <= coverage["checked_until_cut"] <= coverage["end_cut"]:
            raise RebuildContractError("coverage position outside its edge lifetime")
    # Deep copy the small closed projection; caller mutation cannot relabel a
    # previously observed committed checkpoint.
    return {**row, **({extra[0]: dict(local) if local is not None else None} if extra else {}),
            **({"coverage": dict(coverage) if coverage is not None else None} if component == "graph" else {})}


def project_qualification(component: str, value: Mapping[str, Any]) -> dict[str, Any] | None:
    """No queries or private identities: project facts already in owner status."""
    if component not in QUALIFICATION_NUMBERS:
        return None
    phase = value.get("phase")
    if component == "timeline":
        phase = value.get("timeline_phase")
    if component == "graph" and phase == "inventory":
        phase += ":" + value["table"]
    row = {"component": component, "phase": phase,
           **{name: value.get(name) for name in QUALIFICATION_NUMBERS[component]}}
    if component == "derive":
        # Input has closed before derive: this is the earned whole-source
        # maximum. Legacy checkpoints without the intake metric stay unknown;
        # historical projections which omit it remain readable.
        row["max_source_key_bytes"] = value.get("max_source_key_bytes")
    if component == "derive" and phase not in ("derive_spans", "normalize_expected", "observe", "semantic_complete"):
        # Span inventory and its bound are still being discovered during the
        # selection pass. Neither is a final extent before that pass closes.
        row["spans"] = row["span_rows_total"] = row["span_rows_upper_bound"] = None
    if component == "graph":
        if phase in POSTING_GRAPH_PHASES:
            row.update(posting_rows_checked=value.get("posting_rows_checked"), posting_rows_total=value.get("posting_rows_total"))
        row["objects_discovered"] = value.get("objects")
        discovered, checked = row["objects_discovered"], row["objects_checked"]
        row["discovered_pending"] = discovered - checked if type(discovered) is int and type(checked) is int else None
        totals = value.get("domain_totals") or {}
        row.update(heads_total=totals.get("heads"), events_total=totals.get("events"),
                   root_records_total=totals.get("temporal_roots"), targets_total=totals.get("targets"),
                   last_object=value.get("last_object") if phase == "walk" else None, coverage=None)
        edge = (value.get("coverage") or {}).get("edge")
        if phase == "coverage" and edge is not None:
            row["coverage"] = {"start_cut": edge["born"], "checked_until_cut": edge["at"],
                               "end_cut": min(edge["end"], value["temporal"]["latest_cut"] + 1)}
        if phase in (None, "roots"):
            for name in ("map_rows_total", "temporal_pages_total", "domains_total"):
                row[name] = None  # Roots have not established these extents yet.
    elif component == "preservation":
        cursor = value.get("cursor") or {}
        row["cell"] = {name: cursor.get(name) for name in ("column_index", "byte_offset", "cell_bytes", "fk_index")} \
            if cursor.get("active_rowid") is not None else None
    elif component == "cas":
        # Expectations/directories are still being discovered in these phases.
        if phase in (None, "directives", "expectations"):
            row["expected_files"] = row["expected_bytes"] = None
        if phase not in ("hash", "closure", "complete"):
            row["closure_objects_total"] = None
    return validate_qualification(row)


def qualification_advanced(before: Any, after: Any) -> bool:
    """Only completed work/phase transitions, never discovered occupancy."""
    if before is None or after is None:
        return False
    if (before["component"], before["phase"]) != (after["component"], after["phase"]):
        return True
    component = after["component"]
    if any(type(before[name]) is int and type(after[name]) is int and after[name] > before[name]
           for name in _QUALIFICATION_ADVANCEMENT[component]):
        return True
    if component == "graph" and after["phase"] in POSTING_GRAPH_PHASES:
        return after["posting_rows_checked"] > before["posting_rows_checked"]
    if component == "graph" and type(after["objects_checked"]) is int and after["objects_checked"] == before["objects_checked"]:
        prior, current = before["last_object"], after["last_object"]
        return (prior is not None and current is not None and type(prior["checked_rows"]) is int
                and type(current["checked_rows"]) is int and current["checked_rows"] > prior["checked_rows"])
    return False


def validate_progress(value: Any) -> dict[str, Any]:
    row = _object(value, (
        "schema", "job_id", "attempt_id", "request_sha256", "action", "status",
        "phase", "stage", "observation_sequence", "observed_unix_ns", "meaningful_unix_ns",
        "checkpoint", "work", "construction", "recovery", "diagnostics_complete", "failure", "measurements",
    ) + tuple(name for name in ("cleanup", "qualification") if isinstance(value, Mapping) and name in value), "progress")
    if row["schema"] != PROGRESS_SCHEMA or row["status"] not in STATUSES or row["phase"] not in PHASES:
        raise RebuildContractError("invalid progress state")
    if row["stage"] not in STAGES:
        raise RebuildContractError("invalid progress stage")
    _identity(row)
    _checkpoint(row["checkpoint"])
    qualification = validate_qualification(row.get("qualification"))
    if qualification is not None and (row["phase"] != "qualification" or row["checkpoint"]["phase"] != "qualification"
            or row["checkpoint"]["owner"] != "verification" or not row["checkpoint"]["verified"]):
        raise RebuildContractError("qualification context lacks matching verifier checkpoint")
    cleanup = validate_cleanup(row.get("cleanup"))
    if cleanup is not None and (row["phase"] != "closure" or row["checkpoint"]["phase"] != "closure"
            or row["checkpoint"]["owner"] != "target" or not row["checkpoint"]["verified"]):
        raise RebuildContractError("cleanup context lacks matching target checkpoint")
    construction = validate_construction(row["construction"])
    if construction is not None:
        expected_phase = construction_checkpoint_phase(construction["phase"])
        if (row["phase"] != expected_phase or row["checkpoint"]["phase"] != expected_phase
                or row["checkpoint"]["owner"] != "target" or not row["checkpoint"]["verified"]):
            raise RebuildContractError("construction context lacks matching target checkpoint")
    for name in ("observation_sequence", "observed_unix_ns", "meaningful_unix_ns"):
        _natural(row[name], name)
    work = _object(row["work"], ("unit", "completed_units", "total_units", "pending_units",
                                  "read_bytes", "written_bytes"), "work")
    if work["unit"] not in WORK_UNITS:
        raise RebuildContractError("invalid work unit")
    for name in work:
        if name == "unit":
            continue
        if work[name] is None and name in ("total_units", "pending_units", "read_bytes", "written_bytes"):
            continue
        _natural(work[name], name)
    if work["total_units"] is not None and work["completed_units"] > work["total_units"]:
        raise RebuildContractError("completed work exceeds known total")
    recovery = _object(row["recovery"], ("replay_units", "unit_target_ms", "stop_timeout_seconds"), "recovery")
    for name in recovery:
        if name == "replay_units" and recovery[name] is None:
            continue
        _natural(recovery[name], name)
    if type(row["diagnostics_complete"]) is not bool:
        raise RebuildContractError("invalid diagnostic completeness")
    _failure(row["failure"])
    validate_measurements(row["measurements"])
    if (row["status"] == "failed") != (row["failure"] is not None):
        raise RebuildContractError("failure does not match progress status")
    if len(canonical_json_bytes(row)) > MAX_PROGRESS_BYTES:
        raise RebuildContractError("progress envelope too large")
    return dict(row)


def validate_result(value: Any) -> dict[str, Any]:
    row = _object(value, (
        "schema", "job_id", "attempt_id", "request_sha256", "action", "status",
        "checkpoint", "built", "sealed", "qualified", "completion_sha256", "qualification_sha256",
        "diagnostics_complete", "failure", "measurements",
    ), "result")
    if row["schema"] != RESULT_SCHEMA or row["status"] not in ("complete", "stopped", "failed"):
        raise RebuildContractError("invalid result status")
    _identity(row)
    _checkpoint(row["checkpoint"])
    for name in ("built", "sealed", "qualified", "diagnostics_complete"):
        if type(row[name]) is not bool:
            raise RebuildContractError("invalid result flag")
    if row["sealed"] and not row["built"] or row["qualified"] and not row["sealed"]:
        raise RebuildContractError("invalid result closure")
    if row["completion_sha256"] is not None:
        _hex(row["completion_sha256"], _HEX64, "completion digest")
    if row["built"] != (row["completion_sha256"] is not None):
        raise RebuildContractError("built result lacks completion binding")
    if row["qualification_sha256"] is not None:
        _hex(row["qualification_sha256"], _HEX64, "qualification digest")
    if row["qualified"] != (row["qualification_sha256"] is not None):
        raise RebuildContractError("qualified result lacks independent closure binding")
    _failure(row["failure"])
    validate_measurements(row["measurements"])
    if (row["status"] == "failed") != (row["failure"] is not None):
        raise RebuildContractError("failure does not match result status")
    if row["status"] == "complete":
        if not row["checkpoint"]["verified"]:
            raise RebuildContractError("completion lacks verified durable state")
        required = {"build": "built", "resume": "built", "seal": "sealed", "qualify": "qualified"}
        if not row[required[row["action"]]]:
            raise RebuildContractError("action complete without its closure")
    if len(canonical_json_bytes(row)) > MAX_RESULT_BYTES:
        raise RebuildContractError("result envelope too large")
    return dict(row)


# Evaluation is not a new build request. Its immutable control record binds a
# later reader to the original completed artifact without rewriting provenance.
EVALUATION_BINDING_SCHEMA = "research_core.retained_rebuild_evaluation.v1"
EVALUATION_GRAPH_BINDING_SCHEMA = "research_core.retained_rebuild_evaluation.v2"
EVALUATION_PROGRESS_SCHEMA = "research_core.retained_rebuild_evaluation_progress.v1"
EVALUATION_RESULT_SCHEMA = "research_core.retained_rebuild_evaluation_result.v1"
EVALUATION_ACTIONS = ("evaluation-qualify", "evaluation-inspect", "evaluation-fixture-oracle")
MAX_EVALUATION_BYTES = 128 * 1024


def validate_evaluation_binding(value: Any) -> dict[str, Any]:
    fixture = ("fixture_oracle_sha256",) if isinstance(value, dict) and value.get("action") == "evaluation-fixture-oracle" else ()
    graph = ("graph_reader",) if isinstance(value, dict) and value.get("schema") == EVALUATION_GRAPH_BINDING_SCHEMA else ()
    row = _object(value, ("schema", "evaluation_id", "action", "job_id", "request_sha256",
        "completion_sha256", "index_descriptor_sha256", "native_sha256", "format_id",
        "target_root_identity", "target_file_identity", "evaluator_release_sha",
        "evaluator_contract_sha256", "filesystem_capability_sha256") + fixture + graph, "evaluation binding")
    if (row["schema"] not in (EVALUATION_BINDING_SCHEMA, EVALUATION_GRAPH_BINDING_SCHEMA)
            or row["action"] not in EVALUATION_ACTIONS or graph and row["action"] != "evaluation-qualify"):
        raise RebuildContractError("unsupported evaluation binding")
    if graph:
        reader = _object(row["graph_reader"], ("release_sha", "native_sha256", "software_receipt_sha256",
                                             "qualification_sha256"), "evaluation graph reader")
        _hex(reader["release_sha"], _HEX40, "graph reader release")
        for name in ("native_sha256", "software_receipt_sha256", "qualification_sha256"):
            _hex(reader[name], _HEX64, "graph reader " + name)
    for name in ("evaluation_id", "job_id"):
        validate_id(row[name], name)
    for name in ("request_sha256", "completion_sha256", "index_descriptor_sha256", "native_sha256",
                 "evaluator_contract_sha256", "filesystem_capability_sha256"):
        _hex(row[name], _HEX64, name)
    if fixture:
        _hex(row["fixture_oracle_sha256"], _HEX64, "fixture oracle")
    _hex(row["evaluator_release_sha"], _HEX40, "evaluator release")
    _hex(row["format_id"], _SYMBOL, "native format")
    for name, length in (("target_root_identity", 2), ("target_file_identity", 7)):
        parts = row[name]
        # OS identities include unsigned inode values; these are not SQLite
        # counters or scientific integers and must not be narrowed to int64.
        if (type(parts) is not list or len(parts) != length
                or any(type(item) is not int or item < 0 for item in parts)):
            raise RebuildContractError("invalid evaluation filesystem identity")
    device, inode, mode, links, size, _mtime, _ctime = row["target_file_identity"]
    if mode & 0o170000 != 0o100000 or mode & 0o222 or links != 1 or size <= 0:
        raise RebuildContractError("evaluation target is not a sealed independent file")
    raw = canonical_json_bytes(row)
    if len(raw) > MAX_REQUEST_BYTES:
        raise RebuildContractError("evaluation binding envelope too large")
    return dict(loads_strict_json_object(raw))


def evaluation_binding_digest(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(validate_evaluation_binding(value))).hexdigest()


def _evaluation_readback(value: Any, *, result: bool) -> dict[str, Any]:
    fixture = ("fixture_oracle_complete", "fixture_oracle") if isinstance(value, dict) and value.get("action") == "evaluation-fixture-oracle" else ()
    boundary = ("stop_before", "stop_before_reached") if isinstance(value, dict) and "stop_before" in value else ()
    row = _object(value, ("schema", "job_id", "request_sha256", "evaluation_id",
        "evaluation_binding_sha256", "evaluator_release_sha", "attempt_id", "action", "status",
        "completion_sha256", "qualification_complete", "inspection_complete", "stage",
        "diagnostics_complete", "failure", "core") + fixture + boundary, "evaluation readback")
    expected = EVALUATION_RESULT_SCHEMA if result else EVALUATION_PROGRESS_SCHEMA
    if row["schema"] != expected or row["action"] not in EVALUATION_ACTIONS:
        raise RebuildContractError("unsupported evaluation readback")
    for name in ("job_id", "evaluation_id", "attempt_id"):
        validate_id(row[name], name)
    for name in ("request_sha256", "evaluation_binding_sha256", "completion_sha256"):
        _hex(row[name], _HEX64, name)
    _hex(row["evaluator_release_sha"], _HEX40, "evaluator release")
    statuses = ("complete", "stopped", "failed") if result else STATUSES
    if row["status"] not in statuses:
        raise RebuildContractError("invalid evaluation status")
    for name in ("qualification_complete", "inspection_complete", "diagnostics_complete"):
        if type(row[name]) is not bool:
            raise RebuildContractError("invalid evaluation outcome")
    _failure(row["failure"])
    if (row["status"] == "failed") != (row["failure"] is not None):
        raise RebuildContractError("evaluation failure differs from status")
    if boundary:
        if (row["action"] != "evaluation-qualify" or row["stop_before"] != "derive_spans"
                or type(row["stop_before_reached"]) is not bool
                or row["stop_before_reached"] and row["status"] not in ("stopping", "stopped")):
            raise RebuildContractError("evaluation invocation boundary differs from its stopped outcome")
    if row["action"] == "evaluation-qualify":
        core = validate_result(row["core"]) if result else validate_progress(row["core"])
        if (any(core[name] != row[name] for name in ("job_id", "request_sha256", "attempt_id", "status", "failure"))
                or core["action"] != "qualify" or row["inspection_complete"]
                or row["stage"] not in STAGES
                or row["qualification_complete"] != bool(result and core["qualified"] and row["status"] == "complete")
                or result and core["completion_sha256"] != row["completion_sha256"]
                or row["diagnostics_complete"] and not core["diagnostics_complete"]):
            raise RebuildContractError("evaluation qualification differs from actual Core result")
        if boundary and row["stop_before_reached"] and (row["stage"] != "verify_derive"
                or core.get("qualified", False) or core["checkpoint"]["owner"] != "verification"
                or not core["checkpoint"]["verified"] or core["checkpoint"]["phase"] != "qualification"):
            raise RebuildContractError("evaluation boundary lacks its committed derivation checkpoint")
        if boundary and row["stop_before_reached"] and not result:
            context = core.get("qualification") or {}
            if (context.get("component") != "derive" or context.get("phase") != "derive_spans"
                    or context.get("span_rows") != 0 or context.get("span_rows_total") is None):
                raise RebuildContractError("evaluation boundary differs from committed derivation context")
    elif fixture:
        if (row["core"] is not None or row["qualification_complete"] or row["inspection_complete"]
                or type(row["fixture_oracle_complete"]) is not bool
                or row["fixture_oracle_complete"] != bool(result and row["status"] == "complete")
                or row["stage"] not in ("admission", "open_workspace", "tool_oracle", "complete")
                or row["status"] == "complete" and row["stage"] != "complete"):
            raise RebuildContractError("fixture oracle claims another evaluation outcome")
        progress = row["fixture_oracle"]
        if progress is None:
            if row["status"] == "complete" or row["stage"] != "admission":
                raise RebuildContractError("fixture oracle progress is absent")
        else:
            progress = _object(progress, ("oracle_sha256", "pages", "streams", "retained_reads",
                "elapsed_seconds", "observed_unix_ns", "meaningful_unix_ns"), "fixture oracle progress")
            _hex(progress["oracle_sha256"], _HEX64, "fixture oracle")
            for name, upper in (("pages", "limit"), ("streams", "total"), ("retained_reads", "total")):
                counter = _object(progress[name], ("completed", upper), "fixture oracle counter")
                if (type(counter["completed"]) is not int or type(counter[upper]) is not int
                        or not 0 <= counter["completed"] <= counter[upper] < 2**53 or counter[upper] == 0
                        or row["status"] == "complete" and upper == "total" and counter["completed"] != counter[upper]):
                    raise RebuildContractError("fixture oracle counter differs from its finite bound")
            elapsed = progress["elapsed_seconds"]
            if elapsed is not None and (type(elapsed) not in (int, float) or not math.isfinite(elapsed) or not 0 <= elapsed < 2**53):
                raise RebuildContractError("invalid fixture oracle elapsed time")
            for name in ("observed_unix_ns", "meaningful_unix_ns"):
                stamp = progress[name]
                if stamp is not None and (type(stamp) is not int or not 0 <= stamp < 2**63):
                    raise RebuildContractError("invalid fixture oracle observation time")
    elif (row["core"] is not None or row["qualification_complete"]
            or row["stage"] not in ("admission", "open_workspace", "read_metadata", "complete")
            or row["inspection_complete"] != bool(result and row["status"] == "complete")
            or row["status"] == "complete" and row["stage"] != "complete"):
        raise RebuildContractError("evaluation inspection claims unsupported coverage")
    if len(canonical_json_bytes(row)) > MAX_EVALUATION_BYTES:
        raise RebuildContractError("evaluation readback envelope too large")
    return dict(row)


def validate_evaluation_progress(value: Any) -> dict[str, Any]:
    return _evaluation_readback(value, result=False)


def validate_evaluation_result(value: Any) -> dict[str, Any]:
    return _evaluation_readback(value, result=True)
