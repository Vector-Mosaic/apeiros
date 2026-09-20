from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.remote_execution_contract import (  # noqa: E402
    EXPECTED_COMMANDS,
    EXPECTED_HASH_BINDINGS,
    EXPECTED_HOST_RESOURCES,
    EXPECTED_PACKAGES,
    EXPECTED_PROOF_BOUNDARY,
    EXPECTED_PROTECTED_PATHS,
    QualificationContractError,
    WORKSTATION_ISOLATION,
    aggregate_receipt_relative_path,
    build_aggregate_receipt,
    build_qualification_set_receipt,
    qualification_artifact_sha256,
    validate_profile,
    validate_profile_file,
    validate_qualification_set_receipt,
    validate_receipt,
    validate_receipt_bundle,
    write_qualification_artifact,
)
import research_core.remote_execution_contract as remote_contract  # noqa: E402


PROFILE_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "contracts"
    / "rh_remote_execution_qualification_profile.v1.json"
)
RECEIPT_SCHEMA_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "contracts"
    / "schemas"
    / "rh_remote_execution_qualification_receipt.schema.json"
)
QUALIFICATION_SET_SCHEMA_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "contracts"
    / "schemas"
    / "rh_remote_execution_qualification_set_receipt.schema.json"
)
QUALIFICATION_TOOL_PATH = REPO_ROOT / "scripts" / "tools" / "rh_remote_qualification.py"
PYTHON_EXECUTABLE = "/example/research-install/rh/.venv/bin/python"
COMMIT_SHA = "1" * 40
DIGEST = "a" * 64
EXACT_SEMANTIC_DIGEST = "b" * 64
PROFILE_DIGEST = "c" * 64
JOB_ID = "rcj-" + "1" * 20
ATTEMPT_ID = "rca-" + "2" * 20
QUALIFICATION_REPLICA = 1
BOOTSTRAP_ID = "3" * 20


def _artifact(step_id: str, kind: str) -> dict:
    return {
        "path": f"artifacts/remote_execution/{step_id}/{kind}.log",
        "sha256": DIGEST,
        "size_bytes": 128,
    }


def _step(index: int) -> dict:
    command = EXPECTED_COMMANDS[index]
    argv = list(command["argv"])
    argv[0] = PYTHON_EXECUTABLE
    semantic_digest = (
        EXACT_SEMANTIC_DIGEST
        if command["step_id"] in {"direct_exact", "sys_full"}
        else DIGEST
    )
    return {
        "step_id": command["step_id"],
        "argv": argv,
        "timeout_seconds": command["timeout_seconds"],
        "outcome": "passed",
        "exit_code": 0,
        "timed_out": False,
        "started_at": f"2026-07-26T0{index}:00:00Z",
        "ended_at": f"2026-07-26T0{index}:01:00Z",
        "semantic_output_sha256": semantic_digest,
        "telemetry": {
            "wall_seconds": 60.0,
            "user_cpu_seconds": 40.0,
            "system_cpu_seconds": 2.0,
            "peak_rss_bytes": 1_073_741_824,
            "swap_in_bytes": 0,
            "swap_out_bytes": 0,
            "io_read_bytes": 4096,
            "io_write_bytes": 8192,
            "oom_killed": False,
        },
        "artifacts": {
            kind: _artifact(command["step_id"], kind)
            for kind in ("stdout", "stderr", "combined", "summary", "telemetry")
        },
    }


def _qualified_receipt() -> dict:
    hashes = {key: DIGEST for key in EXPECTED_HASH_BINDINGS}
    return {
        "schema_version": 1,
        "kind": "rh_remote_execution_qualification_receipt",
        "profile_id": "rh.remote_execution.qualification.v1",
        "job_id": JOB_ID,
        "attempt_id": ATTEMPT_ID,
        "qualification_replica": QUALIFICATION_REPLICA,
        "attempt": 1,
        "retry_of": None,
        "purpose": "qualification",
        "outcome": "qualified",
        "source_binding": {
            "requested_commit_sha": COMMIT_SHA,
            "pushed_commit_sha": COMMIT_SHA,
            "checked_out_commit_sha": COMMIT_SHA,
            "commit_was_pushed": True,
            "source_delivery": "exact_pushed_commit_archive",
            "controller_worktree_included": False,
            "source_manifest_verified_before": True,
            "expected_sha256": copy.deepcopy(hashes),
            "observed_sha256": copy.deepcopy(hashes),
        },
        "environment": {
            "os_name": "Ubuntu",
            "os_version": "24.04",
            "kernel": "6.8.0",
            "architecture": "x86_64",
            "python_executable": PYTHON_EXECUTABLE,
            "python_version": "3.12.11",
            "isolated_virtual_environment": True,
            "package_versions": copy.deepcopy(EXPECTED_PACKAGES),
            "installed_packages_sha256": DIGEST,
        },
        "host": {
            "vcpu_count": 8,
            "memory_total_bytes": EXPECTED_HOST_RESOURCES["minimum_memory_bytes"],
            "disk_total_bytes": 120_000_000_000,
        },
        "operational_evidence": {
            "owner": "workstation_control",
            "aggregate_role": "mathematical_qualification_summary",
            "attempt_receipts": [
                {
                    "job_id": JOB_ID,
                    "attempt_id": ATTEMPT_ID,
                    "qualification_replica": QUALIFICATION_REPLICA,
                    "attempt": 1,
                    "path": (
                        "artifacts/workstation_control/remote_compute/collected/"
                        f"{ATTEMPT_ID}/receipt.json"
                    ),
                    "sha256": DIGEST,
                }
            ],
        },
        "execution": {
            "sharded": False,
            "shard_count": 1,
            "qualification_complete": True,
        },
        "steps": [_step(index) for index in range(len(EXPECTED_COMMANDS))],
        "semantic_comparison": {
            "performed": True,
            "normalization": "ordered_exact_checker_outcomes_v1",
            "first_step_id": "direct_exact",
            "second_step_id": "sys_full",
            "first_sha256": EXACT_SEMANTIC_DIGEST,
            "second_sha256": EXACT_SEMANTIC_DIGEST,
            "matched": True,
        },
        "state_integrity": {
            "proof_state_writes": False,
            "changed_tracked_paths": [],
            "source_manifest_verified_after": True,
            "protected_path_hashes": [
                {
                    "path": path,
                    "before_sha256": DIGEST,
                    "after_sha256": DIGEST,
                }
                for path in EXPECTED_PROTECTED_PATHS
            ],
        },
        "failure": None,
        "proof_boundary": copy.deepcopy(EXPECTED_PROOF_BOUNDARY),
    }


