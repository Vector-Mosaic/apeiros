"""Semantic validation for the RH remote qualification contract.

This module is deliberately standard-library only and read-only.  It validates
that an execution receipt is bound to the canonical finite verification
commands and environment.  It neither executes commands nor grants mathematical
proof authority.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from .validator import Finding, ValidationResult


PROFILE_SCHEMA_VERSION = 1
PROFILE_KIND = "rh_remote_execution_qualification_profile"
PROFILE_ID = "rh.remote_execution.qualification.v1"
RECEIPT_SCHEMA_VERSION = 1
RECEIPT_KIND = "rh_remote_execution_qualification_receipt"
RECEIPT_PURPOSE = "qualification"

GIT_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
JOB_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,127}$")
ATTEMPT_ID_RE = re.compile(r"^rca-[0-9a-f]{20}$")
PYTHON_312_RE = re.compile(r"^3\.12\.[0-9]+$")

PROFILE_TOP_LEVEL_KEYS = {
    "schema_version",
    "kind",
    "profile_id",
    "receipt_schema",
    "authority",
    "source_binding",
    "environment",
    "host_resources",
    "execution",
    "telemetry",
    "artifacts",
    "operational_evidence",
    "outcomes",
    "semantic_comparison",
    "state_integrity",
    "proof_boundary",
}
RECEIPT_TOP_LEVEL_KEYS = {
    "schema_version",
    "kind",
    "profile_id",
    "job_id",
    "attempt_id",
    "qualification_replica",
    "attempt",
    "retry_of",
    "purpose",
    "outcome",
    "source_binding",
    "environment",
    "host",
    "operational_evidence",
    "execution",
    "steps",
    "semantic_comparison",
    "state_integrity",
    "failure",
    "proof_boundary",
}

EXPECTED_RECEIPT_SCHEMA = (
    "systems/mathematical_research/contracts/schemas/"
    "rh_remote_execution_qualification_receipt.schema.json"
)
EXPECTED_AUTHORITY = {
    "mathematical_truth_owner": "mathematical_research",
    "execution_lifecycle_owner": "workstation_control",
    "provider_lifecycle_is_out_of_scope": True,
    "proof_state_write_policy": "forbidden",
    "receipt_role": "aggregate_qualification_over_workstation_attempt_evidence",
}
EXPECTED_HASH_BINDINGS = (
    "source_tree",
    "qualification_profile",
    "receipt_schema",
    "verification_manifest",
    "requirements_lock",
    "verification_runner",
    "exact_runner",
    "numerical_runner",
    "output_discipline_runner",
)
EXPECTED_SOURCE_BINDING = {
    "commit_algorithm": "git_sha1",
    "hash_algorithm": "sha256",
    "require_pushed_commit": True,
    "require_exact_pushed_commit_archive": True,
    "require_source_manifest_verification_before": True,
    "require_source_manifest_verification_after": True,
    "required_hash_bindings": list(EXPECTED_HASH_BINDINGS),
}
EXPECTED_PACKAGES = {
    "attrs": "25.4.0",
    "jsonschema": "4.26.0",
    "jsonschema-specifications": "2025.9.1",
    "mpmath": "1.3.0",
    "numpy": "2.2.6",
    "python-flint": "0.8.0",
    "referencing": "0.37.0",
    "rpds-py": "2026.6.3",
    "sympy": "1.14.0",
    "typing-extensions": "4.15.0",
}
EXPECTED_ENVIRONMENT = {
    "architecture": "x86_64",
    "python_major_minor": "3.12",
    "record_exact_python_patch": True,
    "isolated_virtual_environment": True,
    "packages": EXPECTED_PACKAGES,
}
EXPECTED_HOST_RESOURCES = {
    "minimum_vcpu_count": 8,
    "minimum_memory_bytes": 32_212_254_720,
    "minimum_disk_bytes": 100_000_000_000,
}
EXPECTED_COMMANDS = (
    {
        "step_id": "sys_ci",
        "argv": [
            "{python}",
            "scripts/tools/run_verification.py",
            "--root",
            ".",
            "--system",
            "mathematical_research",
            "--target",
            "SYS-CI",
        ],
        "timeout_seconds": 900,
        "canonical_target": "SYS-CI",
        "semantic_stream": "full_step_output_v1",
    },
    {
        "step_id": "numerical_diagnostics",
        "argv": [
            "{python}",
            "systems/mathematical_research/checks/riemann_hypothesis/"
            "run_numerical_diagnostics.py",
        ],
        "timeout_seconds": 600,
        "canonical_target": None,
        "semantic_stream": "full_step_output_v1",
    },
    {
        "step_id": "direct_exact",
        "argv": [
            "{python}",
            "systems/mathematical_research/checks/riemann_hypothesis/"
            "run_exact_checks.py",
        ],
        "timeout_seconds": 10_800,
        "canonical_target": None,
        "semantic_stream": "ordered_exact_checker_outcomes_v1",
    },
    {
        "step_id": "sys_full",
        "argv": [
            "{python}",
            "scripts/tools/run_verification.py",
            "--root",
            ".",
            "--system",
            "mathematical_research",
            "--target",
            "SYS-FULL",
        ],
        "timeout_seconds": 12_600,
        "canonical_target": "SYS-FULL",
        "semantic_stream": "ordered_exact_checker_outcomes_v1",
    },
)
EXPECTED_SEQUENCE = tuple(item["step_id"] for item in EXPECTED_COMMANDS)
EXPECTED_QUALIFICATION_REPLICAS = (1, 2, 3)
EXPECTED_EXECUTION = {
    "sharding_allowed": False,
    "required_shard_count": 1,
    "qualification_replicas": list(EXPECTED_QUALIFICATION_REPLICAS),
    "qualification_sequence": list(EXPECTED_SEQUENCE),
    "commands": list(EXPECTED_COMMANDS),
}
EXPECTED_TELEMETRY_FIELDS = (
    "wall_seconds",
    "user_cpu_seconds",
    "system_cpu_seconds",
    "peak_rss_bytes",
    "swap_in_bytes",
    "swap_out_bytes",
    "io_read_bytes",
    "io_write_bytes",
    "oom_killed",
)
EXPECTED_TELEMETRY = {
    "required_fields": list(EXPECTED_TELEMETRY_FIELDS),
    "qualified_max_peak_rss_fraction_of_host_memory": 0.75,
    "qualified_max_swap_bytes": 0,
    "qualified_oom_killed": False,
}
EXPECTED_ARTIFACT_KINDS = ("stdout", "stderr", "combined", "summary", "telemetry")
EXPECTED_ARTIFACTS = {
    "hash_algorithm": "sha256",
    "required_per_step": list(EXPECTED_ARTIFACT_KINDS),
}
EXPECTED_OPERATIONAL_EVIDENCE = {
    "owner": "workstation_control",
    "aggregate_role": "mathematical_qualification_summary",
    "required_attempt_receipt_references": 1,
}
RECEIPT_OUTCOMES = (
    "qualified",
    "verification_failed",
    "timed_out",
    "infrastructure_error",
    "environment_error",
    "preflight_rejected",
    "diagnostic_regression",
    "cancelled",
)
STEP_OUTCOMES = (
    "passed",
    "verification_failed",
    "timed_out",
    "infrastructure_error",
    "environment_error",
    "diagnostic_regression",
    "cancelled",
)
EXPECTED_OUTCOMES = {
    "receipt_classes": list(RECEIPT_OUTCOMES),
    "step_classes": list(STEP_OUTCOMES),
    "automatic_retry_allowed_after": [],
    "failed_receipts_may_be_partial": True,
    "qualified_receipts_must_be_complete": True,
}
EXPECTED_COMPARISON = {
    "first_step_id": "direct_exact",
    "second_step_id": "sys_full",
    "normalization": "ordered_exact_checker_outcomes_v1",
    "digest_algorithm": "sha256",
    "must_match": True,
}
EXPECTED_PROTECTED_PATHS = (
    "systems/mathematical_research/projects/riemann_hypothesis/research_state.json",
    "docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md",
)
EXPECTED_STATE_INTEGRITY = {
    "proof_state_writes_allowed": False,
    "changed_tracked_paths_allowed": [],
    "protected_paths": list(EXPECTED_PROTECTED_PATHS),
}
EXPECTED_PROOF_BOUNDARY = {
    "evidence_class": "software_and_finite_calculations_only",
    "may_change_audit_verdict": False,
    "may_change_rh_chain_status": False,
    "establishes_unproved_convergence": False,
    "establishes_all_order_hankel_positivity": False,
    "establishes_infinite_dimensional_contraction": False,
    "establishes_stieltjes_moment_property": False,
    "establishes_riemann_hypothesis": False,
}

SOURCE_BINDING_KEYS = {
    "requested_commit_sha",
    "pushed_commit_sha",
    "checked_out_commit_sha",
    "commit_was_pushed",
    "source_delivery",
    "controller_worktree_included",
    "source_manifest_verified_before",
    "expected_sha256",
    "observed_sha256",
}
ENVIRONMENT_KEYS = {
    "os_name",
    "os_version",
    "kernel",
    "architecture",
    "python_executable",
    "python_version",
    "isolated_virtual_environment",
    "package_versions",
    "installed_packages_sha256",
}
HOST_KEYS = {
    "vcpu_count",
    "memory_total_bytes",
    "disk_total_bytes",
}
EXECUTION_KEYS = {"sharded", "shard_count", "qualification_complete"}
STEP_KEYS = {
    "step_id",
    "argv",
    "timeout_seconds",
    "outcome",
    "exit_code",
    "timed_out",
    "started_at",
    "ended_at",
    "semantic_output_sha256",
    "telemetry",
    "artifacts",
}
TELEMETRY_KEYS = set(EXPECTED_TELEMETRY_FIELDS)
ARTIFACT_KEYS = {"path", "sha256", "size_bytes"}
COMPARISON_KEYS = {
    "performed",
    "normalization",
    "first_step_id",
    "second_step_id",
    "first_sha256",
    "second_sha256",
    "matched",
}
STATE_INTEGRITY_KEYS = {
    "proof_state_writes",
    "changed_tracked_paths",
    "source_manifest_verified_after",
    "protected_path_hashes",
}
PROTECTED_HASH_KEYS = {"path", "before_sha256", "after_sha256"}
OPERATIONAL_EVIDENCE_KEYS = {"owner", "aggregate_role", "attempt_receipts"}
ATTEMPT_RECEIPT_REFERENCE_KEYS = {
    "job_id",
    "attempt_id",
    "qualification_replica",
    "attempt",
    "path",
    "sha256",
}

WORKSTATION_RECEIPT_SCHEMA_VERSION = "wc.remote_compute_receipt.v1"
WORKSTATION_PROFILE_ID = "wc.remote_compute_profile.rh_linux"
WORKSTATION_JOB_SELECTOR = "rh_qualification"
WORKSTATION_RECEIPT_KEYS = {
    "schema_version",
    "job_id",
    "attempt_id",
    "qualification_replica",
    "attempt",
    "profile_id",
    "profile_sha256",
    "bootstrap_receipt_path",
    "bootstrap_receipt_sha256",
    "bootstrap_host_key_fingerprint",
    "job_selector",
    "source_commit",
    "source_delivery",
    "controller_worktree_included",
    "source_tree_manifest_sha256",
    "authority_hashes",
    "status",
    "started_at",
    "finished_at",
    "duration_seconds",
    "exit_code",
    "timed_out",
    "cancelled",
    "artifact_manifest_sha256",
    "environment",
    "isolation",
    "steps",
    "semantic_comparison",
    "state_integrity",
    "failure",
    "proof_boundary",
}
WORKSTATION_ISOLATION = {
    "cgroup_v2": True,
    "memory_max_bytes": 25_769_803_776,
    "memory_swap_max_bytes": 0,
    "af_inet_denied": True,
    "source_tree_os_read_only": True,
    "environment_os_read_only": True,
    "control_roots_os_read_only": True,
    "writable_paths": ["runtime", "source/artifacts"],
}
WORKSTATION_STATE_INTEGRITY_BASE_KEYS = {
    "proof_state_writes",
    "changed_tracked_paths",
    "source_tree_clean_after",
    "source_tree_os_read_only",
    "protected_path_hashes",
}
WORKSTATION_STATE_INTEGRITY_ENVIRONMENT_KEYS = {
    "environment_os_read_only",
    "environment_authority_unchanged",
    "environment_receipt_sha256",
}
WORKSTATION_STATE_INTEGRITY_KEYS = (
    WORKSTATION_STATE_INTEGRITY_BASE_KEYS
    | WORKSTATION_STATE_INTEGRITY_ENVIRONMENT_KEYS
)
PARTIAL_FAILURE_OUTCOMES = {
    "infrastructure_error",
    "environment_error",
    "preflight_rejected",
}
FAILURE_EVIDENCE_KEYS = {
    "category",
    "code",
    "stage",
    "message",
    "retry_supported",
}
FAILURE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
FAILURE_STAGES = {
    "request_validation",
    "source_preflight",
    "environment_preflight",
    "isolation_preflight",
    "execution",
    "postflight",
    "result_archive",
}
BOOTSTRAP_RECEIPT_SCHEMA_VERSION = "wc.remote_compute_bootstrap_receipt.v1"
BOOTSTRAP_RECEIPT_KEYS = {
    "schema_version",
    "status",
    "profile_id",
    "profile_sha256",
    "qualification_profile_sha256",
    "worker_user",
    "remote_root",
    "architecture",
    "python_executable",
    "python_version",
    "isolated_virtual_environment",
    "package_versions",
    "installed_packages_sha256",
    "vcpu_count",
    "memory_total_bytes",
    "disk_total_bytes",
    "required_tools",
    "isolation",
    "ssh_access",
    "dependency_install",
}
BOOTSTRAP_REQUIRED_TOOLS = {
    "time",
    "flock",
    "tar",
    "sha256sum",
    "systemd_run",
    "sudo",
}
BOOTSTRAP_ISOLATION_KEYS = {
    "enforcer",
    "runner_sha256",
    "cancel_sha256",
    "memory_max_bytes",
    "memory_swap_max_bytes",
    "ip_address_deny",
    "restrict_address_families",
    "private_network",
    "af_inet_probe_denied",
    "remote_root_read_only_in_job",
    "environment_root_owned",
    "bootstrap_state_root_owned",
    "writable_paths",
}
BOOTSTRAP_SSH_KEYS = {
    "steady_dispatcher_sha256",
    "forced_command",
    "root_login_revoked",
}
BOOTSTRAP_DEPENDENCY_KEYS = {
    "network_used_by_worker",
    "no_index",
    "require_hashes",
    "wheelhouse",
    "wheelhouse_manifest_sha256",
}
BOOTSTRAP_HOST_KEY_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}$")
WORKSTATION_JOB_ID_RE = re.compile(r"^rcj-[0-9a-f]{20}$")
BOOTSTRAP_RECEIPT_PATH_RE = re.compile(
    r"^artifacts/workstation_control/remote_compute/bootstrap/receipts/"
    r"[0-9a-f]{20}/bootstrap-receipt\.json$"
)
WORKSTATION_RECEIPT_PATH_RE = re.compile(
    r"^artifacts/workstation_control/remote_compute/collected/"
    r"rca-[0-9a-f]{20}/receipt\.json$"
)

QUALIFICATION_SET_SCHEMA_VERSION = 1
QUALIFICATION_SET_KIND = "rh_remote_execution_qualification_set_receipt"
QUALIFICATION_SET_STATUS = "qualified"
QUALIFICATION_SET_ID_RE = re.compile(r"^rqs-[0-9a-f]{20}$")
AGGREGATE_RECEIPT_PATH_RE = re.compile(
    r"^artifacts/mathematical_research/remote_compute/aggregates/"
    r"replica-([123])/(rca-[0-9a-f]{20})/qualification-receipt\.json$"
)
QUALIFICATION_SET_RECEIPT_PATH_RE = re.compile(
    r"^artifacts/mathematical_research/remote_compute/qualification-sets/"
    r"rqs-[0-9a-f]{20}/qualification-set\.json$"
)
QUALIFICATION_ARTIFACT_ROOT = PurePosixPath(
    "artifacts/mathematical_research/remote_compute"
)
QUALIFICATION_SET_TOP_LEVEL_KEYS = {
    "schema_version",
    "kind",
    "set_id",
    "profile_id",
    "status",
    "qualification_complete",
    "replicas",
    "common_binding",
    "state_integrity",
    "proof_boundary",
}
QUALIFICATION_SET_REPLICA_KEYS = {
    "qualification_replica",
    "job_id",
    "attempt_id",
    "attempt",
    "retry_of",
    "aggregate_receipt",
    "operational_receipt",
    "bootstrap_receipt",
    "bootstrap_host_key_fingerprint",
}
QUALIFICATION_SET_ARTIFACT_REFERENCE_KEYS = {"path", "sha256"}
QUALIFICATION_SET_COMMON_BINDING_KEYS = {
    "source_commit",
    "authority_hashes",
    "qualification_profile_sha256",
    "qualification_receipt_schema_sha256",
    "workstation_profile_id",
    "workstation_profile_sha256",
    "bootstrap_receipt_path",
    "bootstrap_receipt_sha256",
    "bootstrap_host_key_fingerprint",
    "environment_sha256",
    "host_sha256",
    "isolation_sha256",
    "proof_boundary_sha256",
    "semantic_normalization",
    "exact_semantic_sha256",
}
QUALIFICATION_SET_STATE_INTEGRITY_KEYS = {
    "proof_state_writes",
    "changed_tracked_paths",
}


class QualificationContractError(ValueError):
    """Raised when qualification evidence cannot be safely built."""


@dataclass(frozen=True)
class QualificationSpec:
    """Explicit immutable version selection; historical constants stay unchanged."""

    version: int
    profile_id: str
    receipt_schema: str
    hash_bindings: tuple[str, ...]
    workstation_wire_version: int

    @property
    def commands(self) -> list[dict[str, Any]]:
        commands = json.loads(json.dumps(EXPECTED_COMMANDS))
        if self.version == 2:
            for index, operation in ((0, "software"), (3, "software-and-finite-checks")):
                commands[index]["argv"] = [
                    "{python}",
                    "systems/mathematical_research/checks/run_system_checks.py",
                    "run", "--operation", operation,
                ]
                commands[index]["canonical_target"] = operation
        return commands

    @property
    def source_binding(self) -> dict[str, Any]:
        return {**EXPECTED_SOURCE_BINDING, "required_hash_bindings": list(self.hash_bindings)}

    @property
    def execution(self) -> dict[str, Any]:
        return {**json.loads(json.dumps(EXPECTED_EXECUTION)), "commands": self.commands}

    @property
    def workstation_profile_ref(self) -> str:
        return (
            "systems/workstation_control/contracts/"
            f"remote-compute-profile.rh_linux.v{self.version}.json"
        )


QUALIFICATION_V1 = QualificationSpec(
    1, PROFILE_ID, EXPECTED_RECEIPT_SCHEMA, EXPECTED_HASH_BINDINGS, 1,
)
QUALIFICATION_V2 = QualificationSpec(
    2,
    "rh.remote_execution.qualification.v2",
    "systems/mathematical_research/contracts/schemas/"
    "rh_remote_execution_qualification_receipt.v2.schema.json",
    (
        "source_tree", "qualification_profile", "receipt_schema", "requirements_lock",
        "system_checks_runner", "bounded_process_runner", "tool_handshake",
        "exact_runner", "numerical_runner", "output_discipline_runner",
    ),
    9,
)


def qualification_spec(profile: Mapping[str, Any]) -> QualificationSpec:
    """Resolve only explicit supported identities, never infer an upgrade."""

    for spec in (QUALIFICATION_V1, QUALIFICATION_V2):
        if type(profile.get("schema_version")) is int and (
            profile.get("schema_version") == spec.version
            and profile.get("profile_id") == spec.profile_id
        ):
            return spec
    raise QualificationContractError("unsupported qualification profile version/identity")


def _error(findings: list[Finding], location: str, message: str) -> None:
    findings.append(Finding("ERROR", location, message))


def _exact_keys(
    value: Mapping[str, Any],
    expected: set[str],
    location: str,
    findings: list[Finding],
) -> None:
    actual = set(value)
    for key in sorted(expected - actual):
        _error(findings, f"{location}.{key}", "required key is missing")
    for key in sorted(actual - expected):
        _error(findings, f"{location}.{key}", "unknown key for contract version 1")


def _mapping(
    value: Any, location: str, findings: list[Finding]
) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping):
        _error(findings, location, "must be an object")
        return None
    return value


def _list(value: Any, location: str, findings: list[Finding]) -> list[Any]:
    if not isinstance(value, list):
        _error(findings, location, "must be an array")
        return []
    return value


def _string(
    value: Any, location: str, findings: list[Finding], *, nonempty: bool = True
) -> str | None:
    if not isinstance(value, str) or (nonempty and not value):
        _error(findings, location, "must be a nonempty string")
        return None
    return value


def _integer(
    value: Any,
    location: str,
    findings: list[Finding],
    *,
    minimum: int | None = None,
) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        _error(findings, location, "must be an integer")
        return None
    if minimum is not None and value < minimum:
        _error(findings, location, f"must be at least {minimum}")
    return value


def _number(
    value: Any,
    location: str,
    findings: list[Finding],
    *,
    minimum: float | None = None,
    exclusive_minimum: bool = False,
) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _error(findings, location, "must be a number")
        return None
    numeric = float(value)
    if not math.isfinite(numeric):
        _error(findings, location, "must be finite")
        return None
    if minimum is not None:
        invalid = numeric <= minimum if exclusive_minimum else numeric < minimum
        if invalid:
            qualifier = "greater than" if exclusive_minimum else "at least"
            _error(findings, location, f"must be {qualifier} {minimum}")
    return numeric


def _sha256(value: Any, location: str, findings: list[Finding]) -> str | None:
    raw = _string(value, location, findings)
    if raw is not None and not SHA256_RE.fullmatch(raw):
        _error(findings, location, "must be a lowercase SHA-256 digest")
        return None
    if raw == "0" * 64:
        _error(findings, location, "all-zero SHA-256 placeholders are forbidden")
        return None
    return raw


def _git_sha1(value: Any, location: str, findings: list[Finding]) -> str | None:
    raw = _string(value, location, findings)
    if raw is not None and not GIT_SHA1_RE.fullmatch(raw):
        _error(findings, location, "must be a lowercase 40-character Git SHA-1")
        return None
    return raw


def _utc_timestamp(
    value: Any, location: str, findings: list[Finding]
) -> datetime | None:
    raw = _string(value, location, findings)
    if raw is None:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        _error(findings, location, "must be an ISO-8601 timestamp")
        return None
    if parsed.tzinfo is None:
        _error(findings, location, "must include a UTC offset")
        return None
    return parsed


def _must_equal(
    actual: Any, expected: Any, location: str, findings: list[Finding]
) -> None:
    if actual != expected:
        _error(findings, location, "must match the selected canonical qualification profile")


def strict_json_loads(value: str | bytes) -> Any:
    """Parse standards-compliant JSON and reject NaN/Infinity extensions."""

    def reject_constant(constant: str) -> None:
        raise ValueError(f"non-finite JSON constant is forbidden: {constant}")

    return json.loads(value, parse_constant=reject_constant)


def _load_json_object(path: Path) -> tuple[Mapping[str, Any] | None, list[Finding]]:
    findings: list[Finding] = []
    if not path.exists():
        _error(findings, str(path), "file does not exist")
        return None, findings
    try:
        value = strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        _error(findings, str(path), f"unable to load JSON: {exc}")
        return None, findings
    if not isinstance(value, Mapping):
        _error(findings, str(path), "top-level JSON must be an object")
        return None, findings
    return value, findings


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_repo_file(
    repo_root: Path,
    relative_path: Any,
    location: str,
    findings: list[Finding],
    *,
    expected_relative_path: str | None = None,
) -> Path | None:
    raw = _string(relative_path, location, findings)
    if raw is None:
        return None
    if "\\" in raw:
        _error(findings, location, "must use a canonical repo-relative POSIX path")
        return None
    pure = PurePosixPath(raw)
    if (
        pure.is_absolute()
        or not pure.parts
        or any(part in {"", ".", ".."} for part in pure.parts)
    ):
        _error(findings, location, "must be a safe repo-relative artifact path")
        return None
    if expected_relative_path is not None and raw != expected_relative_path:
        _error(
            findings,
            location,
            f"must equal canonical artifact path {expected_relative_path}",
        )
        return None
    root = repo_root.resolve()
    candidate = root.joinpath(*pure.parts)
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            _error(findings, location, "artifact path must not traverse symlinks")
            return None
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        _error(findings, location, "artifact path escapes the repository root")
        return None
    if not resolved.is_file():
        _error(findings, location, "referenced artifact file does not exist")
        return None
    return resolved


def _load_hash_bound_json(
    *,
    repo_root: Path,
    relative_path: Any,
    expected_sha256: Any,
    location: str,
    findings: list[Finding],
    expected_relative_path: str | None = None,
) -> Mapping[str, Any] | None:
    expected = _sha256(expected_sha256, f"{location}.sha256", findings)
    path = _resolve_repo_file(
        repo_root,
        relative_path,
        f"{location}.path",
        findings,
        expected_relative_path=expected_relative_path,
    )
    if expected is None or path is None:
        return None
    try:
        observed = _sha256_file(path)
    except OSError as exc:
        _error(findings, f"{location}.path", f"unable to hash artifact: {exc}")
        return None
    if observed != expected:
        _error(
            findings,
            f"{location}.sha256",
            "does not match the referenced artifact bytes",
        )
        return None
    value, load_findings = _load_json_object(path)
    for finding in load_findings:
        _error(findings, f"{location}.content", finding.message)
    return value


def validate_profile(profile: Mapping[str, Any]) -> ValidationResult:
    """Validate the selected immutable qualification profile boundary."""

    findings: list[Finding] = []
    try:
        spec = qualification_spec(profile)
    except QualificationContractError as exc:
        _error(findings, "profile", str(exc))
        return ValidationResult(tuple(findings), {"commands": 0})
    _exact_keys(profile, PROFILE_TOP_LEVEL_KEYS, "profile", findings)
    _must_equal(
        profile.get("schema_version"),
        spec.version,
        "profile.schema_version",
        findings,
    )
    _must_equal(profile.get("kind"), PROFILE_KIND, "profile.kind", findings)
    _must_equal(profile.get("profile_id"), spec.profile_id, "profile.profile_id", findings)
    _must_equal(
        profile.get("receipt_schema"),
        spec.receipt_schema,
        "profile.receipt_schema",
        findings,
    )
    expected_sections = {
        "authority": EXPECTED_AUTHORITY,
        "source_binding": spec.source_binding,
        "environment": EXPECTED_ENVIRONMENT,
        "host_resources": EXPECTED_HOST_RESOURCES,
        "execution": spec.execution,
        "telemetry": EXPECTED_TELEMETRY,
        "artifacts": EXPECTED_ARTIFACTS,
        "operational_evidence": EXPECTED_OPERATIONAL_EVIDENCE,
        "outcomes": EXPECTED_OUTCOMES,
        "semantic_comparison": EXPECTED_COMPARISON,
        "state_integrity": EXPECTED_STATE_INTEGRITY,
        "proof_boundary": EXPECTED_PROOF_BOUNDARY,
    }
    for key, expected in expected_sections.items():
        _must_equal(profile.get(key), expected, f"profile.{key}", findings)
    return ValidationResult(
        findings=tuple(findings),
        counts={"commands": len(EXPECTED_COMMANDS)},
    )


def validate_profile_file(path: Path) -> ValidationResult:
    profile, findings = _load_json_object(path)
    if profile is None:
        return ValidationResult(tuple(findings), {"commands": 0})
    result = validate_profile(profile)
    return ValidationResult(
        findings=tuple(findings) + result.findings,
        counts=result.counts,
    )


def _validate_source_binding(
    value: Any,
    findings: list[Finding],
    *,
    spec: QualificationSpec,
    allow_partial: bool,
) -> Mapping[str, Any] | None:
    source = _mapping(value, "receipt.source_binding", findings)
    if source is None:
        return None
    _exact_keys(source, SOURCE_BINDING_KEYS, "receipt.source_binding", findings)
    commits = [
        _git_sha1(
            source.get(key),
            f"receipt.source_binding.{key}",
            findings,
        )
        for key in (
            "requested_commit_sha",
            "pushed_commit_sha",
            "checked_out_commit_sha",
        )
    ]
    if all(item is not None for item in commits) and len(set(commits)) != 1:
        _error(
            findings,
            "receipt.source_binding",
            "requested, pushed, and checked-out commits must match exactly",
        )
    if source.get("commit_was_pushed") is not True:
        _error(
            findings,
            "receipt.source_binding.commit_was_pushed",
            "must be true",
        )
    if source.get("source_delivery") != "exact_pushed_commit_archive":
        _error(
            findings,
            "receipt.source_binding.source_delivery",
            "must identify the exact pushed-commit archive",
        )
    if source.get("controller_worktree_included") is not False:
        _error(
            findings,
            "receipt.source_binding.controller_worktree_included",
            "the controller worktree must not be included",
        )
    before_verified = source.get("source_manifest_verified_before")
    if before_verified is not True and not (allow_partial and before_verified is None):
        _error(
            findings,
            "receipt.source_binding.source_manifest_verified_before",
            (
                "must be true, or null only when terminal failure occurred "
                "before source verification"
            ),
        )

    expected = _mapping(
        source.get("expected_sha256"),
        "receipt.source_binding.expected_sha256",
        findings,
    )
    observed_value = source.get("observed_sha256")
    observed: Mapping[str, Any] | None
    if observed_value is None and allow_partial:
        observed = None
    else:
        observed = _mapping(
            observed_value,
            "receipt.source_binding.observed_sha256",
            findings,
        )
    required = set(spec.hash_bindings)
    if expected is not None:
        _exact_keys(
            expected,
            required,
            "receipt.source_binding.expected_sha256",
            findings,
        )
        for key in required:
            _sha256(
                expected.get(key),
                f"receipt.source_binding.expected_sha256.{key}",
                findings,
            )
    if observed is not None:
        _exact_keys(
            observed,
            required,
            "receipt.source_binding.observed_sha256",
            findings,
        )
        for key in required:
            _sha256(
                observed.get(key),
                f"receipt.source_binding.observed_sha256.{key}",
                findings,
            )
    if expected is not None and observed is not None:
        for key in required:
            if expected.get(key) != observed.get(key):
                _error(
                    findings,
                    f"receipt.source_binding.observed_sha256.{key}",
                    "must match the controller-expected digest",
                )
    if not allow_partial and observed is None:
        _error(
            findings,
            "receipt.source_binding.observed_sha256",
            "complete outcomes require observed source/profile hashes",
        )
    return source


def _validate_environment(
    value: Any,
    findings: list[Finding],
    *,
    allow_missing: bool = False,
) -> Mapping[str, Any] | None:
    if value is None and allow_missing:
        return None
    environment = _mapping(value, "receipt.environment", findings)
    if environment is None:
        return None
    _exact_keys(environment, ENVIRONMENT_KEYS, "receipt.environment", findings)
    for key in ("os_name", "os_version", "kernel", "python_executable"):
        _string(environment.get(key), f"receipt.environment.{key}", findings)
    _must_equal(
        environment.get("architecture"),
        EXPECTED_ENVIRONMENT["architecture"],
        "receipt.environment.architecture",
        findings,
    )
    python_version = _string(
        environment.get("python_version"),
        "receipt.environment.python_version",
        findings,
    )
    if python_version is not None and not PYTHON_312_RE.fullmatch(python_version):
        _error(
            findings,
            "receipt.environment.python_version",
            "must record an exact Python 3.12 patch version",
        )
    if environment.get("isolated_virtual_environment") is not True:
        _error(
            findings,
            "receipt.environment.isolated_virtual_environment",
            "must be true",
        )
    packages = _mapping(
        environment.get("package_versions"),
        "receipt.environment.package_versions",
        findings,
    )
    if packages is not None:
        _exact_keys(
            packages,
            set(EXPECTED_PACKAGES),
            "receipt.environment.package_versions",
            findings,
        )
        for name, version in EXPECTED_PACKAGES.items():
            if packages.get(name) != version:
                _error(
                    findings,
                    f"receipt.environment.package_versions.{name}",
                    f"must equal locked version {version}",
                )
    _sha256(
        environment.get("installed_packages_sha256"),
        "receipt.environment.installed_packages_sha256",
        findings,
    )
    return environment


def _validate_host(
    value: Any, findings: list[Finding], *, require_qualification_minimums: bool
) -> Mapping[str, Any] | None:
    host = _mapping(value, "receipt.host", findings)
    if host is None:
        return None
    _exact_keys(host, HOST_KEYS, "receipt.host", findings)
    resources: dict[str, int | None] = {}
    for key in (
        "vcpu_count",
        "memory_total_bytes",
        "disk_total_bytes",
    ):
        resources[key] = _integer(
            host.get(key),
            f"receipt.host.{key}",
            findings,
            minimum=1,
        )
    if require_qualification_minimums:
        minimums = {
            "vcpu_count": EXPECTED_HOST_RESOURCES["minimum_vcpu_count"],
            "memory_total_bytes": EXPECTED_HOST_RESOURCES["minimum_memory_bytes"],
            "disk_total_bytes": EXPECTED_HOST_RESOURCES["minimum_disk_bytes"],
        }
        for key, minimum in minimums.items():
            actual = resources.get(key)
            if actual is not None and actual < minimum:
                _error(
                    findings,
                    f"receipt.host.{key}",
                    f"qualified host must provide at least {minimum}",
                )
    return host


def _validate_artifacts(value: Any, location: str, findings: list[Finding]) -> None:
    artifacts = _mapping(value, location, findings)
    if artifacts is None:
        return
    _exact_keys(artifacts, set(EXPECTED_ARTIFACT_KINDS), location, findings)
    for kind in EXPECTED_ARTIFACT_KINDS:
        artifact_location = f"{location}.{kind}"
        artifact = _mapping(artifacts.get(kind), artifact_location, findings)
        if artifact is None:
            continue
        _exact_keys(artifact, ARTIFACT_KEYS, artifact_location, findings)
        _string(artifact.get("path"), f"{artifact_location}.path", findings)
        _sha256(artifact.get("sha256"), f"{artifact_location}.sha256", findings)
        _integer(
            artifact.get("size_bytes"),
            f"{artifact_location}.size_bytes",
            findings,
            minimum=0,
        )


def _validate_operational_evidence(
    value: Any,
    findings: list[Finding],
    *,
    job_id: str | None,
    attempt_id: str | None,
    qualification_replica: int | None,
    attempt: int | None,
) -> None:
    """Bind the aggregate receipt to Workstation Control attempt evidence."""

    evidence = _mapping(value, "receipt.operational_evidence", findings)
    if evidence is None:
        return
    _exact_keys(
        evidence,
        OPERATIONAL_EVIDENCE_KEYS,
        "receipt.operational_evidence",
        findings,
    )
    if evidence.get("owner") != EXPECTED_OPERATIONAL_EVIDENCE["owner"]:
        _error(
            findings,
            "receipt.operational_evidence.owner",
            "operational attempt evidence must be owned by workstation_control",
        )
    if (
        evidence.get("aggregate_role")
        != EXPECTED_OPERATIONAL_EVIDENCE["aggregate_role"]
    ):
        _error(
            findings,
            "receipt.operational_evidence.aggregate_role",
            "must identify this receipt as a mathematical qualification summary",
        )
    references = _list(
        evidence.get("attempt_receipts"),
        "receipt.operational_evidence.attempt_receipts",
        findings,
    )
    if len(references) != 1:
        _error(
            findings,
            "receipt.operational_evidence.attempt_receipts",
            "must contain exactly one Workstation Control receipt reference",
        )
    for index, raw in enumerate(references):
        location = f"receipt.operational_evidence.attempt_receipts[{index}]"
        reference = _mapping(raw, location, findings)
        if reference is None:
            continue
        _exact_keys(
            reference,
            ATTEMPT_RECEIPT_REFERENCE_KEYS,
            location,
            findings,
        )
        if reference.get("job_id") != job_id:
            _error(
                findings,
                f"{location}.job_id",
                "must equal the aggregate receipt job_id",
            )
        if reference.get("attempt_id") != attempt_id:
            _error(
                findings,
                f"{location}.attempt_id",
                "must equal the aggregate receipt attempt_id",
            )
        if reference.get("qualification_replica") != qualification_replica:
            _error(
                findings,
                f"{location}.qualification_replica",
                "must equal the aggregate receipt qualification_replica",
            )
        if reference.get("attempt") != attempt:
            _error(
                findings,
                f"{location}.attempt",
                "must equal the aggregate receipt attempt",
            )
        _string(reference.get("path"), f"{location}.path", findings)
        _sha256(reference.get("sha256"), f"{location}.sha256", findings)


def _validate_telemetry(
    value: Any,
    location: str,
    findings: list[Finding],
    *,
    host_memory_bytes: int | None,
    qualified: bool,
    timeout_seconds: int,
) -> None:
    telemetry = _mapping(value, location, findings)
    if telemetry is None:
        return
    _exact_keys(telemetry, TELEMETRY_KEYS, location, findings)
    wall = _number(
        telemetry.get("wall_seconds"),
        f"{location}.wall_seconds",
        findings,
        minimum=0,
        exclusive_minimum=True,
    )
    _number(
        telemetry.get("user_cpu_seconds"),
        f"{location}.user_cpu_seconds",
        findings,
        minimum=0,
    )
    _number(
        telemetry.get("system_cpu_seconds"),
        f"{location}.system_cpu_seconds",
        findings,
        minimum=0,
    )
    peak_rss = _integer(
        telemetry.get("peak_rss_bytes"),
        f"{location}.peak_rss_bytes",
        findings,
        minimum=1,
    )
    numeric_counters: dict[str, int | None] = {}
    for key in ("swap_in_bytes", "swap_out_bytes", "io_read_bytes", "io_write_bytes"):
        numeric_counters[key] = _integer(
            telemetry.get(key),
            f"{location}.{key}",
            findings,
            minimum=0,
        )
    oom_killed = telemetry.get("oom_killed")
    if not isinstance(oom_killed, bool):
        _error(findings, f"{location}.oom_killed", "must be a boolean")
    if qualified:
        if wall is not None and wall > timeout_seconds:
            _error(
                findings,
                f"{location}.wall_seconds",
                "qualified step must complete within its contract timeout",
            )
        if (
            peak_rss is not None
            and host_memory_bytes is not None
            and peak_rss
            > host_memory_bytes
            * EXPECTED_TELEMETRY["qualified_max_peak_rss_fraction_of_host_memory"]
        ):
            _error(
                findings,
                f"{location}.peak_rss_bytes",
                "qualified step exceeds the 75 percent memory-headroom gate",
            )
        for key in ("swap_in_bytes", "swap_out_bytes"):
            if numeric_counters.get(key) not in (None, 0):
                _error(
                    findings,
                    f"{location}.{key}",
                    "qualified step must not consume swap",
                )
        if oom_killed is not False:
            _error(
                findings,
                f"{location}.oom_killed",
                "qualified step must not be OOM-killed",
            )


def _expected_argv(command: Mapping[str, Any], python_executable: str) -> list[str]:
    argv = list(command["argv"])
    argv[0] = python_executable
    return argv


def _validate_steps(
    value: Any,
    findings: list[Finding],
    *,
    spec: QualificationSpec,
    python_executable: str | None,
    host_memory_bytes: int | None,
    qualified: bool,
) -> list[Mapping[str, Any]]:
    commands = spec.commands
    raw_steps = _list(value, "receipt.steps", findings)
    steps: list[Mapping[str, Any]] = []
    if len(raw_steps) > len(EXPECTED_SEQUENCE):
        _error(
            findings,
            "receipt.steps",
            f"must contain at most {len(EXPECTED_SEQUENCE)} steps",
        )
    for index, raw in enumerate(raw_steps):
        location = f"receipt.steps[{index}]"
        step = _mapping(raw, location, findings)
        if step is None:
            continue
        steps.append(step)
        _exact_keys(step, STEP_KEYS, location, findings)
        if index >= len(commands):
            continue
        command = commands[index]
        expected_step_id = command["step_id"]
        if step.get("step_id") != expected_step_id:
            _error(
                findings,
                f"{location}.step_id",
                f"must preserve qualification order; expected {expected_step_id}",
            )
        argv = step.get("argv")
        if not isinstance(argv, list) or not all(
            isinstance(item, str) and item for item in argv
        ):
            _error(findings, f"{location}.argv", "must be a nonempty string array")
        else:
            if python_executable is not None:
                argv_matches = argv == _expected_argv(
                    command,
                    python_executable,
                )
            else:
                argv_matches = (
                    len(argv) == len(command["argv"])
                    and argv[1:] == command["argv"][1:]
                )
            if not argv_matches:
                _error(
                    findings,
                    f"{location}.argv",
                    "unauthorized command; must match the canonical step argv",
                )
        if step.get("timeout_seconds") != command["timeout_seconds"]:
            _error(
                findings,
                f"{location}.timeout_seconds",
                f"must equal {command['timeout_seconds']}",
            )
        outcome = step.get("outcome")
        if outcome not in STEP_OUTCOMES:
            _error(
                findings,
                f"{location}.outcome",
                f"must be one of {list(STEP_OUTCOMES)}",
            )
        exit_code = _integer(step.get("exit_code"), f"{location}.exit_code", findings)
        timed_out = step.get("timed_out")
        if not isinstance(timed_out, bool):
            _error(findings, f"{location}.timed_out", "must be a boolean")
        if outcome == "passed":
            if exit_code != 0:
                _error(
                    findings,
                    f"{location}.exit_code",
                    "passed step must exit zero",
                )
            if timed_out is not False:
                _error(
                    findings,
                    f"{location}.timed_out",
                    "passed step cannot be timed out",
                )
        elif outcome in STEP_OUTCOMES and exit_code == 0:
            _error(
                findings,
                f"{location}.exit_code",
                "non-passed step must not exit zero",
            )
        if outcome == "timed_out" and timed_out is not True:
            _error(
                findings,
                f"{location}.timed_out",
                "timed_out outcome requires timed_out=true",
            )
        if outcome != "timed_out" and timed_out is True:
            _error(
                findings,
                f"{location}.timed_out",
                "timed_out=true requires timed_out outcome",
            )
        if expected_step_id == "numerical_diagnostics":
            if outcome == "verification_failed":
                _error(
                    findings,
                    f"{location}.outcome",
                    "numerical failure must be diagnostic_regression",
                )
        elif outcome == "diagnostic_regression":
            _error(
                findings,
                f"{location}.outcome",
                "diagnostic_regression is reserved for numerical_diagnostics",
            )

        started = _utc_timestamp(
            step.get("started_at"), f"{location}.started_at", findings
        )
        ended = _utc_timestamp(step.get("ended_at"), f"{location}.ended_at", findings)
        if started is not None and ended is not None and ended < started:
            _error(
                findings,
                f"{location}.ended_at",
                "must not precede started_at",
            )
        _sha256(
            step.get("semantic_output_sha256"),
            f"{location}.semantic_output_sha256",
            findings,
        )
        _validate_telemetry(
            step.get("telemetry"),
            f"{location}.telemetry",
            findings,
            host_memory_bytes=host_memory_bytes,
            qualified=qualified,
            timeout_seconds=command["timeout_seconds"],
        )
        _validate_artifacts(step.get("artifacts"), f"{location}.artifacts", findings)

    nonpassed = [
        index for index, step in enumerate(steps) if step.get("outcome") != "passed"
    ]
    if nonpassed and nonpassed != [len(steps) - 1]:
        _error(
            findings,
            "receipt.steps",
            "only the final recorded step may be non-passed",
        )
    return steps


def _validate_semantic_comparison(
    value: Any,
    findings: list[Finding],
    *,
    steps: Sequence[Mapping[str, Any]],
    qualified: bool,
) -> None:
    comparison = _mapping(value, "receipt.semantic_comparison", findings)
    if comparison is None:
        return
    _exact_keys(comparison, COMPARISON_KEYS, "receipt.semantic_comparison", findings)
    for key in ("normalization", "first_step_id", "second_step_id"):
        if comparison.get(key) != EXPECTED_COMPARISON[key]:
            _error(
                findings,
                f"receipt.semantic_comparison.{key}",
                "must match the canonical comparison contract",
            )
    performed = comparison.get("performed")
    matched = comparison.get("matched")
    if not isinstance(performed, bool):
        _error(
            findings,
            "receipt.semantic_comparison.performed",
            "must be a boolean",
        )
    if not isinstance(matched, bool):
        _error(
            findings,
            "receipt.semantic_comparison.matched",
            "must be a boolean",
        )
    first = comparison.get("first_sha256")
    second = comparison.get("second_sha256")
    by_id = {step.get("step_id"): step for step in steps}
    first_step = by_id.get(EXPECTED_COMPARISON["first_step_id"])
    second_step = by_id.get(EXPECTED_COMPARISON["second_step_id"])
    expected_first = (
        first_step.get("semantic_output_sha256") if first_step is not None else None
    )
    expected_second = (
        second_step.get("semantic_output_sha256") if second_step is not None else None
    )
    if first != expected_first:
        _error(
            findings,
            "receipt.semantic_comparison.first_sha256",
            "must equal the available direct_exact semantic output digest",
        )
    if second != expected_second:
        _error(
            findings,
            "receipt.semantic_comparison.second_sha256",
            "must equal the available sys_full semantic output digest",
        )
    if performed is True:
        first_digest = _sha256(
            first, "receipt.semantic_comparison.first_sha256", findings
        )
        second_digest = _sha256(
            second, "receipt.semantic_comparison.second_sha256", findings
        )
        if (
            first_digest is not None
            and second_digest is not None
            and matched != (first_digest == second_digest)
        ):
            _error(
                findings,
                "receipt.semantic_comparison.matched",
                "must report whether the two semantic digests are equal",
            )
    else:
        if second is not None or matched is not False:
            _error(
                findings,
                "receipt.semantic_comparison",
                (
                    "unperformed comparison permits only an available direct_exact "
                    "digest and requires a null sys_full digest and matched=false"
                ),
            )
    if qualified:
        if performed is not True or matched is not True:
            _error(
                findings,
                "receipt.semantic_comparison",
                "qualified receipt requires a matching repeated exact comparison",
            )


def _validate_state_integrity(
    value: Any,
    findings: list[Finding],
    *,
    allow_missing: bool = False,
) -> None:
    if value is None and allow_missing:
        return
    integrity = _mapping(value, "receipt.state_integrity", findings)
    if integrity is None:
        return
    _exact_keys(integrity, STATE_INTEGRITY_KEYS, "receipt.state_integrity", findings)
    if integrity.get("proof_state_writes") is not False:
        _error(
            findings,
            "receipt.state_integrity.proof_state_writes",
            "proof-state writes are forbidden",
        )
    if integrity.get("changed_tracked_paths") != []:
        _error(
            findings,
            "receipt.state_integrity.changed_tracked_paths",
            "must be empty",
        )
    if integrity.get("source_manifest_verified_after") is not True:
        _error(
            findings,
            "receipt.state_integrity.source_manifest_verified_after",
            "the extracted committed source manifest must be verified after execution",
        )
    hashes = _list(
        integrity.get("protected_path_hashes"),
        "receipt.state_integrity.protected_path_hashes",
        findings,
    )
    paths: list[str] = []
    for index, raw in enumerate(hashes):
        location = f"receipt.state_integrity.protected_path_hashes[{index}]"
        item = _mapping(raw, location, findings)
        if item is None:
            continue
        _exact_keys(item, PROTECTED_HASH_KEYS, location, findings)
        path = _string(item.get("path"), f"{location}.path", findings)
        if path is not None:
            paths.append(path)
        before = _sha256(
            item.get("before_sha256"), f"{location}.before_sha256", findings
        )
        after = _sha256(item.get("after_sha256"), f"{location}.after_sha256", findings)
        if before is not None and after is not None and before != after:
            _error(
                findings,
                location,
                "protected path digest changed during remote execution",
            )
    if paths != list(EXPECTED_PROTECTED_PATHS):
        _error(
            findings,
            "receipt.state_integrity.protected_path_hashes",
            "must cover the canonical protected paths in profile order",
        )


def _validate_failure_evidence(
    value: Any,
    *,
    status: Any,
    location: str,
    findings: list[Finding],
) -> None:
    if status not in PARTIAL_FAILURE_OUTCOMES:
        if value is not None:
            _error(
                findings,
                location,
                "complete and ordinary outcomes require failure=null",
            )
        return
    failure = _mapping(value, location, findings)
    if failure is None:
        return
    _exact_keys(failure, FAILURE_EVIDENCE_KEYS, location, findings)
    if failure.get("category") != status:
        _error(
            findings,
            f"{location}.category",
            "must match the terminal failure outcome",
        )
    code = _string(failure.get("code"), f"{location}.code", findings)
    if code is not None and not FAILURE_CODE_RE.fullmatch(code):
        _error(
            findings,
            f"{location}.code",
            "must use the canonical lowercase failure-code grammar",
        )
    if failure.get("stage") not in FAILURE_STAGES:
        _error(
            findings,
            f"{location}.stage",
            "must identify a canonical failure stage",
        )
    message = _string(
        failure.get("message"),
        f"{location}.message",
        findings,
    )
    if message is not None and len(message) > 512:
        _error(
            findings,
            f"{location}.message",
            "must contain at most 512 characters",
        )
    if failure.get("retry_supported") is not False:
        _error(
            findings,
            f"{location}.retry_supported",
            "qualification terminal failures are not automatically retryable",
        )


def _validate_bootstrap_receipt(
    value: Mapping[str, Any],
    *,
    operational_receipt: Mapping[str, Any],
    aggregate_receipt: Mapping[str, Any],
    findings: list[Finding],
) -> None:
    location = "operational_receipt.bootstrap_receipt"
    _exact_keys(value, BOOTSTRAP_RECEIPT_KEYS, location, findings)
    expected_values = {
        "schema_version": BOOTSTRAP_RECEIPT_SCHEMA_VERSION,
        "status": "ready",
        "profile_id": WORKSTATION_PROFILE_ID,
        "worker_user": "vmcompute",
        "remote_root": "/example/research-service/remote-compute",
        "architecture": "x86_64",
        "isolated_virtual_environment": True,
    }
    for key, expected in expected_values.items():
        if value.get(key) != expected:
            _error(findings, f"{location}.{key}", f"must equal {expected!r}")
    if value.get("profile_sha256") != operational_receipt.get("profile_sha256"):
        _error(
            findings,
            f"{location}.profile_sha256",
            "must match the operational receipt profile digest",
        )
    _sha256(value.get("profile_sha256"), f"{location}.profile_sha256", findings)

    authority_hashes = operational_receipt.get("authority_hashes")
    expected_qualification_sha = (
        authority_hashes.get("qualification_profile")
        if isinstance(authority_hashes, Mapping)
        else None
    )
    if value.get("qualification_profile_sha256") != expected_qualification_sha:
        _error(
            findings,
            f"{location}.qualification_profile_sha256",
            "must match the operational qualification-profile binding",
        )
    _sha256(
        value.get("qualification_profile_sha256"),
        f"{location}.qualification_profile_sha256",
        findings,
    )

    aggregate_environment = aggregate_receipt.get("environment")
    if isinstance(aggregate_environment, Mapping):
        for key in (
            "architecture",
            "python_executable",
            "python_version",
            "isolated_virtual_environment",
            "package_versions",
            "installed_packages_sha256",
        ):
            if value.get(key) != aggregate_environment.get(key):
                _error(
                    findings,
                    f"{location}.{key}",
                    "must match the aggregate qualification environment",
                )
    python_version = _string(
        value.get("python_version"), f"{location}.python_version", findings
    )
    if python_version is not None and not PYTHON_312_RE.fullmatch(python_version):
        _error(
            findings,
            f"{location}.python_version",
            "must record an exact Python 3.12 patch version",
        )
    _string(value.get("python_executable"), f"{location}.python_executable", findings)
    if value.get("package_versions") != EXPECTED_PACKAGES:
        _error(
            findings,
            f"{location}.package_versions",
            "must match the exact qualification dependency closure",
        )
    _sha256(
        value.get("installed_packages_sha256"),
        f"{location}.installed_packages_sha256",
        findings,
    )

    aggregate_host = aggregate_receipt.get("host")
    for key in ("vcpu_count", "memory_total_bytes", "disk_total_bytes"):
        resource = _integer(value.get(key), f"{location}.{key}", findings, minimum=1)
        if (
            resource is not None
            and isinstance(aggregate_host, Mapping)
            and resource != aggregate_host.get(key)
        ):
            _error(
                findings,
                f"{location}.{key}",
                "must match the aggregate qualification host resource",
            )

    tools = _mapping(
        value.get("required_tools"), f"{location}.required_tools", findings
    )
    if tools is not None:
        _exact_keys(
            tools, BOOTSTRAP_REQUIRED_TOOLS, f"{location}.required_tools", findings
        )
        for key in BOOTSTRAP_REQUIRED_TOOLS:
            if tools.get(key) is not True:
                _error(
                    findings,
                    f"{location}.required_tools.{key}",
                    "required bootstrap tool must be available",
                )

    isolation = _mapping(value.get("isolation"), f"{location}.isolation", findings)
    if isolation is not None:
        _exact_keys(
            isolation, BOOTSTRAP_ISOLATION_KEYS, f"{location}.isolation", findings
        )
        for key in ("runner_sha256", "cancel_sha256"):
            _sha256(isolation.get(key), f"{location}.isolation.{key}", findings)
        expected_isolation = {
            "enforcer": "root_owned_systemd_scope_wrapper",
            "memory_max_bytes": 25_769_803_776,
            "memory_swap_max_bytes": 0,
            "ip_address_deny": "any",
            "restrict_address_families": ["AF_UNIX"],
            "private_network": True,
            "af_inet_probe_denied": True,
            "remote_root_read_only_in_job": True,
            "environment_root_owned": True,
            "bootstrap_state_root_owned": True,
            "writable_paths": ["runtime", "source/artifacts"],
        }
        for key, expected in expected_isolation.items():
            if isolation.get(key) != expected:
                _error(
                    findings,
                    f"{location}.isolation.{key}",
                    f"must equal {expected!r}",
                )

    ssh_access = _mapping(value.get("ssh_access"), f"{location}.ssh_access", findings)
    if ssh_access is not None:
        _exact_keys(ssh_access, BOOTSTRAP_SSH_KEYS, f"{location}.ssh_access", findings)
        _sha256(
            ssh_access.get("steady_dispatcher_sha256"),
            f"{location}.ssh_access.steady_dispatcher_sha256",
            findings,
        )
        for key in ("forced_command", "root_login_revoked"):
            if ssh_access.get(key) is not True:
                _error(
                    findings,
                    f"{location}.ssh_access.{key}",
                    "must be true for steady-state execution",
                )

    dependency = _mapping(
        value.get("dependency_install"),
        f"{location}.dependency_install",
        findings,
    )
    if dependency is not None:
        _exact_keys(
            dependency,
            BOOTSTRAP_DEPENDENCY_KEYS,
            f"{location}.dependency_install",
            findings,
        )
        expected_dependency = {
            "network_used_by_worker": False,
            "no_index": True,
            "require_hashes": True,
            "wheelhouse": True,
        }
        for key, expected in expected_dependency.items():
            if dependency.get(key) is not expected:
                _error(
                    findings,
                    f"{location}.dependency_install.{key}",
                    f"must be {str(expected).lower()}",
                )
        _sha256(
            dependency.get("wheelhouse_manifest_sha256"),
            f"{location}.dependency_install.wheelhouse_manifest_sha256",
            findings,
        )


def _validate_collection_provenance(
    *,
    spec: QualificationSpec,
    repo_root: Path,
    reference: Mapping[str, Any],
    operational: Mapping[str, Any],
    findings: list[Finding],
) -> int:
    """Require Workstation Control's canonical full-collection attestation."""

    attempt_id = operational.get("attempt_id")
    if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
        _error(
            findings,
            "operational_receipt.attempt_id",
            "cannot derive the canonical collection attestation path",
        )
        return 0
    attestation_path = (
        "artifacts/workstation_control/remote_compute/collected/"
        f"{attempt_id}/collection-attestation.json"
    )
    attestation_file = repo_root.joinpath(*attestation_path.split("/"))
    if not attestation_file.is_file() or attestation_file.is_symlink():
        _error(
            findings,
            "operational_receipt.collection_attestation",
            (
                "the Workstation-owned full-collection attestation is missing; "
                "an operational receipt alone cannot qualify"
            ),
        )
        return 0
    try:
        from systems.workstation_control.packages.remote_compute.collection import (
            validate_collection_attestation,
        )
        from systems.workstation_control.packages.remote_compute.errors import (
            RemoteComputeError,
        )
        from systems.workstation_control.packages.remote_compute.models import (
            load_profile,
        )
    except ImportError as exc:
        _error(
            findings,
            "operational_receipt.collection_attestation",
            f"Workstation collection validator is unavailable: {exc}",
        )
        return 0
    try:
        workstation_profile = load_profile(repo_root, profile_ref=spec.workstation_profile_ref)
        attestation = validate_collection_attestation(
            repo_root=repo_root,
            profile=workstation_profile,
            attestation_path=attestation_path,
        )
        if attestation.payload.get("schema_version") != (
            f"wc.remote_compute_collection_attestation.v{spec.workstation_wire_version}"
        ):
            raise ValueError("collection attestation version does not match qualification profile")
    except (OSError, ValueError, RemoteComputeError) as exc:
        _error(
            findings,
            "operational_receipt.collection_attestation",
            f"Workstation collection validation failed: {exc}",
        )
        return 0
    result_evidence = attestation.payload.get("result_evidence")
    attested_receipt = (
        result_evidence.get("operational_receipt")
        if isinstance(result_evidence, Mapping)
        else None
    )
    if not isinstance(attested_receipt, Mapping) or (
        attested_receipt.get("path") != reference.get("path")
        or attested_receipt.get("sha256") != reference.get("sha256")
    ):
        _error(
            findings,
            "operational_receipt.collection_attestation",
            "attestation does not bind the exact aggregate-referenced receipt",
        )
        return 0
    return 1


