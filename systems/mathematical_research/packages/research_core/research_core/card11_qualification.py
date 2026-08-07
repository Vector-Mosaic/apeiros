"""Exact inactive Card-11 plan construction and disposable qualification.

This module composes existing source, Campaign, Evidence, Store, control, and
recovery owners.  It has no live-root selector and accepts only an already
authorized disposable plan and permit.  The cataloged operator tool supplies
the external approval and fresh-process inspection boundaries.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .campaign_compatibility import observe_card11_campaign
from .canonical_snapshot import load_legacy_campaign_snapshot
from .card11_activation import (
    CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
    CARD11_LIVE_ROOT_EFFECT,
    Card11ActivationCommandSource,
    Card11ActivationPermit,
    Card11ActivationPlan,
    Card11LiveActivationAuthorizationEnvelope,
    Card11QualificationAuthorizationEnvelope,
    stable_card11_principal_identity,
    stable_card11_principal_ref,
)
from .card11_lifecycle import (
    Card11ActivationReadbackBody,
    check_card11_capacity,
    classify_card11_bootstrap,
    compose_card11_activation_readback,
    create_card11_closeout_receipt,
    create_card11_live_authorization_reference,
    create_card11_started_receipt,
    exchange_card11_provisioning_grant,
    load_card11_live_preauthorization_reference,
    prepare_card11_control_paths,
    verify_card11_live_preauthorization_reference,
)
from .evidence_store import (
    BlobRecord,
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import deep_thaw
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import (
    PrincipalAttestation,
    TrustedLiveWorkspacePaths,
    WorkspacePaths,
    resolve_disposable_card11_workspace_paths,
    resolve_trusted_live_workspace_paths,
    verify_principal_attestation,
)
from .workspace_recovery import (
    RecoveryLifecycle,
    create_bound_backup,
    prepare_side_by_side_restore,
    verify_backup_set,
    verify_restored_workspace,
)
from .workspace_store import (
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    WorkspaceStore,
)


class Card11QualificationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _digest(value: Mapping[str, Any] | list[Any]) -> str:
    return _sha256(canonical_json_bytes(value))


def _utc_milliseconds(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _require_loaded(result: object, label: str) -> object:
    if not getattr(result, "ok", False) or getattr(result, "value", None) is None:
        failure = getattr(result, "failure", None)
        detail = (
            f"{getattr(failure, 'location', label)}: {getattr(failure, 'message', failure)}"
            if failure is not None
            else "unknown validation failure"
        )
        raise Card11QualificationError(
            "card11_source_invalid", f"{label} failed validation: {detail}"
        )
    return result.value


def _source_bytes(repo_root: Path, relative_path: str) -> bytes:
    path = (repo_root / Path(*relative_path.split("/"))).resolve(strict=True)
    try:
        path.relative_to(repo_root.resolve(strict=True))
    except ValueError as exc:
        raise Card11QualificationError(
            "card11_source_path_escaped", "Card11 source path escaped the repo root"
        ) from exc
    if path.is_symlink() or not path.is_file():
        raise Card11QualificationError(
            "card11_source_missing", "Card11 source is not a plain tracked file"
        )
    return path.read_bytes()


def _git_bytes(repo_root: Path, *arguments: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), *arguments],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if completed.returncode != 0:
        raise Card11QualificationError(
            "card11_git_verification_failed",
            "Card11 could not verify the exact pushed repository source",
        )
    return completed.stdout


def _executing_repo_root() -> Path:
    """Return the Git checkout that owns the executing Card-11 core module."""

    source = Path(__file__).resolve(strict=True)
    for candidate in source.parents:
        if (candidate / ".git").exists():
            return candidate.resolve(strict=True)
    raise Card11QualificationError(
        "card11_executing_checkout_unbound",
        "Card11 qualification code is not bound to a Git checkout",
    )


def _verify_executing_checkout(repo_root: Path) -> None:
    """Prevent attesting one repository while executing code from another."""

    executing_root = _executing_repo_root()
    try:
        same_checkout = os.path.samefile(repo_root, executing_root)
    except OSError as exc:
        raise Card11QualificationError(
            "card11_executing_checkout_unbound",
            "Card11 could not compare the selected and executing checkouts",
        ) from exc
    if not same_checkout:
        raise Card11QualificationError(
            "card11_executing_checkout_mismatch",
            "Card11 must attest the same checkout that supplies its executing code",
        )


def _verify_clean_worktree(repo_root: Path) -> None:
    """Refuse qualification effects unless every repository path is at HEAD."""

    status = _git_bytes(
        repo_root,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
    )
    if status.strip():
        raise Card11QualificationError(
            "card11_worktree_not_clean",
            "Card11 qualification requires a completely clean executing checkout",
        )


def _verify_exact_pushed_source(
    repo_root: Path,
    *,
    source_commit: str,
    relative_paths: tuple[str, ...],
) -> None:
    """Prove that the selected authority bytes belong to current origin/building."""

    _verify_executing_checkout(repo_root)
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise Card11QualificationError(
            "card11_source_commit_invalid",
            "Card11 source commit must be one exact lowercase Git object ID",
        )
    head = _git_bytes(repo_root, "rev-parse", "--verify", "HEAD^{commit}").decode(
        "ascii"
    ).strip()
    pushed = _git_bytes(
        repo_root,
        "rev-parse",
        "--verify",
        "origin/building^{commit}",
    ).decode("ascii").strip()
    if head != source_commit or pushed != source_commit:
        raise Card11QualificationError(
            "card11_source_not_current_pushed_building",
            "Card11 requires HEAD, origin/building, and source_commit to be identical",
        )
    for relative_path in relative_paths:
        current = _source_bytes(repo_root, relative_path)
        committed = _git_bytes(
            repo_root,
            "show",
            f"{source_commit}:{relative_path}",
        )
        if current != committed:
            raise Card11QualificationError(
                "card11_source_not_exact_git_blob",
                f"Card11 authority source differs from {source_commit}:{relative_path}",
            )


def _read_card11_snapshot_in_fresh_process(
    *,
    workspace_root: Path,
    project_id: str,
    canonical_authority: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Reopen one snapshot through a fixed isolated child-process program."""

    package_root = Path(__file__).resolve().parents[1]
    child = (
        "import json,sys; "
        "sys.path.insert(0,sys.argv[1]); "
        "from pathlib import Path; "
        "from research_core.card11_qualification import inspect_card11_snapshot; "
        "request=json.load(sys.stdin); "
        "result=inspect_card11_snapshot(workspace_root=Path(request['root']), "
        "project_id=request['project_id'], canonical_authority=request['authority']); "
        "json.dump(dict(result),sys.stdout,sort_keys=True,separators=(',',':'))"
    )
    request = {
        "root": str(workspace_root),
        "project_id": project_id,
        "authority": dict(canonical_authority),
    }
    completed = subprocess.run(
        [sys.executable, "-I", "-c", child, str(package_root)],
        input=json.dumps(request, sort_keys=True, separators=(",", ":")),
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
        env={**os.environ, "PYTHONSAFEPATH": "1"},
    )
    if completed.returncode != 0:
        raise Card11QualificationError(
            "card11_fresh_process_read_failed",
            "Card11 isolated fresh-process snapshot read failed",
        )
    try:
        return MappingProxyType(dict(loads_strict_json_object(completed.stdout)))
    except (TypeError, ValueError) as exc:
        raise Card11QualificationError(
            "card11_fresh_process_read_invalid",
            "Card11 isolated fresh-process snapshot returned invalid JSON",
        ) from exc


@dataclass(frozen=True, slots=True)
class _Card11BoundSource:
    root: Path
    snapshot: Any
    paths: TrustedLiveWorkspacePaths
    vector: Any
    authority_digest: str
    import_manifest: tuple[str, ...]
    import_manifest_digest: str


def _retention_policy() -> dict[str, Any]:
    return {
        "automatic_delete": False,
        "policy": "retain_complete_restore_tested_generation",
    }


def _capacity_policy() -> dict[str, int]:
    return {
        "maximum_root_bytes": 512 * 1024 * 1024,
        "minimum_free_bytes": 512 * 1024 * 1024,
        "worst_case_staging_backup_bytes": 512 * 1024 * 1024,
    }


