"""Closed Card-11 activation values and process-local capability seals.

The module does not activate a live workspace.  It supplies the exact typed
values used by disposable Card-11 qualification and by the separately gated
live choreography.  Durable replay prevention remains a WorkspaceStore and
parent-scope receipt responsibility; these HMAC tags are only in-process
integrity boundaries.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .evidence_store import BlobRecord, ClosureManifest, EvidenceItemRevision
from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .workspace_paths import (
    PrincipalAttestation,
    TrustedLiveWorkspacePaths,
    verify_principal_attestation,
)


_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,191}$")
_PERMIT_SEAL = object()
_PERMIT_KEY = os.urandom(32)
_DESCENDANT_PROOF_SEAL = object()
_DESCENDANT_PROOF_KEY = os.urandom(32)
_LIVE_DESCENDANT_PROOF_SEAL = object()
_LIVE_DESCENDANT_PROOF_KEY = os.urandom(32)
_LIVE_AUTHORIZATION_LOCK = threading.Lock()
_CONSUMED_LIVE_AUTHORIZATION_PROOFS: set[str] = set()
_PROVISIONING_SEAL = object()
_PROVISIONING_KEY = os.urandom(32)
_STORE_CAPABILITY_SEAL = object()
_STORE_CAPABILITY_KEY = os.urandom(32)

CARD11_LIVE_ROOT_EFFECT = (
    "created_and_quiesced_default_rh_pre_cutover_observer_root"
)
CARD11_LIVE_LOCAL_WORKSPACE_EFFECT = {
    "root": CARD11_LIVE_ROOT_EFFECT,
    "control": "retained_started_closeout_and_authorization_reference",
    "backup": "retained_bound_backup",
    "restore": "retained_verified_read_only_side_by_side_restore",
}


class Card11ActivationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(f"{label} must be non-empty text")
    return value


def _require_digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _DIGEST_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _parse_time(value: str, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _digest(value: Mapping[str, Any] | Sequence[Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


_PLAN_KEYS = frozenset(
    {
        "schema_version",
        "operation_id",
        "project_id",
        "purpose",
        "execution_role",
        "actor",
        "actor_role",
        "approved_command",
        "host_identity",
        "principal_id",
        "principal_attestation_digest",
        "trusted_base_identity",
        "relative_parent_suffix",
        "relative_root_suffix",
        "direct_parent_identity",
        "direct_parent_expected_absent",
        "root_expected_absent",
        "source_commit",
        "campaign_path",
        "campaign_sha256",
        "campaign_schema_version",
        "campaign_status",
        "protocol_path",
        "protocol_sha256",
        "canonical_state_sha256",
        "canonical_authority_digest",
        "canonical_project_ref",
        "import_manifest",
        "import_manifest_digest",
        "retention_policy",
        "capacity_policy",
        "review_packet",
        "approval_packet_digest",
        "created_at",
        "expires_at",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    }
)

_LIVE_PLAN_KEYS = _PLAN_KEYS | {
    "stable_principal_identity",
    "stable_principal_ref",
}

_REVIEW_PACKET_KEYS = frozenset(
    {
        "schema_version",
        "gate",
        "purpose",
        "execution_role",
        "requested_action",
        "operation_id",
        "project_id",
        "source_commit",
        "campaign_path",
        "campaign_sha256",
        "protocol_path",
        "protocol_sha256",
        "canonical_state_sha256",
        "canonical_authority_digest",
        "principal_attestation_digest",
        "trusted_base_identity",
        "relative_parent_suffix",
        "relative_root_suffix",
        "direct_parent_identity",
        "direct_parent_expected_absent",
        "root_expected_absent",
        "import_manifest",
        "import_manifest_digest",
        "coordinator_and_writer_epochs",
        "owned_resources_cost_and_retention",
        "verification_and_independent_review",
        "backup_restore_and_failback",
        "unresolved_risks",
        "non_goals",
        "process_configuration",
        "live_activation_authorized",
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
        "safe_default",
    }
)

_PROCESS_FINDING_KEYS = frozenset(
    {
        "protocol_validity",
        "custody_and_exposure",
        "historical_regression",
        "blinded_capability",
        "matched_arm_interpretation",
        "hard_safety",
        "live_bootstrap_utility",
        "unresolved_objection",
    }
)

_STABLE_PRINCIPAL_KEYS = frozenset(
    {
        "platform_family",
        "host_name",
        "principal_name",
        "principal_sid",
        "session_id",
    }
)

_PREAUTHORIZATION_ENVELOPE_KEYS = frozenset(
    {
        "schema_version",
        "authorization_id",
        "gate",
        "purpose",
        "approval_mode",
        "project_id",
        "source_bindings",
        "principal_identity",
        "principal_ref",
        "path_scope",
        "allowed_effect",
        "retention_policy",
        "capacity_policy",
        "child_contract",
        "interruption_policy",
        "closeout_conditions",
        "created_at",
        "expires_at",
        "authorization_revision",
        "revocation_epoch",
        "live_activation_authorized",
        "c11_h_authorized",
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
        "safe_default",
    }
)

_SOURCE_BINDING_KEYS = frozenset(
    {
        "source_commit",
        "campaign_path",
        "campaign_sha256",
        "campaign_schema_version",
        "campaign_status",
        "protocol_path",
        "protocol_sha256",
        "canonical_state_sha256",
        "canonical_authority_digest",
        "canonical_project_ref",
        "import_manifest",
        "import_manifest_digest",
        "source_update_policy",
    }
)

_PATH_SCOPE_KEYS = frozenset(
    {
        "resource_scope",
        "host_identity",
        "disposable_base_path",
        "trusted_base_identity",
        "relative_parent_suffix",
        "relative_root_suffix",
        "direct_parent_identity",
        "direct_parent_expected_absent",
        "root_expected_absent",
    }
)

_ALLOWED_EFFECT_KEYS = frozenset(
    {
        "operator_commands",
        "store_commands",
        "operation_scope",
        "maximum_child_operations",
        "maximum_retry_count",
        "network_access",
    }
)

_CHILD_CONTRACT_KEYS = frozenset(
    {
        "activation_plan_schema_version",
        "review_packet_schema_version",
        "leaf_subject_schema_version",
        "leaf_subject_kind",
        "strict_descendant_required",
        "one_use_capability_required",
        "fresh_owner_revocation_check_required",
    }
)

_INTERRUPTION_POLICY_KEYS = frozenset(
    {
        "on_expiry",
        "on_revocation",
        "on_source_or_identity_drift",
        "on_integrity_failure",
    }
)

_DESCENDANT_PROOF_KEYS = frozenset(
    {
        "schema_version",
        "parent_authorization_id",
        "parent_envelope_sha256",
        "parent_authorization_revision",
        "expected_parent_revocation_epoch",
        "child_plan_sha256",
        "child_review_packet_sha256",
        "child_leaf_subject",
        "child_leaf_subject_sha256",
        "child_operation_id",
        "stable_principal_ref",
        "fresh_principal_attestation_digest",
        "source_commit",
        "trusted_base_identity",
        "relative_root_suffix",
        "child_created_at",
        "child_expires_at",
        "parent_expires_at",
        "narrowed_dimensions",
        "child_operation_count",
        "retry_count",
        "one_use_capability_required",
        "live_activation_authorized",
        "c11_h_authorized",
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    }
)

_LEAF_SUBJECT_KEYS = frozenset(
    {
        "schemaVersion",
        "kind",
        "packetSha256",
        "sourceCommit",
        "hostPrincipalRef",
        "command",
        "expiresAt",
        "nonce",
    }
)

_LIVE_AUTHORIZATION_ENVELOPE_KEYS = frozenset(
    {
        "schema_version",
        "authorization_id",
        "gate",
        "purpose",
        "approval_mode",
        "operation_id",
        "project_id",
        "exact_plan_sha256",
        "exact_review_packet_sha256",
        "source_bindings",
        "principal_identity",
        "principal_ref",
        "path_scope",
        "allowed_effect",
        "retention_policy",
        "capacity_policy",
        "child_contract",
        "interruption_policy",
        "closeout_conditions",
        "created_at",
        "expires_at",
        "authorization_revision",
        "revocation_epoch",
        "live_activation_authorized",
        "c11_h_authorized",
        "c12_plus_authorized",
        "local_workspace_effect",
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
        "safe_default",
    }
)

_LIVE_PATH_SCOPE_KEYS = frozenset(
    {
        "resource_scope",
        "host_identity",
        "trusted_base_identity",
        "relative_parent_suffix",
        "relative_root_suffix",
        "direct_parent_identity",
        "direct_parent_expected_absent",
        "root_expected_absent",
    }
)

_LIVE_DESCENDANT_PROOF_KEYS = frozenset(
    {
        "schema_version",
        "parent_authorization_id",
        "parent_envelope_sha256",
        "parent_authorization_revision",
        "expected_parent_revocation_epoch",
        "parent_exact_plan_sha256",
        "child_plan_sha256",
        "child_review_packet_sha256",
        "child_leaf_subject",
        "child_leaf_subject_sha256",
        "child_operation_id",
        "stable_principal_ref",
        "fresh_principal_attestation_digest",
        "source_commit",
        "trusted_base_identity",
        "relative_root_suffix",
        "child_created_at",
        "child_expires_at",
        "parent_expires_at",
        "narrowed_dimensions",
        "child_operation_count",
        "retry_count",
        "one_use_capability_required",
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

_LIVE_LEAF_SUBJECT_KEYS = frozenset(
    {
        "schemaVersion",
        "kind",
        "packetSha256",
        "planSha256",
        "sourceCommit",
        "hostPrincipalRef",
        "command",
        "expiresAt",
        "nonce",
    }
)

_LIVE_NARROWED_DIMENSIONS = (
    "fresh_process_principal_attestation",
    "trusted_default_root_reresolution",
    "leaf_subject_nonce",
    "one_use_descendant_capability",
)

_CLOSEOUT_CONDITIONS = (
    "one_disposable_generation_completed",
    "writer_epoch_one_quiesced",
    "bound_backup_verified",
    "side_by_side_restore_verified_read_only",
    "two_fresh_process_snapshots_agree",
    "all_external_and_mathematical_effects_none",
)

_NARROWED_DIMENSIONS = (
    "operation_id",
    "fresh_process_principal_attestation",
    "activation_plan_digest",
    "review_packet_digest",
    "leaf_subject_nonce",
    "child_expiry",
)

_EXPECTED_PROCESS_FINDINGS_BASE = {
    "protocol_validity": {
        "status": "source_digest_bound_only",
        "finding": "qualification imports no mathematical validity conclusion",
    },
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


def _expected_process_findings(execution_role: str) -> dict[str, Any]:
    findings = deep_thaw(deep_freeze(_EXPECTED_PROCESS_FINDINGS_BASE))
    if execution_role == "human_boundary_dry_run":
        findings["custody_and_exposure"] = {
            "status": "local_human_disposable_only",
            "finding": "no restricted corpus, provider, or public exposure",
        }
    elif execution_role == "software_replica":
        findings["custody_and_exposure"] = {
            "status": "software_replica_disposable_only",
            "finding": (
                "test-attested software evidence cannot satisfy the separate "
                "local-human boundary"
            ),
        }
    else:
        raise ValueError("Card11 execution role is unsupported")
    return findings


def stable_card11_principal_identity(
    principal_attestation: PrincipalAttestation,
) -> dict[str, Any]:
    """Project one fresh process attestation onto its stable OS-session identity."""

    verify_principal_attestation(principal_attestation)
    return {
        "platform_family": principal_attestation.platform_family,
        "host_name": principal_attestation.host_name,
        "principal_name": principal_attestation.principal_name,
        "principal_sid": principal_attestation.principal_sid,
        "session_id": principal_attestation.session_id,
    }


def stable_card11_principal_ref(principal_identity: Mapping[str, Any]) -> str:
    """Return the closed stable principal reference used by parent authority."""

    if not isinstance(principal_identity, Mapping) or set(principal_identity) != _STABLE_PRINCIPAL_KEYS:
        raise ValueError("Card11 stable principal identity fields are not exact")
    for key in ("platform_family", "host_name", "principal_name", "principal_sid"):
        _require_text(principal_identity[key], f"principal_identity.{key}")
    if principal_identity["platform_family"] != "windows":
        raise ValueError("Card11 stable principal identity must remain Windows-bound")
    session_id = principal_identity["session_id"]
    if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id < 0:
        raise ValueError("principal_identity.session_id must be a non-negative integer")
    return f"card11-principal:{_digest(dict(principal_identity))}"


@dataclass(frozen=True, slots=True)
class Card11QualificationAuthorizationEnvelope:
    """Finite non-executable C11-G parent authority approved before work."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if set(frozen) != _PREAUTHORIZATION_ENVELOPE_KEYS:
            raise ValueError("Card11 preauthorization-envelope fields are not exact")
        if (
            frozen["schema_version"]
            != "mathematical_research.card11_qualification_authorization_envelope.v1"
            or frozen["gate"] != "c11_g_inactive_disposable_qualification"
            or frozen["purpose"] != "disposable_qualification"
            or frozen["approval_mode"] != "planned_upfront_once"
        ):
            raise ValueError("Card11 preauthorization envelope has the wrong purpose")
        for key in ("authorization_id", "project_id"):
            value = _require_text(frozen[key], key)
            if not _ID_RE.fullmatch(value):
                raise ValueError(f"{key} is not a safe typed identifier")

        source = frozen["source_bindings"]
        if not isinstance(source, Mapping) or set(source) != _SOURCE_BINDING_KEYS:
            raise ValueError("Card11 preauthorization source bindings are not exact")
        for key in (
            "campaign_path",
            "campaign_status",
            "protocol_path",
            "canonical_project_ref",
        ):
            _require_text(source[key], f"source_bindings.{key}")
        if not _COMMIT_RE.fullmatch(str(source["source_commit"])):
            raise ValueError("Card11 preauthorization source commit is invalid")
        if source["campaign_schema_version"] != 4:
            raise ValueError("Card11 preauthorization requires Campaign schema v4")
        for key in (
            "campaign_sha256",
            "protocol_sha256",
            "canonical_state_sha256",
            "canonical_authority_digest",
            "import_manifest_digest",
        ):
            _require_digest(source[key], f"source_bindings.{key}")
        manifest = source["import_manifest"]
        if not isinstance(manifest, tuple) or tuple(manifest) != (source["campaign_path"],):
            raise ValueError("Card11 preauthorization import manifest is not exact")
        if _digest(list(manifest)) != source["import_manifest_digest"]:
            raise ValueError("Card11 preauthorization import-manifest digest is stale")
        if source["source_update_policy"] != "exact_current_pushed_commit_only":
            raise ValueError("Card11 preauthorization cannot admit source evolution")

        principal = frozen["principal_identity"]
        expected_principal_ref = stable_card11_principal_ref(principal)
        if frozen["principal_ref"] != expected_principal_ref:
            raise ValueError("Card11 preauthorization principal reference is stale")

        path_scope = frozen["path_scope"]
        if not isinstance(path_scope, Mapping) or set(path_scope) != _PATH_SCOPE_KEYS:
            raise ValueError("Card11 preauthorization path scope is not exact")
        if principal["host_name"] != path_scope["host_identity"]:
            raise ValueError("Card11 preauthorization host and path scope differ")
        if path_scope["resource_scope"] != "one_caller_owned_disposable_base":
            raise ValueError("Card11 preauthorization resource scope is not disposable-only")
        for key in (
            "host_identity",
            "disposable_base_path",
            "relative_parent_suffix",
            "relative_root_suffix",
        ):
            _require_text(path_scope[key], f"path_scope.{key}")
        _require_digest(path_scope["trusted_base_identity"], "path_scope.trusted_base_identity")
        parent_identity = path_scope["direct_parent_identity"]
        parent_absent = path_scope["direct_parent_expected_absent"]
        if not isinstance(parent_absent, bool) or not isinstance(
            path_scope["root_expected_absent"], bool
        ):
            raise ValueError("Card11 preauthorization absence bindings must be booleans")
        if parent_absent != (parent_identity is None):
            raise ValueError("Card11 preauthorization parent identity and absence disagree")
        if parent_identity is not None:
            _require_digest(parent_identity, "path_scope.direct_parent_identity")
        if path_scope["root_expected_absent"] is not True:
            raise ValueError("Card11 preauthorization requires one absent disposable root")

        effect = frozen["allowed_effect"]
        if not isinstance(effect, Mapping) or set(effect) != _ALLOWED_EFFECT_KEYS:
            raise ValueError("Card11 preauthorization effect boundary is not exact")
        if dict(effect) != {
            "operator_commands": ("qualify",),
            "store_commands": ("activate_campaign_observer",),
            "operation_scope": "one_disposable_generation",
            "maximum_child_operations": 1,
            "maximum_retry_count": 0,
            "network_access": "loopback_approval_broker_only",
        }:
            raise ValueError("Card11 preauthorization effect boundary is wider than C11-G")

        retention = frozen["retention_policy"]
        if not isinstance(retention, Mapping) or dict(retention) != {
            "automatic_delete": False,
            "policy": "retain_complete_restore_tested_generation",
        }:
            raise ValueError("Card11 preauthorization retention policy is not exact")
        capacity = frozen["capacity_policy"]
        if not isinstance(capacity, Mapping) or set(capacity) != {
            "maximum_root_bytes",
            "minimum_free_bytes",
            "worst_case_staging_backup_bytes",
        }:
            raise ValueError("Card11 preauthorization capacity policy is incomplete")
        if any(
            isinstance(capacity[name], bool)
            or not isinstance(capacity[name], int)
            or capacity[name] <= 0
            for name in capacity
        ):
            raise ValueError("Card11 preauthorization capacity bounds must be positive integers")

        child = frozen["child_contract"]
        if not isinstance(child, Mapping) or set(child) != _CHILD_CONTRACT_KEYS:
            raise ValueError("Card11 preauthorization child contract is not exact")
        if dict(child) != {
            "activation_plan_schema_version": "mathematical_research.card11_activation_plan.v1",
            "review_packet_schema_version": "mathematical_research.card11_pre_activation_packet.v1",
            "leaf_subject_schema_version": 1,
            "leaf_subject_kind": "card11_disposable_qualification_packet",
            "strict_descendant_required": True,
            "one_use_capability_required": True,
            "fresh_owner_revocation_check_required": True,
        }:
            raise ValueError("Card11 preauthorization child contract is unsupported")
        interruption = frozen["interruption_policy"]
        if not isinstance(interruption, Mapping) or set(interruption) != _INTERRUPTION_POLICY_KEYS:
            raise ValueError("Card11 preauthorization interruption policy is not exact")
        if dict(interruption) != {
            "on_expiry": "deny_child_issue_or_consume",
            "on_revocation": "deny_child_issue_or_consume",
            "on_source_or_identity_drift": "stop_before_child_issue",
            "on_integrity_failure": "stop_before_effect",
        }:
            raise ValueError("Card11 preauthorization interruption policy is unsafe")
        if tuple(frozen["closeout_conditions"]) != _CLOSEOUT_CONDITIONS:
            raise ValueError("Card11 preauthorization closeout conditions are incomplete")

        created = _parse_time(str(frozen["created_at"]), "created_at")
        expires = _parse_time(str(frozen["expires_at"]), "expires_at")
        validity_seconds = (expires - created).total_seconds()
        if validity_seconds < 300 or validity_seconds > 7200:
            raise ValueError("Card11 preauthorization validity must be from 5 through 120 minutes")
        if frozen["authorization_revision"] != 1 or frozen["revocation_epoch"] != 0:
            raise ValueError("Card11 preauthorization must begin at revision 1 and revocation epoch 0")
        for key in ("live_activation_authorized", "c11_h_authorized"):
            if frozen[key] is not False:
                raise ValueError("Card11 C11-G preauthorization cannot authorize C11-H")
        for key in (
            "provider_effect",
            "public_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            if frozen[key] != "none":
                raise ValueError("Card11 preauthorization must remain effect-neutral")
        if frozen["safe_default"] != "no_child_on_missing_rejected_expired_revoked_or_mismatched_parent":
            raise ValueError("Card11 preauthorization safe default is unsupported")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 preauthorization-envelope digest is stale")

    @classmethod
    def from_document(
        cls, document: Mapping[str, Any]
    ) -> "Card11QualificationAuthorizationEnvelope":
        copied = deep_thaw(deep_freeze(document))
        return cls(copied, _digest(copied))

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value

    def verify_current(self, *, now: datetime | None = None) -> None:
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if current >= _parse_time(str(self.document["expires_at"]), "expires_at"):
            raise Card11ActivationError(
                "card11_preauthorization_expired",
                "Card11 preauthorization envelope has expired",
            )


@dataclass(frozen=True, slots=True)
class Card11LiveActivationAuthorizationEnvelope:
    """Exact finite C11-H parent; it is evidence, never bearer authority."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if set(frozen) != _LIVE_AUTHORIZATION_ENVELOPE_KEYS:
            raise ValueError("Card11 live authorization-envelope fields are not exact")
        if (
            frozen["schema_version"]
            != "mathematical_research.card11_live_activation_authorization_envelope.v1"
            or frozen["gate"] != "c11_h_task_explicit_live_activation"
            or frozen["purpose"] != "live_activation"
            or frozen["approval_mode"] != "task_explicit_front_loaded_once"
        ):
            raise ValueError("Card11 live authorization envelope has the wrong purpose")
        for key in ("authorization_id", "operation_id", "project_id"):
            value = _require_text(frozen[key], key)
            if not _ID_RE.fullmatch(value):
                raise ValueError(f"{key} is not a safe typed identifier")
        for key in ("exact_plan_sha256", "exact_review_packet_sha256"):
            _require_digest(frozen[key], key)

        source = frozen["source_bindings"]
        if not isinstance(source, Mapping) or set(source) != _SOURCE_BINDING_KEYS:
            raise ValueError("Card11 live source bindings are not exact")
        if not _COMMIT_RE.fullmatch(str(source["source_commit"])):
            raise ValueError("Card11 live source commit is invalid")
        if source["campaign_schema_version"] != 4:
            raise ValueError("Card11 live activation requires Campaign schema v4")
        for key in (
            "campaign_sha256",
            "protocol_sha256",
            "canonical_state_sha256",
            "canonical_authority_digest",
            "import_manifest_digest",
        ):
            _require_digest(source[key], f"source_bindings.{key}")
        manifest = source["import_manifest"]
        if not isinstance(manifest, tuple) or tuple(manifest) != (source["campaign_path"],):
            raise ValueError("Card11 live import manifest is not exact")
        if _digest(list(manifest)) != source["import_manifest_digest"]:
            raise ValueError("Card11 live import-manifest digest is stale")
        if source["source_update_policy"] != "exact_current_pushed_commit_only":
            raise ValueError("Card11 live activation cannot admit source evolution")

        principal = frozen["principal_identity"]
        if frozen["principal_ref"] != stable_card11_principal_ref(principal):
            raise ValueError("Card11 live principal reference is stale")
        path_scope = frozen["path_scope"]
        if not isinstance(path_scope, Mapping) or set(path_scope) != _LIVE_PATH_SCOPE_KEYS:
            raise ValueError("Card11 live path scope is not exact")
        if (
            path_scope["resource_scope"] != "one_fixed_default_rh_live_root"
            or path_scope["host_identity"] != principal["host_name"]
            or path_scope["root_expected_absent"] is not True
        ):
            raise ValueError("Card11 live path scope is not the absent default root")
        _require_digest(path_scope["trusted_base_identity"], "path_scope.trusted_base_identity")
        for key in ("relative_parent_suffix", "relative_root_suffix"):
            _require_text(path_scope[key], f"path_scope.{key}")
        parent_identity = path_scope["direct_parent_identity"]
        if path_scope["direct_parent_expected_absent"] != (parent_identity is None):
            raise ValueError("Card11 live parent identity and absence disagree")
        if parent_identity is not None:
            _require_digest(parent_identity, "path_scope.direct_parent_identity")

        effect = frozen["allowed_effect"]
        if not isinstance(effect, Mapping) or dict(effect) != {
            "operator_commands": ("activate",),
            "store_commands": ("activate_campaign_observer",),
            "operation_scope": "one_live_generation",
            "maximum_child_operations": 1,
            "maximum_retry_count": 0,
            "network_access": "loopback_approval_broker_only",
        }:
            raise ValueError("Card11 live allowed effect is wider than C11-H")
        if dict(frozen["retention_policy"]) != {
            "automatic_delete": False,
            "policy": "retain_complete_restore_tested_generation",
        }:
            raise ValueError("Card11 live retention policy is not exact")
        capacity = frozen["capacity_policy"]
        if not isinstance(capacity, Mapping) or set(capacity) != {
            "maximum_root_bytes",
            "minimum_free_bytes",
            "worst_case_staging_backup_bytes",
        } or any(
            isinstance(capacity[name], bool)
            or not isinstance(capacity[name], int)
            or capacity[name] <= 0
            for name in capacity
        ):
            raise ValueError("Card11 live capacity policy is incomplete")
        if dict(frozen["child_contract"]) != {
            "activation_plan_schema_version": "mathematical_research.card11_activation_plan.v1",
            "review_packet_schema_version": "mathematical_research.card11_live_pre_activation_packet.v1",
            "leaf_subject_schema_version": 2,
            "leaf_subject_kind": "card11_live_activation_packet",
            "strict_descendant_required": True,
            "one_use_capability_required": True,
            "fresh_owner_revocation_check_required": True,
        }:
            raise ValueError("Card11 live child contract is unsupported")
        if dict(frozen["interruption_policy"]) != {
            "on_expiry": "deny_child_issue_or_consume",
            "on_revocation": "deny_child_issue_or_consume",
            "on_source_or_identity_drift": "stop_before_child_issue",
            "on_integrity_failure": "stop_before_effect_and_retain_incomplete_state",
        }:
            raise ValueError("Card11 live interruption policy is unsafe")
        if tuple(frozen["closeout_conditions"]) != (
            "one_default_live_generation_completed",
            "writer_epoch_one_quiesced",
            "bound_backup_verified",
            "side_by_side_restore_verified_read_only",
            "two_fresh_process_snapshots_agree",
            "authorization_reference_retained",
            "all_nonlocal_and_mathematical_effects_none",
        ):
            raise ValueError("Card11 live closeout conditions are incomplete")
        created = _parse_time(str(frozen["created_at"]), "created_at")
        expires = _parse_time(str(frozen["expires_at"]), "expires_at")
        if (expires - created).total_seconds() < 300 or (expires - created).total_seconds() > 7200:
            raise ValueError("Card11 live authorization validity must be 5 through 120 minutes")
        if frozen["authorization_revision"] != 1 or frozen["revocation_epoch"] != 0:
            raise ValueError("Card11 live authorization revision is invalid")
        if (
            frozen["live_activation_authorized"] is not True
            or frozen["c11_h_authorized"] is not True
            or frozen["c12_plus_authorized"] is not False
            or deep_thaw(frozen["local_workspace_effect"])
            != CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
        ):
            raise ValueError("Card11 live authorization has the wrong authority ceiling")
        for key in (
            "provider_effect",
            "public_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            if frozen[key] != "none":
                raise ValueError("Card11 live authorization cannot claim a nonlocal effect")
        if frozen["safe_default"] != "no_live_effect_on_missing_rejected_expired_revoked_mismatched_or_interrupted_authority":
            raise ValueError("Card11 live authorization safe default is unsupported")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 live authorization-envelope digest is stale")

    @classmethod
    def from_document(
        cls, document: Mapping[str, Any]
    ) -> "Card11LiveActivationAuthorizationEnvelope":
        copied = deep_thaw(deep_freeze(document))
        return cls(copied, _digest(copied))

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value

    def verify_current(self, *, now: datetime | None = None) -> None:
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if current >= _parse_time(str(self.document["expires_at"]), "expires_at"):
            raise Card11ActivationError(
                "card11_live_authorization_expired",
                "Card11 live authorization envelope has expired",
            )


def _validate_live_review_packet(review: Any, plan: Mapping[str, Any]) -> None:
    if not isinstance(review, Mapping) or set(review) != _REVIEW_PACKET_KEYS:
        raise ValueError("Card11 live review-packet fields are not exact")
    if (
        review["schema_version"]
        != "mathematical_research.card11_live_pre_activation_packet.v1"
        or review["gate"] != "c11_h_task_explicit_live_activation"
        or review["purpose"] != "live_activation"
        or review["execution_role"] != "live_activation"
        or review["live_activation_authorized"] is not True
        or review["safe_default"]
        != "no_live_effect_on_missing_rejected_expired_revoked_mismatched_or_interrupted_authority"
    ):
        raise ValueError("Card11 live review packet is not the C11-H gate")
    if dict(review["requested_action"]) != {
        "operator_command": "activate",
        "store_command": "activate_campaign_observer",
        "scope": "one_live_generation",
        "retry_count": 0,
    }:
        raise ValueError("Card11 live review action is not exact")
    exact_bindings = {
        "operation_id": plan["operation_id"],
        "project_id": plan["project_id"],
        "source_commit": plan["source_commit"],
        "campaign_path": plan["campaign_path"],
        "campaign_sha256": plan["campaign_sha256"],
        "protocol_path": plan["protocol_path"],
        "protocol_sha256": plan["protocol_sha256"],
        "canonical_state_sha256": plan["canonical_state_sha256"],
        "canonical_authority_digest": plan["canonical_authority_digest"],
        "principal_attestation_digest": plan["principal_attestation_digest"],
        "trusted_base_identity": plan["trusted_base_identity"],
        "relative_parent_suffix": plan["relative_parent_suffix"],
        "relative_root_suffix": plan["relative_root_suffix"],
        "direct_parent_identity": plan["direct_parent_identity"],
        "direct_parent_expected_absent": plan["direct_parent_expected_absent"],
        "root_expected_absent": plan["root_expected_absent"],
        "import_manifest": plan["import_manifest"],
        "import_manifest_digest": plan["import_manifest_digest"],
    }
    if any(review[key] != value for key, value in exact_bindings.items()):
        raise ValueError("Card11 live review packet differs from its plan")
    if dict(review["coordinator_and_writer_epochs"]) != {
        "current_coordinator": "campaign_v4_idle",
        "proposed_coordinator": "campaign_v4_idle",
        "current_writer_epoch": None,
        "proposed_writer_epoch": 1,
        "terminal_workspace_lifecycle": "quiesced",
        "mission_authority": None,
    }:
        raise ValueError("Card11 live coordinator/writer epochs are not exact")
    resources = review["owned_resources_cost_and_retention"]
    if not isinstance(resources, Mapping) or dict(resources) != {
        "resource_scope": "one_fixed_default_rh_live_root",
        "provider_cost": "none",
        "retention_policy": plan["retention_policy"],
        "capacity_policy": plan["capacity_policy"],
    }:
        raise ValueError("Card11 live resources differ from the plan")
    if dict(review["verification_and_independent_review"]) != {
        "exact_source_precheck": "required_before_authorization",
        "c11_g_qualification_evidence": "required_as_prerequisite_evidence",
        "fresh_default_root_resolution": "required_before_effect",
        "post_closeout_source_recapture": "required",
        "operator_readback": "required_before_card12",
    }:
        raise ValueError("Card11 live verification contract is not exact")
    if dict(review["backup_restore_and_failback"]) != {
        "bound_backup": "required_during_action",
        "side_by_side_restore": "required_during_action",
        "fresh_process_reopens": 2,
        "restore_selection": "forbidden",
        "mission_auto_resume": "forbidden",
        "failback": "separately_authorized_later_only",
    }:
        raise ValueError("Card11 live backup/restore contract is not exact")
    if tuple(review["unresolved_risks"]) != (
        "live activation changes local workspace availability but proves no mathematics",
        "failure retains a blocked root and requires a fresh disposition decision",
        "Card 12 and later remain separately unauthorized",
    ):
        raise ValueError("Card11 live unresolved risks are incomplete")
    if tuple(review["non_goals"]) != (
        "no Campaign-to-Mission cutover",
        "no provider dispatch or public effect",
        "no restored-root selection or automatic retry",
        "no Admission decision or canonical mathematical mutation",
        "no claim that B0, B1, the Stieltjes bridge, or RH is proved",
    ):
        raise ValueError("Card11 live non-goals are incomplete")
    process = review["process_configuration"]
    expected_findings = {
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
    if (
        not isinstance(process, Mapping)
        or set(process) != {"sha256", "scalar_rollup", "findings"}
        or process["scalar_rollup"] is not None
        or deep_thaw(process["findings"]) != expected_findings
        or process["sha256"]
        != _digest(
            {
                "schema_version": "mathematical_research.card11_live_process_findings.v1",
                "findings": expected_findings,
            }
        )
    ):
        raise ValueError("Card11 live process findings are invalid or stale")
    for effect in (
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    ):
        if review[effect] != "none":
            raise ValueError("Card11 live review packet claims a forbidden effect")


def _validate_review_packet(
    review: Any,
    plan: Mapping[str, Any],
) -> None:
    if plan.get("purpose") == "live_activation":
        _validate_live_review_packet(review, plan)
        return
    if not isinstance(review, Mapping) or set(review) != _REVIEW_PACKET_KEYS:
        raise ValueError("Card11 review-packet fields are not exact")
    if (
        review["schema_version"]
        != "mathematical_research.card11_pre_activation_packet.v1"
        or review["gate"] != "c11_g_inactive_disposable_qualification"
        or review["purpose"] != "disposable_qualification"
        or review["execution_role"] != plan["execution_role"]
        or review["live_activation_authorized"] is not False
        or review["safe_default"]
        != "no_action_on_missing_rejected_expired_or_mismatched_approval"
    ):
        raise ValueError("Card11 review packet is not the disposable no-action gate")
    action = review["requested_action"]
    expected_operator_command = (
        "qualify"
        if plan["execution_role"] == "human_boundary_dry_run"
        else "internal_package_harness"
    )
    if not isinstance(action, Mapping) or dict(action) != {
        "operator_command": expected_operator_command,
        "store_command": "activate_campaign_observer",
        "scope": "one_disposable_generation",
        "retry_count": 0,
    }:
        raise ValueError("Card11 review action is not exact")
    exact_bindings = {
        "operation_id": plan["operation_id"],
        "project_id": plan["project_id"],
        "source_commit": plan["source_commit"],
        "campaign_path": plan["campaign_path"],
        "campaign_sha256": plan["campaign_sha256"],
        "protocol_path": plan["protocol_path"],
        "protocol_sha256": plan["protocol_sha256"],
        "canonical_state_sha256": plan["canonical_state_sha256"],
        "canonical_authority_digest": plan["canonical_authority_digest"],
        "principal_attestation_digest": plan["principal_attestation_digest"],
        "trusted_base_identity": plan["trusted_base_identity"],
        "relative_parent_suffix": plan["relative_parent_suffix"],
        "relative_root_suffix": plan["relative_root_suffix"],
        "direct_parent_identity": plan["direct_parent_identity"],
        "direct_parent_expected_absent": plan["direct_parent_expected_absent"],
        "root_expected_absent": plan["root_expected_absent"],
        "import_manifest": plan["import_manifest"],
        "import_manifest_digest": plan["import_manifest_digest"],
    }
    if any(review[key] != value for key, value in exact_bindings.items()):
        raise ValueError("Card11 review packet differs from its activation plan")
    epochs = review["coordinator_and_writer_epochs"]
    if not isinstance(epochs, Mapping) or dict(epochs) != {
        "current_coordinator": "campaign_v4_idle",
        "proposed_coordinator": "campaign_v4_idle",
        "current_writer_epoch": None,
        "proposed_writer_epoch": 1,
        "terminal_workspace_lifecycle": "quiesced",
        "mission_authority": None,
    }:
        raise ValueError("Card11 review coordinator/writer epochs are not exact")
    resources = review["owned_resources_cost_and_retention"]
    if (
        not isinstance(resources, Mapping)
        or set(resources)
        != {
            "resource_scope",
            "provider_cost",
            "retention_policy",
            "capacity_policy",
        }
        or resources["resource_scope"] != "caller_owned_disposable_base_only"
        or resources["provider_cost"] != "none"
        or resources["retention_policy"] != plan["retention_policy"]
        or resources["capacity_policy"] != plan["capacity_policy"]
    ):
        raise ValueError("Card11 review resources differ from the plan")
    verification = review["verification_and_independent_review"]
    expected_human_boundary = (
        "this_requested_action"
        if plan["execution_role"] == "human_boundary_dry_run"
        else "separate_required_not_satisfied"
    )
    if not isinstance(verification, Mapping) or dict(verification) != {
        "exact_source_precheck": "required_before_prompt",
        "focused_and_parent_preservation": "pending_c11_g_closeout",
        "three_fresh_replicas": "pending_c11_g_closeout",
        "independent_adversarial_review": "pending_c11_g_closeout",
        "real_local_human_dry_run": expected_human_boundary,
    }:
        raise ValueError("Card11 review verification fields are not exact")
    backup = review["backup_restore_and_failback"]
    if not isinstance(backup, Mapping) or dict(backup) != {
        "bound_backup": "required_during_action",
        "side_by_side_restore": "required_during_action",
        "fresh_process_reopens": 2,
        "restore_selection": "forbidden",
        "mission_auto_resume": "forbidden",
        "failback": "not_applicable_disposable_generation",
    }:
        raise ValueError("Card11 review backup/restore fields are not exact")
    if tuple(review["unresolved_risks"]) != (
        "finite software qualification cannot establish mathematical truth",
        "qualification remains incomplete until all C11-G evidence is reviewed",
        "retained disposable and backup bytes require later human-authorized disposition",
    ):
        raise ValueError("Card11 review requires explicit unresolved risks")
    if tuple(review["non_goals"]) != (
        "no live workspace activation",
        "no Campaign-to-Mission cutover",
        "no provider dispatch or public effect",
        "no Admission decision or canonical mathematical mutation",
        "no claim that B0, B1, the Stieltjes bridge, or RH is proved",
    ):
        raise ValueError("Card11 review requires explicit non-goals")
    process = review["process_configuration"]
    if not isinstance(process, Mapping) or set(process) != {
        "sha256",
        "scalar_rollup",
        "findings",
    }:
        raise ValueError("Card11 process-configuration fields are not exact")
    findings = process["findings"]
    if (
        process["scalar_rollup"] is not None
        or not isinstance(findings, Mapping)
        or set(findings) != _PROCESS_FINDING_KEYS
        or deep_thaw(findings)
        != _expected_process_findings(str(plan["execution_role"]))
        or process["sha256"]
        != _digest(
            {
                "schema_version": "mathematical_research.card11_process_findings.v1",
                "findings": deep_thaw(findings),
            }
        )
    ):
        raise ValueError("Card11 process findings are invalid or stale")
    for effect in (
        "provider_effect",
        "public_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    ):
        if review[effect] != "none":
            raise ValueError("Card11 review packet cannot claim an external effect")


@dataclass(frozen=True, slots=True)
class Card11ActivationPlan:
    """One exact pre-activation packet body with no approval authority."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        expected_keys = (
            _LIVE_PLAN_KEYS
            if frozen.get("purpose") == "live_activation"
            else _PLAN_KEYS
        )
        if set(frozen) != expected_keys:
            missing = sorted(expected_keys - set(frozen))
            extra = sorted(set(frozen) - expected_keys)
            raise ValueError(
                f"Card11 activation plan fields differ; missing={missing}, extra={extra}"
            )
        if frozen["schema_version"] != "mathematical_research.card11_activation_plan.v1":
            raise ValueError("unsupported Card11 activation-plan schema")
        for key in (
            "operation_id",
            "project_id",
            "actor",
            "actor_role",
            "host_identity",
            "principal_id",
            "relative_parent_suffix",
            "relative_root_suffix",
            "campaign_path",
            "campaign_status",
            "protocol_path",
            "canonical_project_ref",
        ):
            _require_text(frozen[key], key)
        if not _ID_RE.fullmatch(str(frozen["operation_id"])):
            raise ValueError("operation_id is not a safe typed identifier")
        if frozen["purpose"] not in {"disposable_qualification", "live_activation"}:
            raise ValueError("Card11 plan purpose is unsupported")
        if frozen["execution_role"] not in {
            "software_replica",
            "human_boundary_dry_run",
            "live_activation",
        }:
            raise ValueError("Card11 execution role is unsupported")
        expected_actor_role = {
            "software_replica": "software_replica_attestor",
            "human_boundary_dry_run": "local_human_operator",
            "live_activation": "task_explicit_agent_operator",
        }[str(frozen["execution_role"])]
        if frozen["actor_role"] != expected_actor_role:
            raise ValueError("Card11 actor role differs from its execution role")
        if (frozen["purpose"] == "live_activation") != (
            frozen["execution_role"] == "live_activation"
        ):
            raise ValueError("Card11 live purpose and execution role must agree")
        if frozen["purpose"] == "live_activation":
            stable_identity = frozen["stable_principal_identity"]
            stable_ref = stable_card11_principal_ref(stable_identity)
            if (
                frozen["stable_principal_ref"] != stable_ref
                or frozen["host_identity"] != stable_identity["host_name"]
                or frozen["actor"] != stable_identity["principal_name"]
                or frozen["principal_id"] != stable_identity["principal_sid"]
            ):
                raise ValueError(
                    "Card11 live plan stable principal binding is inconsistent"
                )
        if frozen["approved_command"] != "activate_campaign_observer":
            raise ValueError("Card11 plan authorizes exactly activate_campaign_observer")
        if frozen["campaign_schema_version"] != 4:
            raise ValueError("Card11 requires Campaign schema v4")
        if not _COMMIT_RE.fullmatch(str(frozen["source_commit"])):
            raise ValueError("source_commit must be a full lowercase Git commit")
        for key in (
            "principal_attestation_digest",
            "trusted_base_identity",
            "campaign_sha256",
            "protocol_sha256",
            "canonical_state_sha256",
            "canonical_authority_digest",
            "import_manifest_digest",
            "approval_packet_digest",
        ):
            _require_digest(frozen[key], key)
        parent_identity = frozen["direct_parent_identity"]
        parent_absent = frozen["direct_parent_expected_absent"]
        if not isinstance(parent_absent, bool) or not isinstance(
            frozen["root_expected_absent"], bool
        ):
            raise ValueError("Card11 absence bindings must be booleans")
        if parent_absent != (parent_identity is None):
            raise ValueError("direct-parent identity and expected-absence disagree")
        if parent_identity is not None:
            _require_digest(parent_identity, "direct_parent_identity")
        manifest = frozen["import_manifest"]
        if not isinstance(manifest, tuple) or tuple(manifest) != (
            str(frozen["campaign_path"]),
        ):
            raise ValueError("Card11 import manifest is exactly the Campaign slot")
        if _digest(list(manifest)) != frozen["import_manifest_digest"]:
            raise ValueError("Card11 import-manifest digest is stale")
        retention = frozen["retention_policy"]
        capacity = frozen["capacity_policy"]
        if not isinstance(retention, Mapping) or retention.get("automatic_delete") is not False:
            raise ValueError("Card11 retention must forbid automatic deletion")
        if not isinstance(capacity, Mapping) or set(capacity) != {
            "maximum_root_bytes",
            "minimum_free_bytes",
            "worst_case_staging_backup_bytes",
        }:
            raise ValueError("Card11 capacity policy is incomplete")
        if any(
            not isinstance(capacity[name], int)
            or isinstance(capacity[name], bool)
            or capacity[name] <= 0
            for name in capacity
        ):
            raise ValueError("Card11 capacity bounds must be positive integers")
        _validate_review_packet(frozen["review_packet"], frozen)
        if _digest(deep_thaw(frozen["review_packet"])) != frozen[
            "approval_packet_digest"
        ]:
            raise ValueError("Card11 approval digest differs from its review packet")
        for key in ("canonical_effect", "coordination_effect", "mathematical_effect"):
            if frozen[key] != "none":
                raise ValueError("Card11 activation plan is effect-neutral")
        if _parse_time(str(frozen["expires_at"]), "expires_at") <= _parse_time(
            str(frozen["created_at"]), "created_at"
        ):
            raise ValueError("Card11 activation plan expiry is not after creation")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 activation-plan digest does not match its document")

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "Card11ActivationPlan":
        copied = deep_thaw(deep_freeze(document))
        return cls(copied, _digest(copied))

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        result = deep_thaw(self.document)
        if include_digest:
            result["digest_sha256"] = self.digest_sha256
        return result