def _validate_operational_receipt_bundle(
    receipt: Mapping[str, Any],
    *,
    spec: QualificationSpec,
    repo_root: Path,
    findings: list[Finding],
) -> tuple[int, int, int]:
    evidence = receipt.get("operational_evidence")
    if not isinstance(evidence, Mapping):
        return 0, 0, 0
    references = evidence.get("attempt_receipts")
    if not isinstance(references, list) or len(references) != 1:
        return 0, 0, 0
    reference = references[0]
    if not isinstance(reference, Mapping):
        return 0, 0, 0
    attempt_id = receipt.get("attempt_id")
    if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
        return 0, 0, 0
    expected_path = (
        "artifacts/workstation_control/remote_compute/collected/"
        f"{attempt_id}/receipt.json"
    )
    operational = _load_hash_bound_json(
        repo_root=repo_root,
        relative_path=reference.get("path"),
        expected_sha256=reference.get("sha256"),
        location="receipt.operational_evidence.attempt_receipts[0]",
        findings=findings,
        expected_relative_path=expected_path,
    )
    if operational is None:
        return 0, 0, 0

    location = "operational_receipt"
    _exact_keys(operational, WORKSTATION_RECEIPT_KEYS, location, findings)
    scalar_bindings = {
        "schema_version": f"wc.remote_compute_receipt.v{spec.workstation_wire_version}",
        "job_id": receipt.get("job_id"),
        "attempt_id": attempt_id,
        "qualification_replica": receipt.get("qualification_replica"),
        "attempt": receipt.get("attempt"),
        "profile_id": WORKSTATION_PROFILE_ID,
        "job_selector": WORKSTATION_JOB_SELECTOR,
        "source_commit": (
            receipt.get("source_binding", {}).get("checked_out_commit_sha")
            if isinstance(receipt.get("source_binding"), Mapping)
            else None
        ),
        "source_delivery": "exact_pushed_commit_archive",
        "controller_worktree_included": False,
        "status": receipt.get("outcome"),
    }
    for key, expected in scalar_bindings.items():
        if operational.get(key) != expected:
            _error(
                findings,
                f"{location}.{key}",
                "must match the aggregate qualification binding",
            )
    operational_status = operational.get("status")
    partial_failure = operational_status in PARTIAL_FAILURE_OUTCOMES
    _validate_failure_evidence(
        operational.get("failure"),
        status=operational_status,
        location=f"{location}.failure",
        findings=findings,
    )
    if operational.get("failure") != receipt.get("failure"):
        _error(
            findings,
            f"{location}.failure",
            "must match the aggregate terminal failure evidence exactly",
        )
    job_id = operational.get("job_id")
    if not isinstance(job_id, str) or not WORKSTATION_JOB_ID_RE.fullmatch(job_id):
        _error(findings, f"{location}.job_id", "must use the canonical rcj identifier")
    _sha256(operational.get("profile_sha256"), f"{location}.profile_sha256", findings)
    fingerprint = operational.get("bootstrap_host_key_fingerprint")
    if not isinstance(fingerprint, str) or not BOOTSTRAP_HOST_KEY_RE.fullmatch(
        fingerprint
    ):
        _error(
            findings,
            f"{location}.bootstrap_host_key_fingerprint",
            "must be a canonical SHA-256 SSH host-key fingerprint",
        )

    source_manifest_sha = _sha256(
        operational.get("source_tree_manifest_sha256"),
        f"{location}.source_tree_manifest_sha256",
        findings,
    )
    authority_hashes = _mapping(
        operational.get("authority_hashes"),
        f"{location}.authority_hashes",
        findings,
    )
    if authority_hashes is not None:
        _exact_keys(
            authority_hashes,
            set(spec.hash_bindings),
            f"{location}.authority_hashes",
            findings,
        )
        for key in spec.hash_bindings:
            _sha256(
                authority_hashes.get(key),
                f"{location}.authority_hashes.{key}",
                findings,
            )
        if authority_hashes.get("source_tree") != source_manifest_sha:
            _error(
                findings,
                f"{location}.authority_hashes.source_tree",
                "must match the source-tree manifest digest",
            )
        source_binding = receipt.get("source_binding")
        if isinstance(source_binding, Mapping):
            if source_binding.get("expected_sha256") != authority_hashes:
                _error(
                    findings,
                    f"{location}.authority_hashes",
                    "must match receipt.source_binding.expected_sha256",
                )
            observed_hashes = source_binding.get("observed_sha256")
            if observed_hashes is not None and observed_hashes != authority_hashes:
                _error(
                    findings,
                    f"{location}.authority_hashes",
                    "must match available observed source/profile hashes",
                )

    for key in ("started_at", "finished_at"):
        _utc_timestamp(operational.get(key), f"{location}.{key}", findings)
    _number(
        operational.get("duration_seconds"),
        f"{location}.duration_seconds",
        findings,
        minimum=0,
    )
    exit_code = operational.get("exit_code")
    if exit_code is not None:
        _integer(exit_code, f"{location}.exit_code", findings)
    for key in ("timed_out", "cancelled"):
        if not isinstance(operational.get(key), bool):
            _error(findings, f"{location}.{key}", "must be a boolean")
    if operational.get("timed_out") is not (operational.get("status") == "timed_out"):
        _error(findings, f"{location}.timed_out", "must agree with status")
    if operational.get("cancelled") is not (operational.get("status") == "cancelled"):
        _error(findings, f"{location}.cancelled", "must agree with status")
    artifact_manifest_sha = operational.get("artifact_manifest_sha256")
    if artifact_manifest_sha is not None:
        _sha256(
            artifact_manifest_sha,
            f"{location}.artifact_manifest_sha256",
            findings,
        )

    if operational.get("environment") != receipt.get("environment"):
        _error(
            findings,
            f"{location}.environment",
            "must match the aggregate qualification environment exactly",
        )
    operational_isolation = operational.get("isolation")
    if operational_isolation is not None and (
        operational_isolation != WORKSTATION_ISOLATION
    ):
        _error(
            findings,
            f"{location}.isolation",
            "must match the bounded no-network read-only worker isolation",
        )
    if not partial_failure and operational_isolation is None:
        _error(
            findings,
            f"{location}.isolation",
            "complete outcomes require worker-isolation evidence",
        )
    if operational.get("steps") != receipt.get("steps"):
        _error(
            findings,
            f"{location}.steps",
            "must match the aggregate step ledger exactly",
        )
    if operational.get("semantic_comparison") != receipt.get("semantic_comparison"):
        _error(
            findings,
            f"{location}.semantic_comparison",
            "must match the aggregate semantic comparison exactly",
        )
    if operational.get("proof_boundary") != receipt.get("proof_boundary"):
        _error(
            findings,
            f"{location}.proof_boundary",
            "must match the aggregate finite-evidence boundary exactly",
        )

    operational_integrity_value = operational.get("state_integrity")
    if operational_integrity_value is None and partial_failure:
        operational_integrity = None
    else:
        operational_integrity = _mapping(
            operational_integrity_value,
            f"{location}.state_integrity",
            findings,
        )
    aggregate_integrity = receipt.get("state_integrity")
    if operational_integrity is not None:
        integrity_keys = set(operational_integrity)
        allowed_integrity_keys = {frozenset(WORKSTATION_STATE_INTEGRITY_KEYS)}
        if partial_failure:
            allowed_integrity_keys.add(
                frozenset(WORKSTATION_STATE_INTEGRITY_BASE_KEYS)
            )
        if frozenset(integrity_keys) not in allowed_integrity_keys:
            _error(
                findings,
                f"{location}.state_integrity",
                "must contain exactly the permitted Workstation integrity evidence",
            )
        expected_integrity = {
            "proof_state_writes": False,
            "changed_tracked_paths": [],
            "source_tree_clean_after": True,
            "source_tree_os_read_only": True,
        }
        if integrity_keys == WORKSTATION_STATE_INTEGRITY_KEYS:
            expected_integrity.update(
                {
                    "environment_os_read_only": True,
                    "environment_authority_unchanged": True,
                }
            )
        for key, expected in expected_integrity.items():
            if operational_integrity.get(key) != expected:
                _error(
                    findings,
                    f"{location}.state_integrity.{key}",
                    f"must equal {expected!r}",
                )
        if integrity_keys == WORKSTATION_STATE_INTEGRITY_KEYS:
            environment_receipt_sha = _sha256(
                operational_integrity.get("environment_receipt_sha256"),
                f"{location}.state_integrity.environment_receipt_sha256",
                findings,
            )
            operational_environment = operational.get("environment")
            if not isinstance(operational_environment, Mapping):
                _error(
                    findings,
                    f"{location}.environment",
                    "augmented integrity evidence requires an environment receipt",
                )
            elif (
                environment_receipt_sha is not None
                and environment_receipt_sha
                != _workstation_json_sha256(operational_environment)
            ):
                _error(
                    findings,
                    f"{location}.state_integrity.environment_receipt_sha256",
                    "must bind the canonical Workstation environment receipt",
                )
        if isinstance(aggregate_integrity, Mapping):
            if operational_integrity.get(
                "protected_path_hashes"
            ) != aggregate_integrity.get("protected_path_hashes"):
                _error(
                    findings,
                    f"{location}.state_integrity.protected_path_hashes",
                    "must match the aggregate protected-path ledger exactly",
                )
            if aggregate_integrity.get("source_manifest_verified_after") is not True:
                _error(
                    findings,
                    "receipt.state_integrity.source_manifest_verified_after",
                    "must record the operational post-run source-manifest verification",
                )
    elif aggregate_integrity is not None:
        _error(
            findings,
            "receipt.state_integrity",
            "must be null when Workstation postflight evidence is unavailable",
        )
    if not partial_failure and operational_integrity is None:
        _error(
            findings,
            f"{location}.state_integrity",
            "complete outcomes require Workstation state-integrity evidence",
        )

    collection_count = _validate_collection_provenance(
        spec=spec,
        repo_root=repo_root,
        reference=reference,
        operational=operational,
        findings=findings,
    )
    bootstrap_path = operational.get("bootstrap_receipt_path")
    if not isinstance(bootstrap_path, str) or not BOOTSTRAP_RECEIPT_PATH_RE.fullmatch(
        bootstrap_path
    ):
        _error(
            findings,
            f"{location}.bootstrap_receipt_path",
            "must be the canonical persisted bootstrap-receipt path",
        )
        return 1, 0, collection_count
    bootstrap = _load_hash_bound_json(
        repo_root=repo_root,
        relative_path=bootstrap_path,
        expected_sha256=operational.get("bootstrap_receipt_sha256"),
        location=f"{location}.bootstrap_receipt",
        findings=findings,
        expected_relative_path=bootstrap_path,
    )
    if bootstrap is None:
        return 1, 0, collection_count
    _validate_bootstrap_receipt(
        bootstrap,
        operational_receipt=operational,
        aggregate_receipt=receipt,
        findings=findings,
    )
    return 1, 1, collection_count


