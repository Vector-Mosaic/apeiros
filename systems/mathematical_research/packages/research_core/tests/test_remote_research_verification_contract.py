from __future__ import annotations

import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.remote_research_verification_contract import (  # noqa: E402
    EXPECTED_JOBS,
    EXPECTED_PROOF_BOUNDARY,
    PROFILE_RELATIVE_PATH,
    PROFILE_WIRE_VERSIONS,
    VALIDATION_FLAGS,
    assess_research_verification,
    canonical_profile_sha256,
    profile_relative_path,
    profile_version_for_receipt,
    selected_entry_sha256,
    stable_research_identity,
    validate_research_collection,
    validate_research_profile,
    validate_research_receipt,
)


PROFILE_PATH = REPO_ROOT / Path(*PROFILE_RELATIVE_PATH.split("/"))
RECEIPT_SCHEMA_PATH = (
    REPO_ROOT
    / "systems"
    / "workstation_control"
    / "contracts"
    / "remote-compute-receipt.v2.schema.json"
)
COLLECTION_SCHEMA_PATH = (
    REPO_ROOT
    / "systems"
    / "workstation_control"
    / "contracts"
    / "remote-compute-collection-attestation.v2.schema.json"
)
DIGEST = "a" * 64
SOURCE_COMMIT = "b" * 40
PYTHON = "/example/research-install/rh/.venv/bin/python"


def _load_profile(version: int = 1) -> tuple[dict, str]:
    raw = (REPO_ROOT / profile_relative_path(version)).read_bytes()
    return json.loads(raw), canonical_profile_sha256(raw)


def _artifact(kind: str) -> dict:
    return {
        "path": f"artifacts/remote/{kind}.json",
        "sha256": DIGEST,
        "size_bytes": 10,
    }


def _reference(name: str) -> dict:
    return {
        "path": f"artifacts/remote/{name}.json",
        "sha256": DIGEST,
        "bytes": 10,
    }