@dataclass(frozen=True, slots=True)
class Card11QualificationDescendantProof:
    """Closed proof that one exact v1 leaf is strictly below one C11-G parent."""

    document: Mapping[str, Any]
    digest_sha256: str
    _seal: object | None = field(default=None, repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if set(frozen) != _DESCENDANT_PROOF_KEYS:
            raise ValueError("Card11 descendant-proof fields are not exact")
        if (
            frozen["schema_version"]
            != "mathematical_research.card11_qualification_descendant_proof.v1"
        ):
            raise ValueError("unsupported Card11 descendant-proof schema")
        for key in (
            "parent_envelope_sha256",
            "child_plan_sha256",
            "child_review_packet_sha256",
            "child_leaf_subject_sha256",
            "fresh_principal_attestation_digest",
            "trusted_base_identity",
        ):
            _require_digest(frozen[key], key)
        for key in (
            "parent_authorization_id",
            "child_operation_id",
            "stable_principal_ref",
            "relative_root_suffix",
        ):
            _require_text(frozen[key], key)
        if not _COMMIT_RE.fullmatch(str(frozen["source_commit"])):
            raise ValueError("Card11 descendant source commit is invalid")
        if (
            frozen["parent_authorization_revision"] != 1
            or frozen["expected_parent_revocation_epoch"] != 0
            or frozen["child_operation_count"] != 1
            or frozen["retry_count"] != 0
            or frozen["one_use_capability_required"] is not True
        ):
            raise ValueError("Card11 descendant exceeds the finite parent accounting")
        if tuple(frozen["narrowed_dimensions"]) != _NARROWED_DIMENSIONS:
            raise ValueError("Card11 descendant is not genuinely narrower than its parent")
        if frozen["child_plan_sha256"] == frozen["parent_envelope_sha256"]:
            raise ValueError("Card11 descendant cannot equal its parent")
        child_created = _parse_time(str(frozen["child_created_at"]), "child_created_at")
        child_expires = _parse_time(str(frozen["child_expires_at"]), "child_expires_at")
        parent_expires = _parse_time(str(frozen["parent_expires_at"]), "parent_expires_at")
        if child_created >= child_expires or child_expires > parent_expires:
            raise ValueError("Card11 descendant expiry widens or invalidates its parent")
        subject = frozen["child_leaf_subject"]
        if not isinstance(subject, Mapping) or set(subject) != _LEAF_SUBJECT_KEYS:
            raise ValueError("Card11 descendant leaf subject is not exact")
        if (
            subject["schemaVersion"] != 1
            or subject["kind"] != "card11_disposable_qualification_packet"
            or subject["command"] != "qualify"
            or subject["sourceCommit"] != frozen["source_commit"]
            or subject["packetSha256"] != frozen["child_review_packet_sha256"]
            or subject["hostPrincipalRef"]
            != f"principal-attestation:{frozen['fresh_principal_attestation_digest']}"
            or subject["expiresAt"] != frozen["child_expires_at"]
        ):
            raise ValueError("Card11 descendant leaf subject differs from its exact child")
        _require_digest(subject["packetSha256"], "child_leaf_subject.packetSha256")
        _require_text(subject["nonce"], "child_leaf_subject.nonce")
        if _digest(deep_thaw(subject)) != frozen["child_leaf_subject_sha256"]:
            raise ValueError("Card11 descendant leaf-subject digest is stale")
        for key in ("live_activation_authorized", "c11_h_authorized"):
            if frozen[key] is not False:
                raise ValueError("Card11 descendant cannot cross C11-H")
        for key in (
            "provider_effect",
            "public_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            if frozen[key] != "none":
                raise ValueError("Card11 descendant must remain effect-neutral")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 descendant-proof digest is stale")

    @classmethod
    def from_document(
        cls, document: Mapping[str, Any]
    ) -> "Card11QualificationDescendantProof":
        copied = deep_thaw(deep_freeze(document))
        return cls(copied, _digest(copied))

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value

    def verify_issued(self) -> None:
        """Require a proof issued by the live strict-descendant builder.

        ``from_document`` deliberately remains available for evidence parsing,
        but reconstructed evidence is not an authorization credential.
        """

        if (
            type(self) is not Card11QualificationDescendantProof
            or self._seal is not _DESCENDANT_PROOF_SEAL
            or self._issuance_tag is None
        ):
            raise Card11ActivationError(
                "card11_descendant_proof_unissued",
                "Card11 descendant proof was not issued by the live Math builder",
            )
        expected = hmac.new(
            _DESCENDANT_PROOF_KEY,
            self.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(self._issuance_tag, expected):
            raise Card11ActivationError(
                "card11_descendant_proof_unissued",
                "Card11 descendant proof issuance authentication is invalid",
            )


def _issue_card11_qualification_descendant_proof(
    document: Mapping[str, Any],
) -> Card11QualificationDescendantProof:
    copied = deep_thaw(deep_freeze(document))
    proof = Card11QualificationDescendantProof(
        copied,
        _digest(copied),
        _seal=_DESCENDANT_PROOF_SEAL,
    )
    tag = hmac.new(
        _DESCENDANT_PROOF_KEY,
        proof.digest_sha256.encode("ascii"),
        hashlib.sha256,
    ).digest()
    object.__setattr__(proof, "_issuance_tag", tag)
    return proof


def build_card11_qualification_descendant_proof(
    *,
    parent: Card11QualificationAuthorizationEnvelope,
    plan: Card11ActivationPlan,
    principal_attestation: PrincipalAttestation,
    paths: TrustedLiveWorkspacePaths,
    child_leaf_subject: Mapping[str, Any],
    now: datetime | None = None,
) -> Card11QualificationDescendantProof:
    """Validate all live bindings and project one exact strict child proof."""

    if type(parent) is not Card11QualificationAuthorizationEnvelope:
        raise TypeError("Card11 descendants require an exact parent envelope")
    if type(plan) is not Card11ActivationPlan:
        raise TypeError("Card11 descendants require an exact activation plan")
    if type(paths) is not TrustedLiveWorkspacePaths:
        raise TypeError("Card11 descendants require exact trusted disposable paths")
    parent.verify_current(now=now)
    verify_principal_attestation(principal_attestation)
    child = plan.document
    if (
        child["purpose"] != "disposable_qualification"
        or child["execution_role"] != "human_boundary_dry_run"
        or child["actor_role"] != "local_human_operator"
        or child["approved_command"] != "activate_campaign_observer"
        or child["review_packet"]["requested_action"]["operator_command"]
        != "qualify"
        or child["review_packet"]["requested_action"]["scope"]
        != "one_disposable_generation"
        or child["review_packet"]["requested_action"]["retry_count"] != 0
    ):
        raise Card11ActivationError(
            "card11_descendant_scope_widened",
            "Card11 child plan is outside the disposable qualify scope",
        )

    parent_document = parent.document
    source = parent_document["source_bindings"]
    source_pairs = {
        "source_commit": "source_commit",
        "campaign_path": "campaign_path",
        "campaign_sha256": "campaign_sha256",
        "campaign_schema_version": "campaign_schema_version",
        "campaign_status": "campaign_status",
        "protocol_path": "protocol_path",
        "protocol_sha256": "protocol_sha256",
        "canonical_state_sha256": "canonical_state_sha256",
        "canonical_authority_digest": "canonical_authority_digest",
        "canonical_project_ref": "canonical_project_ref",
        "import_manifest": "import_manifest",
        "import_manifest_digest": "import_manifest_digest",
    }
    if any(child[child_key] != source[parent_key] for child_key, parent_key in source_pairs.items()):
        raise Card11ActivationError(
            "card11_descendant_source_drift",
            "Card11 child source differs from its preauthorized parent",
        )
    if child["project_id"] != parent_document["project_id"]:
        raise Card11ActivationError(
            "card11_descendant_project_mismatch",
            "Card11 child project differs from its preauthorized parent",
        )

    stable_identity = stable_card11_principal_identity(principal_attestation)
    stable_ref = stable_card11_principal_ref(stable_identity)
    if (
        deep_thaw(parent_document["principal_identity"]) != stable_identity
        or parent_document["principal_ref"] != stable_ref
        or child["host_identity"] != principal_attestation.host_name
        or child["actor"] != principal_attestation.principal_name
        or child["principal_id"] != principal_attestation.principal_sid
        or child["principal_attestation_digest"] != principal_attestation.sha256
    ):
        raise Card11ActivationError(
            "card11_descendant_principal_mismatch",
            "Card11 child principal differs from its preauthorized OS identity",
        )

    path_scope = parent_document["path_scope"]
    current_path_binding = {
        "host_identity": principal_attestation.host_name,
        "disposable_base_path": str(paths.known_folder_base),
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_identity": paths.direct_parent_identity,
        "direct_parent_expected_absent": paths.direct_parent_identity is None,
        "root_expected_absent": paths.root_observed_absent,
    }
    if any(path_scope[key] != value for key, value in current_path_binding.items()):
        raise Card11ActivationError(
            "card11_descendant_path_mismatch",
            "Card11 child path or physical identity differs from its parent",
        )
    if any(
        child[key] != value
        for key, value in (
            ("trusted_base_identity", paths.known_folder_base_identity),
            ("relative_parent_suffix", paths.parent_relative_suffix),
            ("relative_root_suffix", paths.root_relative_suffix),
            ("direct_parent_identity", paths.direct_parent_identity),
            ("direct_parent_expected_absent", paths.direct_parent_identity is None),
            ("root_expected_absent", paths.root_observed_absent),
        )
    ):
        raise Card11ActivationError(
            "card11_descendant_path_mismatch",
            "Card11 child plan does not bind the freshly resolved path",
        )
    if child["retention_policy"] != parent_document["retention_policy"]:
        raise Card11ActivationError(
            "card11_descendant_retention_widened",
            "Card11 child retention differs from its parent",
        )
    child_capacity = child["capacity_policy"]
    parent_capacity = parent_document["capacity_policy"]
    if (
        child_capacity["maximum_root_bytes"] > parent_capacity["maximum_root_bytes"]
        or child_capacity["worst_case_staging_backup_bytes"]
        > parent_capacity["worst_case_staging_backup_bytes"]
        or child_capacity["minimum_free_bytes"] < parent_capacity["minimum_free_bytes"]
    ):
        raise Card11ActivationError(
            "card11_descendant_capacity_widened",
            "Card11 child capacity ceilings widen its parent",
        )

    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    parent_created = _parse_time(str(parent_document["created_at"]), "parent created_at")
    parent_expires = _parse_time(str(parent_document["expires_at"]), "parent expires_at")
    child_created = _parse_time(str(child["created_at"]), "child created_at")
    child_expires = _parse_time(str(child["expires_at"]), "child expires_at")
    if child_created < parent_created or child_expires > parent_expires or current >= child_expires:
        raise Card11ActivationError(
            "card11_descendant_expiry_widened",
            "Card11 child time window is stale or outside its parent",
        )

    subject = deep_thaw(deep_freeze(child_leaf_subject))
    if not isinstance(subject, dict) or set(subject) != _LEAF_SUBJECT_KEYS:
        raise Card11ActivationError(
            "card11_descendant_subject_mismatch",
            "Card11 child leaf subject has unknown or missing fields",
        )
    expected_subject = {
        "schemaVersion": 1,
        "kind": "card11_disposable_qualification_packet",
        "packetSha256": child["approval_packet_digest"],
        "sourceCommit": child["source_commit"],
        "hostPrincipalRef": f"principal-attestation:{principal_attestation.sha256}",
        "command": "qualify",
        "expiresAt": child["expires_at"],
        "nonce": subject["nonce"],
    }
    if subject != expected_subject:
        raise Card11ActivationError(
            "card11_descendant_subject_mismatch",
            "Card11 child leaf subject does not bind the exact child plan",
        )

    proof_document = {
        "schema_version": "mathematical_research.card11_qualification_descendant_proof.v1",
        "parent_authorization_id": parent_document["authorization_id"],
        "parent_envelope_sha256": parent.digest_sha256,
        "parent_authorization_revision": parent_document["authorization_revision"],
        "expected_parent_revocation_epoch": parent_document["revocation_epoch"],
        "child_plan_sha256": plan.digest_sha256,
        "child_review_packet_sha256": child["approval_packet_digest"],
        "child_leaf_subject": subject,
        "child_leaf_subject_sha256": _digest(subject),
        "child_operation_id": child["operation_id"],
        "stable_principal_ref": stable_ref,
        "fresh_principal_attestation_digest": principal_attestation.sha256,
        "source_commit": child["source_commit"],
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_root_suffix": paths.root_relative_suffix,
        "child_created_at": child["created_at"],
        "child_expires_at": child["expires_at"],
        "parent_expires_at": parent_document["expires_at"],
        "narrowed_dimensions": list(_NARROWED_DIMENSIONS),
        "child_operation_count": 1,
        "retry_count": 0,
        "one_use_capability_required": True,
        "live_activation_authorized": False,
        "c11_h_authorized": False,
        "provider_effect": "none",
        "public_effect": "none",
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    return _issue_card11_qualification_descendant_proof(proof_document)


@dataclass(frozen=True, slots=True)
class Card11LiveActivationDescendantProof:
    """Process-issued proof binding one exact C11-H leaf to its live parent."""

    document: Mapping[str, Any]
    digest_sha256: str
    _seal: object | None = field(default=None, repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if set(frozen) != _LIVE_DESCENDANT_PROOF_KEYS:
            raise ValueError("Card11 live descendant-proof fields are not exact")
        if (
            frozen["schema_version"]
            != "mathematical_research.card11_live_activation_descendant_proof.v1"
        ):
            raise ValueError("unsupported Card11 live descendant-proof schema")
        for key in (
            "parent_envelope_sha256",
            "parent_exact_plan_sha256",
            "child_plan_sha256",
            "child_review_packet_sha256",
            "child_leaf_subject_sha256",
            "fresh_principal_attestation_digest",
            "trusted_base_identity",
        ):
            _require_digest(frozen[key], key)
        if frozen["parent_exact_plan_sha256"] != frozen["child_plan_sha256"]:
            raise ValueError("Card11 live descendant plan differs from its exact parent")
        if (
            frozen["parent_authorization_revision"] != 1
            or frozen["expected_parent_revocation_epoch"] != 0
            or frozen["child_operation_count"] != 1
            or frozen["retry_count"] != 0
            or frozen["one_use_capability_required"] is not True
            or tuple(frozen["narrowed_dimensions"]) != _LIVE_NARROWED_DIMENSIONS
        ):
            raise ValueError("Card11 live descendant exceeds finite accounting")
        subject = frozen["child_leaf_subject"]
        if not isinstance(subject, Mapping) or set(subject) != _LIVE_LEAF_SUBJECT_KEYS:
            raise ValueError("Card11 live leaf subject is not exact")
        if (
            subject["schemaVersion"] != 2
            or subject["kind"] != "card11_live_activation_packet"
            or subject["command"] != "activate"
            or subject["packetSha256"] != frozen["child_review_packet_sha256"]
            or subject["planSha256"] != frozen["child_plan_sha256"]
            or subject["sourceCommit"] != frozen["source_commit"]
            or subject["hostPrincipalRef"]
            != f"principal-attestation:{frozen['fresh_principal_attestation_digest']}"
            or subject["expiresAt"] != frozen["child_expires_at"]
            or _digest(deep_thaw(subject)) != frozen["child_leaf_subject_sha256"]
        ):
            raise ValueError("Card11 live leaf subject differs from its child")
        child_created = _parse_time(str(frozen["child_created_at"]), "child_created_at")
        child_expires = _parse_time(str(frozen["child_expires_at"]), "child_expires_at")
        parent_expires = _parse_time(str(frozen["parent_expires_at"]), "parent_expires_at")
        if child_created >= child_expires or child_expires > parent_expires:
            raise ValueError("Card11 live child expiry widens its parent")
        if (
            frozen["live_activation_authorized"] is not True
            or frozen["c11_h_authorized"] is not True
            or frozen["c12_plus_authorized"] is not False
            or deep_thaw(frozen["local_workspace_effect"])
            != CARD11_LIVE_LOCAL_WORKSPACE_EFFECT
        ):
            raise ValueError("Card11 live descendant has the wrong authority ceiling")
        for effect in (
            "provider_effect",
            "public_effect",
            "canonical_effect",
            "coordination_effect",
            "mathematical_effect",
        ):
            if frozen[effect] != "none":
                raise ValueError("Card11 live descendant claims a forbidden effect")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 live descendant-proof digest is stale")

    @classmethod
    def from_document(
        cls, document: Mapping[str, Any]
    ) -> "Card11LiveActivationDescendantProof":
        copied = deep_thaw(deep_freeze(document))
        return cls(copied, _digest(copied))

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value

    def verify_issued(self) -> None:
        if (
            type(self) is not Card11LiveActivationDescendantProof
            or self._seal is not _LIVE_DESCENDANT_PROOF_SEAL
            or self._issuance_tag is None
        ):
            raise Card11ActivationError(
                "card11_live_descendant_proof_unissued",
                "Card11 live descendant proof was not issued by the Math builder",
            )
        expected = hmac.new(
            _LIVE_DESCENDANT_PROOF_KEY,
            self.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(self._issuance_tag, expected):
            raise Card11ActivationError(
                "card11_live_descendant_proof_unissued",
                "Card11 live descendant proof authentication is invalid",
            )


def _issue_card11_live_activation_descendant_proof(
    document: Mapping[str, Any],
) -> Card11LiveActivationDescendantProof:
    copied = deep_thaw(deep_freeze(document))
    proof = Card11LiveActivationDescendantProof(
        copied,
        _digest(copied),
        _seal=_LIVE_DESCENDANT_PROOF_SEAL,
    )
    object.__setattr__(
        proof,
        "_issuance_tag",
        hmac.new(
            _LIVE_DESCENDANT_PROOF_KEY,
            proof.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest(),
    )
    return proof


def build_card11_live_activation_descendant_proof(
    *,
    parent: Card11LiveActivationAuthorizationEnvelope,
    child_plan: Card11ActivationPlan,
    paths: TrustedLiveWorkspacePaths,
    fresh_principal_attestation: PrincipalAttestation,
    child_leaf_subject: Mapping[str, Any],
    now: datetime | None = None,
) -> Card11LiveActivationDescendantProof:
    """Revalidate the default-root bindings and issue one exact live proof."""

    if type(parent) is not Card11LiveActivationAuthorizationEnvelope:
        raise TypeError("Card11 live descendants require the exact live parent")
    if type(child_plan) is not Card11ActivationPlan:
        raise TypeError("Card11 live descendants require an exact activation plan")
    if type(paths) is not TrustedLiveWorkspacePaths:
        raise TypeError("Card11 live descendants require freshly resolved trusted paths")
    parent.verify_current(now=now)
    verify_principal_attestation(fresh_principal_attestation)
    child = child_plan.document
    parent_document = parent.document
    if (
        child["purpose"] != "live_activation"
        or child["execution_role"] != "live_activation"
        or child["review_packet"]["requested_action"]["operator_command"]
        != "activate"
        or child["review_packet"]["requested_action"]["scope"]
        != "one_live_generation"
        or child["review_packet"]["requested_action"]["retry_count"] != 0
        or parent_document["exact_plan_sha256"] != child_plan.digest_sha256
        or parent_document["exact_review_packet_sha256"]
        != child["approval_packet_digest"]
        or parent_document["operation_id"] != child["operation_id"]
        or parent_document["project_id"] != child["project_id"]
    ):
        raise Card11ActivationError(
            "card11_live_descendant_scope_mismatch",
            "Card11 live child is not the exact plan frozen by its parent",
        )
    source = parent_document["source_bindings"]
    for key in (
        "source_commit",
        "campaign_path",
        "campaign_sha256",
        "campaign_schema_version",
        "campaign_status",
        "protocol_path",
        "protocol_sha256",
        "canonical_state_sha256",
        "canonical_authority_digest",
        "canonical_project_ref",
        "import_manifest",
        "import_manifest_digest",
    ):
        if child[key] != source[key]:
            raise Card11ActivationError(
                "card11_live_descendant_source_drift",
                "Card11 live child source differs from its parent",
            )
    stable_identity = stable_card11_principal_identity(fresh_principal_attestation)
    stable_ref = stable_card11_principal_ref(stable_identity)
    if (
        deep_thaw(parent_document["principal_identity"]) != stable_identity
        or parent_document["principal_ref"] != stable_ref
        or deep_thaw(child["stable_principal_identity"]) != stable_identity
        or child["stable_principal_ref"] != stable_ref
        or child["host_identity"] != fresh_principal_attestation.host_name
        or child["actor"] != fresh_principal_attestation.principal_name
        or child["principal_id"] != fresh_principal_attestation.principal_sid
    ):
        raise Card11ActivationError(
            "card11_live_descendant_principal_mismatch",
            "Card11 live child principal differs from current OS identity",
        )
    path_scope = parent_document["path_scope"]
    current_path = {
        "resource_scope": "one_fixed_default_rh_live_root",
        "host_identity": fresh_principal_attestation.host_name,
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_parent_suffix": paths.parent_relative_suffix,
        "relative_root_suffix": paths.root_relative_suffix,
        "direct_parent_identity": paths.direct_parent_identity,
        "direct_parent_expected_absent": paths.direct_parent_identity is None,
        "root_expected_absent": paths.root_observed_absent,
    }
    if deep_thaw(path_scope) != current_path or any(
        child[key] != value
        for key, value in (
            ("trusted_base_identity", paths.known_folder_base_identity),
            ("relative_parent_suffix", paths.parent_relative_suffix),
            ("relative_root_suffix", paths.root_relative_suffix),
            ("direct_parent_identity", paths.direct_parent_identity),
            ("direct_parent_expected_absent", paths.direct_parent_identity is None),
            ("root_expected_absent", paths.root_observed_absent),
        )
    ):
        raise Card11ActivationError(
            "card11_live_descendant_path_mismatch",
            "Card11 live child path differs from the freshly resolved default root",
        )
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    child_created = _parse_time(str(child["created_at"]), "child created_at")
    child_expires = _parse_time(str(child["expires_at"]), "child expires_at")
    parent_created = _parse_time(str(parent_document["created_at"]), "parent created_at")
    parent_expires = _parse_time(str(parent_document["expires_at"]), "parent expires_at")
    if child_created < parent_created or child_expires > parent_expires or current >= child_expires:
        raise Card11ActivationError(
            "card11_live_descendant_expiry_mismatch",
            "Card11 live child time window is stale or outside its parent",
        )
    subject = deep_thaw(deep_freeze(child_leaf_subject))
    expected_subject = {
        "schemaVersion": 2,
        "kind": "card11_live_activation_packet",
        "packetSha256": child["approval_packet_digest"],
        "planSha256": child_plan.digest_sha256,
        "sourceCommit": child["source_commit"],
        "hostPrincipalRef": (
            f"principal-attestation:{fresh_principal_attestation.sha256}"
        ),
        "command": "activate",
        "expiresAt": child["expires_at"],
        "nonce": subject.get("nonce") if isinstance(subject, Mapping) else None,
    }
    if not isinstance(subject, dict) or set(subject) != _LIVE_LEAF_SUBJECT_KEYS or subject != expected_subject:
        raise Card11ActivationError(
            "card11_live_descendant_subject_mismatch",
            "Card11 live leaf subject does not bind the exact child plan",
        )
    _require_text(subject["nonce"], "child_leaf_subject.nonce")
    proof_document = {
        "schema_version": "mathematical_research.card11_live_activation_descendant_proof.v1",
        "parent_authorization_id": parent_document["authorization_id"],
        "parent_envelope_sha256": parent.digest_sha256,
        "parent_authorization_revision": parent_document["authorization_revision"],
        "expected_parent_revocation_epoch": parent_document["revocation_epoch"],
        "parent_exact_plan_sha256": parent_document["exact_plan_sha256"],
        "child_plan_sha256": child_plan.digest_sha256,
        "child_review_packet_sha256": child["approval_packet_digest"],
        "child_leaf_subject": subject,
        "child_leaf_subject_sha256": _digest(subject),
        "child_operation_id": child["operation_id"],
        "stable_principal_ref": stable_ref,
        "fresh_principal_attestation_digest": fresh_principal_attestation.sha256,
        "source_commit": child["source_commit"],
        "trusted_base_identity": paths.known_folder_base_identity,
        "relative_root_suffix": paths.root_relative_suffix,
        "child_created_at": child["created_at"],
        "child_expires_at": child["expires_at"],
        "parent_expires_at": parent_document["expires_at"],
        "narrowed_dimensions": list(_LIVE_NARROWED_DIMENSIONS),
        "child_operation_count": 1,
        "retry_count": 0,
        "one_use_capability_required": True,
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
    return _issue_card11_live_activation_descendant_proof(proof_document)


@dataclass(frozen=True, slots=True)
class Card11ActivationPermit:
    permit_id: str
    plan_digest: str
    principal_attestation_digest: str
    approval_capability_digest: str
    approval_checkpoint_ref: str
    operation_id: str
    project_id: str
    actor: str
    actor_role: str
    host_identity: str
    trusted_base_identity: str
    relative_parent_suffix: str
    relative_root_suffix: str
    source_commit: str
    approved_command: str
    expires_at: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _PERMIT_SEAL:
            raise TypeError("Card11ActivationPermit is issued only by its authorizer")
        for value, label in (
            (self.plan_digest, "plan_digest"),
            (self.principal_attestation_digest, "principal_attestation_digest"),
            (self.approval_capability_digest, "approval_capability_digest"),
            (self.trusted_base_identity, "trusted_base_identity"),
        ):
            _require_digest(value, label)
        for value, label in (
            (self.permit_id, "permit_id"),
            (self.approval_checkpoint_ref, "approval_checkpoint_ref"),
            (self.operation_id, "operation_id"),
            (self.project_id, "project_id"),
            (self.actor, "actor"),
            (self.actor_role, "actor_role"),
            (self.host_identity, "host_identity"),
            (self.relative_parent_suffix, "relative_parent_suffix"),
            (self.relative_root_suffix, "relative_root_suffix"),
        ):
            _require_text(value, label)
        if not _COMMIT_RE.fullmatch(self.source_commit):
            raise ValueError("permit source_commit is invalid")
        if self.approved_command != "activate_campaign_observer":
            raise ValueError("permit command is not Card11 activation")
        _parse_time(self.expires_at, "permit expires_at")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "permit_id": self.permit_id,
            "plan_digest": self.plan_digest,
            "principal_attestation_digest": self.principal_attestation_digest,
            "approval_capability_digest": self.approval_capability_digest,
            "approval_checkpoint_ref": self.approval_checkpoint_ref,
            "operation_id": self.operation_id,
            "project_id": self.project_id,
            "actor": self.actor,
            "actor_role": self.actor_role,
            "host_identity": self.host_identity,
            "trusted_base_identity": self.trusted_base_identity,
            "relative_parent_suffix": self.relative_parent_suffix,
            "relative_root_suffix": self.relative_root_suffix,
            "source_commit": self.source_commit,
            "approved_command": self.approved_command,
            "expires_at": self.expires_at,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(self.to_mapping())

    def verify_issued(self, *, now: datetime | None = None) -> None:
        if type(self) is not Card11ActivationPermit or self._seal is not _PERMIT_SEAL:
            raise Card11ActivationError("card11_permit_forged", "permit type or seal is invalid")
        expected = hmac.new(
            _PERMIT_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(self._issuance_tag, expected):
            raise Card11ActivationError("card11_permit_forged", "permit issuance tag is invalid")
        current = now or datetime.now(timezone.utc)
        if current.astimezone(timezone.utc) >= _parse_time(self.expires_at, "expires_at"):
            raise Card11ActivationError("card11_permit_expired", "permit has expired")


def _mint_card11_activation_permit(
    *,
    plan: Card11ActivationPlan,
    principal_attestation_digest: str,
    approval_capability_digest: str,
    approval_checkpoint_ref: str,
    permit_id: str,
) -> Card11ActivationPermit:
    """Mint one already-authorized, exact-plan Card11 permit."""

    _require_digest(principal_attestation_digest, "principal_attestation_digest")
    if (
        plan.document["purpose"] != "live_activation"
        and principal_attestation_digest
        != plan.document["principal_attestation_digest"]
    ):
        raise Card11ActivationError(
            "card11_principal_mismatch", "principal attestation does not bind the plan"
        )
    permit = Card11ActivationPermit(
        permit_id=permit_id,
        plan_digest=plan.digest_sha256,
        principal_attestation_digest=principal_attestation_digest,
        approval_capability_digest=_require_digest(
            approval_capability_digest, "approval_capability_digest"
        ),
        approval_checkpoint_ref=_require_text(
            approval_checkpoint_ref, "approval_checkpoint_ref"
        ),
        operation_id=str(plan.document["operation_id"]),
        project_id=str(plan.document["project_id"]),
        actor=str(plan.document["actor"]),
        actor_role=str(plan.document["actor_role"]),
        host_identity=str(plan.document["host_identity"]),
        trusted_base_identity=str(plan.document["trusted_base_identity"]),
        relative_parent_suffix=str(plan.document["relative_parent_suffix"]),
        relative_root_suffix=str(plan.document["relative_root_suffix"]),
        source_commit=str(plan.document["source_commit"]),
        approved_command=str(plan.document["approved_command"]),
        expires_at=str(plan.document["expires_at"]),
        _seal=_PERMIT_SEAL,
    )
    object.__setattr__(
        permit,
        "_issuance_tag",
        hmac.new(_PERMIT_KEY, permit.digest_sha256.encode("ascii"), hashlib.sha256).digest(),
    )
    permit.verify_issued()
    return permit


def _issue_card11_activation_permit(
    *,
    plan: Card11ActivationPlan,
    principal_attestation_digest: str,
    approval_capability_digest: str,
    approval_checkpoint_ref: str,
    permit_id: str,
) -> Card11ActivationPermit:
    """Issue a software-test permit for one explicit internal replica plan."""

    requested_action = plan.document["review_packet"]["requested_action"]
    if (
        plan.document["purpose"] != "disposable_qualification"
        or plan.document["execution_role"] != "software_replica"
        or requested_action["operator_command"] != "internal_package_harness"
    ):
        raise Card11ActivationError(
            "card11_software_permit_role_forbidden",
            "the package-private issuer accepts only disposable software-replica plans",
        )
    if not approval_checkpoint_ref.startswith("approval-checkpoint:software-test:"):
        raise Card11ActivationError(
            "card11_software_authority_name_invalid",
            "software-replica approval references must be visibly software-test scoped",
        )
    if not permit_id.startswith("permit.software-test."):
        raise Card11ActivationError(
            "card11_software_authority_name_invalid",
            "software-replica permit identifiers must be visibly software-test scoped",
        )
    return _mint_card11_activation_permit(
        plan=plan,
        principal_attestation_digest=principal_attestation_digest,
        approval_capability_digest=approval_capability_digest,
        approval_checkpoint_ref=approval_checkpoint_ref,
        permit_id=permit_id,
    )


def authorize_card11_disposable_qualification(
    *,
    plan: Card11ActivationPlan,
    principal_attestation: PrincipalAttestation,
    approval_client: object,
    approval_capability: object,
    approval_subject: object,
    permit_id: str,
) -> Card11ActivationPermit:
    """Consume one Workstation-owned checkpoint and issue one Card-11 permit.

    The dependency is intentionally checked at the owner boundary rather than
    by accepting caller-authored JSON.  This function is limited to the
    disposable ``qualify`` subject; it cannot authorize C11-H live activation.
    """

    try:
        from workstation_approval_checkpoint import (
            ApprovalBrokerClient,
            ApprovalCheckpointCapability,
            ApprovalPacketSubject,
        )
    except ImportError as exc:  # pragma: no cover - deployment dependency guard
        raise Card11ActivationError(
            "card11_approval_client_unavailable",
            "the Workstation-owned approval checkpoint client is unavailable",
        ) from exc

    if (
        plan.document["purpose"] != "disposable_qualification"
        or plan.document["execution_role"] != "human_boundary_dry_run"
    ):
        raise Card11ActivationError(
            "card11_live_authority_forbidden",
            "the human Card-11 authorizer cannot approve a live or software-replica plan",
        )
    if type(principal_attestation) is not PrincipalAttestation:
        raise TypeError("Card11 authorization requires an exact principal attestation")
    verify_principal_attestation(principal_attestation)
    if principal_attestation.sha256 != plan.document["principal_attestation_digest"]:
        raise Card11ActivationError(
            "card11_principal_mismatch",
            "the live principal attestation differs from the activation plan",
        )
    if principal_attestation.host_name != plan.document["host_identity"]:
        raise Card11ActivationError(
            "card11_host_mismatch",
            "the live host differs from the activation plan",
        )
    if type(approval_client) is not ApprovalBrokerClient:
        raise TypeError("Card11 authorization requires the Workstation approval client")
    if type(approval_capability) is not ApprovalCheckpointCapability:
        raise TypeError("Card11 authorization requires a module-issued approval capability")
    if type(approval_subject) is not ApprovalPacketSubject:
        raise TypeError("Card11 authorization requires the exact Workstation packet subject")
    expected_principal_ref = f"principal-attestation:{principal_attestation.sha256}"
    if (
        approval_subject.kind != "card11_disposable_qualification_packet"
        or approval_subject.command != "qualify"
        or approval_subject.packet_sha256 != plan.document["approval_packet_digest"]
        or approval_subject.source_commit != plan.document["source_commit"]
        or approval_subject.host_principal_ref != expected_principal_ref
        or approval_subject.expires_at != plan.document["expires_at"]
    ):
        raise Card11ActivationError(
            "card11_approval_subject_mismatch",
            "the Workstation approval subject does not bind the activation plan",
        )

    issued = approval_client.verify_card11_checkpoint_capability(
        approval_capability,
        approval_subject,
    )
    consumed = approval_client.consume_card11_checkpoint_capability(
        approval_capability,
        approval_subject,
    )
    if issued.capability_id != consumed.capability_id:
        raise Card11ActivationError(
            "card11_approval_capability_changed",
            "the approval capability changed while it was consumed",
        )
    immutable_descriptor = {
        "capability_id": consumed.capability_id,
        "request_id": consumed.request_id,
        "subject": approval_subject.to_api_dict(),
        "terminal_checkpoint_sha256": consumed.terminal_checkpoint_sha256,
        "issued_at": consumed.issued_at,
        "expires_at": consumed.expires_at,
    }
    approval_capability_digest = _digest(immutable_descriptor)
    checkpoint_ref = (
        f"approval-checkpoint:{consumed.request_id}:{consumed.capability_id}"
    )
    if checkpoint_ref.startswith("approval-checkpoint:software-test:"):
        raise Card11ActivationError(
            "card11_human_authority_name_invalid",
            "the Workstation checkpoint cannot use the software-test namespace",
        )
    if not permit_id.startswith("permit.") or permit_id.startswith(
        "permit.software-test."
    ):
        raise Card11ActivationError(
            "card11_human_authority_name_invalid",
            "the human-bound permit identifier must remain outside software-test scope",
        )
    return _mint_card11_activation_permit(
        plan=plan,
        principal_attestation_digest=principal_attestation.sha256,
        approval_capability_digest=approval_capability_digest,
        approval_checkpoint_ref=checkpoint_ref,
        permit_id=permit_id,
    )


def authorize_card11_preauthorized_disposable_qualification(
    *,
    parent: Card11QualificationAuthorizationEnvelope,
    plan: Card11ActivationPlan,
    principal_attestation: PrincipalAttestation,
    approval_client: object,
    approval_capability: object,
    parent_subject: object,
    approval_subject: object,
    math_descendant_proof: Card11QualificationDescendantProof,
    workstation_descendant_proof: object,
    permit_id: str,
) -> Card11ActivationPermit:
    """Consume one strict wcap2 descendant without changing the v1 lane."""

    try:
        from workstation_approval_checkpoint import (
            ApprovalBrokerClient,
            ApprovalPacketSubject,
            Card11DescendantCapability,
            Card11DescendantProof,
            Card11PreauthorizationSubject,
        )
    except ImportError as exc:  # pragma: no cover - deployment dependency guard
        raise Card11ActivationError(
            "card11_approval_client_unavailable",
            "the Workstation-owned descendant approval client is unavailable",
        ) from exc

    if (
        plan.document["purpose"] != "disposable_qualification"
        or plan.document["execution_role"] != "human_boundary_dry_run"
    ):
        raise Card11ActivationError(
            "card11_live_authority_forbidden",
            "the preauthorized Card11 lane cannot approve a live or software-replica plan",
        )
    if type(parent) is not Card11QualificationAuthorizationEnvelope:
        raise TypeError("Card11 authorization requires the exact parent envelope")
    parent.verify_current()
    if type(principal_attestation) is not PrincipalAttestation:
        raise TypeError("Card11 authorization requires an exact principal attestation")
    verify_principal_attestation(principal_attestation)
    if (
        principal_attestation.sha256 != plan.document["principal_attestation_digest"]
        or principal_attestation.host_name != plan.document["host_identity"]
    ):
        raise Card11ActivationError(
            "card11_principal_mismatch",
            "the fresh principal attestation differs from the exact child plan",
        )
    if type(approval_client) is not ApprovalBrokerClient:
        raise TypeError("Card11 authorization requires the Workstation approval client")
    if type(approval_capability) is not Card11DescendantCapability:
        raise TypeError("Card11 authorization requires a module-issued wcap2 descendant")
    if type(parent_subject) is not Card11PreauthorizationSubject:
        raise TypeError("Card11 authorization requires the exact parent subject")
    if type(approval_subject) is not ApprovalPacketSubject:
        raise TypeError("Card11 authorization requires the exact v1 descendant subject")
    if type(math_descendant_proof) is not Card11QualificationDescendantProof:
        raise TypeError("Card11 authorization requires the Math-owned descendant proof")
    math_descendant_proof.verify_issued()
    if type(workstation_descendant_proof) is not Card11DescendantProof:
        raise TypeError("Card11 authorization requires the Workstation descendant projection")

    parent_document = parent.document
    parent_source = parent_document["source_bindings"]
    stable_identity = stable_card11_principal_identity(principal_attestation)
    stable_ref = stable_card11_principal_ref(stable_identity)
    if (
        parent_subject.envelope_sha256 != parent.digest_sha256
        or parent_subject.source_commit != parent_source["source_commit"]
        or parent_subject.host_principal_ref != parent_document["principal_ref"]
        or parent_subject.expires_at != parent_document["expires_at"]
    ):
        raise Card11ActivationError(
            "card11_parent_subject_mismatch",
            "the Workstation parent subject does not bind the exact Math parent envelope",
        )
    if (
        deep_thaw(parent_document["principal_identity"]) != stable_identity
        or parent_document["principal_ref"] != stable_ref
    ):
        raise Card11ActivationError(
            "card11_parent_principal_mismatch",
            "the current OS identity differs from the exact Math parent envelope",
        )

    child = plan.document
    source_pairs = {
        "source_commit": "source_commit",
        "campaign_path": "campaign_path",
        "campaign_sha256": "campaign_sha256",
        "campaign_schema_version": "campaign_schema_version",
        "campaign_status": "campaign_status",
        "protocol_path": "protocol_path",
        "protocol_sha256": "protocol_sha256",
        "canonical_state_sha256": "canonical_state_sha256",
        "canonical_authority_digest": "canonical_authority_digest",
        "canonical_project_ref": "canonical_project_ref",
        "import_manifest": "import_manifest",
        "import_manifest_digest": "import_manifest_digest",
    }
    if (
        child["project_id"] != parent_document["project_id"]
        or any(
            child[child_key] != parent_source[parent_key]
            for child_key, parent_key in source_pairs.items()
        )
    ):
        raise Card11ActivationError(
            "card11_parent_source_mismatch",
            "the child plan source differs from the exact Math parent envelope",
        )
    parent_path = parent_document["path_scope"]
    if any(
        child[child_key] != parent_path[parent_key]
        for child_key, parent_key in (
            ("host_identity", "host_identity"),
            ("trusted_base_identity", "trusted_base_identity"),
            ("relative_parent_suffix", "relative_parent_suffix"),
            ("relative_root_suffix", "relative_root_suffix"),
            ("direct_parent_identity", "direct_parent_identity"),
            ("direct_parent_expected_absent", "direct_parent_expected_absent"),
            ("root_expected_absent", "root_expected_absent"),
        )
    ):
        raise Card11ActivationError(
            "card11_parent_path_mismatch",
            "the child plan path differs from the exact Math parent envelope",
        )
    if child["retention_policy"] != parent_document["retention_policy"]:
        raise Card11ActivationError(
            "card11_parent_retention_mismatch",
            "the child retention policy differs from the exact Math parent envelope",
        )
    child_capacity = child["capacity_policy"]
    parent_capacity = parent_document["capacity_policy"]
    if (
        child_capacity["maximum_root_bytes"] > parent_capacity["maximum_root_bytes"]
        or child_capacity["worst_case_staging_backup_bytes"]
        > parent_capacity["worst_case_staging_backup_bytes"]
        or child_capacity["minimum_free_bytes"] < parent_capacity["minimum_free_bytes"]
    ):
        raise Card11ActivationError(
            "card11_parent_capacity_mismatch",
            "the child capacity policy widens the exact Math parent envelope",
        )

    expected_principal_ref = f"principal-attestation:{principal_attestation.sha256}"
    if (
        approval_subject.kind != "card11_disposable_qualification_packet"
        or approval_subject.command != "qualify"
        or approval_subject.packet_sha256 != plan.document["approval_packet_digest"]
        or approval_subject.source_commit != plan.document["source_commit"]
        or approval_subject.host_principal_ref != expected_principal_ref
        or approval_subject.expires_at != plan.document["expires_at"]
    ):
        raise Card11ActivationError(
            "card11_approval_subject_mismatch",
            "the Workstation descendant subject does not bind the child plan",
        )

    proof = math_descendant_proof.document
    if (
        proof["parent_authorization_id"]
        != parent_document["authorization_id"]
        or proof["parent_authorization_revision"]
        != parent_document["authorization_revision"]
        or proof["expected_parent_revocation_epoch"]
        != parent_document["revocation_epoch"]
        or deep_thaw(proof["child_leaf_subject"])
        != approval_subject.to_api_dict()
        or proof["child_plan_sha256"] != plan.digest_sha256
        or proof["child_review_packet_sha256"]
        != plan.document["approval_packet_digest"]
        or proof["fresh_principal_attestation_digest"]
        != principal_attestation.sha256
        or proof["stable_principal_ref"] != parent_subject.host_principal_ref
        or proof["parent_envelope_sha256"] != parent_subject.envelope_sha256
        or proof["parent_expires_at"] != parent_subject.expires_at
        or proof["source_commit"] != parent_subject.source_commit
        or proof["live_activation_authorized"] is not False
        or proof["c11_h_authorized"] is not False
    ):
        raise Card11ActivationError(
            "card11_descendant_proof_mismatch",
            "the Math-owned descendant proof does not bind the parent and child subjects",
        )
    projected = workstation_descendant_proof
    if (
        projected.parent_envelope_sha256 != proof["parent_envelope_sha256"]
        or projected.descendant_packet_sha256
        != proof["child_review_packet_sha256"]
        or projected.descendant_plan_sha256 != proof["child_plan_sha256"]
        or projected.source_commit != proof["source_commit"]
        or projected.parent_host_principal_ref != proof["stable_principal_ref"]
        or projected.descendant_host_principal_ref != expected_principal_ref
        or projected.operation_id != proof["child_operation_id"]
        or projected.retry_count != 0
        or projected.descendant_count != 1
        or projected.strictly_narrower is not True
        or projected.live_activation_authorized is not False
        or any(
            getattr(projected, effect) != "none"
            for effect in (
                "provider_effect",
                "public_effect",
                "canonical_effect",
                "coordination_effect",
                "mathematical_effect",
            )
        )
    ):
        raise Card11ActivationError(
            "card11_descendant_projection_mismatch",
            "the Workstation descendant projection differs from the Math proof",
        )

    issued = approval_client.verify_card11_descendant_capability(
        approval_capability,
        parent_subject,
        approval_subject,
        workstation_descendant_proof,
    )
    consumed = approval_client.consume_card11_descendant_capability(
        approval_capability,
        parent_subject,
        approval_subject,
        workstation_descendant_proof,
    )
    if issued.capability_id != consumed.capability_id:
        raise Card11ActivationError(
            "card11_approval_capability_changed",
            "the descendant capability changed while it was consumed",
        )
    immutable_descriptor = {
        "capability_id": consumed.capability_id,
        "request_id": consumed.request_id,
        "parent_request_id": consumed.parent_request_id,
        "subject": approval_subject.to_api_dict(),
        "parent_subject": parent_subject.to_api_dict(),
        "terminal_checkpoint_sha256": consumed.terminal_checkpoint_sha256,
        "parent_terminal_checkpoint_sha256": consumed.parent_terminal_checkpoint_sha256,
        "descendant_proof_sha256": consumed.descendant_proof_sha256,
        "issued_at": consumed.issued_at,
        "expires_at": consumed.expires_at,
    }
    approval_capability_digest = _digest(immutable_descriptor)
    checkpoint_ref = (
        f"approval-checkpoint:{consumed.parent_request_id}:{consumed.capability_id}"
    )
    if checkpoint_ref.startswith("approval-checkpoint:software-test:"):
        raise Card11ActivationError(
            "card11_human_authority_name_invalid",
            "the Workstation checkpoint cannot use the software-test namespace",
        )
    if not permit_id.startswith("permit.") or permit_id.startswith(
        "permit.software-test."
    ):
        raise Card11ActivationError(
            "card11_human_authority_name_invalid",
            "the human-bound permit identifier must remain outside software-test scope",
        )
    return _mint_card11_activation_permit(
        plan=plan,
        principal_attestation_digest=principal_attestation.sha256,
        approval_capability_digest=approval_capability_digest,
        approval_checkpoint_ref=checkpoint_ref,
        permit_id=permit_id,
    )


def authorize_card11_preauthorized_live_activation(
    *,
    parent: Card11LiveActivationAuthorizationEnvelope,
    plan: Card11ActivationPlan,
    principal_attestation: PrincipalAttestation,
    approval_client: object,
    approval_capability: object,
    parent_subject: object,
    approval_subject: object,
    math_descendant_proof: Card11LiveActivationDescendantProof,
    workstation_descendant_proof: object,
    permit_id: str,
) -> Card11ActivationPermit:
    """Consume one exact Workstation wcap3 descendant and mint one live permit."""

    try:
        from workstation_approval_checkpoint import (
            ApprovalBrokerClient,
            Card11LiveActivationSubject,
            Card11LiveDescendantCapability,
            Card11LiveDescendantProof,
            Card11LivePreauthorizationSubject,
        )
    except ImportError as exc:  # pragma: no cover - deployment dependency guard
        raise Card11ActivationError(
            "card11_live_approval_client_unavailable",
            "the Workstation-owned live activation client is unavailable",
        ) from exc
    if type(parent) is not Card11LiveActivationAuthorizationEnvelope:
        raise TypeError("Card11 live authorization requires the exact live parent")
    if type(plan) is not Card11ActivationPlan:
        raise TypeError("Card11 live authorization requires the exact activation plan")
    if (
        plan.document["purpose"] != "live_activation"
        or plan.document["execution_role"] != "live_activation"
        or parent.document["exact_plan_sha256"] != plan.digest_sha256
    ):
        raise Card11ActivationError(
            "card11_live_authority_scope_mismatch",
            "the live parent and exact activation plan differ",
        )
    parent.verify_current()
    verify_principal_attestation(principal_attestation)
    stable_identity = stable_card11_principal_identity(principal_attestation)
    stable_ref = stable_card11_principal_ref(stable_identity)
    if (
        deep_thaw(parent.document["principal_identity"]) != stable_identity
        or parent.document["principal_ref"] != stable_ref
        or deep_thaw(plan.document["stable_principal_identity"])
        != stable_identity
        or plan.document["stable_principal_ref"] != stable_ref
        or principal_attestation.host_name != plan.document["host_identity"]
        or principal_attestation.principal_name != plan.document["actor"]
        or principal_attestation.principal_sid != plan.document["principal_id"]
        or plan.document["actor_role"] != "task_explicit_agent_operator"
    ):
        raise Card11ActivationError(
            "card11_live_principal_mismatch",
            "the live principal attestation differs from the activation plan",
        )
    if type(approval_client) is not ApprovalBrokerClient:
        raise TypeError("Card11 live authorization requires the Workstation client")
    if type(approval_capability) is not Card11LiveDescendantCapability:
        raise TypeError("Card11 live authorization requires a module-issued wcap3")
    if type(parent_subject) is not Card11LivePreauthorizationSubject:
        raise TypeError("Card11 live authorization requires the exact parent subject")
    if type(approval_subject) is not Card11LiveActivationSubject:
        raise TypeError("Card11 live authorization requires the exact leaf subject")
    if type(math_descendant_proof) is not Card11LiveActivationDescendantProof:
        raise TypeError("Card11 live authorization requires the Math-owned proof")
    math_descendant_proof.verify_issued()
    if type(workstation_descendant_proof) is not Card11LiveDescendantProof:
        raise TypeError("Card11 live authorization requires the Workstation proof")

    parent_document = parent.document
    if (
        parent_subject.envelope_sha256 != parent.digest_sha256
        or parent_subject.plan_sha256 != plan.digest_sha256
        or parent_subject.source_commit != plan.document["source_commit"]
        or parent_subject.host_principal_ref != stable_ref
        or parent_subject.command != "authorize_activate"
        or parent_subject.expires_at != parent_document["expires_at"]
    ):
        raise Card11ActivationError(
            "card11_live_parent_subject_mismatch",
            "the Workstation live parent subject differs from the Math parent",
        )
    expected_principal_ref = f"principal-attestation:{principal_attestation.sha256}"
    if (
        approval_subject.packet_sha256
        != plan.document["approval_packet_digest"]
        or approval_subject.plan_sha256 != plan.digest_sha256
        or approval_subject.source_commit != plan.document["source_commit"]
        or approval_subject.host_principal_ref != expected_principal_ref
        or approval_subject.command != "activate"
        or approval_subject.expires_at != plan.document["expires_at"]
    ):
        raise Card11ActivationError(
            "card11_live_leaf_subject_mismatch",
            "the Workstation live leaf subject differs from the exact plan",
        )
    proof = math_descendant_proof.document
    projected = workstation_descendant_proof
    if (
        proof["parent_envelope_sha256"] != parent.digest_sha256
        or proof["parent_exact_plan_sha256"] != plan.digest_sha256
        or proof["child_plan_sha256"] != plan.digest_sha256
        or proof["child_review_packet_sha256"]
        != plan.document["approval_packet_digest"]
        or deep_thaw(proof["child_leaf_subject"])
        != approval_subject.to_api_dict()
        or proof["fresh_principal_attestation_digest"]
        != principal_attestation.sha256
        or proof["stable_principal_ref"] != stable_ref
        or projected.parent_envelope_sha256 != proof["parent_envelope_sha256"]
        or projected.parent_plan_sha256 != proof["parent_exact_plan_sha256"]
        or projected.descendant_packet_sha256
        != proof["child_review_packet_sha256"]
        or projected.descendant_plan_sha256 != proof["child_plan_sha256"]
        or projected.source_commit != proof["source_commit"]
        or projected.parent_host_principal_ref != stable_ref
        or projected.descendant_host_principal_ref != expected_principal_ref
        or projected.operation_id != proof["child_operation_id"]
        or projected.retry_count != 0
        or projected.descendant_count != 1
        or projected.strictly_narrower is not True
        or projected.live_activation_authorized is not True
        or projected.c11h_authorized is not True
        or projected.c12_plus_authorized is not False
        or projected.local_workspace_effect
        != "one_default_rh_pre_cutover_observer_activation"
        or any(
            getattr(projected, effect) != "none"
            for effect in (
                "provider_effect",
                "public_effect",
                "canonical_effect",
                "coordination_effect",
                "mathematical_effect",
            )
        )
    ):
        raise Card11ActivationError(
            "card11_live_descendant_projection_mismatch",
            "the Workstation live descendant projection differs from the Math proof",
        )
    if not permit_id.startswith("permit.live."):
        raise Card11ActivationError(
            "card11_live_permit_id_invalid",
            "the live permit identifier must remain visibly live scoped",
        )

    with _LIVE_AUTHORIZATION_LOCK:
        if math_descendant_proof.digest_sha256 in _CONSUMED_LIVE_AUTHORIZATION_PROOFS:
            raise Card11ActivationError(
                "card11_live_descendant_replayed",
                "the Math live descendant proof was already consumed",
            )
        issued = approval_client.verify_card11_live_descendant_capability(
            approval_capability,
            parent_subject,
            approval_subject,
            workstation_descendant_proof,
        )
        consumed = approval_client.consume_card11_live_descendant_capability(
            approval_capability,
            parent_subject,
            approval_subject,
            workstation_descendant_proof,
        )
        if issued.capability_id != consumed.capability_id:
            raise Card11ActivationError(
                "card11_live_approval_capability_changed",
                "the live descendant capability changed while consumed",
            )
        _CONSUMED_LIVE_AUTHORIZATION_PROOFS.add(
            math_descendant_proof.digest_sha256
        )
    immutable_descriptor = {
        "capability_id": consumed.capability_id,
        "request_id": consumed.request_id,
        "parent_request_id": consumed.parent_request_id,
        "subject": approval_subject.to_api_dict(),
        "parent_subject": parent_subject.to_api_dict(),
        "terminal_checkpoint_sha256": consumed.terminal_checkpoint_sha256,
        "parent_terminal_checkpoint_sha256": consumed.parent_terminal_checkpoint_sha256,
        "descendant_proof_sha256": consumed.descendant_proof_sha256,
        "issued_at": consumed.issued_at,
        "expires_at": consumed.expires_at,
    }
    checkpoint_ref = (
        f"live-approval-checkpoint:{consumed.parent_request_id}:"
        f"{consumed.capability_id}"
    )
    return _mint_card11_activation_permit(
        plan=plan,
        principal_attestation_digest=principal_attestation.sha256,
        approval_capability_digest=_digest(immutable_descriptor),
        approval_checkpoint_ref=checkpoint_ref,
        permit_id=permit_id,
    )


@dataclass(frozen=True, slots=True)
class ProvisioningCapability:
    operation_id: str
    project_id: str
    plan_digest: str
    permit_digest: str
    grant_digest: str
    lease_digest: str
    lease_id: str
    trusted_base_identity: str
    parent_identity: str
    relative_root_suffix: str
    nonce: str
    expires_at: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _PROVISIONING_SEAL:
            raise TypeError("ProvisioningCapability is issued only by the Card11 grant exchange")
        for name in (
            "plan_digest",
            "permit_digest",
            "grant_digest",
            "lease_digest",
            "trusted_base_identity",
            "parent_identity",
        ):
            _require_digest(getattr(self, name), name)
        for name in (
            "operation_id",
            "project_id",
            "lease_id",
            "relative_root_suffix",
            "nonce",
        ):
            _require_text(getattr(self, name), name)

    def to_mapping(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "project_id": self.project_id,
            "plan_digest": self.plan_digest,
            "permit_digest": self.permit_digest,
            "grant_digest": self.grant_digest,
            "lease_digest": self.lease_digest,
            "lease_id": self.lease_id,
            "trusted_base_identity": self.trusted_base_identity,
            "parent_identity": self.parent_identity,
            "relative_root_suffix": self.relative_root_suffix,
            "nonce": self.nonce,
            "expires_at": self.expires_at,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(self.to_mapping())

    def verify_issued(self, *, now: datetime | None = None) -> None:
        if type(self) is not ProvisioningCapability or self._seal is not _PROVISIONING_SEAL:
            raise Card11ActivationError(
                "card11_provisioning_forged", "provisioning capability is forged"
            )
        expected = hmac.new(
            _PROVISIONING_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(self._issuance_tag, expected):
            raise Card11ActivationError(
                "card11_provisioning_forged", "provisioning issuance tag is invalid"
            )
        current = now or datetime.now(timezone.utc)
        if current.astimezone(timezone.utc) >= _parse_time(self.expires_at, "expires_at"):
            raise Card11ActivationError(
                "card11_provisioning_expired", "provisioning capability has expired"
            )


def _issue_provisioning_capability(**values: Any) -> ProvisioningCapability:
    capability = ProvisioningCapability(_seal=_PROVISIONING_SEAL, **values)
    object.__setattr__(
        capability,
        "_issuance_tag",
        hmac.new(
            _PROVISIONING_KEY,
            capability.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest(),
    )
    capability.verify_issued()
    return capability


@dataclass(frozen=True, slots=True)
class Card11StoreCapability:
    capability_kind: str
    operation_id: str
    project_id: str
    root_identity: str
    operating_mode: str
    writer_epoch: int | None
    command_id: str | None
    expected_project_commit: int
    expected_root_digest: str
    canonical_authority_digest: str
    genesis_digest: str
    lease_digest: str
    lease_id: str
    nonce: str
    expires_at: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _STORE_CAPABILITY_SEAL:
            raise TypeError("Card11StoreCapability is issued only by WorkspaceStore")
        if self.capability_kind not in {
            "claim_writer",
            "activate_campaign_observer",
            "release_writer",
            "fail_card11_activation",
        }:
            raise ValueError("unsupported Card11 store capability kind")
        if self.operating_mode != "pre_cutover_observer":
            raise ValueError("Card11 store capability is bound to another mode")
        if self.expected_project_commit < 0:
            raise ValueError("Card11 capability commit must be nonnegative")
        if self.capability_kind == "claim_writer" and self.writer_epoch is not None:
            raise ValueError("claim-writer capability cannot pre-bind an epoch")
        if self.capability_kind != "claim_writer" and (
            self.writer_epoch is None or self.writer_epoch < 1
        ):
            raise ValueError("post-claim Card11 capability requires an epoch")
        if self.capability_kind == "activate_campaign_observer" and not self.command_id:
            raise ValueError("activation command capability requires command_id")
        for name in (
            "root_identity",
            "expected_root_digest",
            "canonical_authority_digest",
            "genesis_digest",
            "lease_digest",
        ):
            _require_digest(getattr(self, name), name)
        for name in ("operation_id", "project_id", "lease_id", "nonce"):
            _require_text(getattr(self, name), name)

    def to_mapping(self) -> dict[str, Any]:
        return {
            "capability_kind": self.capability_kind,
            "operation_id": self.operation_id,
            "project_id": self.project_id,
            "root_identity": self.root_identity,
            "operating_mode": self.operating_mode,
            "writer_epoch": self.writer_epoch,
            "command_id": self.command_id,
            "expected_project_commit": self.expected_project_commit,
            "expected_root_digest": self.expected_root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "genesis_digest": self.genesis_digest,
            "lease_digest": self.lease_digest,
            "lease_id": self.lease_id,
            "nonce": self.nonce,
            "expires_at": self.expires_at,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(self.to_mapping())

    def verify_issued(self, *, now: datetime | None = None, allow_expired_failure: bool = False) -> None:
        if type(self) is not Card11StoreCapability or self._seal is not _STORE_CAPABILITY_SEAL:
            raise Card11ActivationError(
                "card11_store_capability_forged", "store capability is forged"
            )
        expected = hmac.new(
            _STORE_CAPABILITY_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(self._issuance_tag, expected):
            raise Card11ActivationError(
                "card11_store_capability_forged", "store capability issuance tag is invalid"
            )
        current = now or datetime.now(timezone.utc)
        if current.astimezone(timezone.utc) >= _parse_time(self.expires_at, "expires_at"):
            if not (allow_expired_failure and self.capability_kind == "fail_card11_activation"):
                raise Card11ActivationError(
                    "card11_store_capability_expired", "store capability has expired"
                )


def _issue_card11_store_capability(**values: Any) -> Card11StoreCapability:
    capability = Card11StoreCapability(_seal=_STORE_CAPABILITY_SEAL, **values)
    object.__setattr__(
        capability,
        "_issuance_tag",
        hmac.new(
            _STORE_CAPABILITY_KEY,
            capability.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest(),
    )
    capability.verify_issued(
        allow_expired_failure=capability.capability_kind == "fail_card11_activation"
    )
    return capability


@dataclass(frozen=True, slots=True)
class Card11ActivationCommandSource:
    """Exact composition of Card11, Campaign, and Evidence owners."""

    operation_id: str
    activation_plan_digest: str
    observation: object
    closure: ClosureManifest
    evidence: EvidenceItemRevision
    blob: BlobRecord
    provenance: Mapping[str, Any]
    independence: Mapping[str, Any]
    import_manifest_digest: str
    capability: Card11StoreCapability

    def __post_init__(self) -> None:
        from .campaign_compatibility import CampaignObservation

        if type(self.observation) is not CampaignObservation:
            raise TypeError("Card11 activation source requires exact CampaignObservation")
        if getattr(self.observation, "compatibility_version", None) != 2:
            raise ValueError("Card11 activation requires compatibility observation v2")
        self.closure.verify_issued(for_commit=True)
        if type(self.evidence) is not EvidenceItemRevision or type(self.blob) is not BlobRecord:
            raise TypeError("Card11 activation source requires exact Evidence values")
        if self.blob.sha256 not in self.closure.blob_sha256s:
            raise ValueError("Card11 source blob is absent from its closure")
        if tuple(self.evidence.blob_roles) != (("primary", self.blob.sha256),):
            raise ValueError("Card11 administrative Evidence has one exact primary blob")
        if self.capability.capability_kind != "activate_campaign_observer":
            raise ValueError("Card11 source has the wrong store capability")
        if self.capability.operation_id != self.operation_id:
            raise ValueError("Card11 source crosses activation operations")
        for value, label in (
            (self.activation_plan_digest, "activation_plan_digest"),
            (self.import_manifest_digest, "import_manifest_digest"),
        ):
            _require_digest(value, label)
        object.__setattr__(self, "provenance", deep_freeze(self.provenance))
        object.__setattr__(self, "independence", deep_freeze(self.independence))

    @property
    def digest_sha256(self) -> str:
        return _digest(
            {
                "operation_id": self.operation_id,
                "activation_plan_digest": self.activation_plan_digest,
                "observation_digest": self.observation.digest_sha256,
                "closure_digest": self.closure.manifest_sha256,
                "evidence": self.evidence.to_payload(),
                "blob": self.blob.to_payload(),
                "provenance": deep_thaw(self.provenance),
                "independence": deep_thaw(self.independence),
                "import_manifest_digest": self.import_manifest_digest,
                "capability_digest": self.capability.digest_sha256,
            }
        )


__all__ = [
    "authorize_card11_disposable_qualification",
    "authorize_card11_preauthorized_live_activation",
    "authorize_card11_preauthorized_disposable_qualification",
    "build_card11_live_activation_descendant_proof",
    "build_card11_qualification_descendant_proof",
    "CARD11_LIVE_LOCAL_WORKSPACE_EFFECT",
    "CARD11_LIVE_ROOT_EFFECT",
    "Card11ActivationCommandSource",
    "Card11ActivationError",
    "Card11ActivationPermit",
    "Card11ActivationPlan",
    "Card11LiveActivationAuthorizationEnvelope",
    "Card11LiveActivationDescendantProof",
    "Card11QualificationAuthorizationEnvelope",
    "Card11QualificationDescendantProof",
    "Card11StoreCapability",
    "ProvisioningCapability",
    "stable_card11_principal_identity",
    "stable_card11_principal_ref",
]