def validate_receipt(
    receipt: Mapping[str, Any], profile: Mapping[str, Any]
) -> ValidationResult:
    """Validate one RH remote execution qualification receipt."""

    findings = list(validate_profile(profile).findings)
    if findings:
        return ValidationResult(tuple(findings), {"steps": 0})
    spec = qualification_spec(profile)
    _exact_keys(receipt, RECEIPT_TOP_LEVEL_KEYS, "receipt", findings)
    _must_equal(
        receipt.get("schema_version"),
        spec.version,
        "receipt.schema_version",
        findings,
    )
    _must_equal(receipt.get("kind"), RECEIPT_KIND, "receipt.kind", findings)
    _must_equal(receipt.get("profile_id"), spec.profile_id, "receipt.profile_id", findings)
    _must_equal(receipt.get("purpose"), RECEIPT_PURPOSE, "receipt.purpose", findings)

    job_id = _string(receipt.get("job_id"), "receipt.job_id", findings)
    if job_id is not None and not JOB_ID_RE.fullmatch(job_id):
        _error(
            findings,
            "receipt.job_id",
            "must match ^[a-z0-9][a-z0-9._-]{2,127}$",
        )
    attempt_id = _string(receipt.get("attempt_id"), "receipt.attempt_id", findings)
    if attempt_id is not None and not ATTEMPT_ID_RE.fullmatch(attempt_id):
        _error(
            findings,
            "receipt.attempt_id",
            "must match ^rca-[0-9a-f]{20}$",
        )
    qualification_replica = _integer(
        receipt.get("qualification_replica"),
        "receipt.qualification_replica",
        findings,
        minimum=1,
    )
    if (
        qualification_replica is not None
        and qualification_replica not in EXPECTED_QUALIFICATION_REPLICAS
    ):
        _error(
            findings,
            "receipt.qualification_replica",
            "must identify one of the profile-authorized qualification replicas",
        )
    attempt = _integer(receipt.get("attempt"), "receipt.attempt", findings, minimum=1)
    if attempt is not None and attempt != 1:
        _error(
            findings,
            "receipt.attempt",
            "Workstation Control qualification permits only attempt 1",
        )
    if receipt.get("retry_of") is not None:
        _error(
            findings,
            "receipt.retry_of",
            "automatic retries are forbidden by qualification",
        )
    _validate_operational_evidence(
        receipt.get("operational_evidence"),
        findings,
        job_id=job_id,
        attempt_id=attempt_id,
        qualification_replica=qualification_replica,
        attempt=attempt,
    )

    outcome = receipt.get("outcome")
    if outcome not in RECEIPT_OUTCOMES:
        _error(
            findings,
            "receipt.outcome",
            f"must be one of {list(RECEIPT_OUTCOMES)}",
        )
    qualified = outcome == "qualified"
    partial_failure = outcome in PARTIAL_FAILURE_OUTCOMES
    _validate_failure_evidence(
        receipt.get("failure"),
        status=outcome,
        location="receipt.failure",
        findings=findings,
    )

    _validate_source_binding(
        receipt.get("source_binding"),
        findings,
        spec=spec,
        allow_partial=partial_failure,
    )
    environment = _validate_environment(
        receipt.get("environment"),
        findings,
        allow_missing=partial_failure,
    )
    host = _validate_host(
        receipt.get("host"),
        findings,
        require_qualification_minimums=qualified,
    )
    execution = _mapping(receipt.get("execution"), "receipt.execution", findings)
    if execution is not None:
        _exact_keys(execution, EXECUTION_KEYS, "receipt.execution", findings)
        if execution.get("sharded") is not False:
            _error(
                findings,
                "receipt.execution.sharded",
                "sharding is forbidden by the qualification profile",
            )
        if execution.get("shard_count") != 1:
            _error(
                findings,
                "receipt.execution.shard_count",
                "must equal one",
            )
        expected_complete = qualified
        if execution.get("qualification_complete") is not expected_complete:
            _error(
                findings,
                "receipt.execution.qualification_complete",
                f"must be {str(expected_complete).lower()} for outcome {outcome}",
            )

    python_executable: str | None = None
    if environment is not None and isinstance(
        environment.get("python_executable"), str
    ):
        python_executable = environment["python_executable"]
    host_memory_bytes: int | None = None
    if host is not None and isinstance(host.get("memory_total_bytes"), int):
        host_memory_bytes = host["memory_total_bytes"]
    steps = _validate_steps(
        receipt.get("steps"),
        findings,
        spec=spec,
        python_executable=python_executable,
        host_memory_bytes=host_memory_bytes,
        qualified=qualified,
    )
    step_ids = [step.get("step_id") for step in steps]
    if qualified:
        if tuple(step_ids) != EXPECTED_SEQUENCE:
            _error(
                findings,
                "receipt.steps",
                "qualified receipt requires the complete canonical sequence",
            )
        if any(step.get("outcome") != "passed" for step in steps):
            _error(
                findings,
                "receipt.steps",
                "every qualification step must pass",
            )
    elif step_ids != list(EXPECTED_SEQUENCE[: len(step_ids)]):
        _error(
            findings,
            "receipt.steps",
            "partial failure receipt must preserve a canonical sequence prefix",
        )
    step_derived_failures = {
        "verification_failed",
        "timed_out",
        "diagnostic_regression",
    }
    if outcome in step_derived_failures:
        if not steps or steps[-1].get("outcome") != outcome:
            _error(
                findings,
                "receipt.outcome",
                "must equal a final recorded non-passed step outcome",
            )
    elif not qualified and steps and steps[-1].get("outcome") != "passed":
        if steps[-1].get("outcome") != outcome:
            _error(
                findings,
                "receipt.outcome",
                "must equal the final recorded non-passed step outcome",
            )

    _validate_semantic_comparison(
        receipt.get("semantic_comparison"),
        findings,
        steps=steps,
        qualified=qualified,
    )
    _validate_state_integrity(
        receipt.get("state_integrity"),
        findings,
        allow_missing=partial_failure,
    )
    if receipt.get("proof_boundary") != EXPECTED_PROOF_BOUNDARY:
        _error(
            findings,
            "receipt.proof_boundary",
            "must match the finite-evidence boundary exactly",
        )
    return ValidationResult(
        findings=tuple(findings),
        counts={"steps": len(steps)},
    )