def _bind_card11_source_at_paths(
    *,
    repo_root: Path | str,
    source_commit: str,
    paths: TrustedLiveWorkspacePaths,
    principal_attestation: PrincipalAttestation,
) -> _Card11BoundSource:
    root = Path(repo_root).resolve(strict=True)
    verify_principal_attestation(principal_attestation)
    _verify_clean_worktree(root)
    snapshot = _require_loaded(
        load_legacy_campaign_snapshot(root, source_commit=source_commit),
        "live Campaign snapshot",
    )
    for candidate in (paths.workspace.root, paths.control.root):
        try:
            candidate.resolve(strict=False).relative_to(root)
        except ValueError:
            continue
        raise Card11QualificationError(
            "card11_workspace_root_inside_repo",
            "Card11 workspace and control paths must remain outside the repository",
        )
    vector = snapshot.authority_vector
    _verify_exact_pushed_source(
        root,
        source_commit=source_commit,
        relative_paths=(
            vector.canonical_state_path,
            str(vector.campaign_path),
            str(vector.protocol_path),
        ),
    )
    campaign_raw = _source_bytes(root, vector.campaign_path)
    protocol_raw = _source_bytes(root, vector.protocol_path)
    canonical_raw = snapshot.canonical_snapshot.authorized_path.read_bytes()
    if (
        _sha256(campaign_raw) != snapshot.campaign_sha256
        or _sha256(protocol_raw) != snapshot.protocol_sha256
        or _sha256(canonical_raw) != snapshot.canonical_snapshot.raw_sha256
    ):
        raise Card11QualificationError(
            "card11_source_drift", "Card11 source bytes changed after validation"
        )
    import_manifest = (str(vector.campaign_path),)
    return _Card11BoundSource(
        root=root,
        snapshot=snapshot,
        paths=paths,
        vector=vector,
        authority_digest=_digest(vector.to_mapping()),
        import_manifest=import_manifest,
        import_manifest_digest=_digest(list(import_manifest)),
    )


def _resolve_card11_bound_source(
    *,
    repo_root: Path | str,
    source_commit: str,
    disposable_base: Path | str,
    principal_attestation: PrincipalAttestation,
) -> _Card11BoundSource:
    """Resolve the sole exact source, principal, and disposable-path mechanism."""

    root = Path(repo_root).resolve(strict=True)
    disposable_root = Path(disposable_base).resolve(strict=True)
    try:
        disposable_root.relative_to(root)
    except ValueError:
        pass
    else:
        raise Card11QualificationError(
            "card11_disposable_root_inside_repo",
            "Card11 disposable qualification paths must remain outside the repository",
        )
    paths = resolve_disposable_card11_workspace_paths(disposable_base)
    return _bind_card11_source_at_paths(
        repo_root=root,
        source_commit=source_commit,
        paths=paths,
        principal_attestation=principal_attestation,
    )


def build_card11_qualification_authorization_envelope(
    *,
    repo_root: Path | str,
    source_commit: str,
    disposable_base: Path | str,
    principal_attestation: PrincipalAttestation,
    authorization_id: str | None = None,
    validity_minutes: int = 120,
) -> tuple[
    Card11QualificationAuthorizationEnvelope,
    TrustedLiveWorkspacePaths,
    Mapping[str, Any],
]:
    """Build one finite, non-executable C11-G authority envelope for approval."""

    if validity_minutes < 5 or validity_minutes > 120:
        raise ValueError("Card11 preauthorization validity must be between 5 and 120 minutes")
    bound = _resolve_card11_bound_source(
        repo_root=repo_root,
        source_commit=source_commit,
        disposable_base=disposable_base,
        principal_attestation=principal_attestation,
    )
    snapshot = bound.snapshot
    paths = bound.paths
    vector = bound.vector
    created = datetime.now(timezone.utc)
    expires = created + timedelta(minutes=validity_minutes)
    principal_identity = stable_card11_principal_identity(principal_attestation)
    principal_ref = stable_card11_principal_ref(principal_identity)
    envelope_document = {
        "schema_version": "mathematical_research.card11_qualification_authorization_envelope.v1",
        "authorization_id": authorization_id
        or f"card11-preauthorization-{uuid.uuid4().hex}",
        "gate": "c11_g_inactive_disposable_qualification",
        "purpose": "disposable_qualification",
        "approval_mode": "planned_upfront_once",
        "project_id": snapshot.canonical_snapshot.state["project"]["id"],
        "source_bindings": {
            "source_commit": source_commit,
            "campaign_path": str(vector.campaign_path),
            "campaign_sha256": snapshot.campaign_sha256,
            "campaign_schema_version": 4,
            "campaign_status": snapshot.control["campaign_status"],
            "protocol_path": str(vector.protocol_path),
            "protocol_sha256": snapshot.protocol_sha256,
            "canonical_state_sha256": snapshot.canonical_snapshot.raw_sha256,
            "canonical_authority_digest": bound.authority_digest,
            "canonical_project_ref": snapshot.canonical_snapshot.state["project"]["id"],
            "import_manifest": list(bound.import_manifest),
            "import_manifest_digest": bound.import_manifest_digest,
            "source_update_policy": "exact_current_pushed_commit_only",
        },
        "principal_identity": principal_identity,
        "principal_ref": principal_ref,
        "path_scope": {
            "resource_scope": "one_caller_owned_disposable_base",
            "host_identity": principal_attestation.host_name,
            "disposable_base_path": str(paths.known_folder_base),
            "trusted_base_identity": paths.known_folder_base_identity,
            "relative_parent_suffix": paths.parent_relative_suffix,
            "relative_root_suffix": paths.root_relative_suffix,
            "direct_parent_identity": paths.direct_parent_identity,
            "direct_parent_expected_absent": paths.direct_parent_identity is None,
            "root_expected_absent": paths.root_observed_absent,
        },
        "allowed_effect": {
            "operator_commands": ["qualify"],
            "store_commands": ["activate_campaign_observer"],
            "operation_scope": "one_disposable_generation",
            "maximum_child_operations": 1,
            "maximum_retry_count": 0,
            "network_access": "loopback_approval_broker_only",
        },
        "retention_policy": _retention_policy(),
        "capacity_policy": _capacity_policy(),
        "child_contract": {
            "activation_plan_schema_version": "mathematical_research.card11_activation_plan.v1",
            "review_packet_schema_version": "mathematical_research.card11_pre_activation_packet.v1",
            "leaf_subject_schema_version": 1,
            "leaf_subject_kind": "card11_disposable_qualification_packet",
            "strict_descendant_required": True,
            "one_use_capability_required": True,
            "fresh_owner_revocation_check_required": True,
        },
        "interruption_policy": {
            "on_expiry": "deny_child_issue_or_consume",
            "on_revocation": "deny_child_issue_or_consume",
            "on_source_or_identity_drift": "stop_before_child_issue",
            "on_integrity_failure": "stop_before_effect",
        },
        "closeout_conditions": [
            "one_disposable_generation_completed",
            "writer_epoch_one_quiesced",
            "bound_backup_verified",
            "side_by_side_restore_verified_read_only",
            "two_fresh_process_snapshots_agree",
            "all_external_and_mathematical_effects_none",
        ],
        "created_at": _utc_milliseconds(created),
        "expires_at": _utc_milliseconds(expires),
        "authorization_revision": 1,
        "revocation_epoch": 0,
        "live_activation_authorized": False,
        "c11_h_authorized": False,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
        "safe_default": "no_child_on_missing_rejected_expired_revoked_or_mismatched_parent",
    }
    envelope = Card11QualificationAuthorizationEnvelope.from_document(
        envelope_document
    )
    preview = MappingProxyType(
        {
            "schema_version": "mathematical_research.card11_qualification_authorization_preview.v1",
            "authorization_envelope": MappingProxyType(deep_thaw(envelope.document)),
            "envelope_sha256": envelope.digest_sha256,
            "mathematical_effect": "none",
        }
    )
    return envelope, paths, preview