def _bootstrap_receipt(aggregate: dict) -> dict:
    environment = aggregate["environment"]
    host = aggregate["host"]
    return {
        "schema_version": "wc.remote_compute_bootstrap_receipt.v1",
        "status": "ready",
        "profile_id": "wc.remote_compute_profile.rh_linux",
        "profile_sha256": PROFILE_DIGEST,
        "qualification_profile_sha256": aggregate["source_binding"]["expected_sha256"][
            "qualification_profile"
        ],
        "worker_user": "vmcompute",
        "remote_root": "/example/research-service/remote-compute",
        "architecture": environment["architecture"],
        "python_executable": environment["python_executable"],
        "python_version": environment["python_version"],
        "isolated_virtual_environment": environment["isolated_virtual_environment"],
        "package_versions": copy.deepcopy(environment["package_versions"]),
        "installed_packages_sha256": environment["installed_packages_sha256"],
        "vcpu_count": host["vcpu_count"],
        "memory_total_bytes": host["memory_total_bytes"],
        "disk_total_bytes": host["disk_total_bytes"],
        "required_tools": {
            key: True
            for key in (
                "time",
                "flock",
                "tar",
                "sha256sum",
                "systemd_run",
                "sudo",
            )
        },
        "isolation": {
            "enforcer": "root_owned_systemd_scope_wrapper",
            "runner_sha256": DIGEST,
            "cancel_sha256": DIGEST,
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
        },
        "ssh_access": {
            "steady_dispatcher_sha256": DIGEST,
            "forced_command": True,
            "root_login_revoked": True,
        },
        "dependency_install": {
            "network_used_by_worker": False,
            "no_index": True,
            "require_hashes": True,
            "wheelhouse": True,
            "wheelhouse_manifest_sha256": DIGEST,
        },
    }


def _operational_receipt(
    aggregate: dict,
    *,
    bootstrap_path: str,
    bootstrap_sha256: str,
) -> dict:
    return {
        "schema_version": "wc.remote_compute_receipt.v1",
        "job_id": aggregate["job_id"],
        "attempt_id": aggregate["attempt_id"],
        "qualification_replica": aggregate["qualification_replica"],
        "attempt": aggregate["attempt"],
        "profile_id": "wc.remote_compute_profile.rh_linux",
        "profile_sha256": PROFILE_DIGEST,
        "bootstrap_receipt_path": bootstrap_path,
        "bootstrap_receipt_sha256": bootstrap_sha256,
        "bootstrap_host_key_fingerprint": "SHA256:" + "A" * 43,
        "job_selector": "rh_qualification",
        "source_commit": aggregate["source_binding"]["checked_out_commit_sha"],
        "source_delivery": "exact_pushed_commit_archive",
        "controller_worktree_included": False,
        "source_tree_manifest_sha256": aggregate["source_binding"]["expected_sha256"][
            "source_tree"
        ],
        "authority_hashes": copy.deepcopy(
            aggregate["source_binding"]["expected_sha256"]
        ),
        "status": aggregate["outcome"],
        "started_at": "2026-07-26T00:00:00Z",
        "finished_at": "2026-07-26T04:00:00Z",
        "duration_seconds": 14_400.0,
        "exit_code": 0,
        "timed_out": False,
        "cancelled": False,
        "artifact_manifest_sha256": DIGEST,
        "environment": copy.deepcopy(aggregate["environment"]),
        "isolation": copy.deepcopy(WORKSTATION_ISOLATION),
        "steps": copy.deepcopy(aggregate["steps"]),
        "semantic_comparison": copy.deepcopy(aggregate["semantic_comparison"]),
        "state_integrity": {
            "proof_state_writes": False,
            "changed_tracked_paths": [],
            "source_tree_clean_after": True,
            "source_tree_os_read_only": True,
            "environment_os_read_only": True,
            "environment_authority_unchanged": True,
            "environment_receipt_sha256": remote_contract._workstation_json_sha256(
                aggregate["environment"]
            ),
            "protected_path_hashes": copy.deepcopy(
                aggregate["state_integrity"]["protected_path_hashes"]
            ),
        },
        "failure": copy.deepcopy(aggregate["failure"]),
        "proof_boundary": copy.deepcopy(aggregate["proof_boundary"]),
    }


def _failure_evidence(status: str) -> dict:
    return {
        "category": status,
        "code": "remote_preflight_failed",
        "stage": "environment_preflight",
        "message": "The bounded worker failed before qualification evidence existed.",
        "retry_supported": False,
    }


def _partial_operational_receipt(
    aggregate: dict,
    *,
    bootstrap_path: str,
    bootstrap_sha256: str,
    status: str = "environment_error",
    preserve_available_evidence: bool = False,
) -> dict:
    receipt = _operational_receipt(
        aggregate,
        bootstrap_path=bootstrap_path,
        bootstrap_sha256=bootstrap_sha256,
    )
    receipt["status"] = status
    receipt["exit_code"] = None
    receipt["artifact_manifest_sha256"] = None
    receipt["steps"] = []
    receipt["semantic_comparison"] = {
        "performed": False,
        "normalization": "ordered_exact_checker_outcomes_v1",
        "first_step_id": "direct_exact",
        "second_step_id": "sys_full",
        "first_sha256": None,
        "second_sha256": None,
        "matched": False,
    }
    receipt["failure"] = _failure_evidence(status)
    if not preserve_available_evidence:
        receipt["environment"] = None
        receipt["isolation"] = None
        receipt["state_integrity"] = None
    return receipt


