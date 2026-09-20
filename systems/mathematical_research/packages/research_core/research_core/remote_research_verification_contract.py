"""Read-only semantic validation for versioned RH research verification.

Workstation Control owns execution, isolation, collection, and the structural
JSON schemas.  This module supplies the independent Mathematical Research
interpretation gate: it freezes the source-defined job catalog, checks that a
receipt and its full-collection attestation describe the same exact finite run,
and refuses to turn any outcome into mathematical proof state.

The module is deliberately standard-library only.  It never executes a job,
writes research state, promotes a claim, or accepts caller-supplied commands.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping

from .validator import Finding, ValidationResult


PROFILE_SCHEMA_VERSION = 1
PROFILE_KIND = "rh_remote_research_verification_profile"
PROFILE_ID = "rh.remote_research_verification.v1"
PROFILE_RELATIVE_PATH = (
    "systems/mathematical_research/contracts/"
    "rh_remote_research_verification_profile.v1.json"
)
HOST_PROFILE_ID = "wc.remote_compute_profile.rh_linux"
RECEIPT_SCHEMA_VERSION = "wc.remote_compute_receipt.v2"
COLLECTION_SCHEMA_VERSION = "wc.remote_compute_collection_attestation.v2"
COLLECTION_ROLE = "workstation_control_validated_research_collection"

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
GIT_OBJECT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
JOB_ID_RE = re.compile(r"^rcj-[0-9a-f]{20}$")
ATTEMPT_ID_RE = re.compile(r"^rca-[0-9a-f]{20}$")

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
EXPECTED_AUTHORITY = {
    "mathematical_truth_owner": "mathematical_research",
    "execution_lifecycle_owner": "workstation_control",
    "provider_lifecycle_is_out_of_scope": True,
    "proof_state_write_policy": "forbidden",
    "receipt_role": "finite_research_verification_evidence",
}
EXPECTED_SCHEMA_BINDINGS = {
    "operational_job_schema": (
        "systems/workstation_control/contracts/remote-compute-job.v2.schema.json"
    ),
    "operational_receipt_schema": (
        "systems/workstation_control/contracts/remote-compute-receipt.v2.schema.json"
    ),
    "operational_collection_schema": (
        "systems/workstation_control/contracts/"
        "remote-compute-collection-attestation.v2.schema.json"
    ),
    "operational_artifact_manifest_schema": (
        "systems/workstation_control/contracts/"
        "remote-compute-artifact-manifest.v2.schema.json"
    ),
}
EXPECTED_HASH_BINDINGS = (
    "source_tree",
    "research_verification_profile",
    "job_schema",
    "receipt_schema",
    "collection_schema",
    "artifact_manifest_schema",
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
EXPECTED_ENVIRONMENT_SOURCE = {
    "profile_path": (
        "systems/mathematical_research/contracts/"
        "rh_remote_execution_qualification_profile.v1.json"
    ),
    "reuse_qualified_package_closure": True,
}
EXPECTED_OUTCOMES = {
    "success_class": "passed",
    "failure_classes": [
        "verification_failed",
        "timed_out",
        "infrastructure_error",
        "environment_error",
        "preflight_rejected",
        "diagnostic_regression",
        "cancelled",
    ],
    "automatic_retry_allowed_after": [],
}
EXPECTED_STATE_INTEGRITY = {
    "proof_state_writes_allowed": False,
    "changed_tracked_paths_allowed": [],
    "protected_paths": [
        "systems/mathematical_research/projects/riemann_hypothesis/"
        "research_state.json",
        "docs/systems/mathematical_research/Operations/"
        "RH_Active_Research_Campaign.md",
    ],
}
COLLECT_PATHS = [
    "artifacts/mathematical_research",
    "artifacts/tool_output/bounded",
]
EXPECTED_JOBS: dict[str, dict[str, Any]] = {
    "rh_sys_ci": {
        "summary": "Run the canonical Mathematical Research SYS-CI target.",
        "steps": [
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
                "semantic_stream": "full_step_output_v1",
            }
        ],
        "network_access": "none",
        "collect_paths": COLLECT_PATHS,
    },
    "rh_numerical_diagnostics": {
        "summary": (
            "Run the canonical RH numerical diagnostics as finite diagnostic "
            "evidence only."
        ),
        "steps": [
            {
                "step_id": "numerical_diagnostics",
                "argv": [
                    "{python}",
                    "systems/mathematical_research/checks/riemann_hypothesis/"
                    "run_numerical_diagnostics.py",
                ],
                "timeout_seconds": 600,
                "semantic_stream": "full_step_output_v1",
            }
        ],
        "network_access": "none",
        "collect_paths": COLLECT_PATHS,
    },
    "rh_direct_exact": {
        "summary": (
            "Run every exact RH checker registered by the canonical exact runner."
        ),
        "steps": [
            {
                "step_id": "direct_exact",
                "argv": [
                    "{python}",
                    "systems/mathematical_research/checks/riemann_hypothesis/"
                    "run_exact_checks.py",
                ],
                "timeout_seconds": 10_800,
                "semantic_stream": "ordered_exact_checker_outcomes_v1",
            }
        ],
        "network_access": "none",
        "collect_paths": COLLECT_PATHS,
    },
    "rh_sys_full": {
        "summary": "Run the canonical Mathematical Research SYS-FULL target.",
        "steps": [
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
                "semantic_stream": "ordered_exact_checker_outcomes_v1",
            }
        ],
        "network_access": "none",
        "collect_paths": COLLECT_PATHS,
    },
}
EXPECTED_EXECUTION = {
    "sharding_allowed": False,
    "required_shard_count": 1,
    "run_number_minimum": 1,
    "run_number_maximum": 999999,
    "jobs": EXPECTED_JOBS,
}

# Historical profiles remain interpretation formats, not executable fallbacks.
# Keep their commands immutable while current evidence uses system-owned checks.
PROFILE_WIRE_VERSIONS = {1: 2, 2: 3, 3: 4, 4: 7}
STORE_JOBS = {
    "rh_store_focused": (
        "Run the fixed Mathematical Research Store repair regression suite.",
        "store_focused", "RH-STORE-FOCUSED", 3600,
    ),
    "rh_store_retrieval_scale": (
        "Run the opt-in native root6 public retrieval scale qualification.",
        "store_retrieval_scale", "RH-STORE-RETRIEVAL-SCALE", 12600,
    ),
    "rh_store_sys_ci": (
        "Run the canonical Mathematical Research SYS-CI target for the consolidated Store candidate.",
        "store_sys_ci", "SYS-CI", 7200,
    ),
}
SYSTEM_OPERATIONS = {
    "rh_sys_ci": "software",
    "rh_store_sys_ci": "software",
    "rh_sys_full": "software-and-finite-checks",
    "rh_store_focused": "store",
    "rh_store_retrieval_scale": "store-retrieval-scale",
}


def profile_relative_path(version: int) -> str:
    if type(version) is not int or version not in PROFILE_WIRE_VERSIONS:
        raise ValueError("unsupported research-verification profile version")
    return PROFILE_RELATIVE_PATH.replace(".v1.json", f".v{version}.json")


def profile_version_for_receipt(receipt: Mapping[str, Any]) -> int:
    """Select only a supported schema/ref pair, never an arbitrary input path."""

    for version, wire in PROFILE_WIRE_VERSIONS.items():
        if receipt.get("schema_version") == f"wc.remote_compute_receipt.v{wire}":
            if receipt.get("research_profile_ref") == profile_relative_path(version):
                return version
            break
    raise ValueError("unsupported or mismatched research receipt schema/profile")


def expected_research_profile(version: int) -> dict[str, Any]:
    """Return the Math-owned fixed interpretation contract for this version."""

    profile_relative_path(version)  # Reject bools and unsupported versions.
    jobs = deepcopy(EXPECTED_JOBS) if version in (1, 4) else {}
    selectors = (
        ("rh_store_focused",) if version == 2 else
        ("rh_store_retrieval_scale", "rh_store_sys_ci") if version == 3 else
        tuple(STORE_JOBS) if version == 4 else ()
    )
    for selector in selectors:
        summary, step_id, target, timeout = STORE_JOBS[selector]
        jobs[selector] = {
            "summary": summary,
            "steps": [{
                "step_id": step_id,
                "argv": ["{python}", "scripts/tools/run_verification.py",
                         "--root", ".", "--system", "mathematical_research",
                         "--target", target],
                "timeout_seconds": timeout,
                "semantic_stream": "full_step_output_v1",
            }],
            "network_access": "none",
            "collect_paths": list(COLLECT_PATHS),
        }
    hashes = list(EXPECTED_HASH_BINDINGS)
    outcomes = deepcopy(EXPECTED_OUTCOMES)
    if version in (2, 3):
        hashes = hashes[:9]
        outcomes["failure_classes"].remove("diagnostic_regression")
    if version == 4:
        hashes.remove("verification_manifest")
        hashes[hashes.index("verification_runner")] = "system_checks_runner"
        index = hashes.index("system_checks_runner") + 1
        hashes[index:index] = ["bounded_process_runner", "tool_handshake"]
        for selector, operation in SYSTEM_OPERATIONS.items():
            jobs[selector]["steps"][0]["argv"] = [
                "{python}", "systems/mathematical_research/checks/run_system_checks.py",
                "run", "--operation", operation,
            ]
            jobs[selector]["summary"] = (
                f"Run Mathematical Research system-owned {operation} checks "
                "as finite verification evidence."
            )
    source_binding = deepcopy(EXPECTED_SOURCE_BINDING)
    source_binding["required_hash_bindings"] = hashes
    if version == 4:
        source_binding["allowed_source_modes"] = ["integrated-building", "candidate-qualification"]
    environment_source = deepcopy(EXPECTED_ENVIRONMENT_SOURCE)
    if version == 4:
        environment_source["profile_path"] = environment_source["profile_path"].replace(".v1.json", ".v2.json")
    wire = PROFILE_WIRE_VERSIONS[version]
    return {
        "schema_version": version,
        "kind": PROFILE_KIND,
        "profile_id": f"rh.remote_research_verification.v{version}",
        **{key: value.replace(".v2.schema.json", f".v{wire}.schema.json")
           for key, value in EXPECTED_SCHEMA_BINDINGS.items()},
        "authority": deepcopy(EXPECTED_AUTHORITY),
        "environment_source": environment_source,
        "source_binding": source_binding,
        "execution": {**EXPECTED_EXECUTION, "jobs": jobs},
        "outcomes": outcomes,
        "state_integrity": deepcopy(EXPECTED_STATE_INTEGRITY),
        "proof_boundary": deepcopy(EXPECTED_PROOF_BOUNDARY),
    }


def _profile_version(profile: Mapping[str, Any]) -> int:
    version = profile.get("schema_version")
    return version if type(version) is int and version in PROFILE_WIRE_VERSIONS else 1


PROFILE_TOP_LEVEL_KEYS = {
    "schema_version",
    "kind",
    "profile_id",
    *EXPECTED_SCHEMA_BINDINGS,
    "authority",
    "environment_source",
    "source_binding",
    "execution",
    "outcomes",
    "state_integrity",
    "proof_boundary",
}
RECEIPT_TOP_LEVEL_KEYS = {
    "schema_version",
    "job_id",
    "attempt_id",
    "run_number",
    "attempt",
    "profile_id",
    "profile_sha256",
    "bootstrap_receipt_path",
    "bootstrap_receipt_sha256",
    "bootstrap_host_key_fingerprint",
    "environment_authority_sha256",
    "research_profile_ref",
    "research_profile_sha256",
    "selected_entry_sha256",
    "job_selector",
    "source_commit",
    "source_delivery",
    "controller_worktree_included",
    "source_tree_manifest_sha256",
    "authority_hashes",
    "status",
    "transport_terminal_status",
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
    "state_integrity",
    "failure",
    "proof_boundary",
}
COLLECTION_TOP_LEVEL_KEYS = {
    "schema_version",
    "attestation_role",
    "job_id",
    "attempt_id",
    "run_number",
    "attempt",
    "status",
    "transport_terminal_status",
    "profile_id",
    "profile_sha256",
    "research_profile_sha256",
    "selected_entry_sha256",
    "job_selector",
    "source_commit",
    "prepared_evidence",
    "bootstrap_receipt",
    "result_evidence",
    "validation",
    "proof_boundary",
}
TERMINAL_STATUSES = {"passed", *EXPECTED_OUTCOMES["failure_classes"]}
VALIDATION_FLAGS = {
    "prepared_source_rebuilt_from_git_object": True,
    "result_archive_checksum_verified": True,
    "result_archive_safely_extracted": True,
    "result_binding_verified": True,
    "every_payload_file_hash_verified": True,
}


@dataclass(frozen=True)
class ResearchVerificationAssessment:
    """A finite-evidence disposition with an intentionally empty proof effect."""

    validation: ValidationResult
    verification_outcome: str
    evidence_class: str = "software_and_finite_calculations_only"
    mathematical_effect: str = "none"
    may_promote_claim: bool = False
    may_change_proof_state: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.validation.ok,
            "verification_outcome": self.verification_outcome,
            "evidence_class": self.evidence_class,
            "mathematical_effect": self.mathematical_effect,
            "may_promote_claim": self.may_promote_claim,
            "may_change_proof_state": self.may_change_proof_state,
            "findings": [item.to_dict() for item in self.validation.findings],
        }


def _error(findings: list[Finding], location: str, message: str) -> None:
    findings.append(Finding("ERROR", location, message))


def _mapping(
    value: Any, location: str, findings: list[Finding]
) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping):
        _error(findings, location, "must be an object")
        return None
    return value


def _exact_keys(
    value: Mapping[str, Any], expected: set[str], location: str, findings: list[Finding]
) -> None:
    for key in sorted(expected - set(value)):
        _error(findings, f"{location}.{key}", "required key is missing")
    for key in sorted(set(value) - expected):
        _error(findings, f"{location}.{key}", "unknown key for this contract version")


def _must_equal(
    actual: Any, expected: Any, location: str, findings: list[Finding]
) -> None:
    if actual != expected:
        _error(findings, location, "does not match the selected immutable contract")


def _sha256(value: Any, location: str, findings: list[Finding]) -> str | None:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        _error(findings, location, "must be a lowercase SHA-256 digest")
        return None
    if value == "0" * 64:
        _error(findings, location, "all-zero SHA-256 placeholders are forbidden")
        return None
    return value


def _canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def canonical_profile_sha256(raw_bytes: bytes) -> str:
    """Return the raw-byte hash used by the source-bound execution contract."""

    return hashlib.sha256(raw_bytes).hexdigest()


def _validate_source_authority(
    authority: Any, source_commit: Any, location: str, findings: list[Finding],
) -> None:
    """Interpret the bound source statement without claiming live Git checks."""

    if authority == {"mode": "integrated-building"}:
        return
    value = _mapping(authority, location, findings)
    if value is None:
        return
    _exact_keys(value, {"mode", "candidate"}, location, findings)
    _must_equal(value.get("mode"), "candidate-qualification", f"{location}.mode", findings)
    candidate = _mapping(value.get("candidate"), f"{location}.candidate", findings)
    if candidate is None:
        return
    keys = {"schema", "repository", "binding_id", "owner_id", "generation",
            "candidate_id", "commit", "tree", "parent", "selected_tree", "remote", "remote_ref"}
    _exact_keys(candidate, keys, f"{location}.candidate", findings)
    for key, expected in {
        "schema": "wc.concurrent_candidate.v1", "remote": "origin",
        "commit": source_commit,
        "remote_ref": f"refs/heads/codex/candidates/{candidate.get('binding_id')}",
    }.items():
        _must_equal(candidate.get(key), expected, f"{location}.candidate.{key}", findings)
    binding = candidate.get("binding_id")
    if not isinstance(binding, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", binding) is None:
        _error(findings, f"{location}.candidate.binding_id", "invalid binding identity")
    owner = candidate.get("owner_id")
    if (not isinstance(owner, str) or not owner or len(owner) > 512
            or any(ord(character) < 32 for character in owner)):
        _error(findings, f"{location}.candidate.owner_id", "invalid owner identity")
    generation = candidate.get("generation")
    if type(generation) is not int or generation < 1:
        _error(findings, f"{location}.candidate.generation", "must be a positive integer")
    for key in ("commit", "tree", "parent", "selected_tree"):
        value = candidate.get(key)
        if not isinstance(value, str) or not GIT_OBJECT_RE.fullmatch(value):
            _error(findings, f"{location}.candidate.{key}", "invalid Git object identity")
    for key in ("repository", "candidate_id"):
        _sha256(candidate.get(key), f"{location}.candidate.{key}", findings)
    try:
        expected_digest = hashlib.sha256(_canonical_json_bytes(
            {key: value for key, value in candidate.items() if key != "candidate_id"}
        )).hexdigest()
        _must_equal(candidate.get("candidate_id"), expected_digest,
                    f"{location}.candidate.candidate_id", findings)
    except (TypeError, ValueError):
        _error(findings, f"{location}.candidate", "must be a canonical JSON descriptor")


def selected_entry_sha256(selector: str, *, profile_version: int = 1) -> str:
    """Return a fixed catalog entry digest; omitted version preserves v1 use."""

    jobs = expected_research_profile(profile_version)["execution"]["jobs"]
    if not isinstance(selector, str) or selector not in jobs:
        raise ValueError("unknown RH research-verification selector")
    return hashlib.sha256(_canonical_json_bytes(jobs[selector])).hexdigest()


def stable_research_identity(
    *,
    research_profile_sha256: str,
    selector: str,
    source_commit: str,
    run_number: int,
    profile_version: int = 1,
    source_authority: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """Recompute an evidence identity without exposing an execution surface."""

    jobs = expected_research_profile(profile_version)["execution"]["jobs"]
    commit_pattern = GIT_SHA1_RE if profile_version == 1 else GIT_OBJECT_RE
    if (
        not isinstance(research_profile_sha256, str)
        or not SHA256_RE.fullmatch(research_profile_sha256)
        or research_profile_sha256 == "0" * 64
        or not isinstance(selector, str)
        or selector not in jobs
        or not isinstance(source_commit, str)
        or not commit_pattern.fullmatch(source_commit)
        or isinstance(run_number, bool)
        or not isinstance(run_number, int)
        or not 1 <= run_number <= 999999
    ):
        raise ValueError("invalid source-bound research identity")
    descriptor = {
        "host_profile_id": HOST_PROFILE_ID,
        "research_profile_sha256": research_profile_sha256,
        "job_selector": selector,
        "source_commit": source_commit,
        "run_number": run_number,
    }
    if profile_version == 4:
        findings: list[Finding] = []
        _validate_source_authority(source_authority, source_commit, "source_authority", findings)
        if findings:
            raise ValueError("invalid source authority")
        descriptor["source_authority"] = source_authority
    elif source_authority is not None:
        raise ValueError("historical research identities do not carry source authority")
    job_id = "rcj-" + hashlib.sha256(_canonical_json_bytes(descriptor)).hexdigest()[:20]
    attempt_id = "rca-" + hashlib.sha256(
        _canonical_json_bytes({"job_id": job_id, "attempt": 1})
    ).hexdigest()[:20]
    return job_id, attempt_id


def validate_research_profile(profile: Mapping[str, Any]) -> ValidationResult:
    """Validate the immutable source-defined selector catalog and proof boundary."""

    findings: list[Finding] = []
    _exact_keys(profile, PROFILE_TOP_LEVEL_KEYS, "profile", findings)
    version = profile.get("schema_version")
    try:
        expected_profile = expected_research_profile(version)
    except ValueError:
        _error(findings, "profile.schema_version", "unsupported profile version")
        return ValidationResult(tuple(findings), {"selectors": 0})
    for key, expected in expected_profile.items():
        _must_equal(profile.get(key), expected, f"profile.{key}", findings)
    return ValidationResult(tuple(findings), {"selectors": len(expected_profile["execution"]["jobs"])})


def _validate_status_pair(
    status: Any,
    transport_status: Any,
    location: str,
    findings: list[Finding],
    *, profile_version: int = 1,
) -> None:
    outcomes = expected_research_profile(profile_version)["outcomes"]
    if not isinstance(status, str) or status not in {"passed", *outcomes["failure_classes"]}:
        _error(
            findings,
            f"{location}.status",
            "must be passed or a canonical finite-verification failure class; "
            "qualified is not a mathematical-research outcome",
        )
        return
    expected_transport = "qualified" if status == "passed" else status
    if transport_status != expected_transport:
        _error(
            findings,
            f"{location}.transport_terminal_status",
            "must use the frozen transport compatibility mapping",
        )


def _validate_identity(
    payload: Mapping[str, Any],
    expected_profile_sha256: str,
    location: str,
    findings: list[Finding],
    *, profile_version: int = 1,
) -> None:
    selector = payload.get("job_selector")
    source_commit = payload.get("source_commit")
    run_number = payload.get("run_number")
    jobs = expected_research_profile(profile_version)["execution"]["jobs"]
    if not isinstance(selector, str) or selector not in jobs:
        _error(findings, f"{location}.job_selector", "is not in the fixed catalog")
        return
    commit_pattern = GIT_SHA1_RE if profile_version == 1 else GIT_OBJECT_RE
    if not isinstance(source_commit, str) or not commit_pattern.fullmatch(source_commit):
        _error(
            findings,
            f"{location}.source_commit",
            "must be a lowercase pushed Git commit of the selected contract's length",
        )
        return
    if (
        isinstance(run_number, bool)
        or not isinstance(run_number, int)
        or not 1 <= run_number <= 999999
    ):
        _error(findings, f"{location}.run_number", "must be an integer from 1 to 999999")
        return
    try:
        expected_job_id, expected_attempt_id = stable_research_identity(
            research_profile_sha256=expected_profile_sha256,
            selector=selector,
            source_commit=source_commit,
            run_number=run_number,
            profile_version=profile_version,
            source_authority=payload.get("source_authority"),
        )
    except ValueError:
        _error(findings, location, "source-bound identity is malformed")
        return
    job_id = payload.get("job_id")
    attempt_id = payload.get("attempt_id")
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        _error(findings, f"{location}.job_id", "is malformed")
    if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
        _error(findings, f"{location}.attempt_id", "is malformed")
    if job_id != expected_job_id:
        _error(findings, f"{location}.job_id", "does not match selector/run/source identity")
    if attempt_id != expected_attempt_id:
        _error(findings, f"{location}.attempt_id", "does not match attempt-1 identity")


def _validate_reference(value: Any, location: str, findings: list[Finding]) -> None:
    reference = _mapping(value, location, findings)
    if reference is None:
        return
    _exact_keys(reference, {"path", "sha256", "bytes"}, location, findings)
    if not isinstance(reference.get("path"), str) or not reference.get("path"):
        _error(findings, f"{location}.path", "must be a nonempty artifact path")
    _sha256(reference.get("sha256"), f"{location}.sha256", findings)
    byte_count = reference.get("bytes")
    if isinstance(byte_count, bool) or not isinstance(byte_count, int) or byte_count < 0:
        _error(findings, f"{location}.bytes", "must be a nonnegative integer")


def _validate_receipt_step(
    receipt: Mapping[str, Any], selector: str, findings: list[Finding],
    *, profile_version: int = 1,
) -> None:
    steps = receipt.get("steps")
    if not isinstance(steps, list):
        _error(findings, "receipt.steps", "must be an array")
        return
    if len(steps) > 1:
        _error(findings, "receipt.steps", "may contain at most one fixed step")
        return
    if not steps:
        if receipt.get("status") == "passed":
            _error(findings, "receipt.steps", "passed evidence requires one complete fixed step")
        return
    step = _mapping(steps[0], "receipt.steps[0]", findings)
    if step is None:
        return
    expected = expected_research_profile(profile_version)["execution"]["jobs"][selector]["steps"][0]
    environment = receipt.get("environment")
    python_executable = (
        environment.get("python_executable")
        if isinstance(environment, Mapping)
        else None
    )
    if not isinstance(python_executable, str) or not python_executable:
        _error(
            findings,
            "receipt.environment.python_executable",
            "passed evidence requires the recorded qualified Python executable",
        )
        return
    expected_argv = [python_executable, *expected["argv"][1:]]
    _must_equal(step.get("step_id"), expected["step_id"], "receipt.steps[0].step_id", findings)
    _must_equal(step.get("argv"), expected_argv, "receipt.steps[0].argv", findings)
    _must_equal(
        step.get("timeout_seconds"),
        expected["timeout_seconds"],
        "receipt.steps[0].timeout_seconds",
        findings,
    )
    if receipt.get("status") == "passed":
        _must_equal(step.get("outcome"), "passed", "receipt.steps[0].outcome", findings)
        _must_equal(step.get("exit_code"), 0, "receipt.steps[0].exit_code", findings)
        _must_equal(step.get("timed_out"), False, "receipt.steps[0].timed_out", findings)


def validate_research_receipt(
    receipt: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    expected_research_profile_sha256: str,
) -> ValidationResult:
    """Validate Math-facing semantics with an exact supported profile/wire pair."""

    findings = list(validate_research_profile(profile).findings)
    version = _profile_version(profile)
    expected_profile = expected_research_profile(version)
    jobs = expected_profile["execution"]["jobs"]
    hash_bindings = expected_profile["source_binding"]["required_hash_bindings"]
    extra_keys = {"source_authority"} if version == 4 else set()
    _sha256(
        expected_research_profile_sha256,
        "expected_research_profile_sha256",
        findings,
    )
    _exact_keys(receipt, RECEIPT_TOP_LEVEL_KEYS | extra_keys, "receipt", findings)
    _must_equal(
        receipt.get("schema_version"),
        f"wc.remote_compute_receipt.v{PROFILE_WIRE_VERSIONS[version]}",
        "receipt.schema_version",
        findings,
    )
    _must_equal(receipt.get("attempt"), 1, "receipt.attempt", findings)
    _must_equal(receipt.get("profile_id"), HOST_PROFILE_ID, "receipt.profile_id", findings)
    _must_equal(
        receipt.get("research_profile_ref"),
        profile_relative_path(version),
        "receipt.research_profile_ref",
        findings,
    )
    _must_equal(
        receipt.get("research_profile_sha256"),
        expected_research_profile_sha256,
        "receipt.research_profile_sha256",
        findings,
    )
    selector = receipt.get("job_selector")
    if isinstance(selector, str) and selector in jobs:
        _must_equal(
            receipt.get("selected_entry_sha256"),
            selected_entry_sha256(selector, profile_version=version),
            "receipt.selected_entry_sha256",
            findings,
        )
    _must_equal(
        receipt.get("source_delivery"),
        "exact_pushed_commit_archive",
        "receipt.source_delivery",
        findings,
    )
    _must_equal(
        receipt.get("controller_worktree_included"),
        False,
        "receipt.controller_worktree_included",
        findings,
    )
    _must_equal(
        receipt.get("proof_boundary"),
        EXPECTED_PROOF_BOUNDARY,
        "receipt.proof_boundary",
        findings,
    )
    for key in (
        "profile_sha256",
        "bootstrap_receipt_sha256",
        "environment_authority_sha256",
        "research_profile_sha256",
        "selected_entry_sha256",
        "source_tree_manifest_sha256",
    ):
        _sha256(receipt.get(key), f"receipt.{key}", findings)
    authority_hashes = _mapping(
        receipt.get("authority_hashes"), "receipt.authority_hashes", findings
    )
    if authority_hashes is not None:
        _exact_keys(
            authority_hashes,
            set(hash_bindings),
            "receipt.authority_hashes",
            findings,
        )
        for key in hash_bindings:
            _sha256(
                authority_hashes.get(key),
                f"receipt.authority_hashes.{key}",
                findings,
            )
        _must_equal(
            authority_hashes.get("source_tree"),
            receipt.get("source_tree_manifest_sha256"),
            "receipt.authority_hashes.source_tree",
            findings,
        )
        _must_equal(
            authority_hashes.get("research_verification_profile"),
            expected_research_profile_sha256,
            "receipt.authority_hashes.research_verification_profile",
            findings,
        )
    _validate_status_pair(
        receipt.get("status"),
        receipt.get("transport_terminal_status"),
        "receipt",
        findings,
        profile_version=version,
    )
    if version == 4:
        _validate_source_authority(receipt.get("source_authority"), receipt.get("source_commit"),
                                   "receipt.source_authority", findings)
    _validate_identity(receipt, expected_research_profile_sha256, "receipt", findings,
                       profile_version=version)
    if isinstance(selector, str) and selector in jobs:
        _validate_receipt_step(receipt, selector, findings, profile_version=version)
    if receipt.get("status") == "passed":
        _must_equal(receipt.get("exit_code"), 0, "receipt.exit_code", findings)
        _must_equal(receipt.get("timed_out"), False, "receipt.timed_out", findings)
        _must_equal(receipt.get("cancelled"), False, "receipt.cancelled", findings)
        _must_equal(receipt.get("failure"), None, "receipt.failure", findings)
        state = _mapping(receipt.get("state_integrity"), "receipt.state_integrity", findings)
        if state is not None:
            for key, expected in {
                "proof_state_writes": False,
                "changed_tracked_paths": [],
                "source_tree_clean_after": True,
                "source_tree_os_read_only": True,
                "environment_os_read_only": True,
                "environment_authority_unchanged": True,
            }.items():
                _must_equal(state.get(key), expected, f"receipt.state_integrity.{key}", findings)
    return ValidationResult(tuple(findings), {"receipts": 1})


def validate_research_collection(
    collection: Mapping[str, Any],
    receipt: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    expected_research_profile_sha256: str,
) -> ValidationResult:
    """Validate a full collection attestation and its exact receipt binding."""

    findings = list(
        validate_research_receipt(
            receipt,
            profile,
            expected_research_profile_sha256=expected_research_profile_sha256,
        ).findings
    )
    version = _profile_version(profile)
    extra_keys = {"source_authority"} if version == 4 else set()
    _exact_keys(collection, COLLECTION_TOP_LEVEL_KEYS | extra_keys, "collection", findings)
    _must_equal(
        collection.get("schema_version"),
        f"wc.remote_compute_collection_attestation.v{PROFILE_WIRE_VERSIONS[version]}",
        "collection.schema_version",
        findings,
    )
    _must_equal(
        collection.get("attestation_role"),
        COLLECTION_ROLE,
        "collection.attestation_role",
        findings,
    )
    _must_equal(collection.get("attempt"), 1, "collection.attempt", findings)
    _must_equal(
        collection.get("profile_id"), HOST_PROFILE_ID, "collection.profile_id", findings
    )
    _must_equal(
        collection.get("research_profile_sha256"),
        expected_research_profile_sha256,
        "collection.research_profile_sha256",
        findings,
    )
    _must_equal(
        collection.get("proof_boundary"),
        EXPECTED_PROOF_BOUNDARY,
        "collection.proof_boundary",
        findings,
    )
    _must_equal(
        collection.get("validation"),
        VALIDATION_FLAGS,
        "collection.validation",
        findings,
    )
    _validate_status_pair(
        collection.get("status"),
        collection.get("transport_terminal_status"),
        "collection",
        findings,
        profile_version=version,
    )
    _validate_identity(
        collection,
        expected_research_profile_sha256,
        "collection",
        findings,
        profile_version=version,
    )
    if version == 4:
        _validate_source_authority(collection.get("source_authority"), collection.get("source_commit"),
                                   "collection.source_authority", findings)
        _must_equal(collection.get("source_authority"), receipt.get("source_authority"),
                    "collection.source_authority", findings)
    for key in ("profile_sha256", "research_profile_sha256", "selected_entry_sha256"):
        _sha256(collection.get(key), f"collection.{key}", findings)
    for key in (
        "job_id",
        "attempt_id",
        "run_number",
        "attempt",
        "status",
        "transport_terminal_status",
        "profile_id",
        "profile_sha256",
        "research_profile_sha256",
        "selected_entry_sha256",
        "job_selector",
        "source_commit",
        "proof_boundary",
    ):
        _must_equal(
            collection.get(key),
            receipt.get(key),
            f"collection.{key}",
            findings,
        )
    prepared = _mapping(
        collection.get("prepared_evidence"), "collection.prepared_evidence", findings
    )
    if prepared is not None:
        _exact_keys(
            prepared,
            {"descriptor", "request", "source_archive", "source_manifest"},
            "collection.prepared_evidence",
            findings,
        )
        for key in ("descriptor", "request", "source_archive", "source_manifest"):
            _validate_reference(
                prepared.get(key), f"collection.prepared_evidence.{key}", findings
            )
    _validate_reference(
        collection.get("bootstrap_receipt"), "collection.bootstrap_receipt", findings
    )
    result = _mapping(
        collection.get("result_evidence"), "collection.result_evidence", findings
    )
    if result is not None:
        _exact_keys(
            result,
            {
                "archive",
                "checksum",
                "artifact_manifest",
                "operational_receipt",
                "payload_file_count",
                "payload_unpacked_bytes",
            },
            "collection.result_evidence",
            findings,
        )
        for key in ("archive", "checksum", "artifact_manifest", "operational_receipt"):
            _validate_reference(
                result.get(key), f"collection.result_evidence.{key}", findings
            )
        for key in ("payload_file_count", "payload_unpacked_bytes"):
            value = result.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                _error(
                    findings,
                    f"collection.result_evidence.{key}",
                    "must be a nonnegative integer",
                )
    return ValidationResult(tuple(findings), {"receipts": 1, "collections": 1})


def assess_research_verification(
    receipt: Mapping[str, Any] | None,
    collection: Mapping[str, Any] | None,
    profile: Mapping[str, Any],
    *,
    expected_research_profile_sha256: str,
) -> ResearchVerificationAssessment:
    """Classify complete finite evidence without making a mathematical inference.

    Missing or invalid evidence is ``invalid``.  A valid successful software run
    is ``passed``.  Any valid operational failure is ``failed``.  None of these
    outcomes changes proof state or establishes the negation of a theorem.
    """

    if not isinstance(receipt, Mapping) or not isinstance(collection, Mapping):
        validation = ValidationResult(
            (
                Finding(
                    "ERROR",
                    "research_verification_evidence",
                    "both an operational receipt and full collection attestation are required",
                ),
            ),
            {"receipts": 0, "collections": 0},
        )
        return ResearchVerificationAssessment(validation, "invalid")
    validation = validate_research_collection(
        collection,
        receipt,
        profile,
        expected_research_profile_sha256=expected_research_profile_sha256,
    )
    if not validation.ok:
        outcome = "invalid"
    elif receipt.get("status") == "passed":
        outcome = "passed"
    else:
        outcome = "failed"
    return ResearchVerificationAssessment(validation, outcome)