def build_card11_disposable_plan(
    *,
    repo_root: Path | str,
    source_commit: str,
    disposable_base: Path | str,
    principal_attestation: PrincipalAttestation,
    operation_id: str | None = None,
    validity_minutes: int = 30,
    execution_role: str = "human_boundary_dry_run",
) -> tuple[Card11ActivationPlan, TrustedLiveWorkspacePaths, Mapping[str, Any]]:
    """Build one no-action preview and its exact disposable activation plan."""

    if execution_role not in {"software_replica", "human_boundary_dry_run"}:
        raise ValueError("Card11 execution role is unsupported")
    if validity_minutes < 5 or validity_minutes > 120:
        raise ValueError("Card11 plan validity must be between 5 and 120 minutes")
    bound = _resolve_card11_bound_source(
        repo_root=repo_root,
        source_commit=source_commit,
        disposable_base=disposable_base,
        principal_attestation=principal_attestation,
    )
    root = bound.root
    snapshot = bound.snapshot
    paths = bound.paths
    vector = bound.vector
    authority_digest = bound.authority_digest
    import_manifest = list(bound.import_manifest)
    import_manifest_digest = bound.import_manifest_digest
    operation = operation_id or f"card11-qualification-{uuid.uuid4().hex}"
    created = datetime.now(timezone.utc)
    expires = created + timedelta(minutes=validity_minutes)
    retention_policy = _retention_policy()
    capacity_policy = _capacity_policy()
    custody_and_exposure = (
        {
            "status": "local_human_disposable_only",
            "finding": "no restricted corpus, provider, or public exposure",
        }
        if execution_role == "human_boundary_dry_run"
        else {
            "status": "software_replica_disposable_only",
            "finding": (
                "test-attested software evidence cannot satisfy the separate "
                "local-human boundary"
            ),
        }
    )
    process_findings = {
        "protocol_validity": {
            "status": "source_digest_bound_only",
            "finding": "qualification imports no mathematical validity conclusion",
        },
        "custody_and_exposure": custody_and_exposure,
        "historical_regression": {
            "status": "pending_c11_g_closeout",
            "finding": "parent preservation suites must pass before qualification closeout",
        },
        "blinded_capability": {
            "status": "not_applicable",
            "finding": "Card 13 blinded capability is outside this disposable qualification",
        },
        "matched_arm_interpretation": {
            "status": "not_applicable",
            "finding": "no discovery-fitness arm is selected or interpreted",
        },
        "hard_safety": {
            "status": "pre_effect_gates_enforced",
            "finding": "live root, provider, public, canonical, and mathematical effects are denied",
        },
        "live_bootstrap_utility": {
            "status": "pending_disposable_observation",
            "finding": "this action gathers disposable evidence and authorizes no live bootstrap",
        },
        "unresolved_objection": {
            "status": "qualification_not_yet_complete",
            "finding": "three replicas, independent review, and real-human dry run remain required",
        },
    }
    process_configuration_hash = _digest(
        {
            "schema_version": "mathematical_research.card11_process_findings.v1",
            "findings": process_findings,
        }
    )
    review_packet = {
        "schema_version": "mathematical_research.card11_pre_activation_packet.v1",
        "gate": "c11_g_inactive_disposable_qualification",
        "purpose": "disposable_qualification",
        "execution_role": execution_role,
        "requested_action": {
            "operator_command": (
                "qualify"
                if execution_role == "human_boundary_dry_run"
                else "internal_package_harness"
            ),
            "store_command": "activate_campaign_observer",
            "scope": "one_disposable_generation",
            "retry_count": 0,
        },
        "operation_id": operation,
        "project_id": snapshot.canonical_snapshot.state["project"]["id"],
        "source_commit": source_commit,
        "campaign_path": vector.campaign_path,
        "campaign_sha256": snapshot.campaign_sha256,
        "protocol_path": vector.protocol_path,
        "protocol_sha256": snapshot.protocol_sha256,
        "canonical_state_sha256": snapshot.canonical_snapshot.raw_sha256,
        "canonical_authority_digest": authority_digest,
        "principal_attestation_digest": principal_attestation.sha256,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_identity": paths.direct_parent_identity,
        "direct_parent_expected_absent": paths.direct_parent_identity is None,
        "root_expected_absent": paths.root_observed_absent,
        "import_manifest": import_manifest,
        "import_manifest_digest": import_manifest_digest,
        "coordinator_and_writer_epochs": {
            "current_coordinator": "campaign_v4_idle",
            "proposed_coordinator": "campaign_v4_idle",
            "current_writer_epoch": None,
            "proposed_writer_epoch": 1,
            "terminal_workspace_lifecycle": "quiesced",
            "mission_authority": None,
        },
        "owned_resources_cost_and_retention": {
            "resource_scope": "caller_owned_disposable_base_only",
            "provider_cost": "none",
            "retention_policy": retention_policy,
            "capacity_policy": capacity_policy,
        },
        "verification_and_independent_review": {
            "exact_source_precheck": "required_before_prompt",
            "focused_and_parent_preservation": "pending_c11_g_closeout",
            "three_fresh_replicas": "pending_c11_g_closeout",
            "independent_adversarial_review": "pending_c11_g_closeout",
            "real_local_human_dry_run": (
                "this_requested_action"
                if execution_role == "human_boundary_dry_run"
                else "separate_required_not_satisfied"
            ),
        },
        "backup_restore_and_failback": {
            "bound_backup": "required_during_action",
            "side_by_side_restore": "required_during_action",
            "fresh_process_reopens": 2,
            "restore_selection": "forbidden",
            "mission_auto_resume": "forbidden",
            "failback": "not_applicable_disposable_generation",
        },
        "unresolved_risks": [
            "finite software qualification cannot establish mathematical truth",
            "qualification remains incomplete until all C11-G evidence is reviewed",
            "retained disposable and backup bytes require later human-authorized disposition",
        ],
        "non_goals": [
            "no live workspace activation",
            "no Campaign-to-Mission cutover",
            "no provider dispatch or public effect",
            "no Admission decision or canonical mathematical mutation",
            "no claim that B0, B1, the Stieltjes bridge, or RH is proved",
        ],
        "process_configuration": {
            "sha256": process_configuration_hash,
            "scalar_rollup": None,
            "findings": process_findings,
        },
        "live_activation_authorized": False,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
        "safe_default": "no_action_on_missing_rejected_expired_or_mismatched_approval",
    }
    approval_packet_digest = _digest(review_packet)
    plan_document = {
        "schema_version": "mathematical_research.card11_activation_plan.v1",
        "operation_id": operation,
        "project_id": review_packet["project_id"],
        "purpose": "disposable_qualification",
        "execution_role": execution_role,
        "actor": principal_attestation.principal_name,
        "actor_role": (
            "local_human_operator"
            if execution_role == "human_boundary_dry_run"
            else "software_replica_attestor"
        ),
        "approved_command": "activate_campaign_observer",
        "host_identity": principal_attestation.host_name,
        "principal_id": principal_attestation.principal_sid,
        "principal_attestation_digest": principal_attestation.sha256,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_identity": paths.direct_parent_identity,
        "direct_parent_expected_absent": paths.direct_parent_identity is None,
        "root_expected_absent": paths.root_observed_absent,
        "source_commit": source_commit,
        "campaign_path": vector.campaign_path,
        "campaign_sha256": snapshot.campaign_sha256,
        "campaign_schema_version": 4,
        "campaign_status": snapshot.control["campaign_status"],
        "protocol_path": vector.protocol_path,
        "protocol_sha256": snapshot.protocol_sha256,
        "canonical_state_sha256": snapshot.canonical_snapshot.raw_sha256,
        "canonical_authority_digest": authority_digest,
        "canonical_project_ref": review_packet["project_id"],
        "import_manifest": import_manifest,
        "import_manifest_digest": import_manifest_digest,
        "retention_policy": retention_policy,
        "capacity_policy": capacity_policy,
        "review_packet": review_packet,
        "approval_packet_digest": approval_packet_digest,
        "created_at": _utc_milliseconds(created),
        "expires_at": _utc_milliseconds(expires),
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    plan = Card11ActivationPlan.from_document(plan_document)
    return plan, paths, MappingProxyType(
        {
            "schema_version": "mathematical_research.card11_review_envelope.v1",
            "review_packet": MappingProxyType(review_packet),
            "packet_sha256": approval_packet_digest,
            "plan_sha256": plan.digest_sha256,
        }
    )


def build_card11_live_plan(
    *,
    repo_root: Path | str,
    source_commit: str,
    principal_attestation: PrincipalAttestation,
    operation_id: str,
    validity_minutes: int = 30,
) -> tuple[Card11ActivationPlan, TrustedLiveWorkspacePaths, Mapping[str, Any]]:
    """Build one exact C11-H plan at the deterministic trusted live path."""

    if validity_minutes < 5 or validity_minutes > 120:
        raise ValueError("Card11 live plan validity must be between 5 and 120 minutes")
    paths = resolve_trusted_live_workspace_paths()
    bound = _bind_card11_source_at_paths(
        repo_root=repo_root,
        source_commit=source_commit,
        paths=paths,
        principal_attestation=principal_attestation,
    )
    snapshot = bound.snapshot
    vector = bound.vector
    created = datetime.now(timezone.utc)
    expires = created + timedelta(minutes=validity_minutes)
    retention_policy = _retention_policy()
    capacity_policy = _capacity_policy()
    process_findings = {
        "protocol_validity": {
            "status": "source_digest_bound_only",
            "finding": "activation imports no mathematical validity conclusion",
        },
        "custody_and_exposure": {
            "status": "local_default_workspace_only",
            "finding": "no restricted corpus, provider, or public exposure",
        },
        "historical_regression": {
            "status": "c11_g_evidence_required",
            "finding": "C11-G evidence is prerequisite evidence, not C11-H authority",
        },
        "blinded_capability": {
            "status": "not_applicable",
            "finding": "Card 13 remains outside this activation",
        },
        "matched_arm_interpretation": {
            "status": "not_applicable",
            "finding": "no discovery-fitness arm is selected or interpreted",
        },
        "hard_safety": {
            "status": "live_root_only",
            "finding": "provider, public, canonical, coordination, and mathematical effects are denied",
        },
        "live_bootstrap_utility": {
            "status": "one_default_root_authorized",
            "finding": "one default RH pre-cutover observer root may be created and quiesced",
        },
        "unresolved_objection": {
            "status": "operator_readback_required",
            "finding": "successful closeout does not authorize Card 12 or continued work",
        },
    }
    process_configuration_hash = _digest(
        {
            "schema_version": "mathematical_research.card11_live_process_findings.v1",
            "findings": process_findings,
        }
    )
    stable_principal_identity = stable_card11_principal_identity(
        principal_attestation
    )
    stable_principal_ref = stable_card11_principal_ref(
        stable_principal_identity
    )
    review_packet = {
        "schema_version": "mathematical_research.card11_live_pre_activation_packet.v1",
        "gate": "c11_h_task_explicit_live_activation",
        "purpose": "live_activation",
        "execution_role": "live_activation",
        "requested_action": {
            "operator_command": "activate",
            "store_command": "activate_campaign_observer",
            "scope": "one_live_generation",
            "retry_count": 0,
        },
        "operation_id": operation_id,
        "project_id": snapshot.canonical_snapshot.state["project"]["id"],
        "source_commit": source_commit,
        "campaign_path": vector.campaign_path,
        "campaign_sha256": snapshot.campaign_sha256,
        "protocol_path": vector.protocol_path,
        "protocol_sha256": snapshot.protocol_sha256,
        "canonical_state_sha256": snapshot.canonical_snapshot.raw_sha256,
        "canonical_authority_digest": bound.authority_digest,
        "principal_attestation_digest": principal_attestation.sha256,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_identity": paths.direct_parent_identity,
        "direct_parent_expected_absent": paths.direct_parent_identity is None,
        "root_expected_absent": paths.root_observed_absent,
        "import_manifest": list(bound.import_manifest),
        "import_manifest_digest": bound.import_manifest_digest,
        "coordinator_and_writer_epochs": {
            "current_coordinator": "campaign_v4_idle",
            "proposed_coordinator": "campaign_v4_idle",
            "current_writer_epoch": None,
            "proposed_writer_epoch": 1,
            "terminal_workspace_lifecycle": "quiesced",
            "mission_authority": None,
        },
        "owned_resources_cost_and_retention": {
            "resource_scope": "one_fixed_default_rh_live_root",
            "provider_cost": "none",
            "retention_policy": retention_policy,
            "capacity_policy": capacity_policy,
        },
        "verification_and_independent_review": {
            "exact_source_precheck": "required_before_authorization",
            "c11_g_qualification_evidence": "required_as_prerequisite_evidence",
            "fresh_default_root_resolution": "required_before_effect",
            "post_closeout_source_recapture": "required",
            "operator_readback": "required_before_card12",
        },
        "backup_restore_and_failback": {
            "bound_backup": "required_during_action",
            "side_by_side_restore": "required_during_action",
            "fresh_process_reopens": 2,
            "restore_selection": "forbidden",
            "mission_auto_resume": "forbidden",
            "failback": "separately_authorized_later_only",
        },
        "unresolved_risks": [
            "live activation changes local workspace availability but proves no mathematics",
            "failure retains a blocked root and requires a fresh disposition decision",
            "Card 12 and later remain separately unauthorized",
        ],
        "non_goals": [
            "no Campaign-to-Mission cutover",
            "no provider dispatch or public effect",
            "no restored-root selection or automatic retry",
            "no Admission decision or canonical mathematical mutation",
            "no claim that B0, B1, the Stieltjes bridge, or RH is proved",
        ],
        "process_configuration": {
            "sha256": process_configuration_hash,
            "scalar_rollup": None,
            "findings": process_findings,
        },
        "live_activation_authorized": True,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
        "safe_default": "no_live_effect_on_missing_rejected_expired_revoked_mismatched_or_interrupted_authority",
    }
    approval_packet_digest = _digest(review_packet)
    plan_document = {
        "schema_version": "mathematical_research.card11_activation_plan.v1",
        "operation_id": operation_id,
        "project_id": review_packet["project_id"],
        "purpose": "live_activation",
        "execution_role": "live_activation",
        "actor": principal_attestation.principal_name,
        "actor_role": "task_explicit_agent_operator",
        "approved_command": "activate_campaign_observer",
        "host_identity": principal_attestation.host_name,
        "principal_id": principal_attestation.principal_sid,
        "principal_attestation_digest": principal_attestation.sha256,
        "stable_principal_identity": stable_principal_identity,
        "stable_principal_ref": stable_principal_ref,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_identity": paths.direct_parent_identity,
        "direct_parent_expected_absent": paths.direct_parent_identity is None,
        "root_expected_absent": paths.root_observed_absent,
        "source_commit": source_commit,
        "campaign_path": vector.campaign_path,
        "campaign_sha256": snapshot.campaign_sha256,
        "campaign_schema_version": 4,
        "campaign_status": snapshot.control["campaign_status"],
        "protocol_path": vector.protocol_path,
        "protocol_sha256": snapshot.protocol_sha256,
        "canonical_state_sha256": snapshot.canonical_snapshot.raw_sha256,
        "canonical_authority_digest": bound.authority_digest,
        "canonical_project_ref": review_packet["project_id"],
        "import_manifest": list(bound.import_manifest),
        "import_manifest_digest": bound.import_manifest_digest,
        "retention_policy": retention_policy,
        "capacity_policy": capacity_policy,
        "review_packet": review_packet,
        "approval_packet_digest": approval_packet_digest,
        "created_at": _utc_milliseconds(created),
        "expires_at": _utc_milliseconds(expires),
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    plan = Card11ActivationPlan.from_document(plan_document)
    return plan, paths, MappingProxyType(
        {
            "schema_version": "mathematical_research.card11_live_review_envelope.v1",
            "review_packet": MappingProxyType(review_packet),
            "packet_sha256": approval_packet_digest,
            "plan_sha256": plan.digest_sha256,
        }
    )


def build_card11_live_authorization_envelope(
    *,
    repo_root: Path | str,
    source_commit: str,
    principal_attestation: PrincipalAttestation,
    operation_id: str | None = None,
    validity_minutes: int = 30,
) -> tuple[
    Card11LiveActivationAuthorizationEnvelope,
    Card11ActivationPlan,
    TrustedLiveWorkspacePaths,
    Mapping[str, Any],
]:
    """Freeze one exact plan-bound C11-H parent for front-loaded approval."""

    operation = operation_id or f"card11-live-{uuid.uuid4().hex}"
    plan, paths, _plan_preview = build_card11_live_plan(
        repo_root=repo_root,
        source_commit=source_commit,
        principal_attestation=principal_attestation,
        operation_id=operation,
        validity_minutes=validity_minutes,
    )
    child = plan.document
    principal_identity = stable_card11_principal_identity(principal_attestation)
    document = {
        "schema_version": "mathematical_research.card11_live_activation_authorization_envelope.v1",
        "authorization_id": f"card11-live-authorization-{uuid.uuid4().hex}",
        "gate": "c11_h_task_explicit_live_activation",
        "purpose": "live_activation",
        "approval_mode": "task_explicit_front_loaded_once",
        "operation_id": operation,
        "project_id": child["project_id"],
        "exact_plan_sha256": plan.digest_sha256,
        "exact_review_packet_sha256": child["approval_packet_digest"],
        "source_bindings": {
            "source_commit": child["source_commit"],
            "campaign_path": child["campaign_path"],
            "campaign_sha256": child["campaign_sha256"],
            "campaign_schema_version": child["campaign_schema_version"],
            "campaign_status": child["campaign_status"],
            "protocol_path": child["protocol_path"],
            "protocol_sha256": child["protocol_sha256"],
            "canonical_state_sha256": child["canonical_state_sha256"],
            "canonical_authority_digest": child["canonical_authority_digest"],
            "canonical_project_ref": child["canonical_project_ref"],
            "import_manifest": child["import_manifest"],
            "import_manifest_digest": child["import_manifest_digest"],
            "source_update_policy": "exact_current_pushed_commit_only",
        },
        "principal_identity": principal_identity,
        "principal_ref": stable_card11_principal_ref(principal_identity),
        "path_scope": {
            "resource_scope": "one_fixed_default_rh_live_root",
            "host_identity": child["host_identity"],
            "trusted_base_identity": child["trusted_base_identity"],
            "relative_parent_suffix": child["relative_parent_suffix"],
            "relative_root_suffix": child["relative_root_suffix"],
            "direct_parent_identity": child["direct_parent_identity"],
            "direct_parent_expected_absent": child[
                "direct_parent_expected_absent"
            ],
            "root_expected_absent": child["root_expected_absent"],
        },
        "allowed_effect": {
            "operator_commands": ["activate"],
            "store_commands": ["activate_campaign_observer"],
            "operation_scope": "one_live_generation",
            "maximum_child_operations": 1,
            "maximum_retry_count": 0,
            "network_access": "loopback_approval_broker_only",
        },
        "retention_policy": child["retention_policy"],
        "capacity_policy": child["capacity_policy"],
        "child_contract": {
            "activation_plan_schema_version": "mathematical_research.card11_activation_plan.v1",
            "review_packet_schema_version": "mathematical_research.card11_live_pre_activation_packet.v1",
            "leaf_subject_schema_version": 2,
            "leaf_subject_kind": "card11_live_activation_packet",
            "strict_descendant_required": True,
            "one_use_capability_required": True,
            "fresh_owner_revocation_check_required": True,
        },
        "interruption_policy": {
            "on_expiry": "deny_child_issue_or_consume",
            "on_revocation": "deny_child_issue_or_consume",
            "on_source_or_identity_drift": "stop_before_child_issue",
            "on_integrity_failure": "stop_before_effect_and_retain_incomplete_state",
        },
        "closeout_conditions": [
            "one_default_live_generation_completed",
            "writer_epoch_one_quiesced",
            "bound_backup_verified",
            "side_by_side_restore_verified_read_only",
            "two_fresh_process_snapshots_agree",
            "authorization_reference_retained",
            "all_nonlocal_and_mathematical_effects_none",
        ],
        "created_at": child["created_at"],
        "expires_at": child["expires_at"],
        "authorization_revision": 1,
        "revocation_epoch": 0,
        "live_activation_authorized": True,
        "c11_h_authorized": True,
        "c12_plus_authorized": False,
        "local_workspace_effect": CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
        "safe_default": "no_live_effect_on_missing_rejected_expired_revoked_mismatched_or_interrupted_authority",
    }
    parent = Card11LiveActivationAuthorizationEnvelope.from_document(document)
    preview = MappingProxyType(
        {
            "schema_version": "mathematical_research.card11_live_authorization_preview.v1",
            "authorization_envelope": MappingProxyType(deep_thaw(parent.document)),
            "envelope_sha256": parent.digest_sha256,
            "activation_plan": MappingProxyType(deep_thaw(plan.document)),
            "plan_sha256": plan.digest_sha256,
            "local_workspace_effect": MappingProxyType(
                dict(CARD11_LIVE_LOCAL_WORKSPACE_EFFECT)
            ),
            "mathematical_effect": "none",
        }
    )
    return parent, plan, paths, preview


def _administrative_source(
    *,
    store: WorkspaceStore,
    plan: Card11ActivationPlan,
    capability: object,
    repo_root: Path,
) -> tuple[
    Card11ActivationCommandSource,
    tuple[AuxiliaryWrite, ...],
    tuple[EvidenceHeadAdvance, ...],
]:
    snapshot = _require_loaded(
        load_legacy_campaign_snapshot(repo_root, source_commit=plan.document["source_commit"]),
        "Card11 Campaign source",
    )
    campaign_raw = _source_bytes(repo_root, snapshot.authority_vector.campaign_path)
    cas = EvidenceCAS(store.paths)
    installed = cas.ingest_bytes(
        campaign_raw,
        original_name="campaign-v4.json",
        media_type="application/json",
        encoding="utf-8",
    )
    blob: BlobRecord = replace(
        installed.record,
        availability_state="verified_available",
    )
    operation_id = str(plan.document["operation_id"])
    evidence = EvidenceItemRevision(
        evidence_id=f"evidence.card11.campaign.{operation_id}",
        revision=1,
        subtype="administrative_import",
        subject={
            "operation_id": operation_id,
            "source_kind": "campaign_v4",
        },
        exact_scope="exact pushed idle Campaign-v4 source slot",
        rigor="administrative_exact_bytes",
        limitations=("compatibility observation only",),
        non_inferences=(
            "does not create a Mission, Branch, Strategy, Candidate, or proof claim",
            "does not establish either Hankel ladder or RH",
        ),
        security_classification="internal_nonsecret",
        retention="retain_with_card11_generation",
        blob_roles=(("primary", blob.sha256),),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(canonical_json_bytes(evidence.to_payload()))
    provenance = {
        "provenance_id": f"provenance.card11.{operation_id}",
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "origin_json": {
            "source": "tracked_campaign_slot",
            "source_commit": plan.document["source_commit"],
        },
        "activity_json": {"kind": "exact_byte_import"},
        "agent_json": {"id": plan.document["actor"]},
        "tool_json": {"id": "rh_workspace_card11"},
        "input_json": {"digest": blob.sha256},
        "transformation_json": {"kind": "none"},
        "custody_json": {"state": "sealed"},
    }
    independence = {
        "disclosure_id": f"independence.card11.{operation_id}",
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        "model_json": {"model": None},
        "exposure_json": {"context": "canonical_source_only"},
        "method_json": {"method": "administrative_import"},
        "sources_json": [snapshot.authority_vector.campaign_path],
        "implementation_json": {"shared": True},
        "environment_json": {"kind": plan.document["purpose"]},
        "correlation_json": {"known": ["same_canonical_source"]},
    }
    provenance_contract = {
        "provenance_id": provenance["provenance_id"],
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        **{
            key.removesuffix("_json"): value
            for key, value in provenance.items()
            if key.endswith("_json")
        },
    }
    independence_contract = {
        "disclosure_id": independence["disclosure_id"],
        "evidence_id": evidence.evidence_id,
        "evidence_revision": evidence.revision,
        **{
            key.removesuffix("_json"): value
            for key, value in independence.items()
            if key.endswith("_json")
        },
    }
    members = (
        ClosureMember(
            "evidence",
            evidence.evidence_id,
            evidence.revision,
            evidence_digest,
            references=(
                ClosureReference("blob", "blob", blob.sha256),
                ClosureReference(
                    "provenance",
                    "provenance",
                    str(provenance["provenance_id"]),
                    1,
                ),
                ClosureReference(
                    "independence_disclosure",
                    "independence_disclosure",
                    str(independence["disclosure_id"]),
                    1,
                ),
                ClosureReference(
                    "dependency",
                    "dependency",
                    f"dependency.card11.{operation_id}",
                    1,
                ),
            ),
        ),
        ClosureMember(
            "provenance",
            str(provenance["provenance_id"]),
            1,
            _sha256(canonical_json_bytes(provenance_contract)),
        ),
        ClosureMember(
            "independence_disclosure",
            str(independence["disclosure_id"]),
            1,
            _sha256(canonical_json_bytes(independence_contract)),
        ),
        ClosureMember(
            "dependency",
            f"dependency.card11.{operation_id}",
            1,
            _sha256(
                canonical_json_bytes(
                    {
                        "dependency_id": f"dependency.card11.{operation_id}",
                        "scope": "exact pushed Campaign-v4 source",
                        "canonical_effect": "none",
                    }
                )
            ),
        ),
        ClosureMember("blob", blob.sha256, None, blob.sha256),
    )
    closure = build_closure_manifest(
        closure_id=f"closure.card11.campaign.{operation_id}",
        root=ClosureReference(
            "evidence", "evidence", evidence.evidence_id, evidence.revision
        ),
        members=members,
        blobs={blob.sha256: blob},
        cas=cas,
        canonical_pre_state=snapshot.authority_vector.to_mapping(),
    )
    observed = observe_card11_campaign(
        snapshot,
        pushed_commit=str(plan.document["source_commit"]),
        source_blob_sha256=blob.sha256,
        administrative_evidence_ref=f"{evidence.evidence_id}@{evidence.revision}",
        administrative_closure_ref=closure.closure_id,
        administrative_closure_sha256=closure.manifest_sha256,
    )
    observation = _require_loaded(observed, "Card11 Campaign observation")
    source = Card11ActivationCommandSource(
        operation_id=operation_id,
        activation_plan_digest=plan.digest_sha256,
        observation=observation,
        closure=closure,
        evidence=evidence,
        blob=blob,
        provenance=provenance,
        independence=independence,
        import_manifest_digest=str(plan.document["import_manifest_digest"]),
        capability=capability,
    )
    binding = observation.card11_binding
    rows = (
        AuxiliaryWrite(
            AuxiliaryTable.BLOB,
            {
                "sha256": blob.sha256,
                "byte_length": blob.length,
                "media_type": blob.media_type,
                "encoding": blob.encoding,
                "integrity_state": "verified",
                "availability_state": "verified_available",
                "logical_cas_path": blob.logical_path,
                "first_verified_at": blob.first_verified_at,
                "last_verified_at": blob.last_verified_at,
                "quarantine_state": "clear",
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.EVIDENCE_ITEM_REVISION,
            {
                "evidence_id": evidence.evidence_id,
                "revision": evidence.revision,
                "subtype": evidence.subtype,
                "subject_json": deep_thaw(evidence.subject),
                "exact_scope_json": {"scope": evidence.exact_scope},
                "rigor": evidence.rigor,
                "limitations_json": list(evidence.limitations),
                "non_inferences_json": list(evidence.non_inferences),
                "security_json": {
                    "classification": evidence.security_classification
                },
                "retention_json": {"policy": evidence.retention},
                "availability_state": "verified_available",
                "payload_digest": evidence_digest,
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.EVIDENCE_BLOB,
            {
                "evidence_id": evidence.evidence_id,
                "evidence_revision": evidence.revision,
                "ordinal": 0,
                "role": "primary",
                "blob_sha256": blob.sha256,
            },
        ),
        AuxiliaryWrite(AuxiliaryTable.PROVENANCE_EVENT, provenance),
        AuxiliaryWrite(AuxiliaryTable.INDEPENDENCE_DISCLOSURE, independence),
        AuxiliaryWrite(
            AuxiliaryTable.CLOSURE_MANIFEST,
            {
                "closure_id": closure.closure_id,
                "root_kind": closure.root.target_kind,
                "root_digest": closure.manifest_sha256,
                "members_json": [member.to_payload() for member in closure.members],
                "contract_json": closure.to_payload(),
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.CARD11_ACTIVATION_BINDING,
            {
                "operation_id": operation_id,
                "activation_plan_digest": plan.digest_sha256,
                "observation_digest": observation.digest_sha256,
                "closure_id": closure.closure_id,
                "closure_digest": closure.manifest_sha256,
                "import_manifest_digest": plan.document["import_manifest_digest"],
                "source_blob_sha256": blob.sha256,
            },
        ),
        AuxiliaryWrite(
            AuxiliaryTable.CARD11_CAMPAIGN_OBSERVATION,
            {
                "operation_id": operation_id,
                "compatibility_version": observation.compatibility_version,
                "source_path": binding["campaign_source_path"],
                "source_commit": binding["pushed_commit"],
                "campaign_sha256": observation.campaign_sha256,
                "campaign_schema_version": binding["campaign_schema_version"],
                "campaign_status": binding["campaign_status"],
                "protocol_path": binding["protocol_source_path"],
                "protocol_sha256": observation.protocol_sha256,
                "canonical_authority_digest": binding[
                    "canonical_authority_digest"
                ],
                "project_ref": binding["canonical_project_ref"],
                "observation_json": observation.to_mapping(),
                "observation_digest": observation.digest_sha256,
                "closure_id": closure.closure_id,
                "source_blob_sha256": blob.sha256,
            },
        ),
    )
    advances = (
        EvidenceHeadAdvance(
            evidence.evidence_id,
            evidence.revision,
            evidence_digest,
        ),
    )
    return source, rows, advances


def _activation_request(source: Card11ActivationCommandSource) -> dict[str, Any]:
    return {
        "operation_id": source.operation_id,
        "activation_plan_digest": source.activation_plan_digest,
        "observation_digest": source.observation.digest_sha256,
        "closure_id": source.closure.closure_id,
        "closure_digest": source.closure.manifest_sha256,
        "evidence_id": source.evidence.evidence_id,
        "evidence_revision": source.evidence.revision,
        "source_blob_sha256": source.blob.sha256,
        "import_manifest_digest": source.import_manifest_digest,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }


def _restore_evidence(restored: object) -> dict[str, Any]:
    verification = restored.verification
    return {
        "schema_version": "mathematical_research.card11_retained_restore.v1",
        "relative_path": f"recovery/{restored.root.name}",
        "lifecycle": restored.lifecycle.value,
        "selected_live_root": restored.selected_live_root,
        "mission_auto_resume": restored.mission_auto_resume,
        "reconciliation": restored.reconciliation.to_payload(),
        "verification": {
            "restored_root_sha256": verification.restored_root_sha256,
            "deletion_fence_sha256": verification.deletion_fence_sha256,
            "read_only_seal_sha256": verification.read_only_seal_sha256,
            "sqlite_integrity": verification.sqlite_integrity,
            "evidence_count": verification.evidence_count,
            "verified_at": verification.verified_at,
        },
    }


def _restore_digest(restored: object) -> str:
    return _digest(_restore_evidence(restored))


@dataclass(frozen=True, slots=True)
class Card11QualificationResult:
    operation_id: str
    root_identity: str
    activation_plan_digest: str
    source_snapshot_digest: str
    research_control_digest: str
    backup_manifest_digest: str
    restore_verification_digest: str
    readback_body: Card11ActivationReadbackBody
    closeout_receipt: Mapping[str, Any]
    bootstrap_classification: str
    canonical_effect: str = "none"
    coordination_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "closeout_receipt", MappingProxyType(dict(self.closeout_receipt))
        )
        if self.bootstrap_classification != "completed":
            raise ValueError("Card11 qualification did not reach completed closeout")
        if any(
            value != "none"
            for value in (
                self.canonical_effect,
                self.coordination_effect,
                self.mathematical_effect,
            )
        ):
            raise ValueError("Card11 qualification cannot claim a mathematical effect")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "root_identity": self.root_identity,
            "activation_plan_digest": self.activation_plan_digest,
            "source_snapshot_digest": self.source_snapshot_digest,
            "research_control_digest": self.research_control_digest,
            "backup_manifest_digest": self.backup_manifest_digest,
            "restore_verification_digest": self.restore_verification_digest,
            "readback_body": self.readback_body.to_mapping(),
            "closeout_receipt": dict(self.closeout_receipt),
            "bootstrap_classification": self.bootstrap_classification,
            "canonical_effect": "none",
            "coordination_effect": "none",
            "mathematical_effect": "none",
        }


@dataclass(frozen=True, slots=True)
class Card11LiveActivationResult:
    operation_id: str
    root_identity: str
    activation_plan_digest: str
    source_snapshot_digest: str
    research_control_digest: str
    backup_manifest_digest: str
    restore_verification_digest: str
    readback_body: Card11ActivationReadbackBody
    closeout_receipt: Mapping[str, Any]
    bootstrap_classification: str
    local_workspace_effect: Mapping[str, str]
    canonical_effect: str = "none"
    coordination_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "closeout_receipt", MappingProxyType(dict(self.closeout_receipt))
        )
        object.__setattr__(
            self,
            "local_workspace_effect",
            MappingProxyType(dict(self.local_workspace_effect)),
        )
        if (
            self.bootstrap_classification != "completed"
            or self.readback_body.document["schema_version"]
            != "mathematical_research.card11_readback_body.v2"
            or dict(self.local_workspace_effect)
            != CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
        ):
            raise ValueError("Card11 live activation did not reach exact closeout")
        if any(
            value != "none"
            for value in (
                self.canonical_effect,
                self.coordination_effect,
                self.mathematical_effect,
            )
        ):
            raise ValueError("Card11 live activation cannot claim mathematical effect")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "root_identity": self.root_identity,
            "activation_plan_digest": self.activation_plan_digest,
            "source_snapshot_digest": self.source_snapshot_digest,
            "research_control_digest": self.research_control_digest,
            "backup_manifest_digest": self.backup_manifest_digest,
            "restore_verification_digest": self.restore_verification_digest,
            "readback_body": self.readback_body.to_mapping(),
            "closeout_receipt": dict(self.closeout_receipt),
            "bootstrap_classification": self.bootstrap_classification,
            "local_workspace_effect": dict(self.local_workspace_effect),
            "canonical_effect": "none",
            "coordination_effect": "none",
            "mathematical_effect": "none",
        }


def _paths_bind_plan(
    paths: TrustedLiveWorkspacePaths, plan: Card11ActivationPlan
) -> bool:
    return all(
        plan.document[key] == value
        for key, value in (
            ("trusted_base_identity", paths.known_folder_base_identity),
            ("relative_parent_suffix", paths.parent_relative_suffix),
            ("relative_root_suffix", paths.root_relative_suffix),
            ("direct_parent_identity", paths.direct_parent_identity),
            ("direct_parent_expected_absent", paths.direct_parent_identity is None),
            ("root_expected_absent", paths.root_observed_absent),
        )
    )


def _execute_card11_activation_at_paths(
    *,
    repo_root: Path | str,
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    principal_attestation: PrincipalAttestation,
    expected_purpose: str,
    software_replica_start_capability: object | None = None,
    path_revalidator: Callable[[], TrustedLiveWorkspacePaths] | None = None,
    live_authorization_envelope: (
        Card11LiveActivationAuthorizationEnvelope | None
    ) = None,
) -> Card11QualificationResult | Card11LiveActivationResult:
    """Shared one-epoch executor; callers own disposable versus live selection."""

    root = Path(repo_root).resolve(strict=True)
    verify_principal_attestation(principal_attestation)
    permit.verify_issued()
    current_stable_identity = stable_card11_principal_identity(
        principal_attestation
    )
    current_stable_ref = stable_card11_principal_ref(current_stable_identity)
    principal_matches = (
        permit.principal_attestation_digest == principal_attestation.sha256
    )
    if expected_purpose == "live_activation":
        principal_matches = principal_matches and (
            deep_thaw(plan.document["stable_principal_identity"])
            == current_stable_identity
            and plan.document["stable_principal_ref"] == current_stable_ref
            and plan.document["host_identity"] == principal_attestation.host_name
            and plan.document["actor"] == principal_attestation.principal_name
            and plan.document["principal_id"]
            == principal_attestation.principal_sid
            and plan.document["actor_role"] == "task_explicit_agent_operator"
        )
    else:
        principal_matches = principal_matches and (
            plan.document["principal_attestation_digest"]
            == principal_attestation.sha256
        )
    if (
        plan.document["purpose"] != expected_purpose
        or not principal_matches
        or permit.plan_digest != plan.digest_sha256
        or not _paths_bind_plan(paths, plan)
        or paths.workspace.root.exists()
        or not paths.root_observed_absent
    ):
        raise Card11QualificationError(
            "card11_qualification_precondition",
            "Card11 plan, permit, principal, trusted path, or absent root differs",
        )
    if expected_purpose == "live_activation":
        if (
            plan.document["execution_role"] != "live_activation"
            or type(live_authorization_envelope)
            is not Card11LiveActivationAuthorizationEnvelope
            or software_replica_start_capability is not None
        ):
            raise Card11QualificationError(
                "card11_live_execution_role_invalid",
                "Card11 live activation cannot use a qualification execution role",
            )
    elif plan.document["execution_role"] == "software_replica":
        from .card11_replica_qualification import (
            _consume_card11_replica_start_capability,
        )

        _consume_card11_replica_start_capability(
            software_replica_start_capability,
            plan=plan,
            permit=permit,
            paths=paths,
        )
    elif software_replica_start_capability is not None:
        raise Card11QualificationError(
            "card11_replica_start_forbidden",
            "human-bound qualification cannot consume a software-replica start",
        )
    _verify_clean_worktree(root)
    snapshot = _require_loaded(
        load_legacy_campaign_snapshot(root, source_commit=plan.document["source_commit"]),
        "Card11 qualification source",
    )
    vector = snapshot.authority_vector
    _verify_exact_pushed_source(
        root,
        source_commit=str(plan.document["source_commit"]),
        relative_paths=(
            vector.canonical_state_path,
            str(vector.campaign_path),
            str(vector.protocol_path),
        ),
    )
    if path_revalidator is not None:
        refreshed_paths = path_revalidator()
        if type(refreshed_paths) is not TrustedLiveWorkspacePaths or not _paths_bind_plan(
            refreshed_paths, plan
        ):
            raise Card11QualificationError(
                "card11_live_path_drift",
                "the trusted default live path changed before root effect",
            )
        paths = refreshed_paths
    canonical_before = snapshot.canonical_snapshot.authorized_path.read_bytes()
    campaign_before = _source_bytes(root, vector.campaign_path)
    protocol_before = _source_bytes(root, vector.protocol_path)
    prepare_card11_control_paths(paths)
    capacity_before = check_card11_capacity(
        paths, plan, phase="before_initialization"
    )
    lease_scope = {
        "project_id": plan.document["project_id"],
        "trusted_base_identity": paths.known_folder_base_identity,
        "logical_root_suffix": paths.root_relative_suffix,
    }
    with acquire_kernel_lease(
        paths.control.activation_lock,
        format_name="mathematical-research-card11-activation-v1",
        scope=lease_scope,
    ) as held_lease:
        initial = classify_card11_bootstrap(
            paths, operation_id=str(plan.document["operation_id"])
        )
        expected_initial = (
            "authorized_unstarted"
            if expected_purpose == "live_activation"
            else "absent"
        )
        if initial.classification != expected_initial:
            raise Card11QualificationError(
                "card11_bootstrap_not_absent", initial.reason
            )
        if expected_purpose == "live_activation":
            assert live_authorization_envelope is not None
            verify_card11_live_preauthorization_reference(
                paths=paths,
                parent=live_authorization_envelope,
                plan=plan,
                permit=permit,
            )
        grant = create_card11_started_receipt(
            paths=paths,
            plan=plan,
            permit=permit,
            held_lease=held_lease,
        )
        if expected_purpose == "live_activation":
            create_card11_live_authorization_reference(
                paths=paths,
                plan=plan,
                permit=permit,
                held_lease=held_lease,
            )
        provisioning = exchange_card11_provisioning_grant(
            grant=grant,
            paths=paths,
            plan=plan,
            permit=permit,
            held_lease=held_lease,
        )
        store = WorkspaceStore.initialize_card11(
            paths.workspace,
            project_id=str(plan.document["project_id"]),
            canonical_authority=vector.to_mapping(),
            actor=str(plan.document["actor"]),
            activation_plan=plan,
            provisioning_capability=provisioning,
            held_lease=held_lease,
        )
        claim_capability = store.issue_card11_store_capability(
            capability_kind="claim_writer", held_lease=held_lease
        )
        writer = store.claim_card11_writer(
            owner=str(plan.document["actor"]),
            capability=claim_capability,
            held_lease=held_lease,
        )
        quiesced = False
        try:
            command_id = f"command.{plan.document['operation_id']}.observe"
            activation_capability = store.issue_card11_store_capability(
                capability_kind="activate_campaign_observer",
                held_lease=held_lease,
                command_id=command_id,
            )
            source, rows, advances = _administrative_source(
                store=store,
                plan=plan,
                capability=activation_capability,
                repo_root=root,
            )
            store.apply_card11_activation_command(
                source=source,
                lease=writer,
                held_lease=held_lease,
                command_id=command_id,
                actor=str(plan.document["actor"]),
                request=_activation_request(source),
                result={
                    "accepted": True,
                    "canonical_effect": "none",
                    "coordination_effect": "none",
                    "mathematical_effect": "none",
                },
                auxiliary_writes=rows,
                evidence_head_advances=advances,
            )
            active_control = store.read_research_control_snapshot()
            active_control.verify_issued()
            if (
                active_control.mission_bundle_sha256 is not None
                or active_control.current_writer_epoch != 1
                or active_control.projection.payload["coordination_owner"]
                != "campaign_v4"
            ):
                raise Card11QualificationError(
                    "card11_control_invalid",
                    "Card11 control projection is not the zero-Mission variant",
                )
            release_capability = store.issue_card11_store_capability(
                capability_kind="release_writer", held_lease=held_lease
            )
            store.release_card11_writer(
                writer,
                capability=release_capability,
                held_lease=held_lease,
            )
            quiesced = True
        except BaseException:
            if not quiesced:
                try:
                    failure_capability = store.issue_card11_store_capability(
                        capability_kind="fail_card11_activation",
                        held_lease=held_lease,
                    )
                    store.fail_card11_activation(
                        writer,
                        capability=failure_capability,
                        held_lease=held_lease,
                        reason_code=(
                            "live_activation_failed"
                            if expected_purpose == "live_activation"
                            else "qualification_failed"
                        ),
                    )
                except Exception:
                    pass
            raise

        source_snapshot = store.read_card11_workspace_snapshot()
        source_snapshot.verify_issued()
        control = store.read_research_control_snapshot()
        control.verify_issued()
        if (
            source_snapshot.lifecycle != "quiesced"
            or source_snapshot.current_writer_epoch is not None
            or source_snapshot.writer_epoch_high_watermark != 1
            or source_snapshot.project_commit != 1
            or source_snapshot.source_quiesced_digest is None
            or source_snapshot.campaign_observation_digest is None
            or source_snapshot.administrative_closure_digest is None
            or source_snapshot.strategy_record_count != 0
            or any(source_snapshot.launch_capable_record_counts.values())
        ):
            raise Card11QualificationError(
                "card11_source_not_quiesced",
                "Card11 source snapshot is incomplete or launch-capable",
            )
        capacity_backup = check_card11_capacity(paths, plan, phase="before_backup")
        cas = EvidenceCAS(store.paths)
        backup = create_bound_backup(
            store=store,
            cas=cas,
            backup_id=f"card11-{plan.document['operation_id']}",
            authority_repo_root=root,
            closure_id=source.closure.closure_id,
        )
        backup = verify_backup_set(backup.path)
        restored = prepare_side_by_side_restore(
            backup=backup,
            authority_repo_root=root,
            expected_transition_head=source_snapshot.transition_head_digest,
            minimum_project_commit_id=source_snapshot.project_commit,
        )
        verify_restored_workspace(restored)
        if (
            restored.lifecycle is not RecoveryLifecycle.VERIFIED_READ_ONLY
            or restored.selected_live_root
            or restored.mission_auto_resume
            or restored.reconciliation.blocks_takeover
        ):
            raise Card11QualificationError(
                "card11_restore_unsafe",
                "Card11 restored workspace is selectable, resumable, or unresolved",
            )
        expected_snapshot = {
            **source_snapshot.to_mapping(),
            "snapshot_sha256": source_snapshot.snapshot_sha256,
        }
        first_fresh = dict(
            _read_card11_snapshot_in_fresh_process(
                workspace_root=paths.workspace.root,
                project_id=str(plan.document["project_id"]),
                canonical_authority=vector.to_mapping(),
            )
        )
        second_fresh = dict(
            _read_card11_snapshot_in_fresh_process(
                workspace_root=paths.workspace.root,
                project_id=str(plan.document["project_id"]),
                canonical_authority=vector.to_mapping(),
            )
        )
        if first_fresh != expected_snapshot or second_fresh != expected_snapshot:
            raise Card11QualificationError(
                "card11_fresh_process_mismatch",
                "fresh-process Card11 snapshots differ from the source snapshot",
            )
        _verify_exact_pushed_source(
            root,
            source_commit=str(plan.document["source_commit"]),
            relative_paths=(
                vector.canonical_state_path,
                str(vector.campaign_path),
                str(vector.protocol_path),
            ),
        )
        _verify_clean_worktree(root)
        canonical_after = snapshot.canonical_snapshot.authorized_path.read_bytes()
        campaign_after = _source_bytes(root, vector.campaign_path)
        protocol_after = _source_bytes(root, vector.protocol_path)
        operation_paths = paths.control.for_operation(str(plan.document["operation_id"]))
        started_digest = _sha256(operation_paths.started.read_bytes())
        restore_evidence = _restore_evidence(restored)
        restore_digest = _digest(restore_evidence)
        readback_document = {
                "schema_version": (
                    "mathematical_research.card11_readback_body.v2"
                    if expected_purpose == "live_activation"
                    else "mathematical_research.card11_readback_body.v1"
                ),
                "operation_id": plan.document["operation_id"],
                "project_id": plan.document["project_id"],
                "source_commit": plan.document["source_commit"],
                "activation_plan_digest": plan.digest_sha256,
                "principal_attestation_digest": principal_attestation.sha256,
                "approval_capability_digest": permit.approval_capability_digest,
                "approval_checkpoint_ref": permit.approval_checkpoint_ref,
                "permit_digest": permit.digest_sha256,
                "started_receipt_digest": started_digest,
                "genesis_digest": source_snapshot.genesis_digest,
                "source_quiesced_digest": source_snapshot.source_quiesced_digest,
                "source_snapshot_digest": source_snapshot.snapshot_sha256,
                "fresh_process_snapshot_digests": [
                    first_fresh["snapshot_sha256"],
                    second_fresh["snapshot_sha256"],
                ],
                "research_control_digest": control.digest_sha256,
                "backup_manifest_digest": backup.manifest.manifest_sha256,
                "restore_verification_digest": restore_digest,
                "retained_restore": restore_evidence,
                "capacity_report_digests": [
                    capacity_before.digest_sha256,
                    capacity_backup.digest_sha256,
                ],
                "canonical_before_sha256": _sha256(canonical_before),
                "canonical_after_sha256": _sha256(canonical_after),
                "campaign_before_sha256": _sha256(campaign_before),
                "campaign_after_sha256": _sha256(campaign_after),
                "protocol_before_sha256": _sha256(protocol_before),
                "protocol_after_sha256": _sha256(protocol_after),
                "provider_effect": "none",
                "public_effect": "none",
                "live_root_effect": (
                    CARD11_LIVE_ROOT_EFFECT
                    if expected_purpose == "live_activation"
                    else "none"
                ),
                "canonical_effect": "none",
                "coordination_effect": "none",
                "mathematical_effect": "none",
            }
        if expected_purpose == "live_activation":
            readback_document["operation_purpose"] = "live_activation"
            readback_document["local_workspace_effect"] = (
                CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
            )
            readback_document["preauthorization_reference_digest"] = (
                _sha256(operation_paths.preauthorization_reference.read_bytes())
            )
            readback_document["authorization_reference_digest"] = (
                _sha256(operation_paths.authorization_reference.read_bytes())
            )
        readback = compose_card11_activation_readback(readback_document)
        closeout = create_card11_closeout_receipt(
            paths=paths,
            plan=plan,
            permit=permit,
            held_lease=held_lease,
            readback=readback,
        )
        final = classify_card11_bootstrap(
            paths, operation_id=str(plan.document["operation_id"])
        )
        if not final.accepted:
            raise Card11QualificationError(
                "card11_closeout_not_accepted", final.reason
            )
        result_type = (
            Card11LiveActivationResult
            if expected_purpose == "live_activation"
            else Card11QualificationResult
        )
        result_kwargs = dict(
            operation_id=str(plan.document["operation_id"]),
            root_identity=source_snapshot.root_identity,
            activation_plan_digest=plan.digest_sha256,
            source_snapshot_digest=source_snapshot.snapshot_sha256,
            research_control_digest=control.digest_sha256,
            backup_manifest_digest=backup.manifest.manifest_sha256,
            restore_verification_digest=restore_digest,
            readback_body=readback,
            closeout_receipt=closeout,
            bootstrap_classification=final.classification,
        )
        if result_type is Card11LiveActivationResult:
            result_kwargs["local_workspace_effect"] = (
                CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
            )
        return result_type(**result_kwargs)


def execute_card11_disposable_qualification(
    *,
    repo_root: Path | str,
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    principal_attestation: PrincipalAttestation,
    software_replica_start_capability: object | None = None,
) -> Card11QualificationResult:
    """Execute the unchanged no-retry C11-G disposable choreography."""

    result = _execute_card11_activation_at_paths(
        repo_root=repo_root,
        paths=paths,
        plan=plan,
        permit=permit,
        principal_attestation=principal_attestation,
        expected_purpose="disposable_qualification",
        software_replica_start_capability=software_replica_start_capability,
    )
    if type(result) is not Card11QualificationResult:
        raise AssertionError("Card11 disposable executor returned a live result")
    return result


def execute_card11_live_activation(
    *,
    repo_root: Path | str,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    principal_attestation: PrincipalAttestation,
) -> Card11LiveActivationResult:
    """Execute one exact C11-H operation at the freshly resolved default root."""

    paths = resolve_trusted_live_workspace_paths()
    initial = classify_card11_bootstrap(
        paths, operation_id=str(plan.document["operation_id"])
    )
    if initial.classification != "authorized_unstarted":
        raise Card11QualificationError(
            "card11_live_preauthorization_required",
            "Card11 live activation requires an exact authorized-unstarted state",
        )
    parent, stored_plan, _metadata = load_card11_live_preauthorization_reference(
        paths=paths,
        operation_id=str(plan.document["operation_id"]),
    )
    if stored_plan.digest_sha256 != plan.digest_sha256:
        raise Card11QualificationError(
            "card11_live_preauthorization_plan_mismatch",
            "Card11 live preauthorization identifies another plan",
        )
    verify_card11_live_preauthorization_reference(
        paths=paths,
        parent=parent,
        plan=plan,
        permit=permit,
    )
    result = _execute_card11_activation_at_paths(
        repo_root=repo_root,
        paths=paths,
        plan=plan,
        permit=permit,
        principal_attestation=principal_attestation,
        expected_purpose="live_activation",
        path_revalidator=resolve_trusted_live_workspace_paths,
        live_authorization_envelope=parent,
    )
    if type(result) is not Card11LiveActivationResult:
        raise AssertionError("Card11 live executor returned a qualification result")
    return result


def inspect_card11_snapshot(
    *,
    workspace_root: Path | str,
    project_id: str,
    canonical_authority: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Fresh-process-safe Card11 inspection used by the cataloged tool only."""

    store = WorkspaceStore.open(
        WorkspacePaths.from_root(workspace_root),
        expected_project_id=project_id,
        expected_canonical_authority=canonical_authority,
    )
    snapshot = store.read_card11_workspace_snapshot()
    snapshot.verify_issued()
    return MappingProxyType(
        {**snapshot.to_mapping(), "snapshot_sha256": snapshot.snapshot_sha256}
    )


__all__ = [
    "Card11LiveActivationResult",
    "Card11QualificationError",
    "Card11QualificationResult",
    "build_card11_disposable_plan",
    "build_card11_live_authorization_envelope",
    "build_card11_live_plan",
    "build_card11_qualification_authorization_envelope",
    "execute_card11_disposable_qualification",
    "execute_card11_live_activation",
    "inspect_card11_snapshot",
]