def validate_receipt_bundle(
    receipt: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    repo_root: Path,
) -> ValidationResult:
    """Validate the aggregate receipt and its hash-bound operational evidence."""

    aggregate = validate_receipt(receipt, profile)
    findings = list(aggregate.findings)
    try:
        spec = qualification_spec(profile)
    except QualificationContractError:
        return aggregate
    (
        operational_count,
        bootstrap_count,
        collection_attestation_count,
    ) = _validate_operational_receipt_bundle(
        receipt,
        spec=spec,
        repo_root=repo_root,
        findings=findings,
    )
    return ValidationResult(
        findings=tuple(findings),
        counts={
            **aggregate.counts,
            "operational_receipts": operational_count,
            "bootstrap_receipts": bootstrap_count,
            "collection_attestations": collection_attestation_count,
        },
    )


def _infer_repo_root(profile_path: Path) -> Path | None:
    resolved = profile_path.resolve()
    for version in (1, 2):
        expected = Path(
            "systems/mathematical_research/contracts/"
            f"rh_remote_execution_qualification_profile.v{version}.json"
        )
        for parent in resolved.parents:
            if (parent / expected).resolve() == resolved:
                return parent
    return None


def validate_receipt_file(
    receipt_path: Path,
    profile_path: Path,
    *,
    repo_root: Path | None = None,
) -> ValidationResult:
    profile, profile_findings = _load_json_object(profile_path)
    receipt, receipt_findings = _load_json_object(receipt_path)
    findings = profile_findings + receipt_findings
    if profile is None or receipt is None:
        return ValidationResult(tuple(findings), {"steps": 0})
    root = (
        repo_root.resolve() if repo_root is not None else _infer_repo_root(profile_path)
    )
    if root is None:
        _error(
            findings,
            str(profile_path),
            "cannot infer repository root for operational evidence validation",
        )
        return ValidationResult(tuple(findings), {"steps": 0})
    result = validate_receipt_bundle(receipt, profile, repo_root=root)
    return ValidationResult(
        findings=tuple(findings) + result.findings,
        counts=result.counts,
    )


