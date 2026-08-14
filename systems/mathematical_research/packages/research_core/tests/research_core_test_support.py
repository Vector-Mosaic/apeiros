from __future__ import annotations

import copy
import hashlib
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Iterator
from unittest.mock import patch

from research_core.admission_preparation import (
    INCUMBENT_ADMISSION_ADAPTER_ID,
    INCUMBENT_ADMISSION_ADAPTER_SHA256,
    INCUMBENT_ADMISSION_ADAPTER_VERSION,
)
from research_core.attempt_contract import session_semantic_intent_digest
from research_core.candidate_contract import candidate_schema_digest
from research_core.context_manifest import context_manifest_schema_digest
from research_core.historical_replay import compare_json_pointer_delta
from research_core.json_support import (
    canonical_json_bytes,
    loads_strict_json_bytes,
    loads_strict_json_object,
)
from research_core.mission_model import (
    prompt_input_assessment_digest,
    session_plan_digest,
)
from research_core.mission_semantic_output import semantic_output_contract_digest
from research_core.research_model import CONTEXT_RENDERER_CONTRACT_VERSION, deep_thaw
from research_core.workspace_commands import (
    AlertClass,
    AuthenticatedPrincipal,
    CommandClass,
    CommandEnvelope,
    CommandKind,
    CommandTarget,
    OpenHold,
    OperatorRole,
    OperatorStateSnapshot,
)


SHA = "a" * 64
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64
DIGEST_D = "d" * 64
TARGET = CommandTarget("mission", "mission:M1", 4)
_SOURCE_COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")
DEFAULT_CONTEXT_PACKET_BYTES = (
    b"Execute the exact bounded branch-work unit and retain the result as evidence.\n"
)


class TestSourceBindingError(RuntimeError):
    """Raised when neither Git nor the sealed worker source bundle proves identity."""


