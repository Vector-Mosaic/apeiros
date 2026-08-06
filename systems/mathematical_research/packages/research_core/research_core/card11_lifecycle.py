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

from .card11_activation import (
    Card11ActivationPermit,
    Card11ActivationPlan,
    ProvisioningCapability,
    _issue_provisioning_capability,
)
from .json_support import (
    canonical_json_bytes,
    loads_strict_json_bytes,
)
from .research_model import deep_freeze, deep_thaw
from .workspace_operation_lease import HeldKernelLease
from .workspace_paths import TrustedLiveWorkspacePaths, WorkspacePaths


_GRANT_ISSUER = object()
_READBACK_ISSUER = object()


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
    if operation_path_present and not operation_directory_present:
        classification, reason = (
            "ambiguous_operation_path",
            "operation path exists but is not a plain directory",
        )
    elif not started_present and not root_present and operation_directory_present:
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
                required_closeout = {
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
                readback_document = closeout.get("readback_body")
                readback = (
                    compose_card11_activation_readback(readback_document)
                    if isinstance(readback_document, Mapping)
                    else None
                )
                backup_digest = closeout.get("backup_manifest_digest")
                restore_digest = closeout.get("restore_verification_digest")
                exact_closeout = (
                    set(closeout) == required_closeout
                    and closeout.get("schema_version")
                    == "mathematical_research.card11_closeout.v1"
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
        required = {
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
        if set(frozen) != required:
            raise ValueError("Card11 activation-readback fields are not exact")
        if frozen["schema_version"] != "mathematical_research.card11_readback_body.v1":
            raise ValueError("unsupported Card11 readback schema")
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
            "live_root_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            if frozen[key] != "none":
                raise ValueError("Card11 readback cannot claim an external effect")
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
    body = {
        "schema_version": "mathematical_research.card11_closeout.v1",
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
    closeout_digest = _write_exclusive(operation.closeout, body)
    return MappingProxyType({**body, "receipt_sha256": closeout_digest})


__all__ = [
    "Card11ActivationReadbackBody",
    "Card11BootstrapState",
    "Card11CapacityReport",
    "Card11LifecycleError",
    "Card11ProvisioningGrant",
    "check_card11_capacity",
    "classify_card11_bootstrap",
    "compose_card11_activation_readback",
    "create_card11_closeout_receipt",
    "create_card11_started_receipt",
    "exchange_card11_provisioning_grant",
    "prepare_card11_control_paths",
]