def _canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _workstation_json_sha256(value: Any) -> str:
    data = (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _copy_json(value: Any) -> Any:
    return strict_json_loads(json.dumps(value, allow_nan=False))


def _json_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json_bytes(value)).hexdigest()


def qualification_artifact_sha256(payload: Mapping[str, Any]) -> str:
    """Return the digest produced by the canonical qualification writer."""

    return _json_sha256(payload)


def _raise_for_findings(
    findings: Sequence[Finding],
    *,
    context: str,
) -> None:
    errors = [item for item in findings if item.severity == "ERROR"]
    if not errors:
        return
    detail = "; ".join(f"{item.location}: {item.message}" for item in errors[:8])
    if len(errors) > 8:
        detail += f"; plus {len(errors) - 8} more error(s)"
    raise QualificationContractError(f"{context}: {detail}")


def _load_unbound_repo_json(
    *,
    repo_root: Path,
    relative_path: str,
    location: str,
    path_pattern: re.Pattern[str],
) -> tuple[Mapping[str, Any], str]:
    findings: list[Finding] = []
    if not path_pattern.fullmatch(relative_path):
        _error(
            findings,
            location,
            "must use the canonical qualification artifact path",
        )
    path = _resolve_repo_file(
        repo_root,
        relative_path,
        location,
        findings,
        expected_relative_path=relative_path,
    )
    _raise_for_findings(findings, context="unsafe qualification artifact")
    assert path is not None
    payload, load_findings = _load_json_object(path)
    _raise_for_findings(
        load_findings,
        context="invalid qualification artifact JSON",
    )
    assert payload is not None
    return payload, _sha256_file(path)


