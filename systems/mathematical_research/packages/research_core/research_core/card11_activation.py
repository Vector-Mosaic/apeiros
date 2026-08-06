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
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .evidence_store import BlobRecord, ClosureManifest, EvidenceItemRevision
from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .workspace_paths import (
    PrincipalAttestation,
    verify_principal_attestation,
)


_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,191}$")
_PERMIT_SEAL = object()
_PERMIT_KEY = os.urandom(32)
_PROVISIONING_SEAL = object()
_PROVISIONING_KEY = os.urandom(32)
_STORE_CAPABILITY_SEAL = object()
_STORE_CAPABILITY_KEY = os.urandom(32)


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


def _validate_review_packet(
    review: Any,
    plan: Mapping[str, Any],
) -> None:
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
        if set(frozen) != _PLAN_KEYS:
            missing = sorted(_PLAN_KEYS - set(frozen))
            extra = sorted(set(frozen) - _PLAN_KEYS)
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
        }:
            raise ValueError("Card11 execution role is unsupported")
        expected_actor_role = (
            "software_replica_attestor"
            if frozen["execution_role"] == "software_replica"
            else "local_human_operator"
        )
        if frozen["actor_role"] != expected_actor_role:
            raise ValueError("Card11 actor role differs from its execution role")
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

    if principal_attestation_digest != plan.document["principal_attestation_digest"]:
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
    "Card11ActivationCommandSource",
    "Card11ActivationError",
    "Card11ActivationPermit",
    "Card11ActivationPlan",
    "Card11StoreCapability",
    "ProvisioningCapability",
]
