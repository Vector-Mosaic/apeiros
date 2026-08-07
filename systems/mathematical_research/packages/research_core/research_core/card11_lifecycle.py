"""Crash-reconcilable parent-scope lifecycle for Card-11 qualification.

The workspace store owns SQLite/CAS state.  This module owns only the
parent-scope lease-adjacent receipts, one-use provisioning-grant exchange,
capacity preflight, restart classification, and proof-neutral closeout body.
It selects no live root, launches no work, and performs no recovery takeover.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .canonical_snapshot import (
    CANONICAL_STATE_REPO_PATH,
    load_legacy_campaign_snapshot_from_git_commit,
)
from .card11_activation import (
    CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
    CARD11_LIVE_ROOT_EFFECT,
    Card11ActivationPermit,
    Card11ActivationPlan,
    Card11LiveActivationAuthorizationEnvelope,
    ProvisioningCapability,
    _issue_provisioning_capability,
)
from .json_support import (
    canonical_json_bytes,
    loads_strict_json_bytes,
)
from .research_model import deep_freeze, deep_thaw
from .workspace_operation_lease import HeldKernelLease, verify_released_kernel_lease
from .workspace_paths import (
    TrustedLiveWorkspacePaths,
    WorkspacePathError,
    WorkspacePaths,
    resolve_trusted_live_workspace_paths,
    validate_workspace_root,
)


_GRANT_ISSUER = object()
_READBACK_ISSUER = object()
_TASK_AUTHORIZATION_REF_RE = re.compile(
    r"codex-task:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)

_LIVE_PREAUTHORIZATION_REFERENCE_KEYS = frozenset(
    {
        "schema_version",
        "operation_id",
        "project_id",
        "operation_purpose",
        "approval_request_id",
        "task_authorization_ref",
        "task_directive_sha256",
        "parent_envelope",
        "authorization_envelope_digest",
        "parent_subject_digest",
        "activation_plan",
        "activation_plan_digest",
        "review_packet_digest",
        "source_commit",
        "stable_principal_ref",
        "host_identity",
        "trusted_base_identity",
        "relative_parent_suffix",
        "relative_root_suffix",
        "direct_parent_identity",
        "direct_parent_expected_absent",
        "root_expected_absent",
        "expires_at",
        "live_activation_authorized",
        "c11_h_authorized",
        "c12_plus_authorized",
        "local_workspace_effect",
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    }
)

_LIVE_AUTHORIZATION_REFERENCE_KEYS = frozenset(
    {
        "schema_version",
        "operation_id",
        "project_id",
        "operation_purpose",
        "activation_plan_digest",
        "permit_id",
        "permit_digest",
        "approval_capability_digest",
        "approval_checkpoint_ref",
        "source_commit",
        "created_at",
        "live_activation_authorized",
        "c11_h_authorized",
        "c12_plus_authorized",
        "local_workspace_effect",
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    }
)


class Card11LifecycleError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _digest(value: Mapping[str, Any] | Sequence[Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_exclusive(path: Path, payload: Mapping[str, Any]) -> str:
    raw = canonical_json_bytes(payload)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)
    _fsync_directory(path.parent)
    return hashlib.sha256(raw).hexdigest()


def _read_object(path: Path) -> Mapping[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise Card11LifecycleError(
            "card11_receipt_missing",
            f"Card-11 receipt is absent or unsafe: {path.name}",
        )
    value = loads_strict_json_bytes(path.read_bytes())
    if not isinstance(value, Mapping):
        raise Card11LifecycleError(
            "card11_receipt_invalid", "Card-11 receipt must be a JSON object"
        )
    return value


def prepare_card11_control_paths(paths: TrustedLiveWorkspacePaths) -> None:
    """Create only the parent-scope control directory, never the workspace root."""

    if not isinstance(paths, TrustedLiveWorkspacePaths):
        raise TypeError("Card11 control preparation requires trusted paths")
    if paths.workspace.root.exists() or paths.workspace.root.is_symlink():
        raise Card11LifecycleError(
            "card11_root_present", "Card-11 qualification requires an absent root"
        )
    paths.control.root.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.control.operations.mkdir(parents=False, exist_ok=True, mode=0o700)
    for value in (paths.control.root, paths.control.operations):
        if value.is_symlink() or not value.is_dir():
            raise Card11LifecycleError(
                "card11_control_unsafe", "Card-11 control path is not a plain directory"
            )


@dataclass(frozen=True, slots=True)
class Card11CapacityReport:
    phase: str
    root_bytes: int
    free_bytes: int
    required_free_bytes: int
    maximum_root_bytes: int
    worst_case_staging_backup_bytes: int
    passed: bool
    digest_sha256: str

    def to_mapping(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "root_bytes": self.root_bytes,
            "free_bytes": self.free_bytes,
            "required_free_bytes": self.required_free_bytes,
            "maximum_root_bytes": self.maximum_root_bytes,
            "worst_case_staging_backup_bytes": self.worst_case_staging_backup_bytes,
            "passed": self.passed,
        }


def check_card11_capacity(
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    *,
    phase: str,
) -> Card11CapacityReport:
    if phase not in {"before_initialization", "before_backup"}:
        raise ValueError("unsupported Card11 capacity phase")
    policy = plan.document["capacity_policy"]
    root_bytes = 0
    if paths.workspace.root.exists():
        root_bytes = sum(
            item.stat().st_size
            for item in paths.workspace.root.rglob("*")
            if item.is_file() and not item.is_symlink()
        )
    free_bytes = shutil.disk_usage(paths.known_folder_base).free
    required_free = int(policy["minimum_free_bytes"])
    if phase == "before_backup":
        required_free += int(policy["worst_case_staging_backup_bytes"])
    passed = (
        root_bytes <= int(policy["maximum_root_bytes"])
        and free_bytes >= required_free
    )
    values = {
        "phase": phase,
        "root_bytes": root_bytes,
        "free_bytes": free_bytes,
        "required_free_bytes": required_free,
        "maximum_root_bytes": int(policy["maximum_root_bytes"]),
        "worst_case_staging_backup_bytes": int(
            policy["worst_case_staging_backup_bytes"]
        ),
        "passed": passed,
    }
    report = Card11CapacityReport(**values, digest_sha256=_digest(values))
    if not passed:
        raise Card11LifecycleError(
            "card11_capacity_failed", "Card-11 capacity policy is not satisfied"
        )
    return report


class Card11ProvisioningGrant:
    """One process-local exchange right sealed by the parent started receipt."""

    __slots__ = (
        "_active",
        "_exchanged",
        "_held_lease",
        "_issuer",
        "_mapping",
        "_started_digest",
    )

    def __init__(
        self,
        *,
        mapping: Mapping[str, Any],
        held_lease: HeldKernelLease,
        started_digest: str,
        issuer: object,
    ) -> None:
        if issuer is not _GRANT_ISSUER:
            raise TypeError("Card11 provisioning grants are lifecycle-issued")
        self._issuer = issuer
        self._mapping = deep_freeze(deep_thaw(mapping))
        self._held_lease = held_lease
        self._started_digest = started_digest
        self._active = True
        self._exchanged = False

    @property
    def digest_sha256(self) -> str:
        return _digest(deep_thaw(self._mapping))

    @property
    def started_receipt_digest(self) -> str:
        return self._started_digest

    def _assert_exchangeable(self, held_lease: HeldKernelLease) -> None:
        if (
            self._issuer is not _GRANT_ISSUER
            or not self._active
            or self._exchanged
            or held_lease is not self._held_lease
        ):
            raise Card11LifecycleError(
                "card11_grant_unavailable",
                "Card-11 provisioning grant is stale, reused, or cross-lease",
            )
        held_lease.assert_held()


def _card11_live_preauthorization_binding(
    *,
    parent: Card11LiveActivationAuthorizationEnvelope,
    plan: Card11ActivationPlan,
    paths: TrustedLiveWorkspacePaths,
) -> dict[str, Any]:
    if type(parent) is not Card11LiveActivationAuthorizationEnvelope:
        raise TypeError("Card11 live preauthorization requires the exact parent")
    if type(plan) is not Card11ActivationPlan:
        raise TypeError("Card11 live preauthorization requires the exact plan")
    if type(paths) is not TrustedLiveWorkspacePaths:
        raise TypeError("Card11 live preauthorization requires trusted paths")
    parent_document = parent.document
    child = plan.document
    if (
        child["purpose"] != "live_activation"
        or child["execution_role"] != "live_activation"
        or child["actor_role"] != "task_explicit_agent_operator"
        or parent_document["exact_plan_sha256"] != plan.digest_sha256
        or parent_document["exact_review_packet_sha256"]
        != child["approval_packet_digest"]
        or parent_document["operation_id"] != child["operation_id"]
        or parent_document["project_id"] != child["project_id"]
        or parent_document["principal_ref"] != child["stable_principal_ref"]
        or parent_document["path_scope"]["trusted_base_identity"]
        != paths.known_folder_base_identity
        or parent_document["path_scope"]["relative_parent_suffix"]
        != paths.parent_relative_suffix
        or parent_document["path_scope"]["relative_root_suffix"]
        != paths.root_relative_suffix
        or parent_document["path_scope"]["direct_parent_identity"]
        != paths.direct_parent_identity
        or child["trusted_base_identity"] != paths.known_folder_base_identity
        or child["relative_parent_suffix"] != paths.parent_relative_suffix
        or child["relative_root_suffix"] != paths.root_relative_suffix
        or child["direct_parent_identity"] != paths.direct_parent_identity
    ):
        raise Card11LifecycleError(
            "card11_live_preauthorization_binding_mismatch",
            "Card-11 live parent, plan, principal, or default path differs",
        )
    return {
        "schema_version": (
            "mathematical_research.card11_live_preauthorization_reference.v1"
        ),
        "operation_id": child["operation_id"],
        "project_id": child["project_id"],
        "operation_purpose": "live_activation",
        "authorization_envelope_digest": parent.digest_sha256,
        "activation_plan_digest": plan.digest_sha256,
        "review_packet_digest": child["approval_packet_digest"],
        "source_commit": child["source_commit"],
        "stable_principal_ref": child["stable_principal_ref"],
        "host_identity": child["host_identity"],
        "trusted_base_identity": child["trusted_base_identity"],
        "relative_parent_suffix": child["relative_parent_suffix"],
        "relative_root_suffix": child["relative_root_suffix"],
        "direct_parent_identity": child["direct_parent_identity"],
        "direct_parent_expected_absent": child[
            "direct_parent_expected_absent"
        ],
        "root_expected_absent": child["root_expected_absent"],
        "expires_at": parent_document["expires_at"],
        "live_activation_authorized": True,
        "c11_h_authorized": True,
        "c12_plus_authorized": False,
        "local_workspace_effect": CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }


def create_card11_live_preauthorization_reference(
    *,
    paths: TrustedLiveWorkspacePaths,
    parent: Card11LiveActivationAuthorizationEnvelope,
    plan: Card11ActivationPlan,
    approval_request_id: str,
    parent_subject_digest: str,
    task_authorization_ref: str,
    task_directive_sha256: str,
) -> str:
    """Persist one token-free parent reference before live permit issuance."""

    parent.verify_current()
    binding = _card11_live_preauthorization_binding(
        parent=parent,
        plan=plan,
        paths=paths,
    )
    if not isinstance(approval_request_id, str) or re.fullmatch(
        r"[A-Za-z0-9._:-]{1,128}", approval_request_id
    ) is None:
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_invalid",
            "Card-11 live preauthorization approval_request_id is invalid",
        )
    if not isinstance(task_authorization_ref, str) or _TASK_AUTHORIZATION_REF_RE.fullmatch(
        task_authorization_ref
    ) is None:
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_invalid",
            "Card-11 live preauthorization task_authorization_ref is invalid",
        )
    for value, label in (
        (parent_subject_digest, "parent_subject_digest"),
        (task_directive_sha256, "task_directive_sha256"),
    ):
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise Card11LifecycleError(
                "card11_live_preauthorization_reference_invalid",
                f"Card-11 live preauthorization {label} is not a digest",
            )
    body = {
        **binding,
        "approval_request_id": approval_request_id,
        "task_authorization_ref": task_authorization_ref,
        "task_directive_sha256": task_directive_sha256,
        "parent_subject_digest": parent_subject_digest,
        "parent_envelope": deep_thaw(parent.document),
        "activation_plan": deep_thaw(plan.document),
    }
    if paths.workspace.root.exists() or not paths.root_observed_absent:
        raise Card11LifecycleError(
            "card11_live_preauthorization_root_present",
            "Card-11 live preauthorization requires the still-absent default root",
        )
    prepare_card11_control_paths(paths)
    operation = paths.control.for_operation(str(plan.document["operation_id"]))
    if operation.root.exists() or operation.root.is_symlink():
        raise Card11LifecycleError(
            "card11_live_preauthorization_operation_exists",
            "Card-11 live preauthorization operation already exists",
        )
    operation.root.mkdir(parents=False, exist_ok=False, mode=0o700)
    _fsync_directory(paths.control.operations)
    return _write_exclusive(operation.preauthorization_reference, body)


def verify_card11_live_preauthorization_reference(
    *,
    paths: TrustedLiveWorkspacePaths,
    parent: Card11LiveActivationAuthorizationEnvelope,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit | None = None,
) -> str:
    """Reread and exactly verify the token-free live parent reference."""

    loaded_parent, loaded_plan, metadata = (
        load_card11_live_preauthorization_reference(
            paths=paths,
            operation_id=str(plan.document["operation_id"]),
        )
    )
    expected_binding = _card11_live_preauthorization_binding(
        parent=parent,
        plan=plan,
        paths=paths,
    )
    if (
        loaded_parent.digest_sha256 != parent.digest_sha256
        or loaded_plan.digest_sha256 != plan.digest_sha256
        or any(metadata.get(key) != value for key, value in expected_binding.items())
    ):
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_mismatch",
            "Card-11 live preauthorization reference differs from parent or plan",
        )
    if permit is not None:
        permit.verify_issued()
        checkpoint_parts = permit.approval_checkpoint_ref.split(":")
        if (
            permit.plan_digest != plan.digest_sha256
            or len(checkpoint_parts) != 3
            or checkpoint_parts[0] != "live-approval-checkpoint"
            or checkpoint_parts[1] != metadata["approval_request_id"]
        ):
            raise Card11LifecycleError(
                "card11_live_preauthorization_permit_mismatch",
                "Card-11 live permit does not contain the approved parent request",
            )
    return str(metadata["receipt_sha256"])


def load_card11_live_preauthorization_reference(
    *,
    paths: TrustedLiveWorkspacePaths,
    operation_id: str,
) -> tuple[
    Card11LiveActivationAuthorizationEnvelope,
    Card11ActivationPlan,
    Mapping[str, Any],
]:
    """Load and reconstruct one exact token-free live authorization record."""

    operation = paths.control.for_operation(operation_id)
    actual = _read_object(operation.preauthorization_reference)
    if set(actual) != _LIVE_PREAUTHORIZATION_REFERENCE_KEYS:
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_mismatch",
            "Card-11 live preauthorization reference fields are not exact",
        )
    parent_document = actual.get("parent_envelope")
    plan_document = actual.get("activation_plan")
    if not isinstance(parent_document, Mapping) or not isinstance(
        plan_document, Mapping
    ):
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_mismatch",
            "Card-11 live preauthorization lacks canonical parent or plan bodies",
        )
    try:
        parent = Card11LiveActivationAuthorizationEnvelope.from_document(
            parent_document
        )
        plan = Card11ActivationPlan.from_document(plan_document)
        expected_binding = _card11_live_preauthorization_binding(
            parent=parent,
            plan=plan,
            paths=paths,
        )
    except (TypeError, ValueError, Card11LifecycleError) as exc:
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_mismatch",
            "Card-11 live preauthorization parent or plan is invalid",
        ) from exc
    metadata = {
        key: deep_thaw(value)
        for key, value in actual.items()
        if key not in {"parent_envelope", "activation_plan"}
    }
    structurally_valid = (
        operation_id == plan.document["operation_id"]
        and actual["authorization_envelope_digest"] == parent.digest_sha256
        and actual["activation_plan_digest"] == plan.digest_sha256
        and all(actual.get(key) == value for key, value in expected_binding.items())
        and isinstance(actual.get("approval_request_id"), str)
        and re.fullmatch(
            r"[A-Za-z0-9._:-]{1,128}", str(actual.get("approval_request_id"))
        )
        is not None
        and isinstance(actual.get("task_authorization_ref"), str)
        and _TASK_AUTHORIZATION_REF_RE.fullmatch(
            str(actual.get("task_authorization_ref"))
        )
        is not None
        and isinstance(actual.get("parent_subject_digest"), str)
        and re.fullmatch(r"[0-9a-f]{64}", str(actual.get("parent_subject_digest")))
        is not None
        and isinstance(actual.get("task_directive_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", str(actual.get("task_directive_sha256")))
        is not None
    )
    if not structurally_valid:
        raise Card11LifecycleError(
            "card11_live_preauthorization_reference_mismatch",
            "Card-11 live preauthorization metadata is stale or mismatched",
        )
    receipt_digest = hashlib.sha256(
        operation.preauthorization_reference.read_bytes()
    ).hexdigest()
    return (
        parent,
        plan,
        MappingProxyType({**metadata, "receipt_sha256": receipt_digest}),
    )


def reconstruct_card11_live_closeout_paths(
    *,
    operation_id: str,
) -> TrustedLiveWorkspacePaths:
    """Reconstruct the immutable precreation binding for fresh closeout review.

    The trusted resolver necessarily observes the retained root and its direct
    parent after C11-H completes.  The authorization record, however, is bound
    to their point-in-time precreation state.  This helper validates the
    current fixed OS-derived paths, reconstructs only that historical view from
    the immutable preauthorization, and then reuses the canonical loader to
    prove the complete parent/plan/reference binding before returning it.
    """

    current = resolve_trusted_live_workspace_paths()
    if (
        current.root_observed_absent
        or current.direct_parent_identity is None
        or current.direct_parent.is_symlink()
        or not current.direct_parent.is_dir()
        or current.workspace.root.is_symlink()
        or not current.workspace.root.is_dir()
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_current_path_invalid",
            "Card-11 retained root or direct parent is absent or unsafe",
        )

    operation = current.control.for_operation(operation_id)
    try:
        validate_workspace_root(current.control.operations)
        validate_workspace_root(operation.root)
    except (OSError, WorkspacePathError) as exc:
        raise Card11LifecycleError(
            "card11_live_closeout_operation_path_invalid",
            "Card-11 retained operation path traverses a reparse point",
        ) from exc
    if (
        current.control.operations.is_symlink()
        or not current.control.operations.is_dir()
        or operation.root.is_symlink()
        or not operation.root.is_dir()
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_operation_path_invalid",
            "Card-11 retained operation path is absent or unsafe",
        )
    preauthorization = _read_object(operation.preauthorization_reference)
    historical_parent_identity = preauthorization.get("direct_parent_identity")
    historical_parent_absent = preauthorization.get(
        "direct_parent_expected_absent"
    )
    if (
        set(preauthorization) != _LIVE_PREAUTHORIZATION_REFERENCE_KEYS
        or preauthorization.get("schema_version")
        != "mathematical_research.card11_live_preauthorization_reference.v1"
        or preauthorization.get("operation_id") != operation_id
        or preauthorization.get("operation_purpose") != "live_activation"
        or preauthorization.get("trusted_base_identity")
        != current.known_folder_base_identity
        or preauthorization.get("relative_parent_suffix")
        != current.parent_relative_suffix
        or preauthorization.get("relative_root_suffix")
        != current.root_relative_suffix
        or historical_parent_identity is not None
        or historical_parent_absent is not True
        or preauthorization.get("root_expected_absent") is not True
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_historical_path_invalid",
            "Card-11 immutable precreation path binding is stale or mismatched",
        )

    historical = TrustedLiveWorkspacePaths(
        known_folder_base=current.known_folder_base,
        known_folder_base_identity=current.known_folder_base_identity,
        parent_relative_suffix=current.parent_relative_suffix,
        root_relative_suffix=current.root_relative_suffix,
        direct_parent=current.direct_parent,
        direct_parent_identity=historical_parent_identity,
        root_observed_absent=True,
        workspace=current.workspace,
        control=current.control,
    )
    load_card11_live_preauthorization_reference(
        paths=historical,
        operation_id=operation_id,
    )
    return historical


def create_card11_started_receipt(
    *,
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    held_lease: HeldKernelLease,
) -> Card11ProvisioningGrant:
    """Consume the permit operationally and seal exactly one grant."""

    if type(permit) is not Card11ActivationPermit:
        raise TypeError("Card11 start requires an exact activation permit")
    permit.verify_issued()
    held_lease.assert_held()
    if (
        permit.plan_digest != plan.digest_sha256
        or permit.operation_id != plan.document["operation_id"]
        or permit.project_id != plan.document["project_id"]
        or permit.trusted_base_identity != paths.known_folder_base_identity
        or permit.relative_root_suffix != paths.root_relative_suffix
        or permit.relative_parent_suffix != paths.parent_relative_suffix
        or held_lease.scope_sha256
        != _digest(
            {
                "project_id": permit.project_id,
                "trusted_base_identity": permit.trusted_base_identity,
                "logical_root_suffix": permit.relative_root_suffix,
            }
        )
    ):
        raise Card11LifecycleError(
            "card11_started_binding_mismatch",
            "Card-11 permit, path, plan, or lease binding differs",
        )
    operation = paths.control.for_operation(permit.operation_id)
    if plan.document["purpose"] == "live_activation":
        existing_names = (
            {item.name for item in operation.root.iterdir()}
            if operation.root.is_dir() and not operation.root.is_symlink()
            else set()
        )
        if existing_names != {operation.preauthorization_reference.name}:
            raise Card11LifecycleError(
                "card11_live_operation_not_preauthorized",
                "Card-11 live start requires only its preauthorization reference",
            )
    else:
        if operation.root.exists() or operation.root.is_symlink():
            raise Card11LifecycleError(
                "card11_operation_exists", "Card-11 activation operation already exists"
            )
        operation.root.mkdir(parents=False, exist_ok=False, mode=0o700)
        _fsync_directory(paths.control.operations)
    grant_mapping = {
        "schema_version": "mathematical_research.card11_provisioning_grant.v1",
        "operation_id": permit.operation_id,
        "project_id": permit.project_id,
        "plan_digest": plan.digest_sha256,
        "permit_digest": permit.digest_sha256,
        "lease_scope_digest": held_lease.scope_sha256,
        "lease_id": held_lease.lease_id,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_root_suffix": paths.root_relative_suffix,
        "nonce": f"grant-{uuid.uuid4().hex}",
        "expires_at": permit.expires_at,
    }
    grant_digest = _digest(grant_mapping)
    started = {
        "schema_version": "mathematical_research.card11_started.v1",
        "operation_id": permit.operation_id,
        "project_id": permit.project_id,
        "activation_plan_digest": plan.digest_sha256,
        "permit_id": permit.permit_id,
        "permit_digest": permit.digest_sha256,
        "grant_digest": grant_digest,
        "lease_scope_digest": held_lease.scope_sha256,
        "lease_id": held_lease.lease_id,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_expected_absent": plan.document[
            "direct_parent_expected_absent"
        ],
        "root_expected_absent": plan.document["root_expected_absent"],
        "source_commit": plan.document["source_commit"],
        "campaign_sha256": plan.document["campaign_sha256"],
        "protocol_sha256": plan.document["protocol_sha256"],
        "canonical_authority_digest": plan.document[
            "canonical_authority_digest"
        ],
        "import_manifest_digest": plan.document["import_manifest_digest"],
        "approval_checkpoint_ref": permit.approval_checkpoint_ref,
        "created_at": _now(),
        "expires_at": permit.expires_at,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    try:
        started_digest = _write_exclusive(operation.started, started)
    except BaseException:
        # The operation directory is itself an incomplete durable state.  Do
        # not delete it and accidentally make the consumed permit replayable.
        raise
    return Card11ProvisioningGrant(
        mapping=grant_mapping,
        held_lease=held_lease,
        started_digest=started_digest,
        issuer=_GRANT_ISSUER,
    )


def create_card11_live_authorization_reference(
    *,
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    held_lease: HeldKernelLease,
) -> str:
    """Persist safe token-free live authority metadata after permit consumption."""

    held_lease.assert_held()
    permit.verify_issued()
    if (
        plan.document["purpose"] != "live_activation"
        or permit.plan_digest != plan.digest_sha256
        or permit.operation_id != plan.document["operation_id"]
        or not permit.approval_checkpoint_ref.startswith(
            "live-approval-checkpoint:"
        )
    ):
        raise Card11LifecycleError(
            "card11_live_authorization_reference_mismatch",
            "Card-11 live authorization reference inputs differ",
        )
    operation = paths.control.for_operation(permit.operation_id)
    started = _read_object(operation.started)
    if started.get("permit_digest") != permit.digest_sha256:
        raise Card11LifecycleError(
            "card11_live_authorization_reference_mismatch",
            "Card-11 started receipt does not bind the live permit",
        )
    body = {
        "schema_version": "mathematical_research.card11_live_authorization_reference.v1",
        "operation_id": permit.operation_id,
        "project_id": permit.project_id,
        "operation_purpose": "live_activation",
        "activation_plan_digest": plan.digest_sha256,
        "permit_id": permit.permit_id,
        "permit_digest": permit.digest_sha256,
        "approval_capability_digest": permit.approval_capability_digest,
        "approval_checkpoint_ref": permit.approval_checkpoint_ref,
        "source_commit": permit.source_commit,
        "created_at": _now(),
        "live_activation_authorized": True,
        "c11_h_authorized": True,
        "c12_plus_authorized": False,
        "local_workspace_effect": CARD11_LIVE_LOCAL_WORKSPACE_EFFECT,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    return _write_exclusive(operation.authorization_reference, body)


def exchange_card11_provisioning_grant(
    *,
    grant: Card11ProvisioningGrant,
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    held_lease: HeldKernelLease,
) -> ProvisioningCapability:
    if type(grant) is not Card11ProvisioningGrant:
        raise TypeError("Card11 provisioning requires the exact lifecycle grant")
    grant._assert_exchangeable(held_lease)
    permit.verify_issued()
    operation = paths.control.for_operation(permit.operation_id)
    started = _read_object(operation.started)
    if (
        hashlib.sha256(operation.started.read_bytes()).hexdigest()
        != grant.started_receipt_digest
        or started.get("grant_digest") != grant.digest_sha256
        or started.get("permit_digest") != permit.digest_sha256
        or started.get("activation_plan_digest") != plan.digest_sha256
        or started.get("lease_id") != held_lease.lease_id
    ):
        raise Card11LifecycleError(
            "card11_started_receipt_changed",
            "Card-11 started receipt no longer binds its grant",
        )
    if paths.direct_parent.exists() or paths.direct_parent.is_symlink():
        if plan.document["direct_parent_expected_absent"] is True:
            raise Card11LifecycleError(
                "card11_parent_appeared",
                "Card-11 direct parent appeared after the approved absence check",
            )
    else:
        if plan.document["direct_parent_expected_absent"] is not True:
            raise Card11LifecycleError(
                "card11_parent_missing", "Card-11 approved direct parent is missing"
            )
        paths.direct_parent.mkdir(parents=True, exist_ok=False, mode=0o700)
    parent_identity = WorkspacePaths.from_root(paths.direct_parent).root_identity
    if (
        plan.document["direct_parent_identity"] is not None
        and plan.document["direct_parent_identity"] != parent_identity
    ):
        raise Card11LifecycleError(
            "card11_parent_identity_changed",
            "Card-11 direct-parent physical identity changed",
        )
    capability = _issue_provisioning_capability(
        operation_id=permit.operation_id,
        project_id=permit.project_id,
        plan_digest=plan.digest_sha256,
        permit_digest=permit.digest_sha256,
        grant_digest=grant.digest_sha256,
        lease_digest=held_lease.scope_sha256,
        lease_id=held_lease.lease_id,
        trusted_base_identity=paths.known_folder_base_identity,
        parent_identity=parent_identity,
        relative_root_suffix=paths.root_relative_suffix,
        nonce=f"provision-{uuid.uuid4().hex}",
        expires_at=permit.expires_at,
    )
    grant._exchanged = True
    return capability


@dataclass(frozen=True, slots=True)
class Card11BootstrapState:
    classification: str
    operation_directory_present: bool
    started_present: bool
    root_present: bool
    database_present: bool
    closeout_present: bool
    operation_id: str | None
    reason: str

    @property
    def accepted(self) -> bool:
        return self.classification == "completed"


@dataclass(frozen=True, slots=True)
class Card11LiveCloseoutVerification:
    operation_id: str
    classification: str
    preauthorization_reference_digest: str
    authorization_reference_digest: str
    source_snapshot_digest: str
    research_control_digest: str
    backup_manifest_digest: str
    restore_verification_digest: str
    closeout_receipt_digest: str


def _verify_card11_live_retained_source(
    *,
    repo_root: Path | str,
    plan: Card11ActivationPlan,
) -> Any:
    """Reopen and independently bind the complete retained C11-H source."""

    try:
        root = Path(repo_root).resolve(strict=True)
    except OSError as exc:
        raise Card11LifecycleError(
            "card11_live_closeout_source_invalid",
            "Card-11 retained repository source is absent",
        ) from exc
    result = load_legacy_campaign_snapshot_from_git_commit(
        root,
        str(plan.document["source_commit"]),
    )
    if not result.ok or result.value is None:
        failure = result.failure
        detail = getattr(failure, "message", "canonical source validation failed")
        raise Card11LifecycleError(
            "card11_live_closeout_source_invalid",
            f"Card-11 retained canonical source could not be reopened: {detail}",
        )
    source = result.value
    vector = source.authority_vector
    canonical = source.canonical_snapshot
    expected_state_path = (root / CANONICAL_STATE_REPO_PATH).resolve()
    manifest = tuple(plan.document["import_manifest"])
    project_id = canonical.state.get("project", {}).get("id")
    if (
        vector.source_commit != plan.document["source_commit"]
        or vector.canonical_state_path != CANONICAL_STATE_REPO_PATH
        or canonical.authorized_path != expected_state_path
        or canonical.raw_sha256 != plan.document["canonical_state_sha256"]
        or project_id != plan.document["project_id"]
        or project_id != plan.document["canonical_project_ref"]
        or _digest(vector.to_mapping())
        != plan.document["canonical_authority_digest"]
        or str(vector.campaign_path) != plan.document["campaign_path"]
        or source.campaign_path
        != (root / str(plan.document["campaign_path"])).resolve()
        or source.campaign_sha256 != plan.document["campaign_sha256"]
        or source.control.get("campaign_schema_version")
        != plan.document["campaign_schema_version"]
        or source.control.get("campaign_status") != plan.document["campaign_status"]
        or str(vector.protocol_path) != plan.document["protocol_path"]
        or source.protocol_path
        != (root / str(plan.document["protocol_path"])).resolve()
        or source.protocol_sha256 != plan.document["protocol_sha256"]
        or manifest != (str(plan.document["campaign_path"]),)
        or _digest(list(manifest)) != plan.document["import_manifest_digest"]
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_source_binding_mismatch",
            "Card-11 retained canonical, Campaign, protocol, project, or import binding differs",
        )

    return source


def verify_card11_live_closeout(
    *,
    repo_root: Path | str,
    paths: TrustedLiveWorkspacePaths,
    operation_id: str,
) -> Card11LiveCloseoutVerification:
    """Independently reread and fail closed on one retained C11-H closeout."""

    parent, plan, preauthorization = load_card11_live_preauthorization_reference(
        paths=paths,
        operation_id=operation_id,
    )
    if (
        parent.document["exact_plan_sha256"] != plan.digest_sha256
        or plan.document["purpose"] != "live_activation"
        or plan.document["actor_role"] != "task_explicit_agent_operator"
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_plan_mismatch",
            "Card-11 live closeout parent or plan is not the approved C11-H pair",
        )
    operation = paths.control.for_operation(operation_id)
    authorization = _read_object(operation.authorization_reference)
    closeout = _read_object(operation.closeout)
    if set(authorization) != _LIVE_AUTHORIZATION_REFERENCE_KEYS:
        raise Card11LifecycleError(
            "card11_live_closeout_authorization_reference_invalid",
            "Card-11 post-capability authorization reference is not exact",
        )
    checkpoint_parts = str(authorization.get("approval_checkpoint_ref", "")).split(
        ":"
    )
    if (
        authorization.get("schema_version")
        != "mathematical_research.card11_live_authorization_reference.v1"
        or authorization.get("operation_id") != operation_id
        or authorization.get("project_id") != plan.document["project_id"]
        or authorization.get("operation_purpose") != "live_activation"
        or authorization.get("activation_plan_digest") != plan.digest_sha256
        or authorization.get("source_commit") != plan.document["source_commit"]
        or len(checkpoint_parts) != 3
        or checkpoint_parts[0] != "live-approval-checkpoint"
        or checkpoint_parts[1] != preauthorization["approval_request_id"]
        or authorization.get("live_activation_authorized") is not True
        or authorization.get("c11_h_authorized") is not True
        or authorization.get("c12_plus_authorized") is not False
        or authorization.get("local_workspace_effect")
        != CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
        or any(
            authorization.get(effect) != "none"
            for effect in (
                "provider_effect",
                "public_effect",
                "canonical_effect",
                "coordination_effect",
                "mathematical_effect",
            )
        )
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_authorization_reference_invalid",
            "Card-11 post-capability authorization reference is stale or widened",
        )
    preauthorization_digest = str(preauthorization["receipt_sha256"])
    authorization_digest = hashlib.sha256(
        operation.authorization_reference.read_bytes()
    ).hexdigest()
    if (
        closeout.get("schema_version")
        != "mathematical_research.card11_closeout.v2"
        or closeout.get("operation_id") != operation_id
        or closeout.get("project_id") != plan.document["project_id"]
        or closeout.get("operation_purpose") != "live_activation"
        or closeout.get("activation_plan_digest") != plan.digest_sha256
        or closeout.get("preauthorization_reference_digest")
        != preauthorization_digest
        or closeout.get("authorization_reference_digest")
        != authorization_digest
        or closeout.get("permit_digest") != authorization.get("permit_digest")
        or closeout.get("lifecycle") != "completed"
        or any(
            closeout.get(effect) != "none"
            for effect in (
                "canonical_effect",
                "coordination_effect",
                "mathematical_effect",
            )
        )
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_receipt_invalid",
            "Card-11 live closeout receipt is absent, stale, or widened",
        )
    readback_document = closeout.get("readback_body")
    if not isinstance(readback_document, Mapping):
        raise Card11LifecycleError(
            "card11_live_closeout_readback_invalid",
            "Card-11 live closeout readback is absent",
        )
    try:
        readback = compose_card11_activation_readback(readback_document)
    except (TypeError, ValueError) as exc:
        raise Card11LifecycleError(
            "card11_live_closeout_readback_invalid",
            "Card-11 live closeout readback is invalid",
        ) from exc
    if (
        readback.document["schema_version"]
        != "mathematical_research.card11_readback_body.v2"
        or closeout.get("readback_body_digest") != readback.digest_sha256
        or readback.document["preauthorization_reference_digest"]
        != preauthorization_digest
        or readback.document["authorization_reference_digest"]
        != authorization_digest
        or readback.document["activation_plan_digest"] != plan.digest_sha256
        or readback.document["permit_digest"]
        != authorization.get("permit_digest")
        or readback.document["approval_capability_digest"]
        != authorization.get("approval_capability_digest")
        or readback.document["approval_checkpoint_ref"]
        != authorization.get("approval_checkpoint_ref")
        or readback.document["source_commit"] != plan.document["source_commit"]
        or readback.document["canonical_before_sha256"]
        != plan.document["canonical_state_sha256"]
        or readback.document["campaign_before_sha256"]
        != plan.document["campaign_sha256"]
        or readback.document["protocol_before_sha256"]
        != plan.document["protocol_sha256"]
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_readback_invalid",
            "Card-11 live readback does not bind the references, source, or plan",
        )
    retained_source = _verify_card11_live_retained_source(
        repo_root=repo_root,
        plan=plan,
    )
    if (
        readback.document["canonical_after_sha256"]
        != retained_source.canonical_snapshot.raw_sha256
        or readback.document["campaign_after_sha256"]
        != retained_source.campaign_sha256
        or readback.document["protocol_after_sha256"]
        != retained_source.protocol_sha256
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_source_changed",
            "Card-11 canonical, Campaign, or protocol source changed after activation",
        )
    from .workspace_recovery import verify_backup_set
    from .workspace_store import WorkspaceStore

    store = WorkspaceStore.open(
        WorkspacePaths.from_root(paths.workspace.root),
        expected_project_id=str(plan.document["project_id"]),
    )
    snapshot = store.read_card11_workspace_snapshot()
    snapshot.verify_issued()
    control = store.read_research_control_snapshot()
    control.verify_issued()
    control_source = control.source_snapshot.document
    started = _read_object(operation.started)
    expected_lease_scope = {
        "project_id": plan.document["project_id"],
        "trusted_base_identity": paths.known_folder_base_identity,
        "logical_root_suffix": paths.root_relative_suffix,
    }
    expected_lease_scope_digest = _digest(expected_lease_scope)
    if (
        plan.document["trusted_base_identity"] != paths.known_folder_base_identity
        or plan.document["relative_parent_suffix"] != paths.parent_relative_suffix
        or plan.document["relative_root_suffix"] != paths.root_relative_suffix
        or started.get("schema_version")
        != "mathematical_research.card11_started.v1"
        or started.get("operation_id") != operation_id
        or started.get("project_id") != plan.document["project_id"]
        or started.get("activation_plan_digest") != plan.digest_sha256
        or started.get("trusted_base_identity") != paths.known_folder_base_identity
        or started.get("relative_parent_suffix") != paths.parent_relative_suffix
        or started.get("relative_root_suffix") != paths.root_relative_suffix
        or started.get("source_commit") != plan.document["source_commit"]
        or started.get("campaign_sha256") != plan.document["campaign_sha256"]
        or started.get("protocol_sha256") != plan.document["protocol_sha256"]
        or started.get("canonical_authority_digest")
        != plan.document["canonical_authority_digest"]
        or started.get("import_manifest_digest")
        != plan.document["import_manifest_digest"]
        or started.get("lease_scope_digest") != expected_lease_scope_digest
        or not isinstance(started.get("lease_id"), str)
        or closeout.get("lease_scope_digest") != expected_lease_scope_digest
        or closeout.get("lease_id") != started.get("lease_id")
        or snapshot.lease_scope_digest != expected_lease_scope_digest
        or snapshot.lease_id != started.get("lease_id")
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_lease_binding_invalid",
            "Card-11 lease, started receipt, snapshot, closeout, plan, or path differs",
        )
    try:
        released_lease = verify_released_kernel_lease(
            paths.control.activation_lock,
            format_name="mathematical-research-card11-activation-v1",
            scope=expected_lease_scope,
            expected_lease_id=str(started["lease_id"]),
            require_pristine_predecessor=True,
        )
    except Exception as exc:
        raise Card11LifecycleError(
            "card11_live_closeout_lease_not_released",
            "Card-11 activation lease is not one exact released first-root lease",
        ) from exc
    if released_lease.scope_sha256 != expected_lease_scope_digest:
        raise Card11LifecycleError(
            "card11_live_closeout_lease_binding_invalid",
            "Card-11 released lease scope digest differs from the plan",
        )
    if (
        snapshot.operation_id != operation_id
        or snapshot.activation_plan_digest != plan.digest_sha256
        or snapshot.lifecycle != "quiesced"
        or snapshot.current_writer_epoch is not None
        or snapshot.writer_epoch_high_watermark != 1
        or snapshot.project_commit != 1
        or snapshot.source_quiesced_digest is None
        or snapshot.campaign_observation_digest is None
        or snapshot.administrative_closure_digest is None
        or snapshot.strategy_record_count != 0
        or any(snapshot.launch_capable_record_counts.values())
        or control.current_writer_epoch is not None
        or control.writer_epoch_high_watermark != 1
        or control.project_commit != 1
        or control.mission_bundle_sha256 is not None
        or control_source.get("mission") is not None
        or any(
            control_source.get(name)
            for name in (
                "strategies",
                "contexts",
                "sessions",
                "settlements",
                "resolution_requirements",
                "satisfaction_uses",
                "holds",
                "reservations",
                "a1_intakes",
            )
        )
        or control_source.get("coordination_owner") != "campaign_v4"
        or control_source.get("launch_control", {}).get("adapter_state")
        != "inactive"
        or control.projection.payload.get("coordination_owner") != "campaign_v4"
        or snapshot.canonical_authority_digest
        != plan.document["canonical_authority_digest"]
        or control.canonical_authority_digest
        != plan.document["canonical_authority_digest"]
        or readback.document["source_snapshot_digest"]
        != snapshot.snapshot_sha256
        or readback.document["source_quiesced_digest"]
        != snapshot.source_quiesced_digest
        or readback.document["research_control_digest"] != control.digest_sha256
        or tuple(readback.document["fresh_process_snapshot_digests"])
        != (snapshot.snapshot_sha256, snapshot.snapshot_sha256)
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_workspace_invalid",
            "Card-11 live workspace or ResearchControl is not quiesced and inert",
        )
    for _ in range(2):
        reopened = WorkspaceStore.open(
            WorkspacePaths.from_root(paths.workspace.root),
            expected_project_id=str(plan.document["project_id"]),
        ).read_card11_workspace_snapshot()
        reopened.verify_issued()
        if reopened.snapshot_sha256 != snapshot.snapshot_sha256:
            raise Card11LifecycleError(
                "card11_live_closeout_fresh_read_mismatch",
                "Card-11 independent workspace rereads disagree",
            )
    backup = verify_backup_set(
        paths.workspace.backups / f"card11-{operation_id}"
    )
    if (
        backup.manifest.manifest_sha256
        != readback.document["backup_manifest_digest"]
        or closeout.get("backup_manifest_digest")
        != backup.manifest.manifest_sha256
        or closeout.get("restore_verification_digest")
        != readback.document["restore_verification_digest"]
    ):
        raise Card11LifecycleError(
            "card11_live_closeout_backup_invalid",
            "Card-11 live backup or restore evidence is not bound",
        )
    classification = classify_card11_bootstrap(
        paths, operation_id=operation_id
    )
    if classification.classification != "completed":
        raise Card11LifecycleError(
            "card11_live_closeout_not_completed",
            classification.reason,
        )
    return Card11LiveCloseoutVerification(
        operation_id=operation_id,
        classification=classification.classification,
        preauthorization_reference_digest=preauthorization_digest,
        authorization_reference_digest=authorization_digest,
        source_snapshot_digest=snapshot.snapshot_sha256,
        research_control_digest=control.digest_sha256,
        backup_manifest_digest=backup.manifest.manifest_sha256,
        restore_verification_digest=str(
            readback.document["restore_verification_digest"]
        ),
        closeout_receipt_digest=hashlib.sha256(
            operation.closeout.read_bytes()
        ).hexdigest(),
    )


def classify_card11_bootstrap(
    paths: TrustedLiveWorkspacePaths,
    *,
    operation_id: str,
) -> Card11BootstrapState:
    """Classify every persisted bootstrap pair without retrying or mutating it."""

    operation = paths.control.for_operation(operation_id)
    operation_directory_present = (
        operation.root.is_dir() and not operation.root.is_symlink()
    )
    operation_path_present = operation.root.exists() or operation.root.is_symlink()
    started_present = operation.started.is_file() and not operation.started.is_symlink()
    root_present = paths.workspace.root.is_dir() and not paths.workspace.root.is_symlink()
    database_present = paths.workspace.database.is_file() and not paths.workspace.database.is_symlink()
    closeout_present = operation.closeout.is_file() and not operation.closeout.is_symlink()
    preauthorization_present = (
        operation.preauthorization_reference.is_file()
        and not operation.preauthorization_reference.is_symlink()
    )
    if operation_path_present and not operation_directory_present:
        classification, reason = (
            "ambiguous_operation_path",
            "operation path exists but is not a plain directory",
        )
    elif not started_present and not root_present and operation_directory_present:
        if preauthorization_present:
            try:
                load_card11_live_preauthorization_reference(
                    paths=paths, operation_id=operation_id
                )
                if (
                    {item.name for item in operation.root.iterdir()}
                    == {operation.preauthorization_reference.name}
                ):
                    classification, reason = (
                        "authorized_unstarted",
                        "exact live preauthorization reference exists without a started receipt",
                    )
                else:
                    classification, reason = (
                        "ambiguous_preauthorization_reference",
                        "live preauthorization reference is malformed or mismatched",
                    )
            except Exception as exc:
                classification, reason = (
                    "ambiguous_preauthorization_reference",
                    f"live preauthorization reference is unreadable: {type(exc).__name__}",
                )
        else:
            classification, reason = (
                "incomplete_operation_directory",
                "operation directory exists without a durable started receipt",
            )
    elif not started_present and not root_present:
        classification, reason = "absent", "no started receipt and no root"
    elif started_present and not root_present:
        classification, reason = (
            "incomplete_started_only",
            "permit was consumed but no root was initialized",
        )
    elif not started_present and root_present:
        classification, reason = (
            "ambiguous_root_without_started",
            "root exists without its parent started receipt",
        )
    elif root_present and not database_present:
        classification, reason = (
            "incomplete_partial_root",
            "root exists without a complete workspace database",
        )
    else:
        try:
            from .workspace_store import WorkspaceStore

            store = WorkspaceStore.open(
                WorkspacePaths.from_root(paths.workspace.root),
                expected_project_id=(
                    str(_read_object(operation.started).get("project_id"))
                ),
            )
            snapshot = store.read_card11_workspace_snapshot()
            started = _read_object(operation.started)
            started_digest = hashlib.sha256(operation.started.read_bytes()).hexdigest()
            current_root_identity = WorkspacePaths.from_root(
                paths.workspace.root
            ).root_identity
            current_parent_identity = WorkspacePaths.from_root(
                paths.direct_parent
            ).root_identity
            started_matches = (
                started.get("schema_version")
                == "mathematical_research.card11_started.v1"
                and started.get("operation_id") == operation_id
                and started.get("project_id") == snapshot.project_id
                and started.get("activation_plan_digest")
                == snapshot.activation_plan_digest
                and started.get("permit_digest") == snapshot.permit_digest
                and started.get("grant_digest") == snapshot.grant_digest
                and started.get("lease_scope_digest") == snapshot.lease_scope_digest
                and started.get("lease_id") == snapshot.lease_id
                and started.get("trusted_base_identity")
                == snapshot.trusted_base_identity
                and started.get("relative_parent_suffix")
                == paths.parent_relative_suffix
                and started.get("relative_root_suffix") == paths.root_relative_suffix
                and started.get("source_commit") == snapshot.source_commit
                and started.get("campaign_sha256") == snapshot.campaign_sha256
                and started.get("protocol_sha256") == snapshot.protocol_sha256
                and started.get("canonical_authority_digest")
                == snapshot.canonical_authority_digest
                and started.get("import_manifest_digest")
                == snapshot.import_manifest_digest
                and all(
                    started.get(effect) == "none"
                    for effect in (
                        "canonical_effect",
                        "coordination_effect",
                        "mathematical_effect",
                    )
                )
                and snapshot.root_identity == current_root_identity
                and snapshot.direct_parent_identity == current_parent_identity
            )
            if snapshot.operation_id != operation_id or not started_matches:
                classification, reason = (
                    "ambiguous_binding_mismatch",
                    "started receipt, genesis, source, lease, or root binding differs",
                )
            elif closeout_present and (
                snapshot.lifecycle != "quiesced"
                or snapshot.source_quiesced_digest is None
            ):
                classification, reason = (
                    "ambiguous_closeout_without_quiescence",
                    "closeout exists without a quiesced source",
                )
            elif closeout_present:
                closeout = _read_object(operation.closeout)
                required_closeout_v1 = {
                    "schema_version",
                    "operation_id",
                    "project_id",
                    "activation_plan_digest",
                    "permit_digest",
                    "lease_scope_digest",
                    "lease_id",
                    "readback_body_digest",
                    "readback_body",
                    "source_snapshot_digest",
                    "source_quiesced_digest",
                    "backup_manifest_digest",
                    "restore_verification_digest",
                    "completed_at",
                    "lifecycle",
                    "canonical_effect",
                    "coordination_effect",
                    "mathematical_effect",
                }
                required_closeout_v2 = required_closeout_v1 | {
                    "operation_purpose",
                    "preauthorization_reference_digest",
                    "authorization_reference_digest",
                }
                readback_document = closeout.get("readback_body")
                readback = (
                    compose_card11_activation_readback(readback_document)
                    if isinstance(readback_document, Mapping)
                    else None
                )
                backup_digest = closeout.get("backup_manifest_digest")
                restore_digest = closeout.get("restore_verification_digest")
                closeout_schema = closeout.get("schema_version")
                is_live_closeout = (
                    closeout_schema == "mathematical_research.card11_closeout.v2"
                )
                authorization_reference_digest = None
                preauthorization_reference_digest = None
                if is_live_closeout:
                    preauthorization_reference_digest = (
                        hashlib.sha256(
                            operation.preauthorization_reference.read_bytes()
                        ).hexdigest()
                        if operation.preauthorization_reference.is_file()
                        and not operation.preauthorization_reference.is_symlink()
                        else None
                    )
                    authorization_reference_digest = (
                        hashlib.sha256(
                            operation.authorization_reference.read_bytes()
                        ).hexdigest()
                        if operation.authorization_reference.is_file()
                        and not operation.authorization_reference.is_symlink()
                        else None
                    )
                exact_closeout = (
                    (
                        (
                            not is_live_closeout
                            and set(closeout) == required_closeout_v1
                            and closeout_schema
                            == "mathematical_research.card11_closeout.v1"
                        )
                        or (
                            is_live_closeout
                            and set(closeout) == required_closeout_v2
                            and closeout.get("operation_purpose")
                            == "live_activation"
                            and closeout.get("preauthorization_reference_digest")
                            == preauthorization_reference_digest
                            and closeout.get("authorization_reference_digest")
                            == authorization_reference_digest
                        )
                    )
                    and closeout.get("operation_id") == operation_id
                    and closeout.get("project_id") == snapshot.project_id
                    and closeout.get("activation_plan_digest")
                    == snapshot.activation_plan_digest
                    and closeout.get("permit_digest") == snapshot.permit_digest
                    and closeout.get("lease_scope_digest")
                    == snapshot.lease_scope_digest
                    and closeout.get("lease_id") == snapshot.lease_id
                    and closeout.get("lifecycle") == "completed"
                    and all(
                        closeout.get(effect) == "none"
                        for effect in (
                            "canonical_effect",
                            "coordination_effect",
                            "mathematical_effect",
                        )
                    )
                    and readback is not None
                    and closeout.get("readback_body_digest")
                    == readback.digest_sha256
                    and readback.document["operation_id"] == operation_id
                    and readback.document["project_id"] == snapshot.project_id
                    and readback.document["source_commit"] == snapshot.source_commit
                    and readback.document["activation_plan_digest"]
                    == snapshot.activation_plan_digest
                    and readback.document["permit_digest"] == snapshot.permit_digest
                    and readback.document["started_receipt_digest"]
                    == started_digest
                    and readback.document["genesis_digest"]
                    == snapshot.genesis_digest
                    and readback.document["source_snapshot_digest"]
                    == snapshot.snapshot_sha256
                    and readback.document["source_quiesced_digest"]
                    == snapshot.source_quiesced_digest
                    and readback.document["backup_manifest_digest"] == backup_digest
                    and readback.document["restore_verification_digest"]
                    == restore_digest
                    and (
                        (
                            not is_live_closeout
                            and readback.document["schema_version"]
                            == "mathematical_research.card11_readback_body.v1"
                        )
                        or (
                            is_live_closeout
                            and readback.document["schema_version"]
                            == "mathematical_research.card11_readback_body.v2"
                            and readback.document["operation_purpose"]
                            == closeout.get("operation_purpose")
                            and readback.document[
                                "preauthorization_reference_digest"
                            ]
                            == preauthorization_reference_digest
                            and readback.document[
                                "authorization_reference_digest"
                            ]
                            == authorization_reference_digest
                        )
                    )
                    and closeout.get("source_snapshot_digest")
                    == snapshot.snapshot_sha256
                    and closeout.get("source_quiesced_digest")
                    == snapshot.source_quiesced_digest
                    and isinstance(backup_digest, str)
                    and re.fullmatch(r"[0-9a-f]{64}", backup_digest) is not None
                    and isinstance(restore_digest, str)
                    and re.fullmatch(r"[0-9a-f]{64}", restore_digest) is not None
                )
                if exact_closeout:
                    from .workspace_recovery import (
                        ExternalReconciliation,
                        RecoveryLifecycle,
                        RestoredWorkspace,
                        RestoreVerification,
                        verify_backup_set,
                        verify_restored_workspace,
                    )

                    backup = verify_backup_set(
                        paths.workspace.backups / f"card11-{operation_id}"
                    )
                    if backup.manifest.manifest_sha256 != backup_digest:
                        raise Card11LifecycleError(
                            "card11_backup_binding_mismatch",
                            "closeout and retained backup identify different generations",
                        )
                    retained = readback.document["retained_restore"]
                    reconciliation_data = retained["reconciliation"]
                    verification_data = retained["verification"]
                    if set(reconciliation_data) != {
                        "unresolved_attempt_ids",
                        "unknown_effect_attempt_ids",
                        "late_result_ids",
                        "unsettled_reservation_ids",
                        "persisted_state_sha256",
                        "blocks_takeover",
                    } or set(verification_data) != {
                        "restored_root_sha256",
                        "deletion_fence_sha256",
                        "read_only_seal_sha256",
                        "sqlite_integrity",
                        "evidence_count",
                        "verified_at",
                    }:
                        raise Card11LifecycleError(
                            "card11_restore_binding_mismatch",
                            "retained restore evidence fields are not exact",
                        )
                    relative_parts = retained["relative_path"].split("/")
                    restore_root = paths.workspace.root.joinpath(
                        *relative_parts
                    ).resolve(strict=True)
                    if (
                        restore_root.parent.resolve(strict=True)
                        != paths.workspace.recovery.resolve(strict=True)
                    ):
                        raise Card11LifecycleError(
                            "card11_restore_binding_mismatch",
                            "retained restore escaped the workspace recovery root",
                        )
                    reconciliation = ExternalReconciliation(
                        unresolved_attempt_ids=tuple(
                            reconciliation_data["unresolved_attempt_ids"]
                        ),
                        unknown_effect_attempt_ids=tuple(
                            reconciliation_data["unknown_effect_attempt_ids"]
                        ),
                        late_result_ids=tuple(
                            reconciliation_data["late_result_ids"]
                        ),
                        unsettled_reservation_ids=tuple(
                            reconciliation_data["unsettled_reservation_ids"]
                        ),
                        persisted_state_sha256=str(
                            reconciliation_data["persisted_state_sha256"]
                        ),
                    )
                    if reconciliation.blocks_takeover != reconciliation_data[
                        "blocks_takeover"
                    ]:
                        raise Card11LifecycleError(
                            "card11_restore_binding_mismatch",
                            "retained restore reconciliation changed",
                        )
                    verification = RestoreVerification(
                        restored_root_sha256=str(
                            verification_data["restored_root_sha256"]
                        ),
                        deletion_fence_sha256=str(
                            verification_data["deletion_fence_sha256"]
                        ),
                        read_only_seal_sha256=str(
                            verification_data["read_only_seal_sha256"]
                        ),
                        sqlite_integrity=str(verification_data["sqlite_integrity"]),
                        evidence_count=int(verification_data["evidence_count"]),
                        verified_at=str(verification_data["verified_at"]),
                    )
                    verify_restored_workspace(
                        RestoredWorkspace(
                            root=restore_root,
                            backup=backup,
                            lifecycle=RecoveryLifecycle.VERIFIED_READ_ONLY,
                            reconciliation=reconciliation,
                            verification=verification,
                        )
                    )
                    classification, reason = (
                        "completed",
                        "matching started, genesis, quiescence, backup, retained restore, readback, and closeout chain",
                    )
                else:
                    classification, reason = (
                        "ambiguous_closeout_mismatch",
                        "closeout does not bind the persisted source snapshot",
                    )
            else:
                classification, reason = (
                    "initialized_incomplete",
                    "root is initialized but terminal closeout is absent",
                )
        except Exception as exc:
            classification, reason = (
                "ambiguous_unreadable_root",
                f"persisted root cannot be reconciled: {type(exc).__name__}",
            )
    return Card11BootstrapState(
        classification=classification,
        operation_directory_present=operation_directory_present,
        started_present=started_present,
        root_present=root_present,
        database_present=database_present,
        closeout_present=closeout_present,
        operation_id=(
            operation_id
            if operation_directory_present or started_present or root_present
            else None
        ),
        reason=reason,
    )


@dataclass(frozen=True, slots=True)
class Card11ActivationReadbackBody:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer is not _READBACK_ISSUER:
            raise TypeError("Card11 readback bodies are lifecycle-composed")
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        required_v1 = {
            "schema_version",
            "operation_id",
            "project_id",
            "source_commit",
            "activation_plan_digest",
            "principal_attestation_digest",
            "approval_capability_digest",
            "approval_checkpoint_ref",
            "permit_digest",
            "started_receipt_digest",
            "genesis_digest",
            "source_quiesced_digest",
            "source_snapshot_digest",
            "fresh_process_snapshot_digests",
            "research_control_digest",
            "backup_manifest_digest",
            "restore_verification_digest",
            "retained_restore",
            "capacity_report_digests",
            "canonical_before_sha256",
            "canonical_after_sha256",
            "campaign_before_sha256",
            "campaign_after_sha256",
            "protocol_before_sha256",
            "protocol_after_sha256",
            "provider_effect",
            "public_effect",
            "live_root_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        }
        required_v2 = required_v1 | {
            "operation_purpose",
            "local_workspace_effect",
            "preauthorization_reference_digest",
            "authorization_reference_digest",
        }
        schema_version = frozen.get("schema_version")
        if (
            schema_version == "mathematical_research.card11_readback_body.v1"
            and set(frozen) != required_v1
        ) or (
            schema_version == "mathematical_research.card11_readback_body.v2"
            and set(frozen) != required_v2
        ) or schema_version not in {
            "mathematical_research.card11_readback_body.v1",
            "mathematical_research.card11_readback_body.v2",
        }:
            raise ValueError("Card11 activation-readback fields are not exact")
        retained_restore = frozen["retained_restore"]
        if (
            not isinstance(retained_restore, Mapping)
            or set(retained_restore)
            != {
                "schema_version",
                "relative_path",
                "lifecycle",
                "selected_live_root",
                "mission_auto_resume",
                "reconciliation",
                "verification",
            }
            or retained_restore["schema_version"]
            != "mathematical_research.card11_retained_restore.v1"
            or not isinstance(retained_restore["relative_path"], str)
            or not re.fullmatch(r"recovery/restore-[A-Za-z0-9_.-]+", retained_restore["relative_path"])
            or retained_restore["lifecycle"] != "verified_read_only"
            or retained_restore["selected_live_root"] is not False
            or retained_restore["mission_auto_resume"] is not False
            or not isinstance(retained_restore["reconciliation"], Mapping)
            or not isinstance(retained_restore["verification"], Mapping)
            or _digest(deep_thaw(retained_restore))
            != frozen["restore_verification_digest"]
        ):
            raise ValueError("Card11 retained restore evidence is invalid")
        for key in (
            "provider_effect",
            "public_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            if frozen[key] != "none":
                raise ValueError("Card11 readback cannot claim a forbidden effect")
        if schema_version == "mathematical_research.card11_readback_body.v1":
            if frozen["live_root_effect"] != "none":
                raise ValueError("Card11 v1 readback cannot claim a live-root effect")
        elif (
            frozen["operation_purpose"] != "live_activation"
            or frozen["live_root_effect"] != CARD11_LIVE_ROOT_EFFECT
            or deep_thaw(frozen["local_workspace_effect"])
            != CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
            or any(
                not isinstance(frozen[key], str)
                or re.fullmatch(r"[0-9a-f]{64}", str(frozen[key])) is None
                for key in (
                    "preauthorization_reference_digest",
                    "authorization_reference_digest",
                )
            )
        ):
            raise ValueError("Card11 v2 readback has the wrong bounded local effect")
        if (
            frozen["canonical_before_sha256"] != frozen["canonical_after_sha256"]
            or frozen["campaign_before_sha256"] != frozen["campaign_after_sha256"]
            or frozen["protocol_before_sha256"] != frozen["protocol_after_sha256"]
        ):
            raise ValueError("Card11 readback detects source-authority mutation")
        snapshots = tuple(frozen["fresh_process_snapshot_digests"])
        if len(snapshots) != 2 or any(
            item != frozen["source_snapshot_digest"] for item in snapshots
        ):
            raise ValueError("Card11 fresh-process snapshots are not identical")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 readback digest differs from its body")

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        result = deep_thaw(self.document)
        if include_digest:
            result["digest_sha256"] = self.digest_sha256
        return result


def compose_card11_activation_readback(
    document: Mapping[str, Any],
) -> Card11ActivationReadbackBody:
    copied = deep_thaw(deep_freeze(document))
    return Card11ActivationReadbackBody(
        document=copied,
        digest_sha256=_digest(copied),
        _issuer=_READBACK_ISSUER,
    )


def create_card11_closeout_receipt(
    *,
    paths: TrustedLiveWorkspacePaths,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    held_lease: HeldKernelLease,
    readback: Card11ActivationReadbackBody,
) -> Mapping[str, Any]:
    held_lease.assert_held()
    permit.verify_issued()
    if (
        readback.document["operation_id"] != permit.operation_id
        or readback.document["activation_plan_digest"] != plan.digest_sha256
        or readback.document["permit_digest"] != permit.digest_sha256
    ):
        raise Card11LifecycleError(
            "card11_closeout_binding_mismatch",
            "Card-11 closeout inputs identify different operations",
        )
    operation = paths.control.for_operation(permit.operation_id)
    started = _read_object(operation.started)
    if started.get("activation_plan_digest") != plan.digest_sha256:
        raise Card11LifecycleError(
            "card11_closeout_started_mismatch", "Card-11 started receipt changed"
        )
    is_live = plan.document["purpose"] == "live_activation"
    if is_live != (
        readback.document["schema_version"]
        == "mathematical_research.card11_readback_body.v2"
    ):
        raise Card11LifecycleError(
            "card11_closeout_purpose_mismatch",
            "Card-11 closeout purpose and readback schema differ",
        )
    preauthorization_reference_digest: str | None = None
    authorization_reference_digest: str | None = None
    if is_live:
        _parent, _loaded_plan, preauthorization = (
            load_card11_live_preauthorization_reference(
                paths=paths,
                operation_id=permit.operation_id,
            )
        )
        checkpoint_parts = permit.approval_checkpoint_ref.split(":")
        authorization_reference = _read_object(operation.authorization_reference)
        if (
            _loaded_plan.digest_sha256 != plan.digest_sha256
            or len(checkpoint_parts) != 3
            or checkpoint_parts[0] != "live-approval-checkpoint"
            or checkpoint_parts[1]
            != preauthorization["approval_request_id"]
            or set(authorization_reference) != _LIVE_AUTHORIZATION_REFERENCE_KEYS
            or authorization_reference.get("operation_id") != permit.operation_id
            or authorization_reference.get("activation_plan_digest")
            != plan.digest_sha256
            or authorization_reference.get("permit_digest") != permit.digest_sha256
            or authorization_reference.get("operation_purpose") != "live_activation"
        ):
            raise Card11LifecycleError(
                "card11_closeout_authorization_reference_mismatch",
                "Card-11 live authorization reference differs from closeout",
            )
        preauthorization_reference_digest = str(
            preauthorization["receipt_sha256"]
        )
        authorization_reference_digest = hashlib.sha256(
            operation.authorization_reference.read_bytes()
        ).hexdigest()
        if (
            readback.document["preauthorization_reference_digest"]
            != preauthorization_reference_digest
            or readback.document["authorization_reference_digest"]
            != authorization_reference_digest
        ):
            raise Card11LifecycleError(
                "card11_closeout_authorization_reference_mismatch",
                "Card-11 live readback reference digests differ from disk",
            )
    body = {
        "schema_version": (
            "mathematical_research.card11_closeout.v2"
            if is_live
            else "mathematical_research.card11_closeout.v1"
        ),
        "operation_id": permit.operation_id,
        "project_id": permit.project_id,
        "activation_plan_digest": plan.digest_sha256,
        "permit_digest": permit.digest_sha256,
        "lease_scope_digest": held_lease.scope_sha256,
        "lease_id": held_lease.lease_id,
        "readback_body_digest": readback.digest_sha256,
        "readback_body": deep_thaw(readback.document),
        "source_snapshot_digest": readback.document["source_snapshot_digest"],
        "source_quiesced_digest": readback.document["source_quiesced_digest"],
        "backup_manifest_digest": readback.document["backup_manifest_digest"],
        "restore_verification_digest": readback.document[
            "restore_verification_digest"
        ],
        "completed_at": _now(),
        "lifecycle": "completed",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    if is_live:
        body["operation_purpose"] = "live_activation"
        body["preauthorization_reference_digest"] = (
            preauthorization_reference_digest
        )
        body["authorization_reference_digest"] = authorization_reference_digest
    closeout_digest = _write_exclusive(operation.closeout, body)
    return MappingProxyType({**body, "receipt_sha256": closeout_digest})


__all__ = [
    "Card11ActivationReadbackBody",
    "Card11BootstrapState",
    "Card11CapacityReport",
    "Card11LiveCloseoutVerification",
    "Card11LifecycleError",
    "Card11ProvisioningGrant",
    "check_card11_capacity",
    "classify_card11_bootstrap",
    "compose_card11_activation_readback",
    "create_card11_closeout_receipt",
    "create_card11_live_authorization_reference",
    "create_card11_live_preauthorization_reference",
    "create_card11_started_receipt",
    "exchange_card11_provisioning_grant",
    "load_card11_live_preauthorization_reference",
    "prepare_card11_control_paths",
    "reconstruct_card11_live_closeout_paths",
    "verify_card11_live_closeout",
    "verify_card11_live_preauthorization_reference",
]