def aggregate_receipt_relative_path(
    qualification_replica: int,
    attempt_id: str,
) -> str:
    """Return the one canonical artifact path for a Math aggregate receipt."""

    if qualification_replica not in EXPECTED_QUALIFICATION_REPLICAS:
        raise QualificationContractError(
            "qualification replica must be exactly one of 1, 2, or 3"
        )
    if not ATTEMPT_ID_RE.fullmatch(attempt_id):
        raise QualificationContractError(
            "attempt id must use the canonical rca identifier"
        )
    return (
        "artifacts/mathematical_research/remote_compute/aggregates/"
        f"replica-{qualification_replica}/{attempt_id}/"
        "qualification-receipt.json"
    )


def qualification_set_receipt_relative_path(set_id: str) -> str:
    """Return the canonical artifact path for one qualification-set receipt."""

    if not QUALIFICATION_SET_ID_RE.fullmatch(set_id):
        raise QualificationContractError(
            "qualification set id must use the canonical rqs identifier"
        )
    return (
        "artifacts/mathematical_research/remote_compute/qualification-sets/"
        f"{set_id}/qualification-set.json"
    )


def write_qualification_artifact(
    *,
    repo_root: Path,
    relative_path: str,
    payload: Mapping[str, Any],
) -> tuple[Path, str]:
    """Atomically write only beneath the ignored Math qualification artifact root."""

    if not (
        AGGREGATE_RECEIPT_PATH_RE.fullmatch(relative_path)
        or QUALIFICATION_SET_RECEIPT_PATH_RE.fullmatch(relative_path)
    ):
        raise QualificationContractError(
            "qualification builders may write only their canonical ignored "
            "artifact paths"
        )
    pure = PurePosixPath(relative_path)
    if tuple(pure.parts[: len(QUALIFICATION_ARTIFACT_ROOT.parts)]) != tuple(
        QUALIFICATION_ARTIFACT_ROOT.parts
    ):
        raise QualificationContractError(
            "qualification output path is outside the canonical artifact root"
        )
    root = repo_root.resolve()
    current = root
    for part in pure.parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise QualificationContractError(
                "qualification output path must not traverse symlinks"
            )
    parent = root.joinpath(*pure.parts[:-1])
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink():
        raise QualificationContractError(
            "qualification output directory must not be a symlink"
        )
    resolved_parent = parent.resolve()
    try:
        resolved_parent.relative_to(root)
    except ValueError as exc:
        raise QualificationContractError(
            "qualification output path escapes the repository root"
        ) from exc
    target = resolved_parent / pure.name
    if target.is_symlink():
        raise QualificationContractError(
            "qualification output file must not be a symlink"
        )
    data = _canonical_json_bytes(payload)
    digest = qualification_artifact_sha256(payload)
    if target.exists():
        existing = target.read_bytes()
        if existing != data:
            raise QualificationContractError(
                "canonical qualification artifact already exists with different bytes"
            )
        return target, digest
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{pure.name}.",
            suffix=".tmp",
            dir=resolved_parent,
            delete=False,
        ) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            temporary_name = handle.name
        os.replace(temporary_name, target)
    finally:
        if temporary_name is not None:
            temporary = Path(temporary_name)
            if temporary.exists():
                temporary.unlink()
    return target, digest