def _write_json(root: Path, relative_path: str, payload: dict) -> str:
    path = root.joinpath(*relative_path.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _tree_snapshot(root: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            snapshot[relative] = "directory"
        elif path.is_file():
            snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def _qualified_bundle(
    root: Path,
    aggregate: dict | None = None,
    *,
    bootstrap_id: str = BOOTSTRAP_ID,
) -> tuple[dict, dict, dict]:
    aggregate = aggregate or _qualified_receipt()
    bootstrap_path = (
        "artifacts/workstation_control/remote_compute/bootstrap/receipts/"
        f"{bootstrap_id}/bootstrap-receipt.json"
    )
    bootstrap = _bootstrap_receipt(aggregate)
    bootstrap_sha256 = _write_json(root, bootstrap_path, bootstrap)
    operational = _operational_receipt(
        aggregate,
        bootstrap_path=bootstrap_path,
        bootstrap_sha256=bootstrap_sha256,
    )
    operational_path = aggregate["operational_evidence"]["attempt_receipts"][0]["path"]
    operational_sha256 = _write_json(root, operational_path, operational)
    aggregate["operational_evidence"]["attempt_receipts"][0]["sha256"] = (
        operational_sha256
    )
    return aggregate, operational, bootstrap


def _partial_operational_bundle(
    root: Path,
    *,
    status: str = "environment_error",
    preserve_available_evidence: bool = False,
) -> tuple[str, dict, dict]:
    source = _qualified_receipt()
    bootstrap_path = (
        "artifacts/workstation_control/remote_compute/bootstrap/receipts/"
        f"{BOOTSTRAP_ID}/bootstrap-receipt.json"
    )
    bootstrap = _bootstrap_receipt(source)
    bootstrap_sha256 = _write_json(root, bootstrap_path, bootstrap)
    operational = _partial_operational_receipt(
        source,
        bootstrap_path=bootstrap_path,
        bootstrap_sha256=bootstrap_sha256,
        status=status,
        preserve_available_evidence=preserve_available_evidence,
    )
    operational_path = source["operational_evidence"]["attempt_receipts"][0]["path"]
    _write_json(root, operational_path, operational)
    return operational_path, operational, bootstrap


def _replica_receipt(
    replica: int,
    *,
    commit_sha: str = COMMIT_SHA,
    authority_digest: str = DIGEST,
    semantic_digest: str = EXACT_SEMANTIC_DIGEST,
) -> dict:
    receipt = _qualified_receipt()
    job_id = "rcj-" + str(replica) * 20
    attempt_id = "rca-" + str(replica + 3) * 20
    receipt["job_id"] = job_id
    receipt["attempt_id"] = attempt_id
    receipt["qualification_replica"] = replica
    reference = receipt["operational_evidence"]["attempt_receipts"][0]
    reference["job_id"] = job_id
    reference["attempt_id"] = attempt_id
    reference["qualification_replica"] = replica
    reference["path"] = (
        "artifacts/workstation_control/remote_compute/collected/"
        f"{attempt_id}/receipt.json"
    )
    for key in (
        "requested_commit_sha",
        "pushed_commit_sha",
        "checked_out_commit_sha",
    ):
        receipt["source_binding"][key] = commit_sha
    authority = {key: authority_digest for key in EXPECTED_HASH_BINDINGS}
    receipt["source_binding"]["expected_sha256"] = copy.deepcopy(authority)
    receipt["source_binding"]["observed_sha256"] = copy.deepcopy(authority)
    for step in receipt["steps"]:
        if step["step_id"] in {"direct_exact", "sys_full"}:
            step["semantic_output_sha256"] = semantic_digest
    receipt["semantic_comparison"]["first_sha256"] = semantic_digest
    receipt["semantic_comparison"]["second_sha256"] = semantic_digest
    return receipt


def _failed_replica_receipt(replica: int) -> dict:
    receipt = _replica_receipt(replica)
    receipt["outcome"] = "verification_failed"
    receipt["execution"]["qualification_complete"] = False
    receipt["steps"][-1]["outcome"] = "verification_failed"
    receipt["steps"][-1]["exit_code"] = 1
    return receipt


def _persist_aggregate_bundle(
    root: Path,
    replica: int,
    *,
    aggregate: dict | None = None,
    bootstrap_id: str = BOOTSTRAP_ID,
) -> tuple[str, dict, dict, dict]:
    aggregate = aggregate or _replica_receipt(replica)
    aggregate, operational, bootstrap = _qualified_bundle(
        root,
        aggregate,
        bootstrap_id=bootstrap_id,
    )
    relative_path = aggregate_receipt_relative_path(
        aggregate["qualification_replica"],
        aggregate["attempt_id"],
    )
    _write_json(root, relative_path, aggregate)
    return relative_path, aggregate, operational, bootstrap


def _qualification_set_bundle(
    root: Path,
    profile: dict,
) -> tuple[dict, str, list[str]]:
    aggregate_paths = [
        _persist_aggregate_bundle(root, replica)[0] for replica in (1, 2, 3)
    ]
    receipt, relative_path = build_qualification_set_receipt(
        repo_root=root,
        profile=profile,
        aggregate_receipt_paths=aggregate_paths,
    )
    return receipt, relative_path, aggregate_paths


class RhRemoteExecutionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))

    def setUp(self) -> None:
        self._collection_provenance_patch = patch.object(
            remote_contract,
            "_validate_collection_provenance",
            return_value=1,
        )
        self._collection_provenance_patch.start()

    def tearDown(self) -> None:
        if self._collection_provenance_patch is not None:
            self._collection_provenance_patch.stop()

    def messages(self, receipt: dict) -> list[str]:
        return [item.message for item in validate_receipt(receipt, self.profile).errors]

    def test_canonical_profile_and_receipt_schema_are_well_formed(self) -> None:
        result = validate_profile_file(PROFILE_PATH)
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(
            self.profile["execution"]["qualification_replicas"],
            [1, 2, 3],
        )
        schema = json.loads(RECEIPT_SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        self.assertEqual(
            schema["$id"],
            (
                "systems/mathematical_research/contracts/schemas/"
                "rh_remote_execution_qualification_receipt.schema.json"
            ),
        )
        errors = sorted(
            Draft202012Validator(schema).iter_errors(_qualified_receipt()),
            key=lambda item: list(item.absolute_path),
        )
        self.assertFalse(errors, [item.message for item in errors])

    def test_complete_qualified_receipt_is_valid(self) -> None:
        result = validate_receipt(_qualified_receipt(), self.profile)
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(result.counts["steps"], 4)

    def test_operational_fixture_matches_workstation_receipt_schema(self) -> None:
        workstation_schema = json.loads(
            (
                REPO_ROOT
                / "systems/workstation_control/contracts/"
                "remote-compute-receipt.v1.schema.json"
            ).read_text(encoding="utf-8")
        )
        Draft202012Validator.check_schema(workstation_schema)
        with tempfile.TemporaryDirectory() as directory:
            _, operational, _ = _qualified_bundle(Path(directory))
        errors = list(
            Draft202012Validator(workstation_schema).iter_errors(operational)
        )
        self.assertFalse(errors, [item.message for item in errors])

    def _assert_runner_imports_under_worker_safe_path(
        self,
        *,
        name: str,
        interpreter: str,
    ) -> None:
        checks_root = (
            REPO_ROOT
            / "systems/mathematical_research/checks/riemann_hypothesis"
        )
        path = checks_root / name
        probe = (
            "import runpy; "
            f"runpy.run_path({str(path)!r}, run_name='remote_import_probe')"
        )
        environment = dict(os.environ)
        environment.update(
            {
                "PYTHONSAFEPATH": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
            }
        )
        environment.pop("PYTHONHOME", None)
        environment.pop("PYTHONPATH", None)
        with tempfile.TemporaryDirectory() as raw:
            outcome = subprocess.run(
                [interpreter, "-P", "-c", probe],
                cwd=raw,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.assertEqual(outcome.returncode, 0, outcome.stderr)

    def test_numerical_runner_imports_under_worker_safe_path(self) -> None:
        self._assert_runner_imports_under_worker_safe_path(
            name="run_numerical_diagnostics.py",
            interpreter=sys.executable,
        )

    def test_exact_runner_imports_under_worker_safe_path(self) -> None:
        candidates = (
            REPO_ROOT / ".venv-mathematical-research/Scripts/python.exe",
            REPO_ROOT / ".venv-mathematical-research/bin/python",
            Path(sys.executable),
        )
        interpreter = next(
            (
                str(candidate)
                for candidate in candidates
                if candidate.is_file()
                and subprocess.run(
                    [str(candidate), "-P", "-c", "import flint"],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=15,
                ).returncode
                == 0
            ),
            None,
        )
        if interpreter is None:
            self.skipTest("python-flint is unavailable for the exact-runner probe")
        self._assert_runner_imports_under_worker_safe_path(
            name="run_exact_checks.py",
            interpreter=interpreter,
        )

    def test_qualified_receipt_enforces_kernel_observed_memory_floor(self) -> None:
        receipt = _qualified_receipt()
        receipt["host"]["memory_total_bytes"] = (
            EXPECTED_HOST_RESOURCES["minimum_memory_bytes"] - 1
        )
        self.assertTrue(
            any(
                "qualified host must provide at least" in item
                for item in self.messages(receipt)
            )
        )

    def test_nonfinite_telemetry_and_artifacts_are_rejected(self) -> None:
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                receipt = _qualified_receipt()
                receipt["steps"][0]["telemetry"]["wall_seconds"] = value
                self.assertTrue(
                    any("must be finite" in item for item in self.messages(receipt))
                )
                with self.assertRaises(ValueError):
                    qualification_artifact_sha256(receipt)

    def test_draft_2020_12_schema_rejects_placeholder_and_replica_drift(
        self,
    ) -> None:
        schema = json.loads(RECEIPT_SCHEMA_PATH.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        receipt = _qualified_receipt()
        receipt["qualification_replica"] = 4
        receipt["source_binding"]["expected_sha256"]["source_tree"] = "0" * 64
        messages = [item.message for item in validator.iter_errors(receipt)]
        self.assertTrue(any("greater than the maximum" in item for item in messages))
        self.assertTrue(any("does not match" in item for item in messages))

    def test_python_312_patch_is_recorded_but_not_canonized(self) -> None:
        receipt = _qualified_receipt()
        receipt["environment"]["python_version"] = "3.12.99"
        self.assertFalse(self.messages(receipt))
        receipt["environment"]["python_version"] = "3.13.0"
        self.assertTrue(
            any(
                "exact Python 3.12 patch version" in item
                for item in self.messages(receipt)
            )
        )

    def test_missing_hash_binding_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        del receipt["source_binding"]["observed_sha256"]["requirements_lock"]
        self.assertTrue(
            any("required key is missing" in item for item in self.messages(receipt))
        )

    def test_mismatched_hash_binding_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        receipt["source_binding"]["observed_sha256"]["verification_manifest"] = "c" * 64
        self.assertTrue(
            any("controller-expected digest" in item for item in self.messages(receipt))
        )

    def test_invalid_proof_claim_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        receipt["proof_boundary"]["establishes_riemann_hypothesis"] = True
        self.assertTrue(
            any("finite-evidence boundary" in item for item in self.messages(receipt))
        )

    def test_unauthorized_command_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        receipt["steps"][2]["argv"].append("--unreviewed-shortcut")
        self.assertTrue(
            any("unauthorized command" in item for item in self.messages(receipt))
        )

    def test_qualification_v1_forbids_retries(self) -> None:
        receipt = _qualified_receipt()
        receipt["attempt"] = 2
        receipt["operational_evidence"]["attempt_receipts"][0]["attempt"] = 2
        receipt["retry_of"] = {"invented": "retry"}
        messages = self.messages(receipt)
        self.assertTrue(any("permits only attempt 1" in item for item in messages))
        self.assertTrue(
            any("automatic retries are forbidden" in item for item in messages)
        )

    def test_qualified_receipt_cannot_omit_a_sequence_step(self) -> None:
        receipt = _qualified_receipt()
        receipt["steps"].pop()
        self.assertTrue(
            any(
                "complete canonical sequence" in item for item in self.messages(receipt)
            )
        )

    def test_repeated_exact_semantic_outputs_must_match(self) -> None:
        receipt = _qualified_receipt()
        receipt["steps"][3]["semantic_output_sha256"] = "c" * 64
        receipt["semantic_comparison"]["second_sha256"] = "c" * 64
        receipt["semantic_comparison"]["matched"] = False
        self.assertTrue(
            any(
                "matching repeated exact comparison" in item
                for item in self.messages(receipt)
            )
        )

    def test_sharding_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        receipt["execution"]["sharded"] = True
        receipt["execution"]["shard_count"] = 2
        messages = self.messages(receipt)
        self.assertTrue(any("sharding is forbidden" in item for item in messages))
        self.assertTrue(any("must equal one" in item for item in messages))

    def test_proof_state_write_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        receipt["state_integrity"]["proof_state_writes"] = True
        receipt["state_integrity"]["changed_tracked_paths"] = [
            EXPECTED_PROTECTED_PATHS[0]
        ]
        messages = self.messages(receipt)
        self.assertTrue(
            any("proof-state writes are forbidden" in item for item in messages)
        )
        self.assertTrue(any("must be empty" in item for item in messages))

    def test_profile_cannot_redefine_proof_boundary_or_commands(self) -> None:
        profile = copy.deepcopy(self.profile)
        profile["proof_boundary"]["establishes_riemann_hypothesis"] = True
        profile["execution"]["commands"][0]["argv"].append("--invented")
        messages = [item.message for item in validate_profile(profile).errors]
        self.assertGreaterEqual(
            sum("selected canonical qualification profile" in item for item in messages),
            2,
        )

    def test_operational_evidence_must_be_workstation_owned_and_hash_bound(
        self,
    ) -> None:
        receipt = _qualified_receipt()
        reference = receipt["operational_evidence"]["attempt_receipts"][0]
        receipt["operational_evidence"]["owner"] = "mathematical_research"
        reference["sha256"] = "not-a-digest"
        messages = self.messages(receipt)
        self.assertTrue(
            any("owned by workstation_control" in item for item in messages)
        )
        self.assertTrue(any("lowercase SHA-256" in item for item in messages))

    def test_attempt_identity_and_replica_are_cross_bound(self) -> None:
        receipt = _qualified_receipt()
        reference = receipt["operational_evidence"]["attempt_receipts"][0]
        reference["attempt_id"] = "rca-" + "9" * 20
        reference["qualification_replica"] = 2
        messages = self.messages(receipt)
        self.assertTrue(
            any("aggregate receipt attempt_id" in item for item in messages)
        )
        self.assertTrue(
            any("aggregate receipt qualification_replica" in item for item in messages)
        )

    def test_replica_must_be_profile_authorized(self) -> None:
        receipt = _qualified_receipt()
        receipt["qualification_replica"] = 4
        receipt["operational_evidence"]["attempt_receipts"][0][
            "qualification_replica"
        ] = 4
        self.assertTrue(
            any(
                "profile-authorized qualification replicas" in item
                for item in self.messages(receipt)
            )
        )

    def test_all_zero_digest_is_rejected(self) -> None:
        receipt = _qualified_receipt()
        receipt["operational_evidence"]["attempt_receipts"][0]["sha256"] = "0" * 64
        self.assertTrue(
            any("all-zero SHA-256" in item for item in self.messages(receipt))
        )

    def test_bundle_validates_operational_and_bootstrap_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aggregate, _, _ = _qualified_bundle(root)
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(result.counts["operational_receipts"], 1)
        self.assertEqual(result.counts["bootstrap_receipts"], 1)
        self.assertEqual(result.counts["collection_attestations"], 1)

    def test_aggregate_builder_rejects_receipt_without_collection_attestation(
        self,
    ) -> None:
        self._collection_provenance_patch.stop()
        self._collection_provenance_patch = None
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            aggregate, _operational, _bootstrap = _qualified_bundle(root)
            operational_path = aggregate["operational_evidence"][
                "attempt_receipts"
            ][0]["path"]
            with self.assertRaisesRegex(
                QualificationContractError,
                "full-collection attestation is missing",
            ):
                build_aggregate_receipt(
                    repo_root=root,
                    profile=self.profile,
                    operational_receipt_path=operational_path,
                )

    def test_bundle_rejects_missing_operational_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = validate_receipt_bundle(
                _qualified_receipt(),
                self.profile,
                repo_root=Path(directory),
            )
        self.assertTrue(
            any(
                "referenced artifact file does not exist" in item.message
                for item in result.errors
            )
        )

    def test_bundle_rejects_swapped_operational_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aggregate, _, _ = _qualified_bundle(root)
            aggregate["operational_evidence"]["attempt_receipts"][0]["sha256"] = (
                "d" * 64
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                "does not match the referenced artifact bytes" in item.message
                for item in result.errors
            )
        )

    def test_bundle_rejects_hash_valid_swapped_attempt_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aggregate, operational, _ = _qualified_bundle(root)
            operational["job_id"] = "rcj-" + "9" * 20
            operational["attempt_id"] = "rca-" + "8" * 20
            reference = aggregate["operational_evidence"]["attempt_receipts"][0]
            reference["sha256"] = _write_json(
                root,
                reference["path"],
                operational,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        locations = {item.location for item in result.errors}
        self.assertIn("operational_receipt.job_id", locations)
        self.assertIn("operational_receipt.attempt_id", locations)

    def test_bundle_rejects_hash_bound_field_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aggregate, operational, _ = _qualified_bundle(root)
            operational["environment"]["kernel"] = "drifted-kernel"
            reference = aggregate["operational_evidence"]["attempt_receipts"][0]
            reference["sha256"] = _write_json(
                root,
                reference["path"],
                operational,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                item.location == "operational_receipt.environment"
                for item in result.errors
            )
        )

    def test_bundle_rejects_missing_bootstrap_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aggregate, operational, _ = _qualified_bundle(root)
            bootstrap_path = operational["bootstrap_receipt_path"]
            root.joinpath(*bootstrap_path.split("/")).unlink()
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                item.location == "operational_receipt.bootstrap_receipt.path"
                and "does not exist" in item.message
                for item in result.errors
            )
        )

    def test_bundle_rejects_hash_bound_bootstrap_resource_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aggregate, operational, bootstrap = _qualified_bundle(root)
            bootstrap["memory_total_bytes"] += 1
            operational["bootstrap_receipt_sha256"] = _write_json(
                root,
                operational["bootstrap_receipt_path"],
                bootstrap,
            )
            reference = aggregate["operational_evidence"]["attempt_receipts"][0]
            reference["sha256"] = _write_json(
                root,
                reference["path"],
                operational,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                item.location
                == "operational_receipt.bootstrap_receipt.memory_total_bytes"
                and "aggregate qualification host resource" in item.message
                for item in result.errors
            )
        )

    def test_aggregate_builder_reconstructs_and_validates_one_chain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected, _, _ = _qualified_bundle(root)
            operational_path = expected["operational_evidence"]["attempt_receipts"][0][
                "path"
            ]
            aggregate, relative_path = build_aggregate_receipt(
                repo_root=root,
                profile=self.profile,
                operational_receipt_path=operational_path,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(aggregate, expected)
        self.assertEqual(
            relative_path,
            aggregate_receipt_relative_path(
                QUALIFICATION_REPLICA,
                ATTEMPT_ID,
            ),
        )

    def test_partial_failure_builder_preserves_only_available_evidence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operational_path, operational, _ = _partial_operational_bundle(root)
            aggregate, _ = build_aggregate_receipt(
                repo_root=root,
                profile=self.profile,
                operational_receipt_path=operational_path,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        schema = json.loads(RECEIPT_SCHEMA_PATH.read_text(encoding="utf-8"))
        schema_errors = list(Draft202012Validator(schema).iter_errors(aggregate))
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertFalse(schema_errors, [item.message for item in schema_errors])
        self.assertEqual(aggregate["failure"], operational["failure"])
        self.assertIsNone(aggregate["environment"])
        self.assertIsNone(aggregate["state_integrity"])
        self.assertIsNone(
            aggregate["source_binding"]["source_manifest_verified_before"]
        )
        self.assertIsNone(aggregate["source_binding"]["observed_sha256"])

    def test_partial_failure_builder_preserves_available_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operational_path, operational, _ = _partial_operational_bundle(
                root,
                status="infrastructure_error",
                preserve_available_evidence=True,
            )
            for key in (
                "environment_os_read_only",
                "environment_authority_unchanged",
                "environment_receipt_sha256",
            ):
                operational["state_integrity"].pop(key)
            _write_json(root, operational_path, operational)
            aggregate, _ = build_aggregate_receipt(
                repo_root=root,
                profile=self.profile,
                operational_receipt_path=operational_path,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(aggregate["environment"], operational["environment"])
        self.assertIsInstance(aggregate["state_integrity"], dict)
        self.assertEqual(aggregate["failure"]["category"], "infrastructure_error")

    def test_partial_failure_preserves_completed_direct_exact_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operational_path, operational, _ = _partial_operational_bundle(
                root,
                status="infrastructure_error",
                preserve_available_evidence=True,
            )
            completed = _qualified_receipt()["steps"][:3]
            operational["steps"] = completed
            operational["semantic_comparison"]["first_sha256"] = completed[2][
                "semantic_output_sha256"
            ]
            _write_json(root, operational_path, operational)
            aggregate, _ = build_aggregate_receipt(
                repo_root=root,
                profile=self.profile,
                operational_receipt_path=operational_path,
            )
            result = validate_receipt_bundle(
                aggregate,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertFalse(aggregate["semantic_comparison"]["performed"])
        self.assertEqual(
            aggregate["semantic_comparison"]["first_sha256"],
            completed[2]["semantic_output_sha256"],
        )
        self.assertIsNone(aggregate["semantic_comparison"]["second_sha256"])

    def test_partial_failure_rejects_unbound_first_semantic_digest(self) -> None:
        receipt = _qualified_receipt()
        receipt["outcome"] = "infrastructure_error"
        receipt["execution"]["qualification_complete"] = False
        receipt["steps"] = receipt["steps"][:2]
        receipt["semantic_comparison"] = {
            "performed": False,
            "normalization": "ordered_exact_checker_outcomes_v1",
            "first_step_id": "direct_exact",
            "second_step_id": "sys_full",
            "first_sha256": EXACT_SEMANTIC_DIGEST,
            "second_sha256": None,
            "matched": False,
        }
        receipt["failure"] = _failure_evidence("infrastructure_error")
        messages = self.messages(receipt)
        self.assertTrue(
            any("available direct_exact" in message for message in messages)
        )

    def test_partial_failure_rejects_mismatched_first_semantic_digest(self) -> None:
        receipt = _qualified_receipt()
        receipt["outcome"] = "infrastructure_error"
        receipt["execution"]["qualification_complete"] = False
        receipt["steps"] = receipt["steps"][:3]
        receipt["semantic_comparison"] = {
            "performed": False,
            "normalization": "ordered_exact_checker_outcomes_v1",
            "first_step_id": "direct_exact",
            "second_step_id": "sys_full",
            "first_sha256": "f" * 64,
            "second_sha256": None,
            "matched": False,
        }
        receipt["failure"] = _failure_evidence("infrastructure_error")
        messages = self.messages(receipt)
        self.assertTrue(
            any("available direct_exact" in message for message in messages)
        )

    def test_operational_environment_integrity_evidence_is_tamper_detected(
        self,
    ) -> None:
        mutations = (
            ("environment_os_read_only", None),
            ("environment_authority_unchanged", False),
            ("environment_receipt_sha256", DIGEST),
        )
        for key, replacement in mutations:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                aggregate, operational, _ = _qualified_bundle(root)
                operational_path = aggregate["operational_evidence"][
                    "attempt_receipts"
                ][0]["path"]
                if replacement is None:
                    operational["state_integrity"].pop(key)
                else:
                    operational["state_integrity"][key] = replacement
                _write_json(root, operational_path, operational)
                with self.assertRaises(QualificationContractError):
                    build_aggregate_receipt(
                        repo_root=root,
                        profile=self.profile,
                        operational_receipt_path=operational_path,
                    )

    def test_operational_isolation_evidence_is_tamper_detected(self) -> None:
        for key in (
            "environment_os_read_only",
            "control_roots_os_read_only",
        ):
            for mutation in ("missing", False):
                with (
                    self.subTest(key=key, mutation=mutation),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    aggregate, operational, _ = _qualified_bundle(root)
                    operational_path = aggregate["operational_evidence"][
                        "attempt_receipts"
                    ][0]["path"]
                    if mutation == "missing":
                        operational["isolation"].pop(key)
                    else:
                        operational["isolation"][key] = False
                    _write_json(root, operational_path, operational)
                    with self.assertRaises(QualificationContractError):
                        build_aggregate_receipt(
                            repo_root=root,
                            profile=self.profile,
                            operational_receipt_path=operational_path,
                        )

    def test_partial_augmented_integrity_requires_environment_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operational_path, operational, _ = _partial_operational_bundle(
                root,
                status="infrastructure_error",
                preserve_available_evidence=True,
            )
            operational["environment"] = None
            _write_json(root, operational_path, operational)
            with self.assertRaises(QualificationContractError):
                build_aggregate_receipt(
                    repo_root=root,
                    profile=self.profile,
                    operational_receipt_path=operational_path,
                )

    def test_partial_failure_category_must_match_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operational_path, operational, _ = _partial_operational_bundle(root)
            operational["failure"]["category"] = "preflight_rejected"
            _write_json(root, operational_path, operational)
            with self.assertRaisesRegex(
                QualificationContractError,
                "must match the terminal failure outcome",
            ):
                build_aggregate_receipt(
                    repo_root=root,
                    profile=self.profile,
                    operational_receipt_path=operational_path,
                )

    def test_ordinary_outcome_rejects_failure_and_partial_evidence(self) -> None:
        receipt = _qualified_receipt()
        receipt["failure"] = _failure_evidence("environment_error")
        receipt["environment"] = None
        receipt["state_integrity"] = None
        receipt["source_binding"]["observed_sha256"] = None
        errors = validate_receipt(receipt, self.profile).errors
        messages = [item.message for item in errors]
        locations = {item.location for item in errors}
        self.assertTrue(any("require failure=null" in item for item in messages))
        self.assertIn("receipt.environment", locations)
        self.assertIn("receipt.state_integrity", locations)
        self.assertTrue(
            any("observed source/profile hashes" in item for item in messages)
        )

    def test_qualification_set_schema_and_semantics_accept_builder_output(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, relative_path, _ = _qualification_set_bundle(
                root,
                self.profile,
            )
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        schema = json.loads(QUALIFICATION_SET_SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        schema_errors = list(Draft202012Validator(schema).iter_errors(receipt))
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertFalse(schema_errors, [item.message for item in schema_errors])
        self.assertEqual(
            [item["qualification_replica"] for item in receipt["replicas"]],
            [1, 2, 3],
        )
        self.assertTrue(relative_path.endswith("/qualification-set.json"))

    def test_qualification_set_rejects_missing_replica(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _qualification_set_bundle(root, self.profile)
            receipt["replicas"].pop()
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                "exactly three replica references" in item.message
                for item in result.errors
            )
        )

    def test_qualification_set_rejects_swapped_replicas(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _qualification_set_bundle(root, self.profile)
            receipt["replicas"][0], receipt["replicas"][1] = (
                receipt["replicas"][1],
                receipt["replicas"][0],
            )
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any("ordered replica" in item.message for item in result.errors)
        )

    def test_qualification_set_rejects_duplicate_replica(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _qualification_set_bundle(root, self.profile)
            receipt["replicas"][1] = copy.deepcopy(receipt["replicas"][0])
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                "must not duplicate replica identities" in item.message
                for item in result.errors
            )
        )

    def test_qualification_set_builder_rejects_changed_source_commit(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [
                _persist_aggregate_bundle(root, 1)[0],
                _persist_aggregate_bundle(
                    root,
                    2,
                    aggregate=_replica_receipt(
                        2,
                        commit_sha="2" * 40,
                    ),
                )[0],
                _persist_aggregate_bundle(root, 3)[0],
            ]
            with self.assertRaisesRegex(
                QualificationContractError,
                "source commit",
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=paths,
                )

    def test_qualification_set_builder_rejects_changed_authority_profile(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [
                _persist_aggregate_bundle(root, 1)[0],
                _persist_aggregate_bundle(
                    root,
                    2,
                    aggregate=_replica_receipt(
                        2,
                        authority_digest="d" * 64,
                    ),
                    bootstrap_id="4" * 20,
                )[0],
                _persist_aggregate_bundle(root, 3)[0],
            ]
            with self.assertRaisesRegex(
                QualificationContractError,
                "authority hashes|bootstrap binding",
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=paths,
                )

    def test_qualification_set_builder_rejects_changed_host_and_bootstrap(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            changed = _replica_receipt(2)
            changed["host"]["memory_total_bytes"] += 4096
            paths = [
                _persist_aggregate_bundle(root, 1)[0],
                _persist_aggregate_bundle(
                    root,
                    2,
                    aggregate=changed,
                    bootstrap_id="4" * 20,
                )[0],
                _persist_aggregate_bundle(root, 3)[0],
            ]
            with self.assertRaisesRegex(
                QualificationContractError,
                "host|bootstrap binding",
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=paths,
                )

    def test_qualification_set_builder_rejects_changed_host_fingerprint(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = _persist_aggregate_bundle(root, 1)[0]
            second, aggregate, operational, _ = _persist_aggregate_bundle(
                root,
                2,
            )
            operational["bootstrap_host_key_fingerprint"] = "SHA256:" + "B" * 43
            reference = aggregate["operational_evidence"]["attempt_receipts"][0]
            reference["sha256"] = _write_json(
                root,
                reference["path"],
                operational,
            )
            _write_json(root, second, aggregate)
            third = _persist_aggregate_bundle(root, 3)[0]
            with self.assertRaisesRegex(
                QualificationContractError,
                "bootstrap binding",
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=[first, second, third],
                )

    def test_qualification_set_builder_rejects_unqualified_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [
                _persist_aggregate_bundle(root, 1)[0],
                _persist_aggregate_bundle(
                    root,
                    2,
                    aggregate=_failed_replica_receipt(2),
                )[0],
                _persist_aggregate_bundle(root, 3)[0],
            ]
            with self.assertRaisesRegex(
                QualificationContractError,
                "every set replica must be qualified",
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=paths,
                )

    def test_qualification_set_builder_rejects_partial_failure_evidence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            operational_path, _, _ = _partial_operational_bundle(root)
            partial, partial_path = build_aggregate_receipt(
                repo_root=root,
                profile=self.profile,
                operational_receipt_path=operational_path,
            )
            _write_json(root, partial_path, partial)
            paths = [
                partial_path,
                _persist_aggregate_bundle(
                    root,
                    2,
                    bootstrap_id="4" * 20,
                )[0],
                _persist_aggregate_bundle(
                    root,
                    3,
                    bootstrap_id="5" * 20,
                )[0],
            ]
            with self.assertRaisesRegex(
                QualificationContractError,
                ("every set replica must be qualified|terminal failure evidence"),
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=paths,
                )

    def test_qualification_set_builder_rejects_cross_replica_digest_mismatch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [
                _persist_aggregate_bundle(root, 1)[0],
                _persist_aggregate_bundle(
                    root,
                    2,
                    aggregate=_replica_receipt(
                        2,
                        semantic_digest="c" * 64,
                    ),
                )[0],
                _persist_aggregate_bundle(root, 3)[0],
            ]
            with self.assertRaisesRegex(
                QualificationContractError,
                "normalized exact semantic digest",
            ):
                build_qualification_set_receipt(
                    repo_root=root,
                    profile=self.profile,
                    aggregate_receipt_paths=paths,
                )

    def test_qualification_set_rejects_all_zero_hash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _qualification_set_bundle(root, self.profile)
            receipt["common_binding"]["workstation_profile_sha256"] = "0" * 64
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                "all-zero SHA-256 placeholders are forbidden" in item.message
                for item in result.errors
            )
        )

    def test_qualification_set_rejects_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _qualification_set_bundle(root, self.profile)
            receipt["replicas"][0]["aggregate_receipt"]["path"] = (
                "../qualification-receipt.json"
            )
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any(
                "canonical artifact path" in item.message
                or "safe repo-relative artifact path" in item.message
                for item in result.errors
            )
        )

    def test_qualification_set_rejects_symlinked_aggregate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _qualification_set_bundle(root, self.profile)
            relative_path = receipt["replicas"][0]["aggregate_receipt"]["path"]
            aggregate_path = root.joinpath(*relative_path.split("/"))
            saved_path = root / "saved-aggregate.json"
            saved_path.write_bytes(aggregate_path.read_bytes())
            aggregate_path.unlink()
            try:
                os.symlink(saved_path, aggregate_path)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            result = validate_qualification_set_receipt(
                receipt,
                self.profile,
                repo_root=root,
            )
        self.assertTrue(
            any("must not traverse symlinks" in item.message for item in result.errors)
        )

    def test_cli_dry_run_rejects_fabricated_aggregate_evidence_without_writing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_json(
                root,
                PROFILE_PATH.relative_to(REPO_ROOT).as_posix(),
                self.profile,
            )
            expected, _, _ = _qualified_bundle(root)
            operational_path = expected["operational_evidence"]["attempt_receipts"][0][
                "path"
            ]
            prospective_path = aggregate_receipt_relative_path(
                QUALIFICATION_REPLICA,
                ATTEMPT_ID,
            )
            target = root.joinpath(*prospective_path.split("/"))
            self.assertFalse(target.exists())
            before = _tree_snapshot(root)
            completed = subprocess.run(
                [
                    sys.executable,
                    str(QUALIFICATION_TOOL_PATH),
                    "build-aggregate",
                    "--workstation-receipt",
                    operational_path,
                    "--dry-run",
                    "--profile-version",
                    "1",
                    "--root",
                    str(root),
                    "--format",
                    "json",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            payload = json.loads(completed.stdout)
            target_existed = target.exists()
            after = _tree_snapshot(root)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(payload["status"], "error")
        self.assertIn(
            "full-collection attestation is missing",
            payload["errors"][0]["message"],
        )
        self.assertFalse(target_existed)
        self.assertEqual(after, before)

    def test_cli_dry_run_rejects_fabricated_set_evidence_without_writing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_json(
                root,
                PROFILE_PATH.relative_to(REPO_ROOT).as_posix(),
                self.profile,
            )
            expected, prospective_path, aggregate_paths = _qualification_set_bundle(
                root, self.profile
            )
            target = root.joinpath(*prospective_path.split("/"))
            self.assertFalse(target.exists())
            before = _tree_snapshot(root)
            command = [
                sys.executable,
                str(QUALIFICATION_TOOL_PATH),
                "build-set",
            ]
            for aggregate_path in aggregate_paths:
                command.extend(["--aggregate", aggregate_path])
            command.extend(
                [
                    "--dry-run",
                    "--profile-version",
                    "1",
                    "--root",
                    str(root),
                    "--format",
                    "json",
                ]
            )
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
            )
            payload = json.loads(completed.stdout)
            target_existed = target.exists()
            after = _tree_snapshot(root)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(payload["status"], "error")
        self.assertIn(
            "full-collection attestation is missing",
            payload["errors"][0]["message"],
        )
        self.assertFalse(target_existed)
        self.assertEqual(after, before)

    def test_qualification_writer_rejects_nonartifact_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(
                QualificationContractError,
                "canonical ignored artifact paths",
            ):
                write_qualification_artifact(
                    repo_root=Path(directory),
                    relative_path="outside.json",
                    payload={"not": "allowed"},
                )


def _v2_receipt(replica: int = 1) -> dict:
    receipt = _replica_receipt(replica)
    spec = remote_contract.QUALIFICATION_V2
    receipt["schema_version"] = spec.version
    receipt["profile_id"] = spec.profile_id
    for key in ("expected_sha256", "observed_sha256"):
        receipt["source_binding"][key] = {name: DIGEST for name in spec.hash_bindings}
    for step, command in zip(receipt["steps"], spec.commands):
        step["argv"] = [PYTHON_EXECUTABLE, *command["argv"][1:]]
    return receipt


def _v2_bundle(root: Path, replica: int = 1) -> tuple[dict, dict, str]:
    aggregate, operational, _ = _qualified_bundle(root, _v2_receipt(replica))
    operational["schema_version"] = "wc.remote_compute_receipt.v9"
    reference = aggregate["operational_evidence"]["attempt_receipts"][0]
    reference["sha256"] = _write_json(root, reference["path"], operational)
    relative_path = aggregate_receipt_relative_path(replica, aggregate["attempt_id"])
    _write_json(root, relative_path, aggregate)
    return aggregate, operational, relative_path


class RhRemoteExecutionV2ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.profile_path = PROFILE_PATH.with_name(
            "rh_remote_execution_qualification_profile.v2.json"
        )
        cls.profile = json.loads(cls.profile_path.read_text(encoding="utf-8"))
        cls.legacy_profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))

    def assert_valid(self, result) -> None:
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])

    def test_v2_profile_and_receipt_preserve_v1_without_shared_mutation(self) -> None:
        legacy_before = copy.deepcopy(EXPECTED_COMMANDS)
        self.assert_valid(validate_profile(self.profile))
        self.assert_valid(validate_receipt(_v2_receipt(), self.profile))
        self.assert_valid(validate_receipt(_qualified_receipt(), self.legacy_profile))
        self.assertEqual(EXPECTED_COMMANDS, legacy_before)
        self.assertFalse(validate_receipt(_v2_receipt(), self.legacy_profile).ok)
        self.assertFalse(validate_receipt(_qualified_receipt(), self.profile).ok)
        changed = remote_contract.QUALIFICATION_V2.commands
        changed[0]["argv"].append("untrusted")
        self.assert_valid(validate_profile(self.profile))

    def test_v2_rejects_drift_retry_candidate_and_missing_runner_binding(self) -> None:
        mutations = (
            lambda value: value["steps"][0].update(argv=_step(0)["argv"]),
            lambda value: value.update(attempt=2),
            lambda value: value.update(retry_of=ATTEMPT_ID),
            lambda value: value.update(qualification_replica=4),
            lambda value: value["source_binding"].update(
                source_delivery="exact_candidate_commit_archive"
            ),
            lambda value: value["source_binding"]["expected_sha256"].pop("tool_handshake"),
        )
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                receipt = _v2_receipt()
                mutate(receipt)
                self.assertFalse(validate_receipt(receipt, self.profile).ok)

    def test_v2_command_profile_remains_exact(self) -> None:
        changed = copy.deepcopy(self.profile)
        changed["execution"]["commands"][0]["argv"] = _step(0)["argv"]
        self.assertFalse(validate_profile(changed).ok)
        changed = copy.deepcopy(self.profile)
        changed["outcomes"]["automatic_retry_allowed_after"] = ["environment_error"]
        self.assertFalse(validate_profile(changed).ok)

    def test_v2_aggregate_and_set_builders_bind_new_wire_and_schemas(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            remote_contract, "_validate_collection_provenance", return_value=1
        ):
            root = Path(directory)
            paths = []
            for replica in (1, 2, 3):
                expected, _, aggregate_path = _v2_bundle(root, replica)
                reference = expected["operational_evidence"]["attempt_receipts"][0]
                aggregate, path = build_aggregate_receipt(
                    repo_root=root, profile=self.profile,
                    operational_receipt_path=reference["path"],
                )
                self.assertEqual(aggregate, expected)
                self.assertEqual(path, aggregate_path)
                schema = json.loads((REPO_ROOT / self.profile["receipt_schema"]).read_text())
                Draft202012Validator.check_schema(schema)
                self.assertEqual(list(Draft202012Validator(schema).iter_errors(aggregate)), [])
                paths.append(path)
            receipt, _ = build_qualification_set_receipt(
                repo_root=root, profile=self.profile, aggregate_receipt_paths=paths,
            )
            self.assert_valid(validate_qualification_set_receipt(
                receipt, self.profile, repo_root=root,
            ))
            self.assertEqual(receipt["schema_version"], 2)
            schema = json.loads(QUALIFICATION_SET_SCHEMA_PATH.with_name(
                "rh_remote_execution_qualification_set_receipt.v2.schema.json"
            ).read_text())
            Draft202012Validator.check_schema(schema)
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(receipt)), [])
            self.assertFalse(validate_qualification_set_receipt(
                receipt, self.legacy_profile, repo_root=root,
            ).ok)

    def test_v2_rejects_old_operational_wire_even_with_rebound_hash(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            remote_contract, "_validate_collection_provenance", return_value=1
        ):
            root = Path(directory)
            receipt, operational, _ = _v2_bundle(root)
            operational["schema_version"] = "wc.remote_compute_receipt.v1"
            reference = receipt["operational_evidence"]["attempt_receipts"][0]
            reference["sha256"] = _write_json(root, reference["path"], operational)
            result = validate_receipt_bundle(receipt, self.profile, repo_root=root)
        self.assertTrue(any(
            item.location == "operational_receipt.schema_version" for item in result.errors
        ))

    def test_v2_fabricated_bundle_still_requires_full_collection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt, _, _ = _v2_bundle(root)
            result = validate_receipt_bundle(receipt, self.profile, repo_root=root)
        self.assertTrue(any("full-collection attestation is missing" in item.message
                            for item in result.errors))

    def test_reader_selection_requires_exact_identity_and_canonical_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = aggregate_receipt_relative_path(1, ATTEMPT_ID)
            for receipt, version in ((_qualified_receipt(), 1), (_v2_receipt(), 2)):
                _write_json(root, path, receipt)
                self.assertEqual(remote_contract.qualification_artifact_profile_version(
                    artifact_path=path, repo_root=root,
                ), version)
            receipt["schema_version"] = 1
            _write_json(root, path, receipt)
            with self.assertRaisesRegex(QualificationContractError, "version/identity"):
                remote_contract.qualification_artifact_profile_version(
                    artifact_path=path, repo_root=root,
                )
            with self.assertRaisesRegex(QualificationContractError, "canonical"):
                remote_contract.qualification_artifact_profile_version(
                    artifact_path="../outside.json", repo_root=root,
                )

    def test_cli_validate_preserves_historical_default_reading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_json(root, PROFILE_PATH.relative_to(REPO_ROOT).as_posix(), self.legacy_profile)
            path, _, _, _ = _persist_aggregate_bundle(root, 1)
            completed = subprocess.run(
                [sys.executable, str(QUALIFICATION_TOOL_PATH), "validate", "--path", path,
                 "--root", str(root), "--format", "json"],
                check=False, capture_output=True, text=True,
            )
            payload = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertTrue(any("full-collection attestation is missing" in item["message"]
                            for item in payload["errors"]))
        self.assertFalse(any("profile" in item["message"] for item in payload["errors"]))

    def test_cli_defaults_to_v2_and_rejects_fabricated_evidence_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_json(root, self.profile_path.relative_to(REPO_ROOT).as_posix(), self.profile)
            receipt, _, _ = _v2_bundle(root)
            reference = receipt["operational_evidence"]["attempt_receipts"][0]
            before = _tree_snapshot(root)
            completed = subprocess.run(
                [sys.executable, str(QUALIFICATION_TOOL_PATH), "build-aggregate",
                 "--workstation-receipt", reference["path"], "--dry-run",
                 "--root", str(root), "--format", "json"],
                check=False, capture_output=True, text=True,
            )
            payload = json.loads(completed.stdout)
            self.assertEqual(_tree_snapshot(root), before)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertIn("full-collection attestation is missing", payload["errors"][0]["message"])


if __name__ == "__main__":
    unittest.main()