def _receipt(selector: str = "rh_sys_ci", run_number: int = 1, *,
             version: int = 1, source_authority: dict | None = None) -> dict:
    profile, profile_sha = _load_profile(version)
    if version == 4 and source_authority is None:
        source_authority = {"mode": "integrated-building"}
    job_id, attempt_id = stable_research_identity(
        research_profile_sha256=profile_sha,
        selector=selector,
        source_commit=SOURCE_COMMIT,
        run_number=run_number,
        profile_version=version,
        source_authority=source_authority,
    )
    expected_step = profile["execution"]["jobs"][selector]["steps"][0]
    python_executable = (
        PYTHON if version == 1 else
        "/example/research-service/remote-compute/venvs/mathematical-research/bin/python"
    )
    step = {
        "step_id": expected_step["step_id"],
        "argv": [python_executable, *expected_step["argv"][1:]],
        "timeout_seconds": expected_step["timeout_seconds"],
        "outcome": "passed",
        "exit_code": 0,
        "timed_out": False,
        "started_at": "2026-08-02T00:00:00Z",
        "ended_at": "2026-08-02T00:00:01Z",
        "semantic_output_sha256": DIGEST,
        "telemetry": {
            "wall_seconds": 1.0,
            "user_cpu_seconds": 0.5,
            "system_cpu_seconds": 0.1,
            "peak_rss_bytes": 1024,
            "swap_in_bytes": 0,
            "swap_out_bytes": 0,
            "io_read_bytes": 0,
            "io_write_bytes": 0,
            "oom_killed": False,
        },
        "artifacts": {
            key: _artifact(key)
            for key in ("stdout", "stderr", "combined", "summary", "telemetry")
        },
    }
    authority = {key: DIGEST for key in profile["source_binding"]["required_hash_bindings"]}
    authority["source_tree"] = DIGEST
    authority["research_verification_profile"] = profile_sha
    return {
        "schema_version": f"wc.remote_compute_receipt.v{PROFILE_WIRE_VERSIONS[version]}",
        "job_id": job_id,
        "attempt_id": attempt_id,
        "run_number": run_number,
        "attempt": 1,
        "profile_id": "wc.remote_compute_profile.rh_linux",
        "profile_sha256": DIGEST,
        "bootstrap_receipt_path": (
            "artifacts/workstation_control/remote_compute/bootstrap/receipts/"
            + "c" * 20
            + "/bootstrap-receipt.json"
        ),
        "bootstrap_receipt_sha256": DIGEST,
        "bootstrap_host_key_fingerprint": "SHA256:" + "A" * 43,
        "environment_authority_sha256": DIGEST,
        "research_profile_ref": profile_relative_path(version),
        "research_profile_sha256": profile_sha,
        "selected_entry_sha256": selected_entry_sha256(selector, profile_version=version),
        "job_selector": selector,
        "source_commit": SOURCE_COMMIT,
        "source_delivery": "exact_pushed_commit_archive",
        "controller_worktree_included": False,
        "source_tree_manifest_sha256": DIGEST,
        "authority_hashes": authority,
        "status": "passed",
        "transport_terminal_status": "qualified",
        "started_at": "2026-08-02T00:00:00Z",
        "finished_at": "2026-08-02T00:00:01Z",
        "duration_seconds": 1.0,
        "exit_code": 0,
        "timed_out": False,
        "cancelled": False,
        "artifact_manifest_sha256": DIGEST,
        "environment": {
            "os_name": "Ubuntu",
            "os_version": "24.04",
            "kernel": "6.8",
            "architecture": "x86_64",
            "python_executable": python_executable,
            "python_version": "3.12.3",
            "isolated_virtual_environment": True,
            "package_versions": {"sympy": "1.14.0"},
            "installed_packages_sha256": DIGEST,
        },
        "isolation": {
            "cgroup_v2": True,
            "memory_max_bytes": 25_769_803_776,
            "memory_swap_max_bytes": 0,
            "af_inet_denied": True,
            "source_tree_os_read_only": True,
            "environment_os_read_only": True,
            "control_roots_os_read_only": True,
            "writable_paths": ["runtime", "source/artifacts"],
        },
        "steps": [step],
        "state_integrity": {
            "proof_state_writes": False,
            "changed_tracked_paths": [],
            "source_tree_clean_after": True,
            "source_tree_os_read_only": True,
            "environment_os_read_only": True,
            "environment_authority_unchanged": True,
            "environment_receipt_sha256": DIGEST,
            "protected_path_hashes": [
                {
                    "path": (
                        "systems/mathematical_research/projects/"
                        "riemann_hypothesis/research_state.json"
                    ),
                    "before_sha256": DIGEST,
                    "after_sha256": DIGEST,
                },
                {
                    "path": (
                        "docs/systems/mathematical_research/Operations/"
                        "RH_Active_Research_Campaign.md"
                    ),
                    "before_sha256": DIGEST,
                    "after_sha256": DIGEST,
                },
            ],
        },
        "failure": None,
        "proof_boundary": copy.deepcopy(EXPECTED_PROOF_BOUNDARY),
        **({"source_authority": source_authority} if version == 4 else {}),
    }


def _collection(receipt: dict) -> dict:
    return {
        "schema_version": receipt["schema_version"].replace("receipt", "collection_attestation"),
        "attestation_role": "workstation_control_validated_research_collection",
        "job_id": receipt["job_id"],
        "attempt_id": receipt["attempt_id"],
        "run_number": receipt["run_number"],
        "attempt": receipt["attempt"],
        "status": receipt["status"],
        "transport_terminal_status": receipt["transport_terminal_status"],
        "profile_id": receipt["profile_id"],
        "profile_sha256": receipt["profile_sha256"],
        "research_profile_sha256": receipt["research_profile_sha256"],
        "selected_entry_sha256": receipt["selected_entry_sha256"],
        "job_selector": receipt["job_selector"],
        "source_commit": receipt["source_commit"],
        "prepared_evidence": {
            key: _reference(key)
            for key in ("descriptor", "request", "source_archive", "source_manifest")
        },
        "bootstrap_receipt": _reference("bootstrap-receipt"),
        "result_evidence": {
            key: _reference(key)
            for key in ("archive", "checksum", "artifact_manifest", "operational_receipt")
        }
        | {"payload_file_count": 5, "payload_unpacked_bytes": 100},
        "validation": copy.deepcopy(VALIDATION_FLAGS),
        "proof_boundary": copy.deepcopy(EXPECTED_PROOF_BOUNDARY),
        **({"source_authority": copy.deepcopy(receipt["source_authority"])}
           if "source_authority" in receipt else {}),
    }