def build_aggregate_receipt(
    *,
    repo_root: Path,
    profile: Mapping[str, Any],
    operational_receipt_path: str,
) -> tuple[dict[str, Any], str]:
    """Build one Math aggregate from one persisted Workstation receipt chain."""

    profile_result = validate_profile(profile)
    _raise_for_findings(
        profile_result.findings,
        context="invalid qualification profile",
    )
    spec = qualification_spec(profile)
    operational, operational_sha256 = _load_unbound_repo_json(
        repo_root=repo_root,
        relative_path=operational_receipt_path,
        location="operational_receipt.path",
        path_pattern=WORKSTATION_RECEIPT_PATH_RE,
    )
    findings: list[Finding] = []
    bootstrap_path = operational.get("bootstrap_receipt_path")
    bootstrap = _load_hash_bound_json(
        repo_root=repo_root,
        relative_path=bootstrap_path,
        expected_sha256=operational.get("bootstrap_receipt_sha256"),
        location="operational_receipt.bootstrap_receipt",
        findings=findings,
        expected_relative_path=(
            bootstrap_path if isinstance(bootstrap_path, str) else None
        ),
    )
    _raise_for_findings(
        findings,
        context="invalid Workstation bootstrap binding",
    )
    assert bootstrap is not None
    try:
        source_commit = str(operational["source_commit"])
        authority_hashes = _copy_json(operational["authority_hashes"])
        qualification_replica = int(operational["qualification_replica"])
        attempt = int(operational["attempt"])
        attempt_id = str(operational["attempt_id"])
        operational_integrity = operational["state_integrity"]
        partial_failure = operational["status"] in PARTIAL_FAILURE_OUTCOMES
        if operational_integrity is None:
            aggregate_integrity = None
        else:
            aggregate_integrity = {
                "proof_state_writes": bool(operational_integrity["proof_state_writes"]),
                "changed_tracked_paths": _copy_json(
                    operational_integrity["changed_tracked_paths"]
                ),
                "source_manifest_verified_after": bool(
                    operational_integrity["source_tree_clean_after"]
                ),
                "protected_path_hashes": _copy_json(
                    operational_integrity["protected_path_hashes"]
                ),
            }
        aggregate = {
            "schema_version": spec.version,
            "kind": RECEIPT_KIND,
            "profile_id": spec.profile_id,
            "job_id": str(operational["job_id"]),
            "attempt_id": attempt_id,
            "qualification_replica": qualification_replica,
            "attempt": attempt,
            "retry_of": None,
            "purpose": RECEIPT_PURPOSE,
            "outcome": str(operational["status"]),
            "source_binding": {
                "requested_commit_sha": source_commit,
                "pushed_commit_sha": source_commit,
                "checked_out_commit_sha": source_commit,
                "commit_was_pushed": True,
                "source_delivery": str(operational["source_delivery"]),
                "controller_worktree_included": bool(
                    operational["controller_worktree_included"]
                ),
                "source_manifest_verified_before": (None if partial_failure else True),
                "expected_sha256": _copy_json(authority_hashes),
                "observed_sha256": (
                    None if partial_failure else _copy_json(authority_hashes)
                ),
            },
            "environment": _copy_json(operational["environment"]),
            "host": {
                "vcpu_count": int(bootstrap["vcpu_count"]),
                "memory_total_bytes": int(bootstrap["memory_total_bytes"]),
                "disk_total_bytes": int(bootstrap["disk_total_bytes"]),
            },
            "operational_evidence": {
                "owner": "workstation_control",
                "aggregate_role": "mathematical_qualification_summary",
                "attempt_receipts": [
                    {
                        "job_id": str(operational["job_id"]),
                        "attempt_id": attempt_id,
                        "qualification_replica": qualification_replica,
                        "attempt": attempt,
                        "path": operational_receipt_path,
                        "sha256": operational_sha256,
                    }
                ],
            },
            "execution": {
                "sharded": False,
                "shard_count": 1,
                "qualification_complete": (
                    operational["status"] == QUALIFICATION_SET_STATUS
                ),
            },
            "steps": _copy_json(operational["steps"]),
            "semantic_comparison": _copy_json(operational["semantic_comparison"]),
            "state_integrity": aggregate_integrity,
            "failure": _copy_json(operational["failure"]),
            "proof_boundary": _copy_json(operational["proof_boundary"]),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise QualificationContractError(
            f"Workstation receipt cannot form a Math aggregate: {exc}"
        ) from exc
    result = validate_receipt_bundle(
        aggregate,
        profile,
        repo_root=repo_root,
    )
    _raise_for_findings(
        result.findings,
        context="built aggregate receipt is invalid",
    )
    output_path = aggregate_receipt_relative_path(
        qualification_replica,
        attempt_id,
    )
    return aggregate, output_path


def _qualification_set_identity(
    replicas: Sequence[Mapping[str, Any]],
    common_binding: Mapping[str, Any],
    spec: QualificationSpec,
) -> str:
    material = {
        "profile_id": spec.profile_id,
        "replicas": replicas,
        "common_binding": common_binding,
    }
    return "rqs-" + _json_sha256(material)[:20]


def _expected_set_common_binding(
    *,
    aggregate: Mapping[str, Any],
    operational: Mapping[str, Any],
) -> dict[str, Any]:
    source_binding = aggregate["source_binding"]
    authority_hashes = source_binding["expected_sha256"]
    semantic = aggregate["semantic_comparison"]
    return {
        "source_commit": source_binding["checked_out_commit_sha"],
        "authority_hashes": _copy_json(authority_hashes),
        "qualification_profile_sha256": authority_hashes["qualification_profile"],
        "qualification_receipt_schema_sha256": authority_hashes["receipt_schema"],
        "workstation_profile_id": operational["profile_id"],
        "workstation_profile_sha256": operational["profile_sha256"],
        "bootstrap_receipt_path": operational["bootstrap_receipt_path"],
        "bootstrap_receipt_sha256": operational["bootstrap_receipt_sha256"],
        "bootstrap_host_key_fingerprint": operational["bootstrap_host_key_fingerprint"],
        "environment_sha256": _json_sha256(aggregate["environment"]),
        "host_sha256": _json_sha256(aggregate["host"]),
        "isolation_sha256": _json_sha256(operational["isolation"]),
        "proof_boundary_sha256": _json_sha256(aggregate["proof_boundary"]),
        "semantic_normalization": semantic["normalization"],
        "exact_semantic_sha256": semantic["first_sha256"],
    }


def _load_chain_for_set_builder(
    *,
    repo_root: Path,
    profile: Mapping[str, Any],
    aggregate_path: str,
) -> tuple[
    Mapping[str, Any],
    str,
    Mapping[str, Any],
    Mapping[str, Any],
]:
    aggregate, aggregate_sha256 = _load_unbound_repo_json(
        repo_root=repo_root,
        relative_path=aggregate_path,
        location="aggregate_receipt.path",
        path_pattern=AGGREGATE_RECEIPT_PATH_RE,
    )
    result = validate_receipt_bundle(
        aggregate,
        profile,
        repo_root=repo_root,
    )
    _raise_for_findings(
        result.findings,
        context="aggregate receipt bundle is invalid",
    )
    reference = aggregate["operational_evidence"]["attempt_receipts"][0]
    findings: list[Finding] = []
    operational = _load_hash_bound_json(
        repo_root=repo_root,
        relative_path=reference["path"],
        expected_sha256=reference["sha256"],
        location="aggregate_receipt.operational_receipt",
        findings=findings,
        expected_relative_path=reference["path"],
    )
    _raise_for_findings(
        findings,
        context="aggregate operational receipt is invalid",
    )
    assert operational is not None
    findings = []
    bootstrap = _load_hash_bound_json(
        repo_root=repo_root,
        relative_path=operational["bootstrap_receipt_path"],
        expected_sha256=operational["bootstrap_receipt_sha256"],
        location="aggregate_receipt.bootstrap_receipt",
        findings=findings,
        expected_relative_path=operational["bootstrap_receipt_path"],
    )
    _raise_for_findings(
        findings,
        context="aggregate bootstrap receipt is invalid",
    )
    assert bootstrap is not None
    expected_path = aggregate_receipt_relative_path(
        int(aggregate["qualification_replica"]),
        str(aggregate["attempt_id"]),
    )
    if aggregate_path != expected_path:
        raise QualificationContractError(
            "aggregate receipt path does not match its replica and attempt"
        )
    return aggregate, aggregate_sha256, operational, bootstrap


def build_qualification_set_receipt(
    *,
    repo_root: Path,
    profile: Mapping[str, Any],
    aggregate_receipt_paths: Sequence[str],
) -> tuple[dict[str, Any], str]:
    """Build the qualified three-replica closeout from existing receipt chains."""

    profile_result = validate_profile(profile)
    _raise_for_findings(
        profile_result.findings,
        context="invalid qualification profile",
    )
    spec = qualification_spec(profile)
    if len(aggregate_receipt_paths) != 3:
        raise QualificationContractError(
            "qualification set requires exactly three aggregate receipts"
        )
    if len(set(aggregate_receipt_paths)) != 3:
        raise QualificationContractError(
            "qualification set cannot contain duplicate aggregate paths"
        )
    chains: list[
        tuple[
            Mapping[str, Any],
            str,
            Mapping[str, Any],
            Mapping[str, Any],
        ]
    ] = []
    for aggregate_path in aggregate_receipt_paths:
        chains.append(
            _load_chain_for_set_builder(
                repo_root=repo_root,
                profile=profile,
                aggregate_path=aggregate_path,
            )
        )
    chains.sort(key=lambda item: int(item[0]["qualification_replica"]))
    replicas = [int(item[0]["qualification_replica"]) for item in chains]
    if replicas != list(EXPECTED_QUALIFICATION_REPLICAS):
        raise QualificationContractError(
            "qualification set must contain replicas exactly 1, 2, and 3"
        )
    replica_references: list[dict[str, Any]] = []
    for aggregate, aggregate_sha256, operational, _bootstrap in chains:
        operational_reference = aggregate["operational_evidence"]["attempt_receipts"][0]
        replica_references.append(
            {
                "qualification_replica": aggregate["qualification_replica"],
                "job_id": aggregate["job_id"],
                "attempt_id": aggregate["attempt_id"],
                "attempt": aggregate["attempt"],
                "retry_of": aggregate["retry_of"],
                "aggregate_receipt": {
                    "path": aggregate_receipt_relative_path(
                        int(aggregate["qualification_replica"]),
                        str(aggregate["attempt_id"]),
                    ),
                    "sha256": aggregate_sha256,
                },
                "operational_receipt": {
                    "path": operational_reference["path"],
                    "sha256": operational_reference["sha256"],
                },
                "bootstrap_receipt": {
                    "path": operational["bootstrap_receipt_path"],
                    "sha256": operational["bootstrap_receipt_sha256"],
                },
                "bootstrap_host_key_fingerprint": operational[
                    "bootstrap_host_key_fingerprint"
                ],
            }
        )
    common_binding = _expected_set_common_binding(
        aggregate=chains[0][0],
        operational=chains[0][2],
    )
    set_id = _qualification_set_identity(
        replica_references,
        common_binding,
        spec,
    )
    receipt = {
        "schema_version": spec.version,
        "kind": QUALIFICATION_SET_KIND,
        "set_id": set_id,
        "profile_id": spec.profile_id,
        "status": QUALIFICATION_SET_STATUS,
        "qualification_complete": True,
        "replicas": replica_references,
        "common_binding": common_binding,
        "state_integrity": {
            "proof_state_writes": False,
            "changed_tracked_paths": [],
        },
        "proof_boundary": _copy_json(EXPECTED_PROOF_BOUNDARY),
    }
    result = validate_qualification_set_receipt(
        receipt,
        profile,
        repo_root=repo_root,
    )
    _raise_for_findings(
        result.findings,
        context="built qualification set is invalid",
    )
    return receipt, qualification_set_receipt_relative_path(set_id)


def _validate_set_artifact_reference(
    value: Any,
    *,
    location: str,
    findings: list[Finding],
    path_pattern: re.Pattern[str],
) -> Mapping[str, Any] | None:
    reference = _mapping(value, location, findings)
    if reference is None:
        return None
    _exact_keys(
        reference,
        QUALIFICATION_SET_ARTIFACT_REFERENCE_KEYS,
        location,
        findings,
    )
    path = _string(reference.get("path"), f"{location}.path", findings)
    if path is not None and not path_pattern.fullmatch(path):
        _error(
            findings,
            f"{location}.path",
            "must use the canonical artifact path",
        )
    _sha256(reference.get("sha256"), f"{location}.sha256", findings)
    return reference


def validate_qualification_set_receipt(
    receipt: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    repo_root: Path,
) -> ValidationResult:
    """Validate a qualified set and every aggregate, operational, and bootstrap file."""

    findings = list(validate_profile(profile).findings)
    if findings:
        return ValidationResult(tuple(findings), {"replicas": 0})
    spec = qualification_spec(profile)
    _exact_keys(
        receipt,
        QUALIFICATION_SET_TOP_LEVEL_KEYS,
        "qualification_set",
        findings,
    )
    expected_scalars = {
        "schema_version": spec.version,
        "kind": QUALIFICATION_SET_KIND,
        "profile_id": spec.profile_id,
        "status": QUALIFICATION_SET_STATUS,
        "qualification_complete": True,
    }
    for key, expected in expected_scalars.items():
        if receipt.get(key) != expected:
            _error(
                findings,
                f"qualification_set.{key}",
                f"must equal {expected!r}",
            )
    set_id = _string(
        receipt.get("set_id"),
        "qualification_set.set_id",
        findings,
    )
    if set_id is not None and not QUALIFICATION_SET_ID_RE.fullmatch(set_id):
        _error(
            findings,
            "qualification_set.set_id",
            "must use the canonical rqs identifier",
        )
    replica_values = _list(
        receipt.get("replicas"),
        "qualification_set.replicas",
        findings,
    )
    if len(replica_values) != 3:
        _error(
            findings,
            "qualification_set.replicas",
            "must contain exactly three replica references",
        )
    chains: list[
        tuple[
            Mapping[str, Any],
            Mapping[str, Any],
            Mapping[str, Any],
            Mapping[str, Any],
        ]
    ] = []
    observed_replica_ids: list[int] = []
    observed_job_ids: list[str] = []
    observed_attempt_ids: list[str] = []
    observed_aggregate_paths: list[str] = []
    for index, raw_replica in enumerate(replica_values):
        location = f"qualification_set.replicas[{index}]"
        replica = _mapping(raw_replica, location, findings)
        if replica is None:
            continue
        _exact_keys(
            replica,
            QUALIFICATION_SET_REPLICA_KEYS,
            location,
            findings,
        )
        qualification_replica = _integer(
            replica.get("qualification_replica"),
            f"{location}.qualification_replica",
            findings,
            minimum=1,
        )
        expected_replica = index + 1
        if qualification_replica != expected_replica:
            _error(
                findings,
                f"{location}.qualification_replica",
                f"must equal ordered replica {expected_replica}",
            )
        if qualification_replica is not None:
            observed_replica_ids.append(qualification_replica)
        job_id = _string(
            replica.get("job_id"),
            f"{location}.job_id",
            findings,
        )
        if job_id is not None:
            observed_job_ids.append(job_id)
            if not WORKSTATION_JOB_ID_RE.fullmatch(job_id):
                _error(
                    findings,
                    f"{location}.job_id",
                    "must use the canonical rcj identifier",
                )
        attempt_id = _string(
            replica.get("attempt_id"),
            f"{location}.attempt_id",
            findings,
        )
        if attempt_id is not None:
            observed_attempt_ids.append(attempt_id)
            if not ATTEMPT_ID_RE.fullmatch(attempt_id):
                _error(
                    findings,
                    f"{location}.attempt_id",
                    "must use the canonical rca identifier",
                )
        if replica.get("attempt") != 1:
            _error(
                findings,
                f"{location}.attempt",
                "qualification sets permit only attempt 1",
            )
        if replica.get("retry_of") is not None:
            _error(
                findings,
                f"{location}.retry_of",
                "qualification sets forbid retries",
            )
        aggregate_reference = _validate_set_artifact_reference(
            replica.get("aggregate_receipt"),
            location=f"{location}.aggregate_receipt",
            findings=findings,
            path_pattern=AGGREGATE_RECEIPT_PATH_RE,
        )
        operational_reference = _validate_set_artifact_reference(
            replica.get("operational_receipt"),
            location=f"{location}.operational_receipt",
            findings=findings,
            path_pattern=WORKSTATION_RECEIPT_PATH_RE,
        )
        bootstrap_reference = _validate_set_artifact_reference(
            replica.get("bootstrap_receipt"),
            location=f"{location}.bootstrap_receipt",
            findings=findings,
            path_pattern=BOOTSTRAP_RECEIPT_PATH_RE,
        )
        fingerprint = replica.get("bootstrap_host_key_fingerprint")
        if not isinstance(fingerprint, str) or not BOOTSTRAP_HOST_KEY_RE.fullmatch(
            fingerprint
        ):
            _error(
                findings,
                f"{location}.bootstrap_host_key_fingerprint",
                "must be a canonical SHA-256 SSH host-key fingerprint",
            )
        if (
            aggregate_reference is None
            or operational_reference is None
            or bootstrap_reference is None
            or qualification_replica is None
            or attempt_id is None
        ):
            continue
        aggregate_path = aggregate_reference.get("path")
        if isinstance(aggregate_path, str):
            observed_aggregate_paths.append(aggregate_path)
        expected_aggregate_path = (
            aggregate_receipt_relative_path(
                qualification_replica,
                attempt_id,
            )
            if qualification_replica in EXPECTED_QUALIFICATION_REPLICAS
            and ATTEMPT_ID_RE.fullmatch(attempt_id)
            else None
        )
        aggregate = _load_hash_bound_json(
            repo_root=repo_root,
            relative_path=aggregate_reference.get("path"),
            expected_sha256=aggregate_reference.get("sha256"),
            location=f"{location}.aggregate_receipt",
            findings=findings,
            expected_relative_path=expected_aggregate_path,
        )
        if aggregate is None:
            continue
        bundle_result = validate_receipt_bundle(
            aggregate,
            profile,
            repo_root=repo_root,
        )
        for finding in bundle_result.errors:
            _error(
                findings,
                f"{location}.aggregate_bundle.{finding.location}",
                finding.message,
            )
        identity_bindings = {
            "qualification_replica": qualification_replica,
            "job_id": job_id,
            "attempt_id": attempt_id,
            "attempt": 1,
            "retry_of": None,
        }
        for key, expected in identity_bindings.items():
            if aggregate.get(key) != expected:
                _error(
                    findings,
                    f"{location}.aggregate_receipt.{key}",
                    "must match the set replica binding",
                )
        if aggregate.get("outcome") != QUALIFICATION_SET_STATUS:
            _error(
                findings,
                f"{location}.aggregate_receipt.outcome",
                "every set replica must be qualified",
            )
        if aggregate.get("failure") is not None:
            _error(
                findings,
                f"{location}.aggregate_receipt.failure",
                "a qualification set cannot include terminal failure evidence",
            )
        if not isinstance(aggregate.get("environment"), Mapping):
            _error(
                findings,
                f"{location}.aggregate_receipt.environment",
                "a qualification set requires complete environment evidence",
            )
        if not isinstance(aggregate.get("state_integrity"), Mapping):
            _error(
                findings,
                f"{location}.aggregate_receipt.state_integrity",
                "a qualification set requires complete state-integrity evidence",
            )
        aggregate_source = aggregate.get("source_binding")
        if not isinstance(aggregate_source, Mapping) or (
            aggregate_source.get("source_manifest_verified_before") is not True
            or not isinstance(aggregate_source.get("observed_sha256"), Mapping)
        ):
            _error(
                findings,
                f"{location}.aggregate_receipt.source_binding",
                "a qualification set requires complete observed source evidence",
            )
        execution = aggregate.get("execution")
        if (
            not isinstance(execution, Mapping)
            or execution.get("qualification_complete") is not True
        ):
            _error(
                findings,
                f"{location}.aggregate_receipt.execution",
                "every set replica must be qualification-complete",
            )
        aggregate_evidence = aggregate.get("operational_evidence")
        aggregate_operational_reference: Mapping[str, Any] | None = None
        if isinstance(aggregate_evidence, Mapping):
            refs = aggregate_evidence.get("attempt_receipts")
            if (
                isinstance(refs, list)
                and len(refs) == 1
                and isinstance(refs[0], Mapping)
            ):
                aggregate_operational_reference = refs[0]
        if aggregate_operational_reference is None:
            _error(
                findings,
                f"{location}.aggregate_receipt.operational_evidence",
                "must contain one operational receipt reference",
            )
            continue
        for key in ("path", "sha256"):
            if operational_reference.get(key) != (
                aggregate_operational_reference.get(key)
            ):
                _error(
                    findings,
                    f"{location}.operational_receipt.{key}",
                    "must match the aggregate operational reference",
                )
        expected_operational_path = (
            "artifacts/workstation_control/remote_compute/collected/"
            f"{attempt_id}/receipt.json"
        )
        operational = _load_hash_bound_json(
            repo_root=repo_root,
            relative_path=operational_reference.get("path"),
            expected_sha256=operational_reference.get("sha256"),
            location=f"{location}.operational_receipt",
            findings=findings,
            expected_relative_path=expected_operational_path,
        )
        if operational is None:
            continue
        for evidence_key in ("environment", "isolation", "state_integrity"):
            if not isinstance(operational.get(evidence_key), Mapping):
                _error(
                    findings,
                    f"{location}.operational_receipt.{evidence_key}",
                    (
                        "a qualification set requires complete Workstation "
                        f"{evidence_key.replace('_', '-')} evidence"
                    ),
                )
        if operational.get("failure") is not None:
            _error(
                findings,
                f"{location}.operational_receipt.failure",
                "a qualification set cannot include a failed Workstation receipt",
            )
        for key in ("path", "sha256"):
            operational_value = operational.get(
                "bootstrap_receipt_path"
                if key == "path"
                else "bootstrap_receipt_sha256"
            )
            if bootstrap_reference.get(key) != operational_value:
                _error(
                    findings,
                    f"{location}.bootstrap_receipt.{key}",
                    "must match the operational bootstrap binding",
                )
        if fingerprint != operational.get("bootstrap_host_key_fingerprint"):
            _error(
                findings,
                f"{location}.bootstrap_host_key_fingerprint",
                "must match the operational bootstrap host key",
            )
        bootstrap_path = bootstrap_reference.get("path")
        bootstrap = _load_hash_bound_json(
            repo_root=repo_root,
            relative_path=bootstrap_path,
            expected_sha256=bootstrap_reference.get("sha256"),
            location=f"{location}.bootstrap_receipt",
            findings=findings,
            expected_relative_path=(
                bootstrap_path if isinstance(bootstrap_path, str) else None
            ),
        )
        if bootstrap is None:
            continue
        chains.append((replica, aggregate, operational, bootstrap))
    uniqueness_checks = (
        (
            observed_replica_ids,
            "qualification_set.replicas",
            "replica identities",
        ),
        (observed_job_ids, "qualification_set.replicas", "job identities"),
        (
            observed_attempt_ids,
            "qualification_set.replicas",
            "attempt identities",
        ),
        (
            observed_aggregate_paths,
            "qualification_set.replicas",
            "aggregate paths",
        ),
    )
    for values, location, label in uniqueness_checks:
        if len(values) != len(set(values)):
            _error(findings, location, f"must not duplicate {label}")

    common = _mapping(
        receipt.get("common_binding"),
        "qualification_set.common_binding",
        findings,
    )
    if common is not None:
        _exact_keys(
            common,
            QUALIFICATION_SET_COMMON_BINDING_KEYS,
            "qualification_set.common_binding",
            findings,
        )
        _git_sha1(
            common.get("source_commit"),
            "qualification_set.common_binding.source_commit",
            findings,
        )
        authority = _mapping(
            common.get("authority_hashes"),
            "qualification_set.common_binding.authority_hashes",
            findings,
        )
        if authority is not None:
            _exact_keys(
                authority,
                set(spec.hash_bindings),
                "qualification_set.common_binding.authority_hashes",
                findings,
            )
            for key in spec.hash_bindings:
                _sha256(
                    authority.get(key),
                    (f"qualification_set.common_binding.authority_hashes.{key}"),
                    findings,
                )
        for key in (
            "qualification_profile_sha256",
            "qualification_receipt_schema_sha256",
            "workstation_profile_sha256",
            "bootstrap_receipt_sha256",
            "environment_sha256",
            "host_sha256",
            "isolation_sha256",
            "proof_boundary_sha256",
            "exact_semantic_sha256",
        ):
            _sha256(
                common.get(key),
                f"qualification_set.common_binding.{key}",
                findings,
            )
        if common.get("workstation_profile_id") != WORKSTATION_PROFILE_ID:
            _error(
                findings,
                "qualification_set.common_binding.workstation_profile_id",
                "must match the canonical Workstation profile",
            )
        common_bootstrap_path = common.get("bootstrap_receipt_path")
        if not isinstance(
            common_bootstrap_path, str
        ) or not BOOTSTRAP_RECEIPT_PATH_RE.fullmatch(common_bootstrap_path):
            _error(
                findings,
                "qualification_set.common_binding.bootstrap_receipt_path",
                "must use the canonical bootstrap receipt path",
            )
        common_fingerprint = common.get("bootstrap_host_key_fingerprint")
        if not isinstance(
            common_fingerprint, str
        ) or not BOOTSTRAP_HOST_KEY_RE.fullmatch(common_fingerprint):
            _error(
                findings,
                ("qualification_set.common_binding.bootstrap_host_key_fingerprint"),
                "must be a canonical SHA-256 SSH host-key fingerprint",
            )
        if common.get("semantic_normalization") != EXPECTED_COMPARISON["normalization"]:
            _error(
                findings,
                "qualification_set.common_binding.semantic_normalization",
                "must match the canonical exact-output normalization",
            )

    if len(chains) == 3 and common is not None:
        first_replica, first_aggregate, first_operational, first_bootstrap = chains[0]
        del first_replica, first_bootstrap
        expected_common = _expected_set_common_binding(
            aggregate=first_aggregate,
            operational=first_operational,
        )
        for key, expected in expected_common.items():
            if common.get(key) != expected:
                _error(
                    findings,
                    f"qualification_set.common_binding.{key}",
                    "must match the first fully validated replica chain",
                )
        first_source = first_aggregate["source_binding"]
        first_environment = first_aggregate["environment"]
        first_host = first_aggregate["host"]
        first_isolation = first_operational["isolation"]
        first_proof_boundary = first_aggregate["proof_boundary"]
        first_semantic = first_aggregate["semantic_comparison"]
        first_wc_profile = (
            first_operational["profile_id"],
            first_operational["profile_sha256"],
        )
        first_bootstrap_binding = (
            first_operational["bootstrap_receipt_path"],
            first_operational["bootstrap_receipt_sha256"],
            first_operational["bootstrap_host_key_fingerprint"],
        )
        for index, (_replica, aggregate, operational, _bootstrap) in enumerate(
            chains[1:],
            start=1,
        ):
            comparisons = (
                (
                    aggregate["source_binding"]["checked_out_commit_sha"],
                    first_source["checked_out_commit_sha"],
                    "source commit",
                ),
                (
                    aggregate["source_binding"]["expected_sha256"],
                    first_source["expected_sha256"],
                    "authority hashes",
                ),
                (
                    aggregate["source_binding"]["observed_sha256"],
                    first_source["observed_sha256"],
                    "observed authority hashes",
                ),
                (
                    aggregate["environment"],
                    first_environment,
                    "environment",
                ),
                (aggregate["host"], first_host, "host"),
                (
                    operational["isolation"],
                    first_isolation,
                    "isolation",
                ),
                (
                    aggregate["proof_boundary"],
                    first_proof_boundary,
                    "proof boundary",
                ),
                (
                    (
                        operational["profile_id"],
                        operational["profile_sha256"],
                    ),
                    first_wc_profile,
                    "Workstation profile",
                ),
                (
                    (
                        operational["bootstrap_receipt_path"],
                        operational["bootstrap_receipt_sha256"],
                        operational["bootstrap_host_key_fingerprint"],
                    ),
                    first_bootstrap_binding,
                    "bootstrap binding",
                ),
                (
                    aggregate["semantic_comparison"]["normalization"],
                    first_semantic["normalization"],
                    "semantic normalization",
                ),
                (
                    aggregate["semantic_comparison"]["first_sha256"],
                    first_semantic["first_sha256"],
                    "normalized exact semantic digest",
                ),
            )
            for actual, expected, label in comparisons:
                if actual != expected:
                    _error(
                        findings,
                        f"qualification_set.replicas[{index}]",
                        f"must match the common {label}",
                    )

    state_integrity = _mapping(
        receipt.get("state_integrity"),
        "qualification_set.state_integrity",
        findings,
    )
    if state_integrity is not None:
        _exact_keys(
            state_integrity,
            QUALIFICATION_SET_STATE_INTEGRITY_KEYS,
            "qualification_set.state_integrity",
            findings,
        )
        if state_integrity.get("proof_state_writes") is not False:
            _error(
                findings,
                "qualification_set.state_integrity.proof_state_writes",
                "qualification closeout cannot write proof state",
            )
        if state_integrity.get("changed_tracked_paths") != []:
            _error(
                findings,
                "qualification_set.state_integrity.changed_tracked_paths",
                "qualification closeout must not change tracked paths",
            )
    if receipt.get("proof_boundary") != EXPECTED_PROOF_BOUNDARY:
        _error(
            findings,
            "qualification_set.proof_boundary",
            "must match the finite-evidence boundary exactly",
        )
    if (
        common is not None
        and len(replica_values) == 3
        and all(isinstance(item, Mapping) for item in replica_values)
    ):
        expected_set_id = _qualification_set_identity(
            replica_values,
            common,
            spec,
        )
        if receipt.get("set_id") != expected_set_id:
            _error(
                findings,
                "qualification_set.set_id",
                "must be derived from the exact replica and common bindings",
            )
    return ValidationResult(
        findings=tuple(findings),
        counts={
            "replicas": len(replica_values),
            "aggregate_receipts": len(chains),
            "operational_receipts": len(chains),
            "bootstrap_receipts": len(chains),
        },
    )


def qualification_artifact_profile_version(*, artifact_path: str, repo_root: Path) -> int:
    """Select a historical/current reader from an exact canonical artifact identity."""

    if AGGREGATE_RECEIPT_PATH_RE.fullmatch(artifact_path):
        pattern, kind = AGGREGATE_RECEIPT_PATH_RE, RECEIPT_KIND
    elif QUALIFICATION_SET_RECEIPT_PATH_RE.fullmatch(artifact_path):
        pattern, kind = QUALIFICATION_SET_RECEIPT_PATH_RE, QUALIFICATION_SET_KIND
    else:
        raise QualificationContractError("must use a canonical qualification artifact path")
    artifact, _ = _load_unbound_repo_json(
        repo_root=repo_root, relative_path=artifact_path,
        location="qualification_artifact.path", path_pattern=pattern,
    )
    if artifact.get("kind") != kind:
        raise QualificationContractError("qualification artifact kind does not match its path")
    return qualification_spec(artifact).version


def validate_qualification_artifact_file(
    artifact_path: str,
    profile_path: Path,
    *,
    repo_root: Path,
) -> ValidationResult:
    """Validate one canonical aggregate or qualification-set artifact."""

    profile, profile_findings = _load_json_object(profile_path)
    if profile is None:
        return ValidationResult(tuple(profile_findings), {})
    findings = list(profile_findings)
    if AGGREGATE_RECEIPT_PATH_RE.fullmatch(artifact_path):
        aggregate, _digest = _load_unbound_repo_json(
            repo_root=repo_root,
            relative_path=artifact_path,
            location="aggregate_receipt.path",
            path_pattern=AGGREGATE_RECEIPT_PATH_RE,
        )
        result = validate_receipt_bundle(
            aggregate,
            profile,
            repo_root=repo_root,
        )
    elif QUALIFICATION_SET_RECEIPT_PATH_RE.fullmatch(artifact_path):
        qualification_set, _digest = _load_unbound_repo_json(
            repo_root=repo_root,
            relative_path=artifact_path,
            location="qualification_set.path",
            path_pattern=QUALIFICATION_SET_RECEIPT_PATH_RE,
        )
        result = validate_qualification_set_receipt(
            qualification_set,
            profile,
            repo_root=repo_root,
        )
    else:
        _error(
            findings,
            artifact_path,
            "path is not a canonical RH qualification artifact",
        )
        return ValidationResult(tuple(findings), {})
    return ValidationResult(
        findings=tuple(findings) + result.findings,
        counts=result.counts,
    )