def resolve_verified_test_source_commit(repo_root: Path | str) -> tuple[str, bool]:
    """Return ``(commit, archive_bound)`` for a checkout or sealed worker archive."""

    root = Path(repo_root).resolve()
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    checkout_commit = result.stdout.strip().lower()
    if result.returncode == 0 and _SOURCE_COMMIT_RE.fullmatch(checkout_commit):
        return checkout_commit, False

    request_path = root.parent / "request.json"
    manifest_path = root.parent / "source-manifest.json"
    try:
        request_raw = request_path.read_bytes()
        manifest_raw = manifest_path.read_bytes()
        request = loads_strict_json_bytes(request_raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise TestSourceBindingError(
            "source identity is unavailable from Git or a sealed worker bundle"
        ) from exc
    if not isinstance(request, Mapping):
        raise TestSourceBindingError("worker request must be a JSON object")
    commit = request.get("source_commit")
    expected_manifest_digest = request.get("source_tree_manifest_sha256")
    if (
        not isinstance(commit, str)
        or _SOURCE_COMMIT_RE.fullmatch(commit) is None
        or request.get("source_delivery") != "exact_pushed_commit_archive"
        or request.get("controller_worktree_included") is not False
        or not isinstance(expected_manifest_digest, str)
        or hashlib.sha256(manifest_raw).hexdigest() != expected_manifest_digest
    ):
        raise TestSourceBindingError("worker request does not bind an exact source archive")

    repository_root = Path(__file__).resolve().parents[5]
    remote_compute_packages = (
        repository_root
        / "systems"
        / "workstation_control"
        / "packages"
    )
    verifier_environment = {
        key: value
        for key in (
            "HOME",
            "LANG",
            "LC_ALL",
            "PATH",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
            "TMPDIR",
            "WINDIR",
        )
        if (value := os.environ.get(key)) is not None
    }
    verifier_environment["PYTHONPATH"] = os.pathsep.join(
        (str(repository_root), str(remote_compute_packages))
    )
    verifier_environment["PYTHONSAFEPATH"] = "1"
    verifier_environment["PYTHONDONTWRITEBYTECODE"] = "1"
    verifier_code = (
        "import json,sys;"
        "from pathlib import Path;"
        "from remote_compute.source import verify_source_tree;"
        "print(json.dumps(verify_source_tree(Path(sys.argv[1]),Path(sys.argv[2])),"
        "sort_keys=True,separators=(',',':')))"
    )
    try:
        verification = subprocess.run(
            [sys.executable, "-c", verifier_code, str(root), str(manifest_path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=verifier_environment,
            timeout=120,
        )
        verified = loads_strict_json_bytes(verification.stdout.encode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, subprocess.TimeoutExpired) as exc:
        raise TestSourceBindingError("worker source tree verification failed") from exc
    if verification.returncode != 0 or not isinstance(verified, Mapping):
        raise TestSourceBindingError("worker source tree verification failed")
    if (
        verified.get("clean") is not True
        or verified.get("source_commit") != commit
        or verified.get("manifest_sha256") != expected_manifest_digest
    ):
        raise TestSourceBindingError("worker source tree identity does not match its request")
    return commit, True


@dataclass(frozen=True)
class VerifiedTestSourceBinding:
    """One exact test-source identity without granting Card-11 runtime authority."""

    repo_root: Path
    source_commit: str
    provenance_kind: str
    request_sha256: str | None = None
    manifest_sha256: str | None = None
    manifest_entries: Mapping[str, str] = MappingProxyType({})

    @property
    def archive_bound(self) -> bool:
        return self.provenance_kind == "sealed_worker_archive"

    def _verify_selected_archive(
        self,
        selected_root: Path | str,
        *,
        source_commit: str,
        relative_paths: tuple[str, ...],
    ) -> None:
        if not self.archive_bound:
            raise TestSourceBindingError("test source is not a sealed worker archive")
        selected = Path(selected_root).resolve()
        try:
            same_root = os.path.samefile(selected, self.repo_root)
        except OSError as exc:
            raise TestSourceBindingError(
                "Card11 test source root could not be compared"
            ) from exc
        if not same_root or source_commit != self.source_commit:
            raise TestSourceBindingError(
                "Card11 test source does not match the verified worker archive"
            )

        request_path = self.repo_root.parent / "request.json"
        manifest_path = self.repo_root.parent / "source-manifest.json"
        try:
            request_raw = request_path.read_bytes()
            manifest_raw = manifest_path.read_bytes()
            request = loads_strict_json_bytes(request_raw)
            manifest = loads_strict_json_bytes(manifest_raw)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise TestSourceBindingError(
                "Card11 worker source metadata is unavailable"
            ) from exc
        if (
            not isinstance(request, Mapping)
            or not isinstance(manifest, Mapping)
            or hashlib.sha256(request_raw).hexdigest() != self.request_sha256
            or hashlib.sha256(manifest_raw).hexdigest() != self.manifest_sha256
            or request.get("source_commit") != self.source_commit
            or manifest.get("source_commit") != self.source_commit
            or request.get("source_delivery") != "exact_pushed_commit_archive"
            or request.get("controller_worktree_included") is not False
            or request.get("source_tree_manifest_sha256") != self.manifest_sha256
        ):
            raise TestSourceBindingError(
                "Card11 worker source metadata changed after verification"
            )

        for relative in relative_paths:
            if not isinstance(relative, str) or not relative:
                raise TestSourceBindingError("Card11 source path is invalid")
            normalized = Path(*relative.replace("\\", "/").split("/"))
            path = (self.repo_root / normalized).resolve()
            try:
                path.relative_to(self.repo_root)
            except ValueError as exc:
                raise TestSourceBindingError("Card11 source path escaped the archive") from exc
            expected_sha256 = self.manifest_entries.get(normalized.as_posix())
            if (
                expected_sha256 is None
                or not path.is_file()
                or path.is_symlink()
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256
            ):
                raise TestSourceBindingError(
                    f"Card11 source path is not exact archive content: {relative}"
                )

    def verify_card11_source(
        self,
        selected_root: Path | str,
        *,
        source_commit: str,
        relative_paths: tuple[str, ...],
    ) -> None:
        """Test-only side effect replacing the checkout-specific production gate."""

        self._verify_selected_archive(
            selected_root,
            source_commit=source_commit,
            relative_paths=relative_paths,
        )

    def verified_archive_head(self, selected_root: Path | str) -> str:
        """Supply recovery tests the commit already bound by the sealed archive."""

        self._verify_selected_archive(
            selected_root,
            source_commit=self.source_commit,
            relative_paths=(),
        )
        return self.source_commit


def resolve_verified_test_source_binding(
    repo_root: Path | str,
) -> VerifiedTestSourceBinding:
    """Resolve a typed Git-checkout or sealed-worker test-source binding."""

    root = Path(repo_root).resolve()
    commit, archive_bound = resolve_verified_test_source_commit(root)
    if not archive_bound:
        return VerifiedTestSourceBinding(
            repo_root=root,
            source_commit=commit,
            provenance_kind="git_checkout",
        )

    executing_root = Path(__file__).resolve().parents[5]
    try:
        same_root = os.path.samefile(root, executing_root)
    except OSError as exc:
        raise TestSourceBindingError(
            "sealed Card11 tests are not executing from their selected source root"
        ) from exc
    if not same_root:
        raise TestSourceBindingError(
            "sealed Card11 tests selected a different executing source root"
        )

    request_raw = (root.parent / "request.json").read_bytes()
    manifest_raw = (root.parent / "source-manifest.json").read_bytes()
    manifest = loads_strict_json_bytes(manifest_raw)
    if not isinstance(manifest, Mapping) or not isinstance(
        manifest.get("entries"), list
    ):
        raise TestSourceBindingError("worker source manifest has no entry inventory")
    entries: dict[str, str] = {}
    for raw_entry in manifest["entries"]:
        if not isinstance(raw_entry, Mapping):
            raise TestSourceBindingError("worker source manifest entry is malformed")
        relative = raw_entry.get("path")
        digest = raw_entry.get("sha256")
        if not isinstance(relative, str) or not isinstance(digest, str):
            raise TestSourceBindingError("worker source manifest entry is malformed")
        entries[relative] = digest
    return VerifiedTestSourceBinding(
        repo_root=root,
        source_commit=commit,
        provenance_kind="sealed_worker_archive",
        request_sha256=hashlib.sha256(request_raw).hexdigest(),
        manifest_sha256=hashlib.sha256(manifest_raw).hexdigest(),
        manifest_entries=MappingProxyType(entries),
    )


@contextmanager
def bind_verified_card11_test_source(
    repo_root: Path | str,
) -> Iterator[VerifiedTestSourceBinding]:
    """Adapt only Card-11 tests to an already verified exact worker archive."""

    binding = resolve_verified_test_source_binding(repo_root)
    if not binding.archive_bound:
        yield binding
        return
    with (
        patch(
            "research_core.card11_qualification._verify_exact_pushed_source",
            side_effect=binding.verify_card11_source,
        ),
        patch(
            "research_core.workspace_recovery._git_head",
            side_effect=binding.verified_archive_head,
        ),
    ):
        yield binding


def root_authorization():
    return {
        "authorization_id": "auth.root.1",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "authorization_revision": 1,
        "control_revision": 1,
        "mode": "owner_root",
        "parent_authorization_id": None,
        "authority_source_ref": "owner.authorization.research.1",
        "allowed_program_ids": ["program.theta"],
        "allowed_branch_ids": ["branch.theta"],
        "allowed_actions": ["prepare_session", "record_evidence", "execute_session"],
        "allowed_tools": ["python"],
        "allowed_execution_profiles": [
            {
                "provider_id": "fake_provider",
                "provider_profile": "fake-provider.v1",
                "model_profile": "fake-model.v1",
                "reasoning_effort": "not_applicable",
            },
            {
                "provider_id": "remote-host",
                "provider_profile": "remote-host.rh.research",
                "model_profile": "legacy-v1-unspecified",
                "reasoning_effort": "not_applicable",
            },
        ],
        "allowed_security_classifications": ["internal", "sensitive"],
        "allowed_network_scopes": ["none"],
        "resource_ceilings": {
            "session_count": 3,
            "attempt_count": 3,
            "vcpu_hours": 20,
            "vcpu": 16,
            "vcpu_seconds": 43_200,
            "memory_mb": 32768,
            "disk_mb": 81920,
            "retained_disk_mb": 61_440,
            "timeout_seconds": 14400,
            "runtime_seconds": 10_800,
            "output_bytes": 3 * 1024 * 1024,
            "context_utf8_bytes": 8 * 1024 * 1024,
            "context_references": 50_000,
            "context_attachment_count": 128,
            "context_attachment_bytes": 128 * 1024 * 1024,
        },
        "allow_no_program": True,
        "expires_at": "2027-01-01T00:00:00+00:00",
    }


def child_authorization():
    return {
        **root_authorization(),
        "authorization_id": "auth.child.2",
        "authorization_revision": 2,
        "control_revision": 2,
        "mode": "restrictive_descendant",
        "parent_authorization_id": "auth.root.1",
        "authority_source_ref": None,
        "allowed_actions": ["prepare_session", "execute_session"],
        "resource_ceilings": {
            "session_count": 1,
            "attempt_count": 1,
            "vcpu_hours": 10,
            "vcpu": 8,
            "vcpu_seconds": 14_400,
            "memory_mb": 16384,
            "disk_mb": 40960,
            "retained_disk_mb": 20_480,
            "timeout_seconds": 7200,
            "runtime_seconds": 3_600,
            "output_bytes": 1024 * 1024,
            "context_utf8_bytes": 6 * 1024 * 1024,
            "context_references": 25_000,
            "context_attachment_count": 64,
            "context_attachment_bytes": 64 * 1024 * 1024,
        },
        "allow_no_program": False,
        "expires_at": "2026-12-01T00:00:00+00:00",
    }


def branch_work_decision_capsule():
    ready_unit = {
        "unit_kind": "construction",
        "exact_reference": "candidate.1@1:derive",
        "question": "derive the frozen candidate identity",
        "decisive_discriminator": (
            "the exact identity either closes or leaves a named residual"
        ),
        "expected_decision_consequence": (
            "continue construction or create a scoped falsification unit"
        ),
        "stop_or_reconsideration_condition": (
            "stop at the first unjustified interchange"
        ),
        "output_contract_sha256": semantic_output_contract_digest(
            Path(__file__).resolve().parents[5],
            "research_synthesis_outcome",
        ),
        "resolution_requirement_ref": None,
    }
    return {
        "decision_class": "ordinary_continuation",
        "attention_transition": "continue",
        "selected_action": "execute the selected construction unit",
        "selected_ready_unit": ready_unit,
        "exact_no_unit_reason": None,
        "concise_rationale": (
            "one exact derivation is the smallest current discriminator"
        ),
        "evidence_basis": ["evidence.baseline@1"],
        "branch_fingerprint_sha256": "e" * 64,
        "eligibility_frontier": [],
        "successor_mapping": None,
    }


def current_single_attempt_policy() -> dict[str, object]:
    """Return the exact no-retry policy used by current formal-Attempt fixtures."""

    return {
        "schema_version": 1,
        "max_attempts": 1,
        "retryable_termination_classes": [],
    }


def current_attempt_reservations(
    *,
    identity_prefix: str,
    vcpu: int = 4,
    memory_mb: int = 8192,
    disk_mb: int = 20480,
    timeout_seconds: int = 3600,
    max_output_bytes: int = 1024 * 1024,
) -> tuple[tuple[str, str, int], ...]:
    """Derive the exact nine-dimension reservation vector for one Attempt."""

    from research_core.mission_model import derive_current_attempt_allocation

    vector = derive_current_attempt_allocation(
        current_single_attempt_policy(),
        vcpu=vcpu,
        memory_mb=memory_mb,
        disk_mb=disk_mb,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
    )
    return tuple(
        (
            kind,
            f"{identity_prefix}.{kind.replace('_', '-')}",
            int(amount),
        )
        for kind, amount in sorted(vector.items())
    )
def context_manifest_document(
    *,
    context_id: str = "context.1",
    revision: int = 1,
    role: str = "independent_derivation",
    question: str = "derive the frozen candidate identity",
    canonical_baseline_sha256: str = SHA,
    project_id: str = "project.rh",
    mission_id: str = "mission.1",
    mission_revision: int = 1,
    session_id: str = "session.1",
    session_revision: int = 1,
    topology: str = "branch_work",
    session_function: str = "construction",
    input_references: tuple[Mapping[str, object], ...] = (),
    semantic_contract_sha256: str | None = None,
    reference_payload_sha256: str = SHA,
):
    if semantic_contract_sha256 is None:
        semantic_contract_sha256 = semantic_output_contract_digest(
            Path(__file__).resolve().parents[5],
            "research_synthesis_outcome",
        )
    reference = {
        "kind": "workspace_evidence",
        "identity": "evidence.baseline",
        "revision": 1,
        "payload_sha256": reference_payload_sha256,
    }
    owner_digests = {
        "source_sha256": "2" * 64,
        "catalog_sha256": "3" * 64,
        "assignment_sha256": "4" * 64,
        "selection_policy_sha256": "5" * 64,
        "projection_bundle_sha256": "6" * 64,
        "mission_bundle_sha256": "7" * 64,
        "execution_policy_sha256": "8" * 64,
        "authored_selection_sha256": "9" * 64,
        "executive_epoch_authority_sha256": "a" * 64,
    }
    references = [copy.deepcopy(reference)]
    references.extend(
        {
            "kind": item["kind"],
            "identity": item["identity"],
            "revision": item["revision"],
            "payload_sha256": item.get("digest_sha256", SHA),
        }
        for item in input_references
    )
    references = sorted(
        {
            (
                item["kind"],
                item["identity"],
                item["revision"],
                item["payload_sha256"],
            ): item
            for item in references
        }.values(),
        key=lambda item: (
            item["kind"],
            item["identity"],
            item["revision"],
            item["payload_sha256"],
        ),
    )
    inclusions = [
        {
            "reference": copy.deepcopy(item),
            "reason": "fixture author explicitly includes this catalog fact",
        }
        for item in references
    ]
    catalog_partition_attestation = hashlib.sha256(
        canonical_json_bytes(
            {
                "catalog_sha256": owner_digests["catalog_sha256"],
                "catalog_universe": references,
                "authored_selection_sha256": owner_digests[
                    "authored_selection_sha256"
                ],
                "inclusions": inclusions,
                "omissions": [],
            }
        )
    ).hexdigest()
    invalidation_sources = (
        ("canonical_baseline_changed", canonical_baseline_sha256),
        ("projection_bundle_changed", owner_digests["projection_bundle_sha256"]),
        ("mission_bundle_changed", owner_digests["mission_bundle_sha256"]),
        ("catalog_changed", owner_digests["catalog_sha256"]),
        ("assignment_changed", owner_digests["assignment_sha256"]),
        ("selection_policy_changed", owner_digests["selection_policy_sha256"]),
        ("authored_selection_changed", owner_digests["authored_selection_sha256"]),
        (
            "executive_epoch_authority_changed",
            owner_digests["executive_epoch_authority_sha256"],
        ),
        ("execution_policy_changed", owner_digests["execution_policy_sha256"]),
        ("semantic_contract_changed", semantic_contract_sha256),
    )
    return {
        "schema_version": 1,
        "kind": "research_context_manifest",
        "contract_schema_sha256": context_manifest_schema_digest(
            Path(__file__).resolve().parents[5]
        ),
        "context_id": context_id,
        "revision": revision,
        "profile": "executive_authored_complete_partition",
        **owner_digests,
        "selection_authored_at": "2026-08-12T00:00:00Z",
        "executive_epoch_id": "epoch.fixture.1",
        "semantic_contract_sha256": semantic_contract_sha256,
        "canonical_baseline_sha256": canonical_baseline_sha256,
        "project_id": project_id,
        "mission_id": mission_id,
        "mission_revision": mission_revision,
        "assignment_kind": "formal_session",
        "assignment_id": session_id,
        "assignment_revision": session_revision,
        "assignment_function": session_function,
        "session_id": session_id,
        "session_revision": session_revision,
        "topology": topology,
        "session_function": session_function,
        "role": role,
        "exact_question": question,
        "input_references": [copy.deepcopy(item) for item in input_references],
        "resolution_requirement_ref": None,
        "policy_exclusions_present": False,
        "inclusions": inclusions,
        "omissions": [],
        "catalog_universe": copy.deepcopy(references),
        "required_control_references": [copy.deepcopy(reference)],
        "catalog_partition_attestation": catalog_partition_attestation,
        "retrieval_permissions": [],
        "expansion_history": [],
        "permitted_heuristics": [],
        "prohibited_circular_inputs": ["equivalent_target_conclusion"],
        "trust_authority": {
            "canonical_references": "canonical_only",
            "workspace_references": "non_authoritative",
            "heuristics": "explicit_only",
        },
        "write_authority": "none",
        "invalidation_conditions": [
            {
                "kind": kind,
                "expected_sha256": digest,
                "reason": "fixture binds every exact owner",
            }
            for kind, digest in invalidation_sources
        ],
        "budgets": {
            "max_utf8_bytes": 1_000_000,
            "max_selected_references": 8,
            "max_attachment_count": 8,
            "max_attachment_bytes": 1_000_000,
        },
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


def autonomous_loop_fake_provider_input_capability():
    """Return the exact fake-provider capability used by live Mission fixtures."""

    from research_attempt_adapter import (
        PromptMeasurementProfile,
        PromptTransport,
        ProviderInputCapability,
    )

    return ProviderInputCapability(
        provider_id="fake_provider",
        provider_profile="fake-provider.v1",
        model_profile="fake-model.v1",
        reasoning_effort="not_applicable",
        prompt_transport=PromptTransport.STDIN_PROMPT,
        max_prompt_bytes=8 * 1024 * 1024,
        prompt_measurement_profile=PromptMeasurementProfile.UTF8_BYTES_V1,
        max_prompt_units=8 * 1024 * 1024,
        qualification_receipt_sha256=hashlib.sha256(
            b"fake-provider-input-qualification.v1"
        ).hexdigest(),
        max_attachment_count=128,
        max_attachment_bytes=128 * 1024 * 1024,
        supported_media_types=(
            "application/json",
            "application/octet-stream",
            "application/x-ndjson",
            "image/jpeg",
            "image/png",
            "text/plain",
        ),
        supported_encodings=("utf-8",),
        binary_encoding_supported=True,
        staged_input_supported=True,
    )


def autonomous_loop_compose_store_context(
    *,
    store,
    canonical_snapshot,
    projections,
    topology: str,
    session_id: str,
    context_id: str,
    semantic_output_kind: str,
    strategy_id: str | None = None,
    mission_id: str | None = None,
    program_revision: str | None = None,
    support_function: str | None = None,
    exact_question: str | None = None,
    input_references: tuple[Mapping[str, object], ...] = (),
    executive_authority=None,
    authored_inclusions: tuple[Mapping[str, object], ...] | None = None,
    authored_omissions: tuple[Mapping[str, object], ...] | None = None,
    authored_at: str = "2026-08-12T00:00:00Z",
    provider_input_capability=None,
    repo_root: Path = Path(__file__).resolve().parents[5],
):
    """Compose one live Context only from the Store's exhaustive source issuer."""

    from research_core.context_catalog import (
        compose_authored_context,
        issue_context_catalog,
        issue_context_selection,
    )
    from research_core.evidence_store import EvidenceCAS
    from research_core.mission_executive import read_current_executive_epoch_authority
    from research_core.mission_semantic_output import semantic_output_contract

    store_snapshot = store.read_mission_runtime_snapshot()
    semantic_contract = semantic_output_contract(repo_root, semantic_output_kind)
    if provider_input_capability is None:
        provider_input_capability = autonomous_loop_fake_provider_input_capability()
    source = store.read_context_source_snapshot(
        snapshot=store_snapshot,
        canonical_snapshot=canonical_snapshot,
        projections=projections,
        semantic_contract=semantic_contract,
        provider_input_capability=provider_input_capability,
        principal_id="autonomous-research-controller",
        execution_policy_requirements={
            "resource_minimum": "hard",
            "tool_minimum": "hard",
            "network_minimum": "hard",
            "sandbox_minimum": "hard",
        },
        topology=topology,
        session_id=session_id,
        strategy_id=strategy_id,
        mission_id=mission_id,
        program_revision=program_revision,
        support_function=support_function,
        exact_question=exact_question,
        input_references=input_references,
    )
    catalog = issue_context_catalog(source)
    if not catalog.ok or catalog.value is None:
        raise AssertionError(catalog.failure)
    cas = EvidenceCAS(store.paths)
    if executive_authority is None:
        executive_authority = read_current_executive_epoch_authority(
            store,
            cas=cas,
            mission_id=source.assignment.document["mission_id"],
        )
    if authored_inclusions is None and authored_omissions is None:
        authored_inclusions = tuple(
            {
                "reference": deep_thaw(entry["reference"]),
                "reason": "test fixture author explicitly includes this catalog fact",
            }
            for entry in catalog.value.document["entries"]
        )
        authored_omissions = ()
    selection = issue_context_selection(
        catalog.value,
        source.assignment,
        source.validation_policy,
        executive_authority,
        store=store,
        cas=cas,
        inclusions=authored_inclusions or (),
        omissions=authored_omissions or (),
        authored_at=authored_at,
    )
    if not selection.ok or selection.value is None:
        raise AssertionError(selection.failure)
    composed = compose_authored_context(
        catalog.value,
        source.assignment,
        source.validation_policy,
        source.semantic_contract,
        selection.value,
        store=store,
        cas=cas,
        context_id=context_id,
        repo_root=repo_root,
    )
    if not composed.ok or composed.value is None:
        raise AssertionError(composed.failure)
    return composed.value


def autonomous_loop_evidence_input_reference(verified_output) -> dict[str, object]:
    return {
        "kind": "evidence",
        "identity": verified_output.evidence_id,
        "revision": verified_output.evidence_revision,
        "digest_sha256": verified_output.evidence_payload_digest,
        "closure_id": verified_output.closure_id,
        "closure_digest": verified_output.closure_digest,
        "blob_sha256": verified_output.blob_sha256,
        "blob_byte_length": verified_output.blob_byte_length,
    }


def autonomous_loop_run_support_session(
    fixture,
    *,
    canonical_snapshot,
    projections,
    support_function: str,
    semantic_output_kind: str,
    session_id: str,
    context_id: str,
    exact_question: str,
    input_references: tuple[Mapping[str, object], ...],
    output_document: Mapping[str, object],
):
    """Create, execute, settle, and verify one real Mission-support Session."""

    from dataclasses import replace

    from research_core.evidence_store import EvidenceCAS
    from research_core.mission_attempt_runtime import (
        dispatch_prepared_mission_session_attempt,
        prepare_mission_session_attempt,
    )
    from research_core.mission_runtime import (
        MissionSupportSessionRequest,
        plan_and_activate_mission_support_session,
    )
    from research_core.mission_semantic_output import (
        load_verified_session_semantic_output,
    )

    composed_context = autonomous_loop_compose_store_context(
        store=fixture.store,
        canonical_snapshot=canonical_snapshot,
        projections=projections,
        topology="mission_support",
        session_id=session_id,
        context_id=context_id,
        semantic_output_kind=semantic_output_kind,
        mission_id="mission.1",
        support_function=support_function,
        exact_question=exact_question,
        input_references=input_references,
        repo_root=fixture.repo_root,
    )
    reservation_suffix = session_id.replace(".", "-")
    request = MissionSupportSessionRequest(
        composed_context=composed_context,
        resource_reservations=current_attempt_reservations(
            identity_prefix=f"reservation.{reservation_suffix}",
            max_output_bytes=fixture.max_output_bytes,
        ),
        attempt_policy=current_single_attempt_policy(),
    )
    plan_and_activate_mission_support_session(
        fixture.store,
        adapter=fixture.adapter,
        lease=fixture.lease,
        canonical_snapshot=canonical_snapshot,
        projections=projections,
        request=request,
        actor="autonomous-admission-controller",
    )
    active = fixture.store.read_mission_runtime_snapshot().mission_bundle
    session = next(
        item for item in active.document["sessions"] if item["session_id"] == session_id
    )
    document = copy.deepcopy(output_document)
    document.update(
        {
            "project_id": active.document["project_id"],
            "mission_id": session["mission_id"],
            "mission_revision": session["mission_revision"],
            "session_id": session["session_id"],
            "session_revision": session["revision"],
            "context_id": session["context_id"],
            "context_revision": session["context_revision"],
            "output_contract_sha256": session["output_contract_sha256"],
        }
    )
    fixture.arrange_output(document)
    configuration = replace(
        fixture.configuration,
        configuration_id=f"configuration.{reservation_suffix}",
        output_root=str(fixture.root / f"provider-output-{reservation_suffix}"),
    )
    prepared = prepare_mission_session_attempt(
        store=fixture.store,
        lease=fixture.lease,
        adapter=fixture.adapter,
        mission_bundle=active,
        session_id=session_id,
        configuration=configuration,
        repo_root=fixture.repo_root,
        actor="autonomous-admission-controller",
    )
    if prepared.status != "prepared":
        raise AssertionError(f"support Attempt preparation returned {prepared.status}")
    dispatched = dispatch_prepared_mission_session_attempt(
        store=fixture.store,
        lease=fixture.lease,
        adapter=fixture.adapter,
        mission_bundle=active,
        session_id=session_id,
        repo_root=fixture.repo_root,
        actor="autonomous-admission-controller",
    )
    if dispatched.status != "settled":
        raise AssertionError(f"support Attempt dispatch returned {dispatched.status}")
    settled = fixture.store.read_mission_runtime_snapshot().mission_bundle
    verified = load_verified_session_semantic_output(
        store=fixture.store,
        cas=EvidenceCAS(fixture.store.paths),
        mission_bundle=settled,
        session_id=session_id,
        repo_root=fixture.repo_root,
        actor="autonomous-admission-controller",
    )
    return verified


def autonomous_loop_reload_and_close_semantic_session(
    fixture,
    *,
    session_id: str,
    command_id: str,
    verified_output=None,
):
    """Close a Session from its persisted source, reloading only when requested."""

    from research_core.evidence_store import EvidenceCAS
    from research_core.mission_model import (
        MissionTransitionKind,
        issue_mission_state_transition,
        record_verified_session_semantic_outcome,
    )
    from research_core.mission_semantic_output import (
        load_verified_session_semantic_output,
    )
    from research_core.research_model import deep_thaw

    snapshot = fixture.store.read_mission_runtime_snapshot()
    verified = verified_output
    if verified is None:
        verified = load_verified_session_semantic_output(
            store=fixture.store,
            cas=EvidenceCAS(fixture.store.paths),
            mission_bundle=snapshot.mission_bundle,
            session_id=session_id,
            repo_root=fixture.repo_root,
            actor="autonomous-admission-controller",
        )
    closed = record_verified_session_semantic_outcome(
        snapshot.mission_bundle,
        verified,
    )
    if not closed.ok or closed.value is None:
        raise AssertionError(closed.failure)
    session = next(
        item
        for item in closed.value.document["sessions"]
        if item["session_id"] == session_id
    )
    binding = deep_thaw(session["semantic_outcome_binding"])
    issued = issue_mission_state_transition(
        snapshot.mission_bundle,
        closed.value,
        transition_kind=MissionTransitionKind.RECORD_SESSION_SEMANTIC_OUTCOME,
        parameters={
            "session_id": session_id,
            "semantic_outcome_binding": binding,
        },
        verified_semantic_output=verified,
    )
    if not issued.ok or issued.value is None:
        raise AssertionError(issued.failure)
    outcome = fixture.store.apply_mission_state_transition(
        issued.value,
        snapshot=snapshot,
        lease=fixture.lease,
        command_id=command_id,
        actor="autonomous-admission-controller",
    )
    return verified, outcome


def autonomous_loop_restart_and_close_persisted_admission_session(
    fixture,
    *,
    table: str,
    identity_column: str,
    document_id: str,
    session_id: str,
    command_id: str,
):
    """Prove restart close accepts freshness changes but rejects semantic drift."""

    from research_core.workspace_store import (
        StaleCommandError,
        WorkspaceStore,
    )

    fixture.store = WorkspaceStore.open(fixture.store.paths)
    before = fixture.store.read_metadata()
    connection = sqlite3.connect(fixture.store.paths.database)
    try:
        row = connection.execute(
            f"SELECT source_json, source_digest FROM {table} "
            f"WHERE {identity_column} = ?",
            (document_id,),
        ).fetchone()
        if row is None:
            raise AssertionError("persisted Admission source is absent")
        original_source_json, original_source_digest = str(row[0]), str(row[1])
        source = loads_strict_json_object(original_source_json)
        original_result_digest = source["verified_output"]["result_digest"]
        source["verified_output"]["result_digest"] = (
            "0" * 64 if original_result_digest != "0" * 64 else "1" * 64
        )
        tampered_source = canonical_json_bytes(source)
        connection.execute(
            f"UPDATE {table} SET source_json = ?, source_digest = ? "
            f"WHERE {identity_column} = ?",
            (
                tampered_source.decode("utf-8"),
                hashlib.sha256(tampered_source).hexdigest(),
                document_id,
            ),
        )
        connection.commit()
        with fixture.test_case.assertRaisesRegex(
            StaleCommandError,
            "differs from its persisted verified source",
        ):
            autonomous_loop_reload_and_close_semantic_session(
                fixture,
                session_id=session_id,
                command_id=f"{command_id}.tampered",
            )
        connection.execute(
            f"UPDATE {table} SET source_json = ?, source_digest = ? "
            f"WHERE {identity_column} = ?",
            (original_source_json, original_source_digest, document_id),
        )
        connection.commit()
    finally:
        connection.close()
    fixture.store = WorkspaceStore.open(fixture.store.paths)
    after = fixture.store.read_metadata()
    fixture.test_case.assertEqual(
        int(after["current_project_commit"]),
        int(before["current_project_commit"]),
    )
    fixture.test_case.assertEqual(
        str(after["current_root_digest"]),
        str(before["current_root_digest"]),
    )
    session = next(
        item
        for item in fixture.store.read_mission_runtime_snapshot().mission_bundle.document[
            "sessions"
        ]
        if item["session_id"] == session_id
    )
    fixture.test_case.assertNotEqual(session["lifecycle"], "closed")
    return autonomous_loop_reload_and_close_semantic_session(
        fixture,
        session_id=session_id,
        command_id=command_id,
    )


def session_and_context():
    ready_unit_digest = hashlib.sha256(
        canonical_json_bytes(branch_work_decision_capsule())
    ).hexdigest()
    packet_sha256 = hashlib.sha256(DEFAULT_CONTEXT_PACKET_BYTES).hexdigest()
    prompt_assessment = {
        "provider_id": "fake_provider",
        "provider_profile": "fake-provider.v1",
        "model_profile": "fake-model.v1",
        "reasoning_effort": "not_applicable",
        "provider_input_capability_sha256": "a" * 64,
        "prompt_digest": packet_sha256,
        "prompt_byte_length": len(DEFAULT_CONTEXT_PACKET_BYTES),
        "prompt_transport": "stdin_prompt",
        "prompt_measurement_profile": "utf8_bytes_v1",
        "measured_units": len(DEFAULT_CONTEXT_PACKET_BYTES),
        "fits": True,
    }
    prompt_assessment_sha256 = prompt_input_assessment_digest(prompt_assessment)
    session = {
        "session_id": "session.1",
        "revision": 1,
        "context_id": "context.1",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "canonical_baseline_sha256": SHA,
        "program_revision": "program.theta@1",
        "explicit_no_program": False,
        "branch_id": "branch.theta",
        "branch_revision": 1,
        "strategy_id": "strategy.theta.1",
        "strategy_revision": 1,
        "mission_id": "mission.1",
        "mission_revision": 1,
        "authorization_id": "auth.child.2",
        "authorization_revision": 2,
        "control_revision": 2,
        "requested_action": "execute_session",
        "role": "independent_derivation",
        "question": "derive the frozen candidate identity",
        "output_contract_sha256": branch_work_decision_capsule()[
            "selected_ready_unit"
        ]["output_contract_sha256"],
        "context_revision": 1,
        "context_manifest_sha256": "0" * 64,
        "context_packet_sha256": packet_sha256,
        "context_packet_byte_length": len(DEFAULT_CONTEXT_PACKET_BYTES),
        "context_renderer_contract_version": CONTEXT_RENDERER_CONTRACT_VERSION,
        "prompt_input_assessment_sha256": prompt_assessment_sha256,
        "planned_session_digest": "0" * 64,
        "candidate_revisions": [{"candidate_id": "candidate.1", "revision": 1}],
        "explicit_no_candidate": False,
        "lifecycle": "active",
        "attempt_refs": [],
        "semantic_outcome_binding": None,
        "topology": "branch_work",
        "session_function": "construction",
        "ready_unit_digest": ready_unit_digest,
        "support_function": None,
        "input_references": [],
        "resolution_requirement_ref": None,
    }
    manifest = context_manifest_document(
        context_id=str(session["context_id"]),
        revision=int(session["context_revision"]),
        role=str(session["role"]),
        question=str(session["question"]),
        canonical_baseline_sha256=str(session["canonical_baseline_sha256"]),
        project_id=str(session["project_id"]),
        mission_id=str(session["mission_id"]),
        mission_revision=int(session["mission_revision"]),
        session_id=str(session["session_id"]),
        session_revision=int(session["revision"]),
        topology=str(session["topology"]),
        session_function=str(session["session_function"]),
        input_references=tuple(session["input_references"]),
        semantic_contract_sha256=str(session["output_contract_sha256"]),
    )
    manifest_sha256 = hashlib.sha256(canonical_json_bytes(manifest)).hexdigest()
    session["context_manifest_sha256"] = manifest_sha256
    session["planned_session_digest"] = session_plan_digest(session)
    context = {
        "context_id": "context.1",
        "revision": 1,
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "canonical_baseline_sha256": SHA,
        "program_revision": "program.theta@1",
        "explicit_no_program": False,
        "branch_id": "branch.theta",
        "branch_revision": 1,
        "strategy_id": "strategy.theta.1",
        "strategy_revision": 1,
        "mission_id": "mission.1",
        "mission_revision": 1,
        "planned_session_digest": session["planned_session_digest"],
        "topology": "branch_work",
        "session_function": "construction",
        "ready_unit_digest": ready_unit_digest,
        "support_function": None,
        "input_references": [],
        "resolution_requirement_ref": None,
        "context_manifest": manifest,
        "context_manifest_sha256": manifest_sha256,
        "context_packet": {
            "profile": "executive_authored_complete_partition",
            "renderer_contract_version": CONTEXT_RENDERER_CONTRACT_VERSION,
            "sha256": session["context_packet_sha256"],
            "byte_length": session["context_packet_byte_length"],
            "media_type": "text/plain",
            "encoding": "utf-8",
        },
        "prompt_input_assessment": prompt_assessment,
        "prompt_input_assessment_sha256": prompt_assessment_sha256,
    }
    return session, context


def synthetic_candidate_revision_document(
    *,
    candidate_id: str = "candidate.1",
    branch_id: str = "branch.theta",
    revision: int = 1,
    previous_revision: int | None = None,
    previous_digest: str | None = None,
) -> dict:
    """Build one structurally exact, proof-neutral Candidate test document."""

    genealogy = []
    if previous_revision is not None:
        genealogy.append(
            {
                "candidate_id": candidate_id,
                "revision": previous_revision,
                "digest_sha256": previous_digest or DIGEST_B,
            }
        )
    return {
        "schema_version": 1,
        "kind": "candidate_revision",
        "contract_schema_sha256": candidate_schema_digest(),
        "candidate_id": candidate_id,
        "revision": revision,
        "previous_revision": previous_revision,
        "branch_id": branch_id,
        "producing_session_id": "session.1",
        "producing_attempt_id": "attempt.1",
        "author": {
            "principal_id": "principal.attempt.attempt.1",
            "role": "candidate_author",
            "mission_id": "mission.1",
            "mission_bundle_digest": DIGEST_A,
            "session_id": "session.1",
            "session_plan_digest": DIGEST_B,
            "attempt_id": "attempt.1",
            "result_digest": DIGEST_C,
            "context_digest": DIGEST_D,
            "context_manifest_sha256": DIGEST_A,
            "evidence_closure_digest": DIGEST_B,
        },
        "lifecycle": "testing",
        "exact_statement": "The bounded transform identity holds on the stated domain.",
        "claimed_scope": "one local transform lemma",
        "domain": "compactly supported smooth test functions",
        "objects": ["theta transform"],
        "hypotheses": ["the stated decay estimate"],
        "normalizations": ["the frozen Fourier convention"],
        "argument_steps": [
            {
                "step_id": "step.1",
                "statement": "Apply the bounded transform identity.",
                "justification": "the exact component Evidence records the identity",
                "premise_refs": [],
                "evidence_refs": [
                    {
                        "kind": "evidence",
                        "id": "evidence.synthetic",
                        "revision": 1,
                        "digest_sha256": DIGEST_A,
                    }
                ],
            }
        ],
        "dependencies": [],
        "component_evidence_refs": [
            {
                "kind": "evidence",
                "id": "evidence.synthetic",
                "revision": 1,
                "digest_sha256": DIGEST_A,
            }
        ],
        "objections": [],
        "gaps": ["the global extension remains unresolved"],
        "circularity_risks": [],
        "smallest_falsifier": "one test function violating the bounded identity",
        "genealogy": genealogy,
        "non_inferences": ["does not establish the Riemann Hypothesis"],
        "full_rh_case": False,
        "evidence_closure": {
            "closure_id": "closure.synthetic",
            "closure_digest": DIGEST_B,
        },
        "created_at": "2026-08-04T12:00:00+00:00",
        "authority_class": "candidate_only",
        "canonical_effect": "none",
        "admission_state": "not_admitted",
    }


def _base_mission_bundle_document():
    session, context = session_and_context()
    return {
        "schema_version": 6,
        "kind": "research_mission_bundle",
        "authority_class": "non_authoritative",
        "coordination_mode": "bounded_autonomous_control",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "evaluated_at": "2026-08-04T12:00:00+00:00",
        "effective_authorization_id": "auth.child.2",
        "authorizations": [root_authorization(), child_authorization()],
        "missions": [
            {
                "mission_id": "mission.1",
                "revision": 1,
                "project_id": "project.rh",
                "coordination_epoch": "epoch.1",
                "authorization_id": "auth.child.2",
                "control_revision": 2,
                "lifecycle": "active",
                "fence_reason": None,
                "fenced_at": None,
                "autonomous": True,
                "effective": True,
                "strategy_ids": ["strategy.theta.1"],
            }
        ],
        "branches": [
            {
                "branch_id": "branch.theta",
                "revision": 1,
                "project_id": "project.rh",
                "coordination_epoch": "epoch.1",
                "current_strategy_id": "strategy.theta.1",
                "current_disposition": "continue",
                "disposition_actor_kind": "autonomous_strategy_controller",
                "lifecycle": "active",
            }
        ],
        "strategies": [
            {
                "strategy_id": "strategy.theta.1",
                "revision": 1,
                "mission_id": "mission.1",
                "branch_id": "branch.theta",
                "is_current": True,
                "lifecycle": "active",
            }
        ],
        "contexts": [context],
        "sessions": [session],
        "candidates": [
            synthetic_candidate_revision_document(
                candidate_id="candidate.1",
                branch_id="branch.theta",
            )
        ],
        "reservations": [
            {
                "reservation_id": f"reservation.{resource_kind}",
                "session_id": "session.1",
                "resource_kind": resource_kind,
                "amount": amount,
                "status": "reserved",
                "attempt_id": None,
            }
            for resource_kind, amount in (
                ("vcpu", 4),
                ("memory_mb", 8192),
                ("disk_mb", 20480),
                ("timeout_seconds", 3600),
                ("vcpu_hours", 4),
            )
        ],
        "holds": [],
        "attempt_references": [],
        "settlements": [],
    }


def mission_bundle_document():
    """Return one current progressive branch-work Mission bundle."""

    document = copy.deepcopy(_base_mission_bundle_document())
    document["schema_version"] = 6
    mission = document["missions"][0]
    mission["unresolved_decision_bundle_ceiling"] = 2
    capsule = branch_work_decision_capsule()
    strategy = document["strategies"][0]
    strategy.update(
        {
            "branch_revision": 1,
            "attention_state": "active",
            "decision_capsule": capsule,
            "decision_capsule_sha256": hashlib.sha256(
                canonical_json_bytes(capsule)
            ).hexdigest(),
        }
    )
    session = document["sessions"][0]
    session.update(
        {
            "topology": "branch_work",
            "session_function": "construction",
            "ready_unit_digest": strategy["decision_capsule_sha256"],
            "support_function": None,
            "input_references": [],
            "resolution_requirement_ref": None,
        }
    )
    session["planned_session_digest"] = session_plan_digest(session)
    context = document["contexts"][0]
    context.update(
        {
            "topology": "branch_work",
            "session_function": "construction",
            "ready_unit_digest": strategy["decision_capsule_sha256"],
            "support_function": None,
            "input_references": [],
            "resolution_requirement_ref": None,
            "planned_session_digest": session["planned_session_digest"],
        }
    )
    return document


def mission_runtime_bootstrap_document():
    """Return a Candidate-empty Mission that must use issuer registration."""

    document = mission_bundle_document()
    document["candidates"] = []
    contexts = {
        context["context_id"]: context for context in document["contexts"]
    }
    for session in document["sessions"]:
        session["candidate_revisions"] = []
        session["explicit_no_candidate"] = True
        refresh_pair(session, contexts[session["context_id"]])
    return document


def mission_support_bundle_document():
    """Return one non-owning source-review Session under the same Mission."""

    document = mission_bundle_document()
    document["candidates"] = []
    session = document["sessions"][0]
    context = document["contexts"][0]
    document["authorizations"][0]["allow_no_program"] = True
    document["authorizations"][1]["allow_no_program"] = True
    for record in (session, context):
        record.update(
            {
                "topology": "mission_support",
                "session_function": "source_work",
                "program_revision": None,
                "explicit_no_program": True,
                "branch_id": None,
                "branch_revision": None,
                "strategy_id": None,
                "strategy_revision": None,
                "ready_unit_digest": None,
                "support_function": "source_work",
                "input_references": [
                    {"kind": "branch", "identity": "branch.theta", "revision": 1}
                ],
                "resolution_requirement_ref": None,
            }
        )
    session["role"] = "independent_source_review"
    session["question"] = "verify the exact source dependency and its limitations"
    session["candidate_revisions"] = []
    session["explicit_no_candidate"] = True
    refresh_pair(session, context)
    return document


def successor_mission_control_document(fenced_document):
    """Retain a fenced Mission while installing one effective successor."""

    document = copy.deepcopy(fenced_document)
    previous_authorization = next(
        item
        for item in document["authorizations"]
        if item["authorization_id"] == "auth.child.2"
    )
    successor_authorization = copy.deepcopy(previous_authorization)
    successor_authorization.update(
        {
            "authorization_id": "auth.child.3",
            "authorization_revision": 3,
            "control_revision": 3,
            "parent_authorization_id": "auth.child.2",
        }
    )
    document["authorizations"].append(successor_authorization)
    document["effective_authorization_id"] = "auth.child.3"

    previous_strategy = next(
        item
        for item in document["strategies"]
        if item["strategy_id"] == "strategy.theta.1"
    )
    previous_strategy["is_current"] = False
    previous_strategy["lifecycle"] = "dormant"
    previous_strategy["attention_state"] = "dormant"
    previous_strategy["decision_capsule"]["attention_transition"] = "pause"
    previous_strategy["decision_capsule_sha256"] = hashlib.sha256(
        canonical_json_bytes(previous_strategy["decision_capsule"])
    ).hexdigest()
    branch = next(
        item
        for item in document["branches"]
        if item["branch_id"] == "branch.theta"
    )
    branch["revision"] = 2
    branch["current_strategy_id"] = "strategy.theta.2"
    successor_strategy = copy.deepcopy(previous_strategy)
    successor_strategy.update(
        {
            "strategy_id": "strategy.theta.2",
            "revision": 1,
            "mission_id": "mission.2",
            "branch_id": "branch.theta",
            "branch_revision": 2,
            "is_current": True,
            "lifecycle": "active",
            "attention_state": "active",
        }
    )
    successor_strategy["decision_capsule"]["attention_transition"] = "continue"
    successor_strategy["decision_capsule_sha256"] = hashlib.sha256(
        canonical_json_bytes(successor_strategy["decision_capsule"])
    ).hexdigest()
    document["strategies"].append(successor_strategy)
    document["missions"].append(
        {
            "mission_id": "mission.2",
            "revision": 1,
            "project_id": document["project_id"],
            "coordination_epoch": document["coordination_epoch"],
            "authorization_id": "auth.child.3",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.theta.2"],
            "unresolved_decision_bundle_ceiling": document["missions"][0][
                "unresolved_decision_bundle_ceiling"
            ],
        }
    )
    return document


def planned_session_creation_payload(
    suffix: str,
    *,
    control_revision: int,
    resource_kind: str = "memory_mb",
    amount: int = 1024,
):
    """Build one planned Session/reservation vector at one control head."""

    session, context = session_and_context()
    session.update(
        {
            "session_id": f"session.{suffix}",
            "context_id": f"context.{suffix}",
            "control_revision": control_revision,
            "lifecycle": "planned",
            "attempt_refs": [],
        }
    )
    context["context_id"] = f"context.{suffix}"
    refresh_pair(session, context)
    return {
        "context": context,
        "session": session,
        "reservations": [
            {
                "reservation_id": f"reservation.{resource_kind}.{suffix}",
                "session_id": session["session_id"],
                "resource_kind": resource_kind,
                "amount": amount,
                "status": "reserved",
                "attempt_id": None,
            }
        ],
    }


def multi_scope_mission_bundle_document():
    """One Mission spanning two authorized programs, Branches, and Sessions."""

    document = mission_bundle_document()
    for authorization in document["authorizations"]:
        authorization["allowed_program_ids"].append("program.spectral")
        authorization["allowed_branch_ids"].append("branch.spectral")
    document["authorizations"][1]["resource_ceilings"]["session_count"] = 2

    document["missions"][0]["strategy_ids"].append("strategy.spectral.1")
    document["branches"].append(
        {
            "branch_id": "branch.spectral",
            "revision": 1,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.1",
            "current_strategy_id": "strategy.spectral.1",
            "current_disposition": "continue",
            "disposition_actor_kind": "autonomous_strategy_controller",
            "lifecycle": "active",
        }
    )
    spectral_strategy = copy.deepcopy(document["strategies"][0])
    spectral_strategy.update(
        {
            "strategy_id": "strategy.spectral.1",
            "mission_id": "mission.1",
            "branch_id": "branch.spectral",
        }
    )
    spectral_strategy["decision_capsule"]["selected_ready_unit"].update(
        {
            "unit_kind": "falsification",
            "exact_reference": "candidate.spectral.1@1:falsify",
            "question": "attack the spectral candidate with its smallest falsifier",
        }
    )
    spectral_strategy["decision_capsule"]["branch_fingerprint_sha256"] = "9" * 64
    spectral_strategy["decision_capsule_sha256"] = hashlib.sha256(
        canonical_json_bytes(spectral_strategy["decision_capsule"])
    ).hexdigest()
    document["strategies"].append(spectral_strategy)
    document["candidates"].append(
        synthetic_candidate_revision_document(
            candidate_id="candidate.spectral.1",
            branch_id="branch.spectral",
        )
    )
    second_session = copy.deepcopy(document["sessions"][0])
    second_context = copy.deepcopy(document["contexts"][0])
    second_session.update(
        {
            "session_id": "session.2",
            "context_id": "context.2",
            "program_revision": "program.spectral@1",
            "branch_id": "branch.spectral",
            "strategy_id": "strategy.spectral.1",
            "role": "adversarial_falsification",
            "question": "attack the spectral candidate with its smallest falsifier",
            "session_function": "falsification",
            "ready_unit_digest": spectral_strategy["decision_capsule_sha256"],
            "candidate_revisions": [
                {"candidate_id": "candidate.spectral.1", "revision": 1}
            ],
        }
    )
    second_context.update(
        {
            "context_id": "context.2",
            "program_revision": "program.spectral@1",
            "branch_id": "branch.spectral",
            "strategy_id": "strategy.spectral.1",
            "session_function": "falsification",
            "ready_unit_digest": spectral_strategy["decision_capsule_sha256"],
        }
    )
    refresh_pair(second_session, second_context)
    document["sessions"].append(second_session)
    document["contexts"].append(second_context)
    for reservation in copy.deepcopy(document["reservations"]):
        reservation["reservation_id"] = f"{reservation['reservation_id']}.session2"
        reservation["session_id"] = "session.2"
        document["reservations"].append(reservation)
    document["missions"][0]["control_revision"] = 3
    return document


def settled_mission_bundle_document():
    document = mission_bundle_document()
    attempt_id = "attempt.1"
    result_digest = "e" * 64
    semantic_digest = "f" * 64
    document["sessions"][0]["attempt_refs"] = [attempt_id]
    document["attempt_references"] = [
        {
            "attempt_id": attempt_id,
            "session_id": "session.1",
            "session_revision": 1,
            "execution_intent_id": "intent.1",
            "intent_sha256": "c" * 64,
            "result_envelope_sha256": result_digest,
            "semantic_intent_sha256": semantic_digest,
            "input_artifact_sha256": "b" * 64,
            "attempt_owner": "workstation_control",
            "observed_lifecycle": "succeeded",
        }
    ]
    reservation_ids = []
    for reservation in document["reservations"]:
        reservation["status"] = "settled"
        reservation["attempt_id"] = attempt_id
        reservation_ids.append(reservation["reservation_id"])
    document["settlements"] = [
        {
            "settlement_id": "settlement.1",
            "session_id": "session.1",
            "reservation_ids": reservation_ids,
            "attempt_id": attempt_id,
            "execution_intent_id": "intent.1",
            "coordination_epoch": "epoch.1",
            "authorization_revision": 2,
            "control_revision": 2,
            "mission_revision": 1,
            "strategy_revision": 1,
            "branch_revision": 1,
            "session_revision": 1,
            "result_envelope_sha256": result_digest,
            "outcome": "succeeded",
            "semantic_intent_sha256": semantic_digest,
        }
    ]
    document["missions"][0]["control_revision"] = 3
    return document


def refresh_pair(session, context):
    for key in (
        "project_id",
        "coordination_epoch",
        "canonical_baseline_sha256",
        "program_revision",
        "explicit_no_program",
        "branch_id",
        "branch_revision",
        "strategy_id",
        "strategy_revision",
        "mission_id",
        "mission_revision",
    ):
        context[key] = session[key]
    manifest = context["context_manifest"]
    manifest.update(
        {
            "context_id": context["context_id"],
            "revision": context["revision"],
            "assignment_kind": "formal_session",
            "assignment_id": session["session_id"],
            "assignment_revision": session["revision"],
            "assignment_function": session["session_function"],
            "semantic_contract_sha256": session["output_contract_sha256"],
            "canonical_baseline_sha256": session["canonical_baseline_sha256"],
            "project_id": session["project_id"],
            "mission_id": session["mission_id"],
            "mission_revision": session["mission_revision"],
            "session_id": session["session_id"],
            "session_revision": session["revision"],
            "topology": session["topology"],
            "session_function": session["session_function"],
            "role": session["role"],
            "exact_question": session["question"],
            "input_references": copy.deepcopy(session["input_references"]),
            "resolution_requirement_ref": copy.deepcopy(
                session["resolution_requirement_ref"]
            ),
        }
    )
    if session["input_references"]:
        references = []
        for item in session["input_references"]:
            references.append(
                {
                    "kind": item["kind"],
                    "identity": item["identity"],
                    "revision": item["revision"],
                    "payload_sha256": item.get("digest_sha256", SHA),
                }
            )
    else:
        references = [
            copy.deepcopy(manifest["catalog_universe"][0])
        ]
    manifest["inclusions"] = [
        {
            "reference": copy.deepcopy(reference),
            "reason": "fixture author explicitly includes this catalog fact",
        }
        for reference in references
    ]
    manifest["omissions"] = []
    manifest["catalog_universe"] = copy.deepcopy(references)
    manifest["required_control_references"] = [copy.deepcopy(references[0])]
    manifest["catalog_partition_attestation"] = hashlib.sha256(
        canonical_json_bytes(
            {
                "catalog_sha256": manifest["catalog_sha256"],
                "catalog_universe": manifest["catalog_universe"],
                "authored_selection_sha256": manifest[
                    "authored_selection_sha256"
                ],
                "inclusions": manifest["inclusions"],
                "omissions": manifest["omissions"],
            }
        )
    ).hexdigest()
    for condition in manifest["invalidation_conditions"]:
        if condition["kind"] == "canonical_baseline_changed":
            condition["expected_sha256"] = session["canonical_baseline_sha256"]
        elif condition["kind"] == "semantic_contract_changed":
            condition["expected_sha256"] = session["output_contract_sha256"]
    context["context_manifest_sha256"] = hashlib.sha256(
        canonical_json_bytes(manifest)
    ).hexdigest()
    session["context_revision"] = context["revision"]
    session["context_manifest_sha256"] = context["context_manifest_sha256"]
    session["context_packet_sha256"] = context["context_packet"]["sha256"]
    session["context_packet_byte_length"] = context["context_packet"]["byte_length"]
    session["context_renderer_contract_version"] = context["context_packet"][
        "renderer_contract_version"
    ]
    assessment = context["prompt_input_assessment"]
    assessment["prompt_digest"] = context["context_packet"]["sha256"]
    assessment["prompt_byte_length"] = context["context_packet"]["byte_length"]
    assessment["measured_units"] = context["context_packet"]["byte_length"]
    context["prompt_input_assessment_sha256"] = prompt_input_assessment_digest(
        assessment
    )
    session["prompt_input_assessment_sha256"] = context[
        "prompt_input_assessment_sha256"
    ]
    session["planned_session_digest"] = session_plan_digest(session)
    context["planned_session_digest"] = session["planned_session_digest"]


def intent_document():
    document = {
        "schema_version": 1,
        "kind": "research_session_execution_intent",
        "adapter_state": "inactive",
        "dispatch_authorized": False,
        "coordination_mode": "campaign_v4_incumbent",
        "intent_id": "intent.1",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.1",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "authorization_revision": 2,
        "control_revision": 2,
        "strategy_id": "strategy.theta.1",
        "strategy_revision": 1,
        "branch_id": "branch.theta",
        "branch_revision": 1,
        "context_id": "context.1",
        "context_revision": 1,
        "session_id": "session.1",
        "session_revision": 1,
        "candidate_revisions": [{"candidate_id": "candidate.1", "revision": 1}],
        "explicit_no_candidate": False,
        "source_commit": "a" * 40,
        "source_tree_sha256": "b" * 64,
        "semantic_intent_sha256": "0" * 64,
        "requested_action": "execute_session",
        "role": "independent_derivation",
        "question": "derive the frozen candidate identity",
        "output_contract_sha256": semantic_output_contract_digest(
            Path(__file__).resolve().parents[5],
            "research_synthesis_outcome",
        ),
        "allowed_tools": ["python"],
        "network_policy": "denied",
        "network_allowlist": [],
        "provider_profile": "remote-host.rh.research",
        "resource_request": {
            "vcpu": 4,
            "memory_mb": 8192,
            "disk_mb": 20480,
            "timeout_seconds": 3600,
        },
        "cancellation_policy": {
            "authorization_epoch_bound": True,
            "on_mission_pause": "request_cancel",
            "on_authorization_revoke": "request_cancel",
        },
        "result_schema_version": 1,
        "created_at": "2026-08-04T12:00:00Z",
        "mathematical_effect": "none",
    }
    document["semantic_intent_sha256"] = session_semantic_intent_digest(document)
    return document


def result_document(
    *,
    lifecycle="succeeded",
    late=False,
    attempt_id="attempt.1",
    retry_of=None,
    attempt_chain_id=None,
    attempt_sequence=None,
):
    terminal = lifecycle in {"succeeded", "failed", "cancelled"}
    if attempt_chain_id is None:
        attempt_chain_id = retry_of or attempt_id
    if attempt_sequence is None:
        attempt_sequence = 2 if retry_of is not None else 1
    return {
        "schema_version": 1,
        "kind": "research_attempt_result_envelope",
        "attempt_owner": "workstation_control",
        "attempt_id": attempt_id,
        "attempt_chain_id": attempt_chain_id,
        "attempt_sequence": attempt_sequence,
        "execution_intent_id": "intent.1",
        "session_id": "session.1",
        "provider_attempt_ref": f"provider/{attempt_id}",
        "lifecycle": lifecycle,
        "terminal": terminal,
        "late": late,
        "unknown_effect": lifecycle == "unknown",
        "input_artifact_sha256": "b" * 64,
        "output_artifact_sha256": "f" * 64 if terminal else None,
        "receipt_sha256": "1" * 64 if terminal else None,
        "raw_measurement_refs": [
            {
                "kind": "telemetry",
                "uri": f"workstation://attempts/{attempt_id}/telemetry",
                "sha256": "2" * 64,
            }
        ],
        "semantic_intent_sha256": intent_document()["semantic_intent_sha256"],
        "retry_of_attempt_id": retry_of,
        "started_at": "2026-08-04T12:01:00Z",
        "finished_at": "2026-08-04T12:02:00Z" if terminal else None,
        "settlement_state": "evidence_only" if late else "eligible" if terminal else "reserved",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }


def admission_digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def admission_ref(kind, identity, revision=1):
    return {"kind": kind, "id": identity, "revision": revision}


def admission_canonical_before():
    return {
        "claims": [{"id": "claim.1", "status": "unproved"}],
        "metadata": {"version": 1},
    }


def admission_case_document():
    before = admission_canonical_before()
    after = copy.deepcopy(before)
    after["claims"][0]["status"] = "verified"
    proposed = [item.to_mapping() for item in compare_json_pointer_delta(before, after)]
    return {
        "case_id": "admission.case.1",
        "candidate_ref": admission_ref("candidate", "candidate.rh.1"),
        "author_ref": admission_ref("author", "person.author.1"),
        "exact_statement": "The frozen candidate establishes both required Hankel ladders.",
        "hypotheses": ["canonical theta normalization", "audited source domain"],
        "domain": "real test polynomials on the named dense core",
        "normalization": "h(x)=xi(1/2+sqrt(x))/xi(1/2)",
        "composition_path": ["candidate", "B0 and B1", "Stieltjes bridge", "RH"],
        "circularity_analysis": "No zero expansion, RH, or target-equivalent premise is used.",
        "prohibited_inputs": ["RH", "zeta-zero expansion"],
        "counterexample_refs": [admission_ref("counterexample", "CE-001")],
        "source_refs": [admission_ref("source", "theta-source")],
        "non_inferences": ["finite diagnostics do not prove all-order positivity"],
        "canonical_baseline_sha256": admission_digest(before),
        "full_rh_case": True,
        "decision_authority_kind": "autonomous_admission_agent",
        "decision_authority_ref": admission_ref(
            "admission_agent", "agent.admission.decision.1"
        ),
        "mission_observer_refs": [admission_ref("mission", "mission.1")],
        "evidence_refs": [admission_ref("evidence", "evidence.derivation.1")],
        "review_bindings": [
            {
                "reviewer_ref": admission_ref("reviewer", "reviewer.independent.1"),
                "role": "blind_rederivation",
                "evidence_refs": [admission_ref("evidence", "evidence.derivation.1")],
                "status": "accepted",
            }
        ],
        "objections": [
            {
                "objection_id": "objection.1",
                "raised_by_ref": admission_ref("reviewer", "reviewer.adversarial.1"),
                "statement": "check normalization",
                "status": "resolved",
                "resolution_ref": "evidence.normalization.1",
            }
        ],
        "allowlisted_delta_pointers": ["/claims/@id=claim.1/status"],
        "proposed_delta": proposed,
        "expected_post_state_sha256": admission_digest(after),
        "simulation_adapter_id": INCUMBENT_ADMISSION_ADAPTER_ID,
        "simulation_adapter_version": INCUMBENT_ADMISSION_ADAPTER_VERSION,
        "simulation_adapter_sha256": INCUMBENT_ADMISSION_ADAPTER_SHA256,
    }


def operator_authorization(*, child: bool = False) -> dict:
    return {
        "authorization_id": "authorization:child" if child else "authorization:root",
        "project_id": "project:riemann_hypothesis",
        "coordination_epoch": "epoch:inactive",
        "authorization_revision": 2 if child else 1,
        "control_revision": 2 if child else 1,
        "mode": "restrictive_descendant" if child else "owner_root",
        "parent_authorization_id": "authorization:root" if child else None,
        "authority_source_ref": (
            None if child else "owner.authorization.operator.1"
        ),
        "allowed_program_ids": ["program:rh"],
        "allowed_branch_ids": ["branch:B1"],
        "allowed_actions": ["derive"],
        "allowed_tools": ["python"],
        "allowed_execution_profiles": [
            {
                "provider_id": "provider:local",
                "provider_profile": "provider-profile:local",
                "model_profile": "model-profile:fixture",
                "reasoning_effort": "not_applicable",
            }
        ],
        "allowed_security_classifications": ["internal"],
        "allowed_network_scopes": [],
        "resource_ceilings": {
            "tokens": 50 if child else 100,
            "context_utf8_bytes": 2_048 if child else 4_096,
            "context_references": 4 if child else 8,
            "context_attachment_count": 2 if child else 4,
            "context_attachment_bytes": 4_096 if child else 8_192,
        },
        "allow_no_program": False,
        "expires_at": "2026-08-05T00:00:00+00:00",
    }


PRINCIPAL = AuthenticatedPrincipal(
    principal_id="principal:research operator",
    role=OperatorRole.OWNER,
    authentication_context_digest=DIGEST_D,
    permitted_kinds=tuple(CommandKind),
)


def operator_payload(kind: CommandKind) -> dict:
    return {
        CommandKind.READ_NOW: {},
        CommandKind.READ_ATTENTION: {},
        CommandKind.READ_DIGEST: {},
        CommandKind.READ_CLOSEOUT: {},
        CommandKind.READ_DRILLDOWN: {"drilldown_kind": "candidate_genealogy", "target_id": "candidate:C1"},
        CommandKind.ACKNOWLEDGE_ALERT: {"alert_id": "alert:A1:item"},
        CommandKind.HANDOFF_ALERT: {"alert_id": "alert:A1:item", "target_context_id": "context:review", "closure_digest": DIGEST_A, "authorization_digest": DIGEST_B},
        CommandKind.PAUSE_AFTER_CHECKPOINT: {"checkpoint_id": "checkpoint:one", "reason_code": "operator_request"},
        CommandKind.DRAIN_THEN_PAUSE: {"reason_code": "operator_request"},
        CommandKind.STOP_NOW: {"reason_code": "safety_review"},
        CommandKind.NARROW_SCOPE: {"reason_code": "scope_reduction"},
        CommandKind.RESOLVE_A2_HOLD: {"hold_id": "hold:alert:A2:item", "alert_id": "alert:A2:item", "target_scope": ["evidence:E1"], "closure_digest": DIGEST_A, "integrity_reconciliation_digest": DIGEST_C, "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESOLVE_B_HOLD: {"hold_id": "hold:alert:B:item", "alert_id": "alert:B:item", "target_scope": ["mission:M1"], "closure_digest": DIGEST_A, "option_id": "option:one", "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESUME: {"reason_code": "operator_request"},
        CommandKind.SELECT_B_OPTION: {"alert_id": "alert:B:item", "hold_id": "hold:alert:B:item", "option_id": "option:one", "closure_digest": DIGEST_A},
        CommandKind.REVISE_AUTHORIZATION: {"new_authorization_id": "authorization:next", "authorization_digest": DIGEST_B},
        CommandKind.CLOSEOUT: {"disposition": "closed_no_result", "reason_code": "closeout"},
    }[kind]


def operator_command(kind: CommandKind, **overrides) -> CommandEnvelope:
    mutating = kind.mutates_workspace
    payload_value = operator_payload(kind)
    target = TARGET
    if kind in {CommandKind.ACKNOWLEDGE_ALERT, CommandKind.HANDOFF_ALERT}:
        target = CommandTarget("alert", payload_value["alert_id"], 1)
    elif kind.resolves_hold_class is not None:
        target = CommandTarget("hold", payload_value["hold_id"], 1)
    values = {
        "command_id": f"command:{kind.value}",
        "principal": PRINCIPAL,
        "kind": kind,
        "project_id": "project:riemann_hypothesis",
        "writer_epoch": 3,
        "expected_project_commit": 8,
        "expected_root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "source_view_digest": DIGEST_C if mutating else None,
        "requested_effect": kind.value,
        "mission_id": "mission:M1" if mutating else None,
        "mission_revision": 4 if mutating else None,
        "authorization_revision": 1 if mutating else None,
        "control_revision": 1 if mutating else None,
        "target": target if mutating else None,
        "restrictive_authorization": operator_authorization(child=True) if kind.command_class is CommandClass.RESTRICTIVE else None,
        "payload": payload_value,
    }
    values.update(overrides)
    return CommandEnvelope(**values)


def operator_hold(alert_class: AlertClass, suffix: str, scope: tuple[str, ...]) -> OpenHold:
    hold_id = f"hold:alert:{alert_class.value}:{suffix}"
    return OpenHold(
        hold_id=hold_id,
        alert_id=f"alert:{alert_class.value}:{suffix}",
        alert_class=alert_class,
        target=CommandTarget("hold", hold_id, 1),
        scope=scope,
        closure_digest=DIGEST_A,
    )


def operator_state(*, holds: tuple[OpenHold, ...] = (), **overrides) -> OperatorStateSnapshot:
    values = {
        "project_id": "project:riemann_hypothesis",
        "writer_epoch": 3,
        "project_commit": 8,
        "root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "mission_id": "mission:M1",
        "mission_revision": 4,
        "authorization_revision": 1,
        "control_revision": 1,
        "current_views": (DIGEST_C,),
        "current_targets": tuple(
            dict.fromkeys(
                (
                    TARGET,
                    CommandTarget("alert", "alert:A1:item", 1),
                    CommandTarget("alert", "alert:A2:item", 1),
                    CommandTarget("alert", "alert:B:item", 1),
                    *(hold.target for hold in holds),
                )
            )
        ),
        "open_holds": holds,
        "current_authorization": operator_authorization(),
    }
    values.update(overrides)
    return OperatorStateSnapshot(**values)


# Autonomous Mission semantic-output and Admission fixtures
#
# Keep this section separate from the older Mission/Candidate topology fixtures
# above.  These helpers exercise the live Mission -> Attempt -> Evidence ->
# semantic-output -> Candidate -> Admission path and are shared by focused tests.

AUTONOMOUS_LOOP_CREATED_AT = "2026-08-09T16:00:00Z"
_AUTONOMOUS_LOOP_REPO_ROOT = Path(__file__).resolve().parents[5]


def autonomous_loop_synthesis_document(
    *,
    disposition: str = "open_question",
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
) -> dict:
    candidate = None
    refutation = None
    questions = [
        {
            "question_id": "question.next.1",
            "question": "Which boundary term controls the unresolved limit?",
            "decisive_discriminator": "derive a uniform boundary estimate",
            "expected_decision_consequence": "continue or refute the route",
            "stop_or_reconsideration_condition": "stop if uniformity fails",
        }
    ]
    no_result_reason = None
    if disposition == "candidate_update":
        candidate = {
            "kind": "candidate_proposal",
            "candidate_id": "candidate.1",
            "revision": 1,
            "previous_revision": None,
            "branch_id": "branch.theta",
            "proposed_lifecycle": "testing",
            "exact_statement": (
                "The bounded transform identity holds on the stated domain."
            ),
            "claimed_scope": "one local transform lemma",
            "domain": "compactly supported smooth test functions",
            "objects": ["theta transform", "Stieltjes measure"],
            "hypotheses": ["the stated decay estimate"],
            "normalizations": ["Fourier transform uses the frozen convention"],
            "argument_steps": [
                {
                    "step_id": "step.1",
                    "statement": "Apply the frozen transform identity.",
                    "justification": (
                        "evidence.baseline supplies the exact identity"
                    ),
                    "premise_refs": [],
                    "evidence_refs": [
                        {
                            "kind": "evidence",
                            "id": "evidence.baseline",
                            "revision": 1,
                            "digest_sha256": SHA,
                        }
                    ],
                },
                {
                    "step_id": "step.2",
                    "statement": "Pass to the bounded Stieltjes form.",
                    "justification": "the boundary estimate is uniform",
                    "premise_refs": ["step.1"],
                    "evidence_refs": [],
                },
            ],
            "dependencies": [],
            "component_evidence_refs": [
                {
                    "kind": "evidence",
                    "id": "evidence.baseline",
                    "revision": 1,
                    "digest_sha256": SHA,
                }
            ],
            "objections": [],
            "gaps": ["uniformity outside the bounded domain is unresolved"],
            "circularity_risks": [],
            "smallest_falsifier": (
                "find a test function violating the boundary estimate"
            ),
            "genealogy": [],
            "non_inferences": ["does not establish the Riemann Hypothesis"],
            "full_rh_case": False,
        }
        questions = []
    elif disposition == "refutation":
        refutation = {
            "target_ref": {
                "kind": "candidate",
                "identity": "candidate.1",
                "revision": 1,
                "digest_sha256": DIGEST_B,
            },
            "exact_statement": "The proposed interchange is not uniformly valid.",
            "method": "construct the boundary counterexample",
            "scope": "the exact proposed interchange",
            "evidence_basis": [
                {
                    "kind": "evidence",
                    "identity": "evidence.counterexample",
                    "revision": 1,
                    "digest_sha256": DIGEST_C,
                }
            ],
        }
        questions = []
    elif disposition == "no_result":
        questions = []
        no_result_reason = (
            "the bounded derivation ended before a justified conclusion"
        )
    return {
        "schema_version": 1,
        "kind": "research_synthesis_outcome",
        "output_id": "output.session.1",
        "project_id": "project.rh",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "session_id": "session.1",
        "session_revision": 1,
        "context_id": "context.1",
        "context_revision": 1,
        "output_contract_sha256": semantic_output_contract_digest(
            repo_root, "research_synthesis_outcome"
        ),
        "disposition": disposition,
        "summary": "The bounded work produced one exact proof-neutral outcome.",
        "claims": [],
        "candidate": candidate,
        "refutation": refutation,
        "open_questions": questions,
        "no_result_reason": no_result_reason,
        "proposed_ready_units": [],
        "non_inferences": ["does not establish canonical mathematical truth"],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


def autonomous_loop_strategy_document(
    *, repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT
) -> dict:
    return {
        "schema_version": 1,
        "kind": "research_strategy_decision",
        "decision_id": "decision.strategy.2",
        "project_id": "project.rh",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "session_id": "session.strategy.1",
        "session_revision": 1,
        "context_id": "context.strategy.1",
        "context_revision": 1,
        "output_contract_sha256": semantic_output_contract_digest(
            repo_root, "research_strategy_decision"
        ),
        "target_branch_id": "branch.theta",
        "target_branch_revision": 1,
        "target_strategy_id": "strategy.theta.1",
        "target_strategy_revision": 1,
        "attention_state": "active",
        "decision_capsule": branch_work_decision_capsule(),
        "non_inferences": [
            "does not itself revise Strategy or canonical mathematics"
        ],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


def autonomous_loop_admission_review_document(
    *,
    disposition: str = "supports",
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
) -> dict:
    evidence = {
        "kind": "evidence",
        "id": "evidence.candidate.1",
        "revision": 1,
        "digest_sha256": "e" * 64,
    }
    objections = []
    if disposition == "rejects":
        objections = [
            {
                "objection_id": "objection.logical.1",
                "statement": "The stated interchange lacks uniform control.",
                "evidence_refs": [copy.deepcopy(evidence)],
            }
        ]
    return {
        "schema_version": 1,
        "kind": "research_admission_review_outcome",
        "output_id": "output.review.1",
        "project_id": "project.rh",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "session_id": "session.review.1",
        "session_revision": 1,
        "context_id": "context.review.1",
        "context_revision": 1,
        "output_contract_sha256": semantic_output_contract_digest(
            repo_root, "research_admission_review_outcome"
        ),
        "case_ref": {"case_id": "case.1", "digest_sha256": DIGEST_C},
        "candidate_ref": {
            "candidate_id": "candidate.1",
            "revision": 2,
            "digest_sha256": DIGEST_D,
        },
        "review_role": "logical_validity",
        "disposition": disposition,
        "evidence_refs": [evidence],
        "blocking_objections": objections,
        "findings": ["Every accepted arrow was checked against the Case Evidence."],
        "non_inferences": ["does not itself admit the Candidate"],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


def autonomous_loop_admission_decision_document(
    *,
    rejected: bool = False,
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
) -> dict:
    return {
        "schema_version": 1,
        "kind": "research_admission_decision_outcome",
        "decision_id": "decision.admission.1",
        "project_id": "project.rh",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "session_id": "session.admission.1",
        "session_revision": 1,
        "context_id": "context.admission.1",
        "context_revision": 1,
        "output_contract_sha256": semantic_output_contract_digest(
            repo_root, "research_admission_decision_outcome"
        ),
        "case_ref": {"case_id": "case.1", "digest_sha256": DIGEST_C},
        "candidate_ref": {
            "candidate_id": "candidate.1",
            "revision": 2,
            "digest_sha256": DIGEST_D,
        },
        "review_refs": [
            {
                "review_id": "review.logical.1",
                "digest_sha256": "e" * 64,
                "review_role": "logical_validity",
                "disposition": "rejects" if rejected else "supports",
            }
        ],
        "disposition": "reject" if rejected else "authorize_exact_delta",
        "basis": "The exact independent review set determines this proposal.",
        "non_inferences": [
            "does not itself authorize or write canonical state"
        ],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


class StoreBoundMissionSemanticOutputFixture:
    """Reusable live-store semantic-output fixture without a discoverable TestCase."""

    def __init__(
        self,
        test_case,
        *,
        repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
        canonical_authority: Mapping[str, object] | None = None,
        session_count_ceiling: int = 1,
        concurrent_attempt_ceiling: int = 1,
        allow_no_program: bool = False,
        max_output_bytes: int = 1024 * 1024,
    ) -> None:
        import tempfile

        workstation_packages = (
            repo_root / "systems" / "workstation_control" / "packages"
        )
        if str(workstation_packages) not in sys.path:
            sys.path.insert(0, str(workstation_packages))

        from research_attempt_adapter import (
            AttemptJournal,
            FakeAttemptProvider,
            FakeProviderBackend,
            FakeSourceVerifier,
            ResearchAttemptAdapter,
        )
        from research_core.mission_attempt_runtime import (
            MissionAttemptExecutionConfiguration,
        )
        from research_core.mission_runtime import (
            BranchWorkSessionRequest,
            plan_and_activate_branch_work_session,
        )
        from research_core.mission_model import validate_mission_bundle
        from research_core.mission_executive import (
            commit_executive_epoch,
            prepare_executive_epoch_record,
        )
        from research_core.evidence_store import EvidenceCAS
        from research_core.canonical_snapshot import load_canonical_snapshot
        from research_core.research_model import deep_thaw
        from research_core.research_projections import project_autonomous_context
        from research_core.workspace_paths import WorkspacePaths
        from research_core.workspace_store import WorkspaceStore

        self.test_case = test_case
        self.repo_root = repo_root
        self.temporary = tempfile.TemporaryDirectory()
        test_case.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.output = self.root / "provider-output"
        self.paths = WorkspacePaths.from_root(self.root / "workspace")
        loaded_canonical = load_canonical_snapshot(repo_root)
        test_case.assertTrue(loaded_canonical.ok, loaded_canonical.failure)
        assert loaded_canonical.value is not None
        self.canonical_snapshot = loaded_canonical.value
        projected = project_autonomous_context(self.canonical_snapshot)
        test_case.assertTrue(projected.ok, projected.failure)
        assert projected.value is not None
        self.projections = projected.value
        actual_canonical_authority = deep_thaw(
            self.canonical_snapshot.authority_vector.to_mapping()
        )
        if canonical_authority is not None and (
            canonical_authority.get("canonical_state_sha256")
            != actual_canonical_authority["canonical_state_sha256"]
        ):
            raise ValueError(
                "fixture canonical authority must equal the loaded canonical source"
            )
        self.store = WorkspaceStore.initialize_mission_runtime(
            self.paths,
            project_id="project.rh",
            canonical_snapshot=self.canonical_snapshot,
            actor="semantic-output-fixture",
        )
        self.lease = self.store.claim_writer(
            owner="semantic-output-fixture",
            creation_basis="focused-semantic-output-test",
            **self.preconditions(),
        )
        document = mission_runtime_bootstrap_document()
        if (
            isinstance(session_count_ceiling, bool)
            or not isinstance(session_count_ceiling, int)
            or session_count_ceiling < 1
        ):
            raise ValueError("session_count_ceiling must be positive")
        if (
            isinstance(concurrent_attempt_ceiling, bool)
            or not isinstance(concurrent_attempt_ceiling, int)
            or concurrent_attempt_ceiling < 1
            or concurrent_attempt_ceiling > session_count_ceiling
        ):
            raise ValueError(
                "concurrent_attempt_ceiling must be positive and not exceed session_count_ceiling"
            )
        if (
            isinstance(max_output_bytes, bool)
            or not isinstance(max_output_bytes, int)
            or max_output_bytes < 1
        ):
            raise ValueError("max_output_bytes must be a positive integer")
        self.max_output_bytes = max_output_bytes
        child = next(
            item
            for item in document["authorizations"]
            if item["authorization_id"] == "auth.child.2"
        )
        root = next(
            item
            for item in document["authorizations"]
            if item["authorization_id"] == "auth.root.1"
        )
        requested_ceilings = {
            "session_count": session_count_ceiling,
            "vcpu_hours": 4 * session_count_ceiling,
            "vcpu": 4 * session_count_ceiling,
            "memory_mb": 8192 * session_count_ceiling,
            "disk_mb": 20480 * session_count_ceiling,
            "timeout_seconds": 3600 * session_count_ceiling,
        }
        current_attempt_vector = dict(
            (kind, amount)
            for kind, _reservation_id, amount in current_attempt_reservations(
                identity_prefix="authorization",
                max_output_bytes=max_output_bytes,
            )
        )
        for kind, amount in current_attempt_vector.items():
            if kind in {"disk_mb", "memory_mb", "timeout_seconds", "vcpu"}:
                requested_ceilings[kind] = amount * concurrent_attempt_ceiling
            else:
                requested_ceilings[kind] = amount * session_count_ceiling
        child["resource_ceilings"].update(requested_ceilings)
        for resource_kind, amount in requested_ceilings.items():
            root["resource_ceilings"][resource_kind] = max(
                root["resource_ceilings"].get(resource_kind, 0),
                amount,
            )
        if not isinstance(allow_no_program, bool):
            raise ValueError("allow_no_program must be a boolean")
        child["allow_no_program"] = allow_no_program
        contract_digest = semantic_output_contract_digest(
            repo_root, "research_synthesis_outcome"
        )
        strategy = document["strategies"][0]
        strategy["decision_capsule"]["selected_ready_unit"][
            "output_contract_sha256"
        ] = contract_digest
        strategy["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(strategy["decision_capsule"])
        ).hexdigest()
        document["contexts"] = []
        document["sessions"] = []
        document["reservations"] = []
        validated = validate_mission_bundle(document)
        test_case.assertTrue(validated.ok, validated.failure)
        self.mission = validated.value
        self.store.persist_mission_runtime_bundle(
            self.mission,
            lease=self.lease,
            command_id="mission-runtime.semantic-output.bootstrap",
            actor="semantic-output-fixture",
            **self.preconditions(),
        )
        epoch_record = prepare_executive_epoch_record(
            self.store,
            cas=EvidenceCAS(self.store.paths),
            mission_id="mission.1",
            executive_epoch_id="epoch.semantic-output-fixture.1",
            objective="Exercise the formal Attempt proposal and synthesis lane.",
            non_goals=(
                "Do not let worker output revise Strategy or canonical mathematics.",
            ),
            resource_limits={
                "token_budget": 100_000,
                "elapsed_time_seconds": 7_200,
                "native_subagent_concurrency": 1,
                "formal_attempt_limit": session_count_ceiling,
                "remote_compute_job_limit": 0,
                "allowed_network_scopes": [],
                "allowed_filesystem_scopes": ["disposable_workspace"],
                "allowed_effects": ["noncanonical_research_state"],
            },
            validation_criteria=(
                "Preserve formal worker output as proposal-only Evidence.",
            ),
            stopping_conditions=("Stop after the bounded fixture assertion.",),
            goal_thread_id="goal-thread:semantic-output-fixture",
            opening_disposition="initial",
            strategy_id="strategy.theta.1",
            opened_at="2026-08-12T00:00:00Z",
        )
        epoch_commit = commit_executive_epoch(
            self.store,
            cas=EvidenceCAS(self.store.paths),
            record=epoch_record,
            lease=self.lease,
            command_id="mission-runtime.semantic-output.open-epoch",
            actor="coordinating-codex-fixture",
        )
        test_case.assertIsNotNone(epoch_commit.authority)
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(
            self.backend,
            input_capability=autonomous_loop_fake_provider_input_capability(),
        )
        self.journal = AttemptJournal(self.root / "workstation-attempts.sqlite")
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=FakeSourceVerifier(),
        )
        provider_input_capability = self.provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        composed_context = autonomous_loop_compose_store_context(
            store=self.store,
            canonical_snapshot=self.canonical_snapshot,
            projections=self.projections,
            topology="branch_work",
            session_id="session.1",
            context_id="context.1",
            semantic_output_kind="research_synthesis_outcome",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
            provider_input_capability=provider_input_capability,
            repo_root=repo_root,
        )
        request = BranchWorkSessionRequest(
            composed_context=composed_context,
            resource_reservations=current_attempt_reservations(
                identity_prefix="reservation",
                max_output_bytes=max_output_bytes,
            ),
            attempt_policy=current_single_attempt_policy(),
        )
        handoff = plan_and_activate_branch_work_session(
            self.store,
            adapter=self.adapter,
            lease=self.lease,
            canonical_snapshot=self.canonical_snapshot,
            projections=self.projections,
            request=request,
            actor="semantic-output-fixture",
        )
        test_case.assertTrue(handoff.launch_eligible)
        self.mission = self.store.read_mission_runtime_snapshot().mission_bundle
        self.configuration = MissionAttemptExecutionConfiguration(
            configuration_id="configuration.semantic-output.1",
            source_commit="c" * 40,
            source_tree_sha256="d" * 64,
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            model_profile="fake-model.v1",
            reasoning_effort="not_applicable",
            sandbox_policy="workspace-write",
            resource_request={
                "vcpu": 4,
                "memory_mb": 8192,
                "disk_mb": 20480,
                "timeout_seconds": 3600,
                "max_output_bytes": max_output_bytes,
            },
            allowed_tools=("python",),
            network_policy="denied",
            network_allowlist=(),
            cancellation_policy={
                "authorization_bound": True,
                "coordination_bound": True,
                "on_pause": "request_cancel",
                "on_revoke": "request_cancel",
                "retry_on_unknown": False,
            },
            execution_policy_requirements={
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            working_directory=str(self.work),
            output_root=str(self.output),
            created_at="2026-08-09T12:00:00Z",
        )

    def preconditions(self) -> dict[str, object]:
        metadata = self.store.read_metadata()
        return {
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }

    def exact_output(self) -> dict:
        session = self.mission.document["sessions"][0]
        document = autonomous_loop_synthesis_document(repo_root=self.repo_root)
        document.update(
            {
                "project_id": self.mission.document["project_id"],
                "mission_id": session["mission_id"],
                "mission_revision": session["mission_revision"],
                "session_id": session["session_id"],
                "session_revision": session["revision"],
                "context_id": session["context_id"],
                "context_revision": session["context_revision"],
                "output_contract_sha256": session["output_contract_sha256"],
            }
        )
        return document

    def arrange_output(self, document: dict, *, name: str = "final_message") -> None:
        from research_attempt_adapter import (
            OutputArtifact,
            ProviderObservation,
            ProviderState,
            sha256_file,
        )

        raw = canonical_json_bytes(document)

        def complete(request) -> None:
            output = (
                Path(request.execution_spec.output_directory)
                / "final-message.json"
            )
            output.write_bytes(raw)
            self.backend.observations[request.attempt_id] = ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{request.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name=name,
                        path=str(output),
                        sha256=sha256_file(output),
                        size_bytes=output.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            )

        self.backend.on_launch = complete

    def execute(self) -> None:
        from research_core.mission_attempt_runtime import (
            dispatch_prepared_mission_session_attempt,
            prepare_mission_session_attempt,
        )

        prepare_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            configuration=self.configuration,
            repo_root=self.repo_root,
            actor="semantic-output-fixture",
        )
        outcome = dispatch_prepared_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=self.repo_root,
            actor="semantic-output-fixture",
        )
        self.test_case.assertEqual(outcome.status, "settled")
        self.test_case.assertEqual(self.backend.launch_calls, 1)
        self.settled_mission = self.store.read_mission_runtime_snapshot().mission_bundle


def autonomous_loop_schema_digest(
    relative_path: str, *, root: Path = _AUTONOMOUS_LOOP_REPO_ROOT
) -> str:
    return hashlib.sha256((root / relative_path).read_bytes()).hexdigest()


def autonomous_loop_store_bound_candidate_fixture(
    test_case,
    *,
    full_rh: bool = False,
    canonical_authority: Mapping[str, object] | None = None,
    session_count_ceiling: int = 1,
    concurrent_attempt_ceiling: int = 1,
    allow_no_program: bool = False,
) -> tuple[StoreBoundMissionSemanticOutputFixture, object, object]:
    from research_core.candidate_contract import (
        issue_candidate_revision_from_verified_output,
    )
    from research_core.evidence_store import EvidenceCAS
    from research_core.mission_semantic_output import (
        load_verified_session_semantic_output,
    )

    fixture = StoreBoundMissionSemanticOutputFixture(
        test_case,
        canonical_authority=canonical_authority,
        session_count_ceiling=session_count_ceiling,
        concurrent_attempt_ceiling=concurrent_attempt_ceiling,
        allow_no_program=allow_no_program,
        max_output_bytes=(4 * 1024 * 1024 if full_rh else 1024 * 1024),
    )
    document = fixture.exact_output()
    candidate_update = autonomous_loop_synthesis_document(
        disposition="candidate_update"
    )
    for key in (
        "disposition",
        "candidate",
        "refutation",
        "open_questions",
        "no_result_reason",
    ):
        document[key] = copy.deepcopy(candidate_update[key])
    document["candidate"]["proposed_lifecycle"] = "ready_for_independent_review"
    document["candidate"]["gaps"] = []
    document["candidate"]["argument_steps"][0]["justification"] = (
        "the exact settled output Evidence records the derivation"
    )
    document["candidate"]["argument_steps"][0]["evidence_refs"] = []
    document["candidate"]["component_evidence_refs"] = []
    if full_rh:
        document["candidate"].update(
            {
                "exact_statement": (
                    "Every nontrivial zero of the Riemann zeta function lies "
                    "on the critical line, proving the Riemann Hypothesis."
                ),
                "claimed_scope": (
                    "a complete proof of the Riemann Hypothesis"
                ),
                "domain": "all nontrivial zeros of the Riemann zeta function",
                "objects": ["Riemann zeta function", "nontrivial zeros"],
                "gaps": [],
                "non_inferences": [
                    "does not alter canonical mathematical state without Admission"
                ],
                # Deliberately false: the issuer must derive the A1 class from
                # the exact statement and scope instead of trusting this bit.
                "full_rh_case": False,
            }
        )
    fixture.arrange_output(document)
    fixture.execute()
    verified = load_verified_session_semantic_output(
        store=fixture.store,
        cas=EvidenceCAS(fixture.store.paths),
        mission_bundle=fixture.settled_mission,
        session_id="session.1",
        repo_root=_AUTONOMOUS_LOOP_REPO_ROOT,
        actor="candidate-contract-test",
    )
    issued = issue_candidate_revision_from_verified_output(
        verified,
        repo_root=_AUTONOMOUS_LOOP_REPO_ROOT,
    )
    test_case.assertTrue(issued.ok, issued.failure)
    test_case.assertIsNotNone(issued.value)
    assert issued.value is not None
    return fixture, issued.value, verified


def autonomous_loop_issue_candidate_fixture(test_case) -> tuple[object, object]:
    _fixture, candidate, verified = autonomous_loop_store_bound_candidate_fixture(
        test_case
    )
    return candidate, verified


def autonomous_loop_commit_candidate_a1_intake(
    fixture: StoreBoundMissionSemanticOutputFixture,
    candidate,
):
    """Exercise the public Store-owned complete-route Evidence + OPEN A1 path."""

    from research_core.complete_route_intake import purported_complete_route_ids
    from research_core.evidence_store import EvidenceCAS

    binding = fixture.store.originate_full_rh_candidate_a1(
        candidate,
        cas=EvidenceCAS(fixture.store.paths),
        lease=fixture.lease,
        actor="autonomous-mission-controller",
    )
    ids = purported_complete_route_ids(binding.package_digest)
    if (
        binding.hold_lifecycle != "open"
        or binding.artifact_digest != candidate.digest_sha256
        or binding.evidence_id != ids.evidence_id
        or binding.closure_id != ids.closure_id
        or binding.alert_id != ids.alert_id
        or binding.hold_id != ids.hold_id
    ):
        raise AssertionError("public full-RH Candidate A1 origination changed")
    return SimpleNamespace(package_digest=binding.package_digest), binding


def autonomous_loop_register_candidate(
    fixture: StoreBoundMissionSemanticOutputFixture,
    candidate,
    *,
    command_id: str,
):
    """Register one issued Candidate through the public Mission transition path."""

    from research_core.mission_model import (
        MissionTransitionKind,
        issue_mission_state_transition,
        register_candidate_revision,
    )

    snapshot = fixture.store.read_mission_runtime_snapshot()
    registered = register_candidate_revision(snapshot.mission_bundle, candidate)
    if not registered.ok or registered.value is None:
        raise AssertionError(registered.failure)
    issued = issue_mission_state_transition(
        snapshot.mission_bundle,
        registered.value,
        transition_kind=MissionTransitionKind.REGISTER_CANDIDATE_REVISION,
        parameters={
            "candidate_id": candidate.document["candidate_id"],
            "candidate_revision": candidate.document["revision"],
            "candidate_digest_sha256": candidate.digest_sha256,
        },
        candidate_revision=candidate,
    )
    if not issued.ok or issued.value is None:
        raise AssertionError(issued.failure)
    return fixture.store.apply_mission_state_transition(
        issued.value,
        snapshot=snapshot,
        lease=fixture.lease,
        command_id=command_id,
        actor="autonomous-mission-controller",
    )

def autonomous_loop_resolve_candidate_a1(
    fixture: StoreBoundMissionSemanticOutputFixture,
    binding,
    *,
    decision,
):
    """Exercise the sole Decision-owned Candidate A1 resolution route."""

    store = fixture.store
    preconditions = fixture.preconditions()
    outcome = store.resolve_candidate_a1_from_admission_decision(
        decision,
        binding,
        lease=fixture.lease,
        command_id=f"admission.a1.resolve.{decision.digest_sha256}",
        actor="autonomous-admission-controller",
        **preconditions,
    )
    resolved = store.read_candidate_a1_binding(
        candidate_id=binding.candidate_id,
        candidate_revision=binding.candidate_revision,
        candidate_digest=binding.candidate_digest,
        require_resolved=True,
    )
    return outcome, resolved


def autonomous_loop_successor_fixture(
    *, repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT
) -> tuple[object, bytes, dict, list[dict]]:
    import json

    from research_core.admission_contract import (
        canonical_state_binding,
        successor_state_binding,
    )
    from research_core.canonical_snapshot import load_canonical_snapshot
    from research_core.research_model import deep_thaw

    loaded = load_canonical_snapshot(repo_root)
    if not loaded.ok or loaded.value is None:
        raise AssertionError(loaded.failure)
    snapshot = loaded.value
    successor = deep_thaw(snapshot.state)
    successor["project"]["title"] = (
        "Riemann Hypothesis disposable Admission test"
    )
    successor_bytes = (
        json.dumps(successor, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    prestate = deep_thaw(canonical_state_binding(snapshot))
    poststate = deep_thaw(
        successor_state_binding(successor_bytes, canonical_prestate=prestate)
    )
    delta = [
        item.to_mapping()
        for item in compare_json_pointer_delta(deep_thaw(snapshot.state), successor)
    ]
    return snapshot, successor_bytes, poststate, delta


def autonomous_loop_issue_admission_case_for_successor(
    candidate,
    successor,
    *,
    declared_review_roles: list[str] | tuple[str, ...],
    base_verified=None,
    case_id: str = "admission.case.candidate.1.r2",
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
):
    from research_core.admission_contract import (
        issue_admission_case_from_verified_output,
    )
    from research_core.mission_semantic_output import (
        validate_research_admission_case_outcome,
    )
    from research_core.research_model import deep_thaw

    evidence_refs = deep_thaw(candidate.document["component_evidence_refs"])
    author = candidate.document["author"]
    document = {
        "schema_version": 1,
        "kind": "research_admission_case_outcome",
        "case_id": case_id,
        "project_id": "project.rh",
        "mission_id": author["mission_id"],
        "mission_revision": 1,
        "session_id": f"session.case.{case_id}",
        "session_revision": 1,
        "context_id": f"context.case.{case_id}",
        "context_revision": 1,
        "output_contract_sha256": semantic_output_contract_digest(
            repo_root, "research_admission_case_outcome"
        ),
        "candidate_ref": deep_thaw(candidate.to_reference()),
        "proposed_successor_state": deep_thaw(successor),
        "evidence_refs": [copy.deepcopy(evidence_refs[-1])],
        "provenance_refs": [copy.deepcopy(evidence_refs[-1])],
        "preexisting_objections": [],
        "declared_review_roles": list(declared_review_roles),
        "non_inferences": ["no automatic proof or public claim"],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    validated = validate_research_admission_case_outcome(
        document, repo_root=repo_root
    )
    if not validated.ok or validated.value is None:
        raise AssertionError(validated.failure)
    verified = autonomous_loop_verified_output_variant(
        base_verified
        if base_verified is not None
        else SimpleNamespace(finished_at=candidate.document["created_at"]),
        validated.value,
        lane=f"case.{case_id}",
    )
    issued = issue_admission_case_from_verified_output(
        verified,
        candidate=candidate,
        repo_root=repo_root,
    )
    if not issued.ok or issued.value is None:
        raise AssertionError(issued.failure)
    return issued.value, canonical_json_bytes(successor), verified


def autonomous_loop_admission_case_fixture(
    candidate,
    *,
    base_verified=None,
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
):
    from research_core.research_model import deep_thaw

    snapshot, _successor_bytes, _poststate, _delta = (
        autonomous_loop_successor_fixture(repo_root=repo_root)
    )
    successor = deep_thaw(snapshot.state)
    successor["project"]["title"] = (
        "Riemann Hypothesis disposable Admission test"
    )
    case, successor_bytes, _verified = (
        autonomous_loop_issue_admission_case_for_successor(
            candidate,
            successor,
            declared_review_roles=["logical_validity"],
            base_verified=base_verified,
            repo_root=repo_root,
        )
    )
    return case, successor_bytes


def autonomous_loop_verified_output_variant(
    base,
    value,
    *,
    lane: str,
    attempt_id: str | None = None,
    preserve_source_bindings: bool = False,
):
    """White-box seam fixture; real Store binding has separate focused tests."""

    import research_core.mission_semantic_output as semantic_output_module

    draft = object.__new__(semantic_output_module.VerifiedSessionSemanticOutput)
    source_values = (
        {
            key: getattr(base, key)
            for key in (
                "mission_bundle_digest",
                "session_id",
                "session_plan_digest",
                "context_id",
                "context_digest",
                "context_manifest_sha256",
                "attempt_id",
                "result_digest",
                "finished_at",
                "evidence_id",
                "evidence_revision",
                "evidence_payload_digest",
                "closure_id",
                "closure_digest",
                "blob_sha256",
                "blob_byte_length",
                "evidence_read_authorization_sha256",
                "observed_project_commit",
                "observed_root_digest",
            )
        }
        if preserve_source_bindings
        else {
            "mission_bundle_digest": hashlib.sha256(
                f"mission-bundle:{lane}".encode()
            ).hexdigest(),
            "session_id": value.document["session_id"],
            "session_plan_digest": hashlib.sha256(
                f"session-plan:{lane}".encode()
            ).hexdigest(),
            "context_id": value.document["context_id"],
            "context_digest": hashlib.sha256(
                f"context:{lane}".encode()
            ).hexdigest(),
            "context_manifest_sha256": hashlib.sha256(
                f"context-manifest:{lane}".encode()
            ).hexdigest(),
            "attempt_id": attempt_id or f"attempt.{lane}.1",
            "result_digest": hashlib.sha256(
                f"result:{lane}".encode()
            ).hexdigest(),
            "finished_at": base.finished_at,
            "evidence_id": f"evidence.{lane}.output.1",
            "evidence_revision": 1,
            "evidence_payload_digest": hashlib.sha256(
                f"evidence:{lane}".encode()
            ).hexdigest(),
            "closure_id": f"closure.{lane}.output.1",
            "closure_digest": hashlib.sha256(
                f"closure:{lane}".encode()
            ).hexdigest(),
            "blob_sha256": hashlib.sha256(
                f"blob:{lane}".encode()
            ).hexdigest(),
            "blob_byte_length": len(canonical_json_bytes(value.document)),
            "evidence_read_authorization_sha256": hashlib.sha256(
                f"authorization:{lane}".encode()
            ).hexdigest(),
            "observed_project_commit": (
                getattr(base, "observed_project_commit", 0) + 1
            ),
            "observed_root_digest": hashlib.sha256(
                f"root:{lane}".encode()
            ).hexdigest(),
        }
    )
    values = {
        "value": value,
        **source_values,
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
        "_issuer_token": semantic_output_module._VERIFIED_OUTPUT_ISSUER_TOKEN,
    }
    for key, item in values.items():
        object.__setattr__(draft, key, item)
    object.__setattr__(draft, "_issuer_seal", "")
    object.__setattr__(
        draft,
        "_issuer_seal",
        semantic_output_module._verified_output_seal(draft),
    )
    draft.__post_init__()
    return draft


def autonomous_loop_issued_review_fixture(
    test_case,
    candidate,
    case,
    base_verified,
    *,
    review_role: str = "logical_validity",
    lane: str = "review",
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
):
    from research_core.admission_contract import (
        issue_admission_review_from_verified_output,
    )
    from research_core.mission_semantic_output import (
        validate_research_admission_review_outcome,
    )
    from research_core.research_model import deep_thaw

    raw = autonomous_loop_admission_review_document(repo_root=repo_root)
    raw.update(
        {
            "output_id": f"output.review.{lane}",
            "project_id": "project.rh",
            "mission_id": candidate.document["author"]["mission_id"],
            "session_id": f"session.review.{lane}",
            "context_id": f"context.review.{lane}",
            "case_ref": deep_thaw(case.to_reference()),
            "candidate_ref": deep_thaw(candidate.to_reference()),
            "review_role": review_role,
            "evidence_refs": [deep_thaw(case.document["evidence_refs"][-1])],
        }
    )
    validated_output = validate_research_admission_review_outcome(
        raw, repo_root=repo_root
    )
    test_case.assertTrue(validated_output.ok, validated_output.failure)
    assert validated_output.value is not None
    verified = autonomous_loop_verified_output_variant(
        base_verified,
        validated_output.value,
        lane=lane,
    )
    issued = issue_admission_review_from_verified_output(
        verified,
        candidate=candidate,
        case=case,
        repo_root=repo_root,
    )
    test_case.assertTrue(issued.ok, issued.failure)
    assert issued.value is not None
    return issued.value, verified


def autonomous_loop_issue_admission_decision_fixture(
    test_case,
    candidate,
    case,
    reviews,
    base_verified,
    *,
    candidate_a1_binding=None,
    lane: str = "admission",
    attempt_id: str | None = None,
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
):
    from research_core.admission_contract import (
        issue_admission_decision_from_verified_output,
    )
    from research_core.mission_semantic_output import (
        validate_research_admission_decision_outcome,
    )
    from research_core.research_model import deep_thaw

    ordered_reviews = sorted(
        reviews, key=lambda item: str(item.document["review_role"])
    )
    raw = autonomous_loop_admission_decision_document(repo_root=repo_root)
    raw.update(
        {
            "decision_id": f"decision.admission.{lane}",
            "mission_id": candidate.document["author"]["mission_id"],
            "session_id": f"session.admission.{lane}",
            "context_id": f"context.admission.{lane}",
            "case_ref": deep_thaw(case.to_reference()),
            "candidate_ref": deep_thaw(candidate.to_reference()),
            "review_refs": [
                deep_thaw(review.to_reference()) for review in ordered_reviews
            ],
        }
    )
    validated_output = validate_research_admission_decision_outcome(
        raw, repo_root=repo_root
    )
    test_case.assertTrue(validated_output.ok, validated_output.failure)
    assert validated_output.value is not None
    verified = autonomous_loop_verified_output_variant(
        base_verified,
        validated_output.value,
        lane=lane,
        attempt_id=attempt_id,
    )
    issued = issue_admission_decision_from_verified_output(
        verified,
        candidate=candidate,
        case=case,
        reviews=ordered_reviews,
        candidate_a1_binding=candidate_a1_binding,
        repo_root=repo_root,
    )
    test_case.assertTrue(issued.ok, issued.failure)
    assert issued.value is not None
    return issued.value, verified


@dataclass(frozen=True, slots=True)
class AutonomousFullRhAdmissionFixture:
    fixture: object
    canonical_snapshot: object
    projections: object
    candidate: object
    producer_output: object
    open_a1_binding: object
    case: object
    case_output: object
    reviews: tuple[object, ...]
    review_outputs: tuple[object, ...]
    decision: object
    decision_output: object
    resolved_a1_binding: object
    successor_bytes: bytes


def autonomous_loop_public_full_rh_admission_fixture(
    test_case,
    *,
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
    resolve_a1: bool = True,
) -> AutonomousFullRhAdmissionFixture:
    """Run the complete public Candidate-to-Decision autonomous Admission path."""

    from research_core.admission_contract import (
        FULL_RH_REVIEW_ROLES,
        issue_admission_case_from_verified_output,
        issue_admission_decision_from_verified_output,
        issue_admission_review_from_verified_output,
    )
    from research_core.canonical_snapshot import load_canonical_snapshot
    from research_core.mission_semantic_output import (
        validate_research_admission_case_outcome,
        validate_research_admission_decision_outcome,
        validate_research_admission_review_outcome,
    )
    from research_core.research_model import deep_thaw
    from research_core.research_projections import project_autonomous_context
    from research_core.workspace_store import StaleCommandError

    loaded = load_canonical_snapshot(repo_root)
    if not loaded.ok or loaded.value is None:
        raise AssertionError(loaded.failure)
    canonical = loaded.value
    projected = project_autonomous_context(canonical)
    if not projected.ok or projected.value is None:
        raise AssertionError(projected.failure)
    projections = projected.value

    fixture, candidate, _producer_output = (
        autonomous_loop_store_bound_candidate_fixture(
            test_case,
            full_rh=True,
            canonical_authority=deep_thaw(
                canonical.authority_vector.to_mapping()
            ),
            session_count_ceiling=8,
            allow_no_program=True,
        )
    )
    autonomous_loop_commit_candidate_a1_intake(fixture, candidate)
    autonomous_loop_register_candidate(
        fixture,
        candidate,
        command_id="candidate.register.full-rh.public-admission",
    )
    open_a1 = fixture.store.read_candidate_a1_binding(
        candidate_id=str(candidate.document["candidate_id"]),
        candidate_revision=int(candidate.document["revision"]),
        candidate_digest=candidate.digest_sha256,
    )
    producer_output, _producer_close = (
        autonomous_loop_reload_and_close_semantic_session(
            fixture,
            session_id="session.1",
            command_id="semantic.close.candidate.full-rh",
        )
    )

    successor = deep_thaw(canonical.state)
    successor["project"]["proof_status"] = "purported_complete_proof"
    successor_bytes = canonical_json_bytes(successor)
    candidate_evidence = deep_thaw(
        candidate.document["component_evidence_refs"][-1]
    )
    case_id = "admission.case.full-rh.1"
    case_document = {
        "schema_version": 1,
        "kind": "research_admission_case_outcome",
        "case_id": case_id,
        "project_id": "project.rh",
        "mission_id": "mission.1",
        "mission_revision": 1,
        "session_id": "session.admission.case.full-rh.1",
        "session_revision": 1,
        "context_id": "context.admission.case.full-rh.1",
        "context_revision": 1,
        "output_contract_sha256": semantic_output_contract_digest(
            fixture.repo_root,
            "research_admission_case_outcome",
        ),
        "candidate_ref": deep_thaw(candidate.to_reference()),
        "proposed_successor_state": successor,
        "evidence_refs": [copy.deepcopy(candidate_evidence)],
        "provenance_refs": [copy.deepcopy(candidate_evidence)],
        "preexisting_objections": [],
        "declared_review_roles": list(FULL_RH_REVIEW_ROLES),
        "non_inferences": ["no automatic proof or public claim"],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    candidate_input = (
        {
            "kind": "candidate",
            "identity": str(candidate.document["candidate_id"]),
            "revision": int(candidate.document["revision"]),
        },
    )
    case_output = autonomous_loop_run_support_session(
        fixture,
        canonical_snapshot=canonical,
        projections=projections,
        support_function="admission_case",
        semantic_output_kind="research_admission_case_outcome",
        session_id="session.admission.case.full-rh.1",
        context_id="context.admission.case.full-rh.1",
        exact_question=(
            "Prepare the exact full-RH Candidate and canonical delta for Admission."
        ),
        input_references=candidate_input,
        output_document=case_document,
    )
    validated_case_output = validate_research_admission_case_outcome(
        deep_thaw(case_output.value.document),
        repo_root=fixture.repo_root,
    )
    if not validated_case_output.ok:
        raise AssertionError(validated_case_output.failure)
    issued_case = issue_admission_case_from_verified_output(
        case_output,
        candidate=candidate,
        repo_root=repo_root,
    )
    if not issued_case.ok or issued_case.value is None:
        raise AssertionError(issued_case.failure)
    case = issued_case.value
    try:
        autonomous_loop_reload_and_close_semantic_session(
            fixture,
            session_id=case_output.session_id,
            command_id=f"semantic.close.case.unpersisted.{case.digest_sha256}",
            verified_output=case_output,
        )
    except StaleCommandError:
        pass
    else:
        raise AssertionError(
            "Admission Case Session closed before its document was persisted"
        )
    fixture.store.persist_admission_case(
        case,
        case_output,
        candidate,
        lease=fixture.lease,
        command_id=f"admission.case.persist.{case.digest_sha256}",
        actor="autonomous-admission-controller",
        **fixture.preconditions(),
    )
    case_output, _case_close = (
        autonomous_loop_restart_and_close_persisted_admission_session(
        fixture,
        table="admission_case",
        identity_column="case_id",
        document_id=case.document["case_id"],
        session_id=case_output.session_id,
        command_id=f"semantic.close.case.{case.digest_sha256}",
        )
    )

    case_input = autonomous_loop_evidence_input_reference(case_output)
    reviews: list[object] = []
    review_outputs: list[object] = []
    for ordinal, review_role in enumerate(FULL_RH_REVIEW_ROLES, start=1):
        lane = review_role.replace("_", "-")
        session_id = f"session.admission.review.{lane}.1"
        context_id = f"context.admission.review.{lane}.1"
        review_document = autonomous_loop_admission_review_document(
            repo_root=fixture.repo_root
        )
        review_document.update(
            {
                "output_id": f"admission.review.{lane}.1",
                "case_ref": deep_thaw(case.to_reference()),
                "candidate_ref": deep_thaw(candidate.to_reference()),
                "review_role": review_role,
                "evidence_refs": [
                    deep_thaw(case.document["case_output_evidence"])
                ],
            }
        )
        review_output = autonomous_loop_run_support_session(
            fixture,
            canonical_snapshot=canonical,
            projections=projections,
            support_function="admission_review",
            semantic_output_kind="research_admission_review_outcome",
            session_id=session_id,
            context_id=context_id,
            exact_question=(
                f"Independently test the full-RH Case as {review_role}."
            ),
            input_references=(copy.deepcopy(case_input),),
            output_document=review_document,
        )
        validated_review_output = validate_research_admission_review_outcome(
            deep_thaw(review_output.value.document),
            repo_root=fixture.repo_root,
        )
        if not validated_review_output.ok:
            raise AssertionError(validated_review_output.failure)
        issued_review = issue_admission_review_from_verified_output(
            review_output,
            candidate=candidate,
            case=case,
            repo_root=repo_root,
        )
        if not issued_review.ok or issued_review.value is None:
            raise AssertionError(issued_review.failure)
        review = issued_review.value
        fixture.store.persist_admission_review(
            review,
            review_output,
            candidate,
            case,
            lease=fixture.lease,
            command_id=(
                f"admission.review.persist.{ordinal}.{review.digest_sha256}"
            ),
            actor="autonomous-admission-controller",
            **fixture.preconditions(),
        )
        review_output, _review_close = (
            autonomous_loop_restart_and_close_persisted_admission_session(
            fixture,
            table="admission_review",
            identity_column="review_id",
            document_id=review.document["review_id"],
            session_id=review_output.session_id,
            command_id=f"semantic.close.review.{ordinal}.{review.digest_sha256}",
            )
        )
        reviews.append(review)
        review_outputs.append(review_output)

    ordered_reviews = tuple(
        sorted(reviews, key=lambda item: str(item.document["review_role"]))
    )
    open_a1 = fixture.store.read_candidate_a1_binding(
        candidate_id=str(candidate.document["candidate_id"]),
        candidate_revision=int(candidate.document["revision"]),
        candidate_digest=candidate.digest_sha256,
    )
    decision_inputs = tuple(
        sorted(
            (
                autonomous_loop_evidence_input_reference(case_output),
                *(
                    autonomous_loop_evidence_input_reference(output)
                    for output in review_outputs
                ),
            ),
            key=lambda item: (
                str(item["kind"]),
                str(item["identity"]),
                int(item["revision"]),
            ),
        )
    )
    decision_document = autonomous_loop_admission_decision_document(
        repo_root=fixture.repo_root
    )
    decision_document.update(
        {
            "decision_id": "admission.decision.full-rh.1",
            "case_ref": deep_thaw(case.to_reference()),
            "candidate_ref": deep_thaw(candidate.to_reference()),
            "review_refs": [
                deep_thaw(review.to_reference()) for review in ordered_reviews
            ],
        }
    )
    decision_output = autonomous_loop_run_support_session(
        fixture,
        canonical_snapshot=canonical,
        projections=projections,
        support_function="admission_decision",
        semantic_output_kind="research_admission_decision_outcome",
        session_id="session.admission.decision.full-rh.1",
        context_id="context.admission.decision.full-rh.1",
        exact_question=(
            "Render the exact autonomous Admission disposition from the Case and all reviews."
        ),
        input_references=decision_inputs,
        output_document=decision_document,
    )
    validated_decision_output = validate_research_admission_decision_outcome(
        deep_thaw(decision_output.value.document),
        repo_root=fixture.repo_root,
    )
    if not validated_decision_output.ok:
        raise AssertionError(validated_decision_output.failure)
    issued_decision = issue_admission_decision_from_verified_output(
        decision_output,
        candidate=candidate,
        case=case,
        reviews=ordered_reviews,
        candidate_a1_binding=open_a1,
        repo_root=repo_root,
    )
    if not issued_decision.ok or issued_decision.value is None:
        raise AssertionError(issued_decision.failure)
    decision = issued_decision.value
    try:
        fixture.store.resolve_candidate_a1_from_admission_decision(
            decision,
            open_a1,
            lease=fixture.lease,
            command_id=(
                f"admission.a1.resolve.unpersisted.{decision.digest_sha256}"
            ),
            actor="autonomous-admission-controller",
            **fixture.preconditions(),
        )
    except StaleCommandError:
        pass
    else:
        raise AssertionError(
            "Candidate A1 resolved before the Admission Decision was persisted"
        )
    fixture.store.persist_admission_decision(
        decision,
        decision_output,
        candidate,
        case,
        ordered_reviews,
        candidate_a1_binding=open_a1,
        lease=fixture.lease,
        command_id=f"admission.decision.persist.{decision.digest_sha256}",
        actor="autonomous-admission-controller",
        **fixture.preconditions(),
    )
    decision_output, _decision_close = (
        autonomous_loop_restart_and_close_persisted_admission_session(
        fixture,
        table="admission_decision",
        identity_column="decision_id",
        document_id=decision.document["decision_id"],
        session_id=decision_output.session_id,
        command_id=f"semantic.close.decision.{decision.digest_sha256}",
        )
    )
    resolved_a1 = None
    if resolve_a1:
        _resolution, resolved_a1 = autonomous_loop_resolve_candidate_a1(
            fixture,
            open_a1,
            decision=decision,
        )
    return AutonomousFullRhAdmissionFixture(
        fixture=fixture,
        canonical_snapshot=canonical,
        projections=projections,
        candidate=candidate,
        producer_output=producer_output,
        open_a1_binding=open_a1,
        case=case,
        case_output=case_output,
        reviews=ordered_reviews,
        review_outputs=tuple(review_outputs),
        decision=decision,
        decision_output=decision_output,
        resolved_a1_binding=resolved_a1,
        successor_bytes=successor_bytes,
    )


def autonomous_loop_issued_admission_fixture(
    test_case,
    *,
    repo_root: Path = _AUTONOMOUS_LOOP_REPO_ROOT,
):
    candidate, base_verified = autonomous_loop_issue_candidate_fixture(test_case)
    case, successor_bytes = autonomous_loop_admission_case_fixture(
        candidate, base_verified=base_verified, repo_root=repo_root
    )
    review, review_verified = autonomous_loop_issued_review_fixture(
        test_case,
        candidate,
        case,
        base_verified,
        repo_root=repo_root,
    )
    decision, _verified = autonomous_loop_issue_admission_decision_fixture(
        test_case,
        candidate,
        case,
        [review],
        base_verified,
        attempt_id=review_verified.attempt_id,
        repo_root=repo_root,
    )
    return candidate, case, review, decision, successor_bytes