def _candidate_authority() -> dict:
    candidate = {
        "schema": "wc.concurrent_candidate.v1", "repository": "d" * 64,
        "binding_id": "research-task", "owner_id": "research-task-owner",
        "generation": 1, "commit": SOURCE_COMMIT, "tree": "c" * 40,
        "parent": "d" * 40, "selected_tree": "e" * 40, "remote": "origin",
        "remote_ref": "refs/heads/codex/candidates/research-task",
    }
    candidate["candidate_id"] = hashlib.sha256((json.dumps(
        candidate, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ) + "\n").encode()).hexdigest()
    return {"mode": "candidate-qualification", "candidate": candidate}


class RemoteResearchVerificationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.profile, cls.profile_sha = _load_profile()

    def test_canonical_profile_has_only_fixed_non_shell_jobs(self) -> None:
        result = validate_research_profile(self.profile)
        self.assertTrue(result.ok, result.findings)
        self.assertEqual(set(EXPECTED_JOBS), {
            "rh_sys_ci",
            "rh_numerical_diagnostics",
            "rh_direct_exact",
            "rh_sys_full",
        })
        for job in EXPECTED_JOBS.values():
            self.assertEqual(len(job["steps"]), 1)
            argv = job["steps"][0]["argv"]
            self.assertEqual(argv[0], "{python}")
            self.assertNotIn(argv[1], {"sh", "bash", "cmd", "powershell", "pwsh"})

    def test_valid_result_is_finite_evidence_only(self) -> None:
        receipt = _receipt()
        collection = _collection(receipt)
        assessment = assess_research_verification(
            receipt,
            collection,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertTrue(assessment.validation.ok, assessment.validation.findings)
        self.assertEqual(assessment.verification_outcome, "passed")
        self.assertEqual(assessment.mathematical_effect, "none")
        self.assertFalse(assessment.may_promote_claim)
        self.assertFalse(assessment.may_change_proof_state)

    def test_valid_fixture_matches_operational_v2_schemas(self) -> None:
        receipt = _receipt()
        collection = _collection(receipt)
        receipt_schema = json.loads(RECEIPT_SCHEMA_PATH.read_text(encoding="utf-8"))
        collection_schema = json.loads(
            COLLECTION_SCHEMA_PATH.read_text(encoding="utf-8")
        )
        Draft202012Validator.check_schema(receipt_schema)
        Draft202012Validator.check_schema(collection_schema)
        Draft202012Validator(receipt_schema).validate(receipt)
        Draft202012Validator(collection_schema).validate(collection)

    def test_semantic_status_qualified_is_rejected(self) -> None:
        receipt = _receipt()
        receipt["status"] = "qualified"
        collection = _collection(receipt)
        result = validate_research_collection(
            collection,
            receipt,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertFalse(result.ok)
        self.assertTrue(any("qualified is not" in item.message for item in result.errors))

    def test_passed_requires_qualified_transport_compatibility(self) -> None:
        receipt = _receipt()
        receipt["transport_terminal_status"] = "passed"
        collection = _collection(receipt)
        result = validate_research_collection(
            collection,
            receipt,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertFalse(result.ok)
        self.assertTrue(any("transport compatibility" in item.message for item in result.errors))

    def test_proof_boundary_tampering_is_rejected(self) -> None:
        receipt = _receipt()
        receipt["proof_boundary"]["establishes_riemann_hypothesis"] = True
        collection = _collection(receipt)
        result = validate_research_collection(
            collection,
            receipt,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertFalse(result.ok)
        self.assertTrue(any("proof_boundary" in item.location for item in result.errors))

    def test_selector_run_source_and_hash_mismatches_are_rejected(self) -> None:
        mutations = {
            "job_selector": "rh_direct_exact",
            "run_number": 2,
            "source_commit": "c" * 40,
            "selected_entry_sha256": "d" * 64,
            "research_profile_sha256": "e" * 64,
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                receipt = _receipt()
                collection = _collection(receipt)
                collection[field] = value
                result = validate_research_collection(
                    collection,
                    receipt,
                    self.profile,
                    expected_research_profile_sha256=self.profile_sha,
                )
                self.assertFalse(result.ok)
                self.assertTrue(
                    any(item.location == f"collection.{field}" for item in result.errors),
                    result.findings,
                )

    def test_fixed_step_argv_tampering_is_rejected(self) -> None:
        receipt = _receipt()
        receipt["steps"][0]["argv"] = [PYTHON, "-c", "print('not allowlisted')"]
        result = validate_research_receipt(
            receipt,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertFalse(result.ok)
        self.assertTrue(any(item.location.endswith(".argv") for item in result.errors))

    def test_failed_execution_still_rejects_arbitrary_step(self) -> None:
        receipt = _receipt()
        receipt["status"] = "verification_failed"
        receipt["transport_terminal_status"] = "verification_failed"
        receipt["exit_code"] = 1
        receipt["steps"][0]["outcome"] = "verification_failed"
        receipt["steps"][0]["exit_code"] = 1
        receipt["steps"][0]["argv"] = [PYTHON, "-c", "print('not allowlisted')"]
        result = validate_research_receipt(
            receipt,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertFalse(result.ok)
        self.assertTrue(any(item.location.endswith(".argv") for item in result.errors))

    def test_failed_verification_is_not_a_mathematical_refutation(self) -> None:
        receipt = _receipt()
        receipt["status"] = "verification_failed"
        receipt["transport_terminal_status"] = "verification_failed"
        receipt["exit_code"] = 1
        receipt["steps"][0]["outcome"] = "verification_failed"
        receipt["steps"][0]["exit_code"] = 1
        collection = _collection(receipt)
        assessment = assess_research_verification(
            receipt,
            collection,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertTrue(assessment.validation.ok, assessment.validation.findings)
        self.assertEqual(assessment.verification_outcome, "failed")
        self.assertEqual(assessment.mathematical_effect, "none")
        self.assertFalse(assessment.may_promote_claim)

    def test_missing_result_cannot_be_used_as_proof_or_refutation(self) -> None:
        assessment = assess_research_verification(
            None,
            None,
            self.profile,
            expected_research_profile_sha256=self.profile_sha,
        )
        self.assertEqual(assessment.verification_outcome, "invalid")
        self.assertEqual(assessment.mathematical_effect, "none")
        self.assertFalse(assessment.may_promote_claim)
        self.assertFalse(assessment.may_change_proof_state)

    def test_profile_cannot_add_an_arbitrary_job(self) -> None:
        profile = copy.deepcopy(self.profile)
        profile["execution"]["jobs"]["arbitrary"] = {
            "summary": "arbitrary",
            "steps": [{"step_id": "arbitrary", "argv": ["sh", "-c", "true"]}],
            "network_access": "none",
            "collect_paths": [],
        }
        result = validate_research_profile(profile)
        self.assertFalse(result.ok)
        self.assertTrue(any(item.location == "profile.execution" for item in result.errors))

    def test_profile_hash_uses_exact_tracked_bytes(self) -> None:
        raw = PROFILE_PATH.read_bytes()
        self.assertEqual(canonical_profile_sha256(raw), hashlib.sha256(raw).hexdigest())

    def test_all_supported_profile_selectors_preserve_finite_interpretation(self) -> None:
        for version in (1, 2, 3, 4):
            profile, profile_sha = _load_profile(version)
            for selector in profile["execution"]["jobs"]:
                with self.subTest(version=version, selector=selector):
                    receipt = _receipt(selector, version=version)
                    self.assertEqual(profile_version_for_receipt(receipt), version)
                    result = assess_research_verification(
                        receipt, _collection(receipt), profile,
                        expected_research_profile_sha256=profile_sha,
                    )
                    self.assertTrue(result.validation.ok, result.validation.findings)
                    self.assertEqual(result.mathematical_effect, "none")
                    self.assertFalse(result.may_promote_claim)

    def test_candidate_source_is_bound_to_identity_and_collection(self) -> None:
        profile, digest = _load_profile(4)
        integrated = _receipt(version=4)
        receipt = _receipt(version=4, source_authority=_candidate_authority())
        self.assertNotEqual(receipt["attempt_id"], integrated["attempt_id"])
        collection = _collection(receipt)
        result = assess_research_verification(
            receipt, collection, profile, expected_research_profile_sha256=digest,
        )
        self.assertTrue(result.validation.ok, result.validation.findings)
        for name in ("receipt", "collection"):
            with self.subTest(surface=name):
                changed_receipt, changed_collection = copy.deepcopy(receipt), copy.deepcopy(collection)
                selected = changed_receipt if name == "receipt" else changed_collection
                selected["source_authority"] = {"mode": "integrated-building"}
                result = assess_research_verification(
                    changed_receipt, changed_collection, profile,
                    expected_research_profile_sha256=digest,
                )
                self.assertFalse(result.validation.ok)

    def test_candidate_descriptor_tampering_and_unknown_fields_are_rejected(self) -> None:
        profile, digest = _load_profile(4)
        for key, value in {
            "commit": "f" * 40, "generation": True, "remote": "other",
            "remote_ref": "refs/heads/building", "binding_id": "../unsafe",
            "owner_id": "owner\n", "tree": "f" * 40, "candidate_id": "a" * 64,
            "extra": "unknown",
        }.items():
            with self.subTest(field=key):
                receipt = _receipt(version=4, source_authority=_candidate_authority())
                receipt["source_authority"]["candidate"][key] = value
                result = validate_research_receipt(
                    receipt, profile, expected_research_profile_sha256=digest,
                )
                self.assertFalse(result.ok)

    def test_current_contract_rejects_old_runner_and_cross_version_evidence(self) -> None:
        profile, digest = _load_profile(4)
        for field, value in {
            "schema_version": "wc.remote_compute_receipt.v2",
            "research_profile_ref": PROFILE_RELATIVE_PATH,
            "job_selector": "arbitrary",
        }.items():
            with self.subTest(field=field):
                receipt = _receipt(version=4)
                receipt[field] = value
                self.assertFalse(validate_research_receipt(
                    receipt, profile, expected_research_profile_sha256=digest,
                ).ok)
        receipt = _receipt(version=4)
        receipt["steps"][0]["argv"] = [receipt["environment"]["python_executable"],
                                      *EXPECTED_JOBS["rh_sys_ci"]["steps"][0]["argv"][1:]]
        self.assertFalse(validate_research_receipt(
            receipt, profile, expected_research_profile_sha256=digest,
        ).ok)

    def test_receipt_profile_selection_never_accepts_an_arbitrary_path(self) -> None:
        for value in ("../../profile.json", PROFILE_RELATIVE_PATH, None):
            receipt = _receipt(version=4)
            receipt["research_profile_ref"] = value
            with self.assertRaises(ValueError):
                profile_version_for_receipt(receipt)

    def test_v7_candidate_fixture_matches_operational_schemas(self) -> None:
        receipt = _receipt(version=4, source_authority=_candidate_authority())
        for name, value in (("receipt", receipt), ("collection-attestation", _collection(receipt))):
            schema = json.loads((REPO_ROOT / "systems/workstation_control/contracts" /
                                 f"remote-compute-{name}.v7.schema.json").read_text())
            Draft202012Validator.check_schema(schema)
            Draft202012Validator(schema).validate(value)


if __name__ == "__main__":
    unittest.main()
